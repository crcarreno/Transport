import io
import os
import uuid
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
from flask_login import current_user, login_required
from PIL import Image
from sqlalchemy.exc import IntegrityError
from werkzeug.utils import secure_filename

from app.extensions import db
from app.logging_db import registrar_log
from app.models import (
    Camion,
    Categoria,
    Chofer,
    Documento,
    Empresa,
    Ruta,
    Viaje,
    ViajeImagen,
)
from app.services import (
    calcular_descuentos_viaje,
    crear_cuenta_viaje,
    cuenta_cobro_vigente,
    eliminar_viaje,
    estimacion_para_viajes,
    sync_documento_viaje,
    tarifa_para,
    vecinos_navegacion,
)
from app.urls import current_return, safe_return
from app.utils import format_date, format_money, parse_date, parse_decimal, parse_int

bp = Blueprint("viajes", __name__)

ESTADOS_COBRO = ("pendiente", "parcial", "cobrado")
_DOC_TO_VIAJE = {"pagado": "cobrado", "parcial": "parcial", "pendiente": "pendiente"}

# Imágenes de guía por viaje.
_EXTENSIONES_PERMITIDAS = {"jpg", "jpeg", "png", "webp"}
_MIMETYPES_PERMITIDOS = {
    "image/jpeg": "JPEG",
    "image/jpg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
# Formato detectado por Pillow -> (extensiones admitidas, extensión guardada,
# mimetype canónico).
_FORMATOS_IMAGEN = {
    "JPEG": ({"jpg", "jpeg"}, "jpg", "image/jpeg"),
    "PNG": ({"png"}, "png", "image/png"),
    "WEBP": ({"webp"}, "webp", "image/webp"),
}
_MAX_IMAGEN_BYTES = 10 * 1024 * 1024
_OBJETIVO_IMAGEN_BYTES = 1024 * 1024
_MAX_LADO_PX = 2560
_CALIDADES_COMPRESION = (90, 85, 80, 75)


def _upload_root():
    return current_app.config["UPLOAD_FOLDER"]


def _ruta_imagen(imagen):
    return os.path.join(_upload_root(), str(imagen.viaje_id), imagen.filename)


def _borrar_archivo(ruta):
    try:
        os.remove(ruta)
    except FileNotFoundError:
        pass
    except OSError:
        current_app.logger.warning("No se pudo eliminar el archivo %s", ruta)


def _borrar_archivos(guardados):
    for _imagen, ruta in guardados:
        _borrar_archivo(ruta)


def _extension(filename):
    filename = (filename or "").strip()
    if "." not in filename:
        return ""
    return filename.rsplit(".", 1)[1].lower()


def _formato_imagen(data):
    """Devuelve el formato real de la imagen o lanza ValueError."""
    try:
        with Image.open(io.BytesIO(data)) as imagen:
            imagen.verify()
        with Image.open(io.BytesIO(data)) as imagen:
            return (imagen.format or "").upper()
    except Exception as error:  # Pillow lanza excepciones variadas
        raise ValueError("El archivo no es una imagen válida.") from error


def _modo_para_guardar(imagen, formato):
    tiene_alfa = imagen.mode in ("RGBA", "LA") or (
        imagen.mode == "P" and "transparency" in imagen.info
    )
    if formato in ("PNG", "WEBP") and tiene_alfa:
        return imagen.convert("RGBA")
    if formato == "JPEG" and imagen.mode not in ("RGB", "L"):
        return imagen.convert("RGB")
    return imagen


def _comprimir_imagen(data, formato):
    """Reduce una imagen a <= 1 MB si es posible.

    Devuelve ``(bytes, bajo_objetivo)``. Nunca amplía la imagen. Para PNG se
    mantiene la transparencia; para JPEG se descarta (no la soporta).
    """
    with Image.open(io.BytesIO(data)) as imagen:
        imagen.load()
        imagen = _modo_para_guardar(imagen, formato)
        if max(imagen.size) > _MAX_LADO_PX:
            imagen.thumbnail(
                (_MAX_LADO_PX, _MAX_LADO_PX), Image.Resampling.LANCZOS
            )

        mejor = None
        for calidad in _CALIDADES_COMPRESION:
            buffer = io.BytesIO()
            opciones = {"format": formato, "optimize": True}
            if formato == "PNG":
                opciones["compress_level"] = 9
            else:
                opciones["quality"] = calidad
            imagen.save(buffer, **opciones)
            resultado = buffer.getvalue()
            if mejor is None or len(resultado) < len(mejor):
                mejor = resultado
            if len(resultado) <= _OBJETIVO_IMAGEN_BYTES:
                return resultado, True
        return mejor, False


def _procesar_imagen(viaje, archivo):
    """Valida y guarda una imagen de un viaje (sin hacer commit).

    Devuelve ``(ViajeImagen, ruta_absoluta)``. Lanza ``ValueError`` cuando el
    archivo no es una imagen admitida.
    """
    filename_original = archivo.filename or ""
    nombre_mostrar = (secure_filename(filename_original) or "imagen")[:255]
    extension = _extension(filename_original)
    if extension not in _EXTENSIONES_PERMITIDAS:
        raise ValueError(
            f"«{nombre_mostrar}»: formato no permitido. "
            "Use JPG, JPEG, PNG o WEBP."
        )

    mimetype_cliente = (archivo.mimetype or "").lower()
    formato_mimetype = _MIMETYPES_PERMITIDOS.get(mimetype_cliente)
    if mimetype_cliente and formato_mimetype is None:
        raise ValueError(f"«{nombre_mostrar}»: tipo de archivo no permitido.")

    data = archivo.read()
    if not data:
        raise ValueError(f"«{nombre_mostrar}»: el archivo está vacío.")
    original_size = len(data)
    if original_size > _MAX_IMAGEN_BYTES:
        raise ValueError(f"«{nombre_mostrar}»: supera el límite de 10 MB.")

    formato = _formato_imagen(data)
    if formato not in _FORMATOS_IMAGEN:
        raise ValueError(f"«{nombre_mostrar}»: formato de imagen no permitido.")
    extensiones, extension_guardada, mimetype = _FORMATOS_IMAGEN[formato]
    if extension not in extensiones:
        raise ValueError(
            f"«{nombre_mostrar}»: la extensión no coincide con el contenido."
        )
    if formato_mimetype is not None and formato_mimetype != formato:
        raise ValueError(
            f"«{nombre_mostrar}»: el tipo declarado no coincide con el contenido."
        )

    comprimida = False
    supera_limite = False
    salida = data
    if original_size > _OBJETIVO_IMAGEN_BYTES:
        comprimida = True
        comprimida_bytes, _bajo_objetivo = _comprimir_imagen(data, formato)
        if comprimida_bytes is None or len(comprimida_bytes) >= original_size:
            # La compresión no reduce el tamaño: conservar el original.
            salida = data
            comprimida = False
        else:
            salida = comprimida_bytes
        supera_limite = len(salida) > _OBJETIVO_IMAGEN_BYTES

    carpeta = os.path.join(_upload_root(), str(viaje.id))
    os.makedirs(carpeta, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{extension_guardada}"
    ruta = os.path.join(carpeta, filename)
    try:
        with open(ruta, "wb") as destino:
            destino.write(salida)
    except OSError:
        _borrar_archivo(ruta)
        raise

    imagen = ViajeImagen(
        viaje=viaje,
        filename=filename,
        original_name=nombre_mostrar,
        mimetype=mimetype,
        size=len(salida),
        original_size=original_size,
        comprimida=comprimida,
        supera_limite=supera_limite,
    )
    db.session.add(imagen)
    return imagen, ruta


def _procesar_imagenes(viaje):
    """Procesa ``request.files['imagenes']`` sin impedir el guardado del viaje."""
    guardados = []
    for archivo in request.files.getlist("imagenes"):
        if archivo is None or not archivo.filename:
            continue
        try:
            guardados.append(_procesar_imagen(viaje, archivo))
        except ValueError as error:
            flash(str(error), "warning")
        except Exception:
            current_app.logger.exception(
                "Error procesando imagen del viaje %s", viaje.id
            )
            flash(f"No se pudo procesar «{archivo.filename}».", "warning")
    return guardados


def _imagenes_por_viaje(ids):
    info = {}
    if not ids:
        return info
    imagenes = (
        ViajeImagen.query.filter(ViajeImagen.viaje_id.in_(ids))
        .order_by(ViajeImagen.id)
        .all()
    )
    for imagen in imagenes:
        info.setdefault(imagen.viaje_id, []).append(imagen)
    return info


def _money(value):
    return (value or Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _aviso_viatico_dia(viaje):
    if not viaje.chofer_id or not viaje.viatico or viaje.viatico <= 0:
        return

    otros = Viaje.query.filter(
        Viaje.chofer_id == viaje.chofer_id,
        Viaje.fecha == viaje.fecha,
        Viaje.viatico > 0,
        Viaje.id != viaje.id,
    ).all()
    if not otros:
        return

    total = sum((otro.viatico or Decimal("0") for otro in otros), Decimal("0"))
    flash(
        "Aviso: ya existe un viático de "
        f"{format_money(total)} para este chofer el {format_date(viaje.fecha)}. "
        "El viático diario normal es $5; si es un viaje adicional no repitas los "
        "$5. Después de las 6 PM puedes asignar $3 extra.",
        "warning",
    )


_CAMPOS_TARIFA_ENTEROS = ("empresa_id", "ruta_id", "categoria_id")
_CAMPOS_TARIFA_DECIMALES = (
    "tarifa",
    "estiva_chofer",
    "estiba_ayudante",
    "retencion_pct",
    "comision_pct",
)
_MENSAJE_BLOQUEO_TARIFAS = (
    "No se pueden modificar las tarifas mientras el viaje tenga una cuenta "
    "por cobrar activa. Anule primero la CxC."
)


def _form_int_coincide(valor, actual):
    nuevo = parse_int(valor)
    if nuevo is None:
        return actual is None and (valor is None or str(valor).strip() == "")
    return nuevo == actual


def _form_decimal_coincide(valor, actual):
    nuevo = parse_decimal(valor)
    if nuevo is None:
        return (
            actual is None or _money(actual) == Decimal("0.00")
        ) and (valor is None or str(valor).strip() == "")
    return _money(nuevo) == _money(actual)


def _cambio_en_campos_tarifa(viaje):
    for campo in _CAMPOS_TARIFA_ENTEROS:
        if campo in request.form and not _form_int_coincide(
            request.form.get(campo), getattr(viaje, campo)
        ):
            return True
    for campo in _CAMPOS_TARIFA_DECIMALES:
        if campo in request.form and not _form_decimal_coincide(
            request.form.get(campo), getattr(viaje, campo)
        ):
            return True
    return False


def _viaje_from_form(viaje, bloquear_tarifas=False):
    fecha = parse_date(request.form.get("fecha"))
    if fecha is None:
        flash("La fecha del viaje es obligatoria y debe ser válida.", "danger")
        return False

    if bloquear_tarifas and _cambio_en_campos_tarifa(viaje):
        flash(_MENSAJE_BLOQUEO_TARIFAS, "danger")
        return False

    viaje.fecha = fecha
    if not bloquear_tarifas:
        viaje.empresa_id = parse_int(request.form.get("empresa_id"))
    viaje.chofer_id = parse_int(request.form.get("chofer_id"))
    viaje.camion_id = parse_int(request.form.get("camion_id"))
    if not bloquear_tarifas:
        viaje.ruta_id = parse_int(request.form.get("ruta_id"))
        viaje.categoria_id = parse_int(request.form.get("categoria_id"))
    viaje.num_guia = (request.form.get("num_guia") or "").strip() or None
    viaje.base_origen = (request.form.get("base_origen") or "").strip() or None
    viaje.destino_texto = (request.form.get("destino_texto") or "").strip() or None

    if viaje.ruta_id or viaje.categoria_id:
        if not viaje.empresa_id:
            flash("Debe seleccionar una empresa para la ruta y categoría.", "danger")
            return False
        if viaje.ruta_id:
            ruta = db.session.get(Ruta, viaje.ruta_id)
            if ruta is None or ruta.empresa_id != viaje.empresa_id:
                flash("La ruta no pertenece a la empresa seleccionada.", "danger")
                return False
        if viaje.categoria_id:
            categoria = db.session.get(Categoria, viaje.categoria_id)
            if categoria is None or categoria.empresa_id != viaje.empresa_id:
                flash("La categoría no pertenece a la empresa seleccionada.", "danger")
                return False

    if not bloquear_tarifas:
        tarifa = parse_decimal(request.form.get("tarifa"))
        if tarifa is None:
            tarifa = tarifa_para(viaje.empresa_id, viaje.ruta_id, viaje.categoria_id)
        viaje.tarifa = _money(tarifa)

    viaje.peaje = _money(parse_decimal(request.form.get("peaje"), 0))
    viaje.viatico = _money(parse_decimal(request.form.get("viatico"), 0))
    viaje.combustible = _money(parse_decimal(request.form.get("combustible"), 0))
    viaje.otros_gastos = _money(parse_decimal(request.form.get("otros_gastos"), 0))
    if not bloquear_tarifas:
        viaje.estiva_chofer = _money(
            parse_decimal(request.form.get("estiva_chofer"), 0)
        )
        viaje.estiba_ayudante = _money(
            parse_decimal(request.form.get("estiba_ayudante"), 0)
        )

    empresa = (
        db.session.get(Empresa, viaje.empresa_id) if viaje.empresa_id else None
    )
    if not bloquear_tarifas:
        retencion_pct = parse_decimal(request.form.get("retencion_pct"))
        if retencion_pct is None:
            retencion_pct = (
                empresa.retencion_pct
                if empresa is not None and empresa.retencion_pct is not None
                else Decimal("0")
            )
        comision_pct = parse_decimal(request.form.get("comision_pct"))
        if comision_pct is None:
            comision_pct = (
                empresa.comision_pct
                if empresa is not None and empresa.comision_pct is not None
                else Decimal("0")
            )
        retencion_pct = _money(retencion_pct)
        comision_pct = _money(comision_pct)
        if (
            retencion_pct < 0
            or comision_pct < 0
            or retencion_pct > 100
            or comision_pct > 100
            or retencion_pct + comision_pct > 100
        ):
            flash("Los porcentajes de retención y comisión no son válidos.", "danger")
            return False

        descuentos = calcular_descuentos_viaje(
            viaje.tarifa, retencion_pct, comision_pct
        )
        viaje.retencion_pct = descuentos["retencion_pct"]
        viaje.retencion_monto = descuentos["retencion_monto"]
        viaje.comision_pct = descuentos["comision_pct"]
        viaje.comision_monto = descuentos["comision_monto"]
        viaje.neto_cobrar = _money(
            viaje.tarifa
            + viaje.estiva_chofer
            + viaje.estiba_ayudante
            - viaje.retencion_monto
            - viaje.comision_monto
        )
        if viaje.neto_cobrar < 0:
            flash("La retención y comisión no pueden superar el valor del viaje.", "danger")
            return False

    pct = parse_decimal(request.form.get("pct_chofer"))
    if pct is None and empresa is not None:
        if (
            empresa.pct_chofer_default is not None
            and empresa.pct_chofer_default > 0
        ):
            pct = empresa.pct_chofer_default
    if pct is None and viaje.chofer_id:
        chofer = db.session.get(Chofer, viaje.chofer_id)
        pct = chofer.pct_conductor if chofer else None
    if pct is None:
        pct = Decimal("0")
    viaje.pct_chofer = pct
    viaje.pct_cia = parse_decimal(request.form.get("pct_cia"), 0)
    viaje.valor_chofer = _money(viaje.tarifa * viaje.pct_chofer / Decimal("100"))
    viaje.notas = (request.form.get("notas") or "").strip() or None
    return True


def _save(viaje, message):
    es_nuevo = viaje.id is None
    archivos = []
    try:
        if es_nuevo:
            db.session.add(viaje)
        db.session.flush()
        documento = sync_documento_viaje(viaje, crear_si_falta=es_nuevo)
        if documento is not None:
            viaje.estado_cobro = _DOC_TO_VIAJE[documento.estado]
            if documento.estado != "pagado":
                viaje.fecha_cobro = None
        # Las imágenes se procesan tras el flush (ya existe viaje.id) y antes
        # del commit. Un fallo en una imagen se informa pero no bloquea el viaje.
        archivos = _procesar_imagenes(viaje)
        db.session.commit()
        flash(message, "success")
        _aviso_viatico_dia(viaje)
        return True
    except ValueError as error:
        db.session.rollback()
        _borrar_archivos(archivos)
        flash(str(error), "danger")
        return False
    except IntegrityError:
        db.session.rollback()
        _borrar_archivos(archivos)
        flash("No se pudo guardar el viaje: revise los datos ingresados.", "danger")
        return False
    except Exception:
        db.session.rollback()
        _borrar_archivos(archivos)
        raise


def _form_context(viaje):
    cuenta_vigente = cuenta_cobro_vigente(viaje.id)
    return {
        "viaje": viaje,
        "cuenta_vigente": cuenta_vigente,
        "bloqueo_tarifas": cuenta_vigente is not None,
        "cuentas_anuladas": Documento.query.filter_by(
            viaje_id=viaje.id, tipo="cobro", anulado=True
        ).count()
        if viaje.id
        else 0,
        "empresas": Empresa.query.filter(
            Empresa.activo.is_(True), Empresa.tipo.in_(("cliente", "ambos"))
        )
        .order_by(Empresa.nombre)
        .all(),
        "choferes": Chofer.query.filter_by(activo=True).order_by(Chofer.nombre).all(),
        "camiones": Camion.query.filter_by(activo=True).order_by(Camion.placa).all(),
        "rutas": Ruta.query.filter_by(activo=True).order_by(Ruta.nombre).all(),
        "categorias": Categoria.query.filter_by(activo=True)
        .order_by(Categoria.codigo)
        .all(),
    }


@bp.route("/viajes")
@login_required
def index():
    empresa_id = parse_int(request.args.get("empresa_id"))
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))
    estado_cobro = request.args.get("estado_cobro")

    query = Viaje.query
    if empresa_id:
        query = query.filter(Viaje.empresa_id == empresa_id)
    if desde:
        query = query.filter(Viaje.fecha >= desde)
    if hasta:
        query = query.filter(Viaje.fecha <= hasta)
    if estado_cobro in ESTADOS_COBRO:
        query = query.filter(Viaje.estado_cobro == estado_cobro)

    items = query.order_by(Viaje.fecha.desc(), Viaje.id.desc()).all()
    estimados = estimacion_para_viajes(items)

    cxc_info = {}
    ids = [viaje.id for viaje in items]
    if ids:
        documentos = Documento.query.filter(
            Documento.tipo == "cobro", Documento.viaje_id.in_(ids)
        ).all()
        for documento in documentos:
            info = cxc_info.setdefault(
                documento.viaje_id, {"vigente": None, "anuladas": 0}
            )
            if documento.anulado:
                info["anuladas"] += 1
            else:
                info["vigente"] = documento

    imagenes_info = _imagenes_por_viaje(ids)

    def _utilidad(viaje):
        estimado = estimados.get(viaje.id, {}).get("costo_est", Decimal("0"))
        costos = sum(
            (
                viaje.peaje or Decimal("0"),
                viaje.viatico or Decimal("0"),
                viaje.otros_gastos or Decimal("0"),
                viaje.valor_chofer or Decimal("0"),
                estimado,
            ),
            Decimal("0"),
        )
        return (
            (viaje.tarifa or Decimal("0"))
            - costos
            - (viaje.comision_monto or Decimal("0"))
            - (viaje.retencion_monto or Decimal("0"))
        )

    return render_template(
        "viajes/index.html",
        items=items,
        viajes=items,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        estados_cobro=ESTADOS_COBRO,
        empresa_id=empresa_id,
        desde=desde,
        hasta=hasta,
        estado_cobro=estado_cobro,
        estimados=estimados,
        cxc_info=cxc_info,
        imagenes_info=imagenes_info,
        return_to=current_return(),
        total_tarifa=sum((v.tarifa or Decimal("0") for v in items), Decimal("0")),
        total_estiva=sum((v.estiva_total for v in items), Decimal("0")),
        total_retencion=sum(
            (v.retencion_monto or Decimal("0") for v in items), Decimal("0")
        ),
        total_comision=sum(
            (v.comision_monto or Decimal("0") for v in items), Decimal("0")
        ),
        total_neto=sum((v.neto_cobrar or Decimal("0") for v in items), Decimal("0")),
        total_utilidad=sum((_utilidad(v) for v in items), Decimal("0")),
        total_combustible_est=sum(
            (
                estimados.get(v.id, {}).get("costo_est", Decimal("0"))
                for v in items
            ),
            Decimal("0"),
        ),
    )


@bp.route("/viajes/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    return_to = safe_return(request.values.get("return_to"))
    viaje = Viaje(estado_cobro="pendiente")
    if request.method == "POST":
        if _viaje_from_form(viaje) and _save(viaje, "Viaje registrado."):
            return redirect(return_to or url_for("viajes.index"))
        destino = url_for("viajes.nuevo")
        if return_to:
            destino = url_for("viajes.nuevo", return_to=return_to)
        return redirect(destino)
    return render_template(
        "viajes/form.html", **_form_context(viaje), return_to=return_to
    )


@bp.route("/viajes/<int:id>/editar", methods=["GET", "POST"])
@login_required
def editar(id):
    return_to = safe_return(request.values.get("return_to"))
    viaje = db.get_or_404(Viaje, id)
    if request.method == "POST":
        bloqueo_tarifas = cuenta_cobro_vigente(viaje.id) is not None
        if (
            _viaje_from_form(viaje, bloquear_tarifas=bloqueo_tarifas)
            and _save(viaje, "Viaje actualizado.")
        ):
            return redirect(return_to or url_for("viajes.index"))
        destino = url_for("viajes.editar", id=viaje.id)
        if return_to:
            destino = url_for("viajes.editar", id=viaje.id, return_to=return_to)
        return redirect(destino)
    nav_prev_id, nav_next_id = vecinos_navegacion(
        Viaje.query, viaje, Viaje.fecha, Viaje.id
    )
    return render_template(
        "viajes/form.html",
        **_form_context(viaje),
        return_to=return_to,
        nav_prev_id=nav_prev_id,
        nav_next_id=nav_next_id,
    )


@bp.route("/viajes/<int:id>/generar-cuenta", methods=["POST"])
@login_required
def generar_cuenta(id):
    return_to = safe_return(request.values.get("return_to"))
    viaje = db.get_or_404(Viaje, id)
    try:
        crear_cuenta_viaje(viaje)
        db.session.commit()
        flash("Cuenta por cobrar generada.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(return_to or url_for("viajes.index"))


@bp.route("/viajes/<int:id>/eliminar", methods=["POST"])
@login_required
def eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    viaje = db.get_or_404(Viaje, id)
    rutas_imagenes = [_ruta_imagen(imagen) for imagen in viaje.imagenes]
    try:
        eliminar_viaje(viaje)
        db.session.commit()
        for ruta in rutas_imagenes:
            _borrar_archivo(ruta)
        flash("Viaje eliminado.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(return_to or url_for("viajes.index"))


@bp.route("/viajes/<int:id>/retencion-recuperada", methods=["POST"])
@login_required
def retencion_recuperada(id):
    return_to = safe_return(request.values.get("return_to"))
    viaje = db.get_or_404(Viaje, id)
    monto = _money(parse_decimal(request.form.get("monto"), 0))
    fecha = parse_date(request.form.get("fecha"), None)

    if monto <= 0:
        flash("El monto recuperado debe ser mayor que cero.", "danger")
        return redirect(return_to or url_for("viajes.editar", id=viaje.id))
    if monto > viaje.retencion_pendiente:
        flash(
            f"El monto supera la retención pendiente "
            f"({format_money(viaje.retencion_pendiente)}).",
            "danger",
        )
        return redirect(return_to or url_for("viajes.editar", id=viaje.id))

    viaje.retencion_recuperada_monto = _money(
        (viaje.retencion_recuperada_monto or Decimal("0")) + monto
    )
    if fecha:
        viaje.retencion_recuperada_at = datetime.combine(
            fecha, datetime.min.time()
        )
    else:
        viaje.retencion_recuperada_at = datetime.utcnow()
    viaje.retencion_recuperada_por = current_user.username
    viaje.retencion_recuperada_notas = (
        request.form.get("notas") or ""
    ).strip() or viaje.retencion_recuperada_notas

    try:
        db.session.commit()
        registrar_log(
            "INFO",
            f"Retención recuperada viaje #{viaje.id}: {format_money(monto)}",
            logger="viajes",
        )
        flash("Retención marcada como recuperada.", "success")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("No se pudo marcar retención recuperada")
        flash("No se pudo guardar la recuperación de retención.", "danger")
    return redirect(return_to or url_for("viajes.editar", id=viaje.id))


@bp.route("/viajes/<int:id>/imagenes/<int:imagen_id>")
@login_required
def ver_imagen(id, imagen_id):
    viaje = db.get_or_404(Viaje, id)
    imagen = db.get_or_404(ViajeImagen, imagen_id)
    if imagen.viaje_id != viaje.id:
        abort(404)
    return send_from_directory(
        os.path.join(_upload_root(), str(viaje.id)),
        imagen.filename,
        mimetype=imagen.mimetype,
    )


@bp.route(
    "/viajes/<int:id>/imagenes/<int:imagen_id>/eliminar", methods=["POST"]
)
@login_required
def eliminar_imagen(id, imagen_id):
    return_to = safe_return(request.values.get("return_to"))
    viaje = db.get_or_404(Viaje, id)
    imagen = db.get_or_404(ViajeImagen, imagen_id)
    if imagen.viaje_id != viaje.id:
        abort(404)
    ruta = _ruta_imagen(imagen)
    _borrar_archivo(ruta)
    try:
        db.session.delete(imagen)
        db.session.commit()
        flash("Imagen eliminada.", "success")
    except Exception:
        db.session.rollback()
        current_app.logger.exception(
            "No se pudo eliminar la imagen %s del viaje %s", imagen.id, viaje.id
        )
        flash("No se pudo eliminar la imagen.", "danger")
    return redirect(return_to or url_for("viajes.editar", id=viaje.id))
