"""Blueprints de facturación electrónica SRI."""

import os

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    render_template_string,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required
from jinja2 import TemplateNotFound
from sqlalchemy.exc import SQLAlchemyError

from app.config import SRI_IVA_OPCIONES as DEFAULT_IVA_OPCIONES
from app.extensions import db
from app.models import (
    Documento,
    Empresa,
    SriConfiguracion,
    SriFactura,
    SriFacturaDetalle,
)
from app.security import admin_required
from app.sri_service import (
    certificado_info,
    cliente_facturacion_default,
    configuracion_lista,
    configurar_ultima_secuencia,
    consultar_autorizacion,
    enviar_factura,
    estado_secuencia,
    generar_factura,
    guardar_certificado_config,
    normalizar_iva_codigo,
    obtener_configuracion,
    resolver_ruta_factura,
)
from app.utils import parse_int, truthy

bp = Blueprint("sri", __name__)

AMBIENTES = (
    ("1", "Pruebas"),
    ("2", "Producción"),
)

FORMAS_PAGO = (
    ("01", "Sin utilización del sistema financiero"),
    ("15", "Compensación de deudas"),
    ("16", "Tarjeta de débito"),
    ("17", "Dinero electrónico"),
    ("18", "Tarjeta prepago"),
    ("19", "Tarjeta de crédito"),
    ("20", "Otros con utilización del sistema financiero"),
    ("21", "Endoso de títulos"),
)

ESTADOS_SRI = (
    "firmada",
    "recibida",
    "en_proceso",
    "autorizada",
    "no_autorizada",
    "devuelta",
    "error",
)


def _iva_opciones():
    return list(current_app.config.get("SRI_IVA_OPCIONES") or DEFAULT_IVA_OPCIONES)


def _render(template, **context):
    """Renderiza la plantilla del módulo; tolera su ausencia en pruebas backend."""
    try:
        return render_template(template, **context)
    except TemplateNotFound:
        return render_template_string("", **context)


def _config_row():
    config = obtener_configuracion()
    if config is not None:
        return config
    return SriConfiguracion(
        obligado_contabilidad="NO",
        estab="001",
        pto_emi="001",
        ambiente="1",
        version="2.1.0",
        iva_codigo_porcentaje="0",
        activo=True,
    )


def _config_context(config=None, ambiente_secuencia=None):
    config = config or _config_row()
    ambiente_secuencia = str(ambiente_secuencia or "").strip()
    if ambiente_secuencia not in ("1", "2"):
        ambiente_actual = str(config.ambiente or "1").strip()
        ambiente_secuencia = (
            ambiente_actual if ambiente_actual in ("1", "2") else "1"
        )
    return {
        "config": config,
        "iva_opciones": _iva_opciones(),
        "ambientes": AMBIENTES,
        "formas_pago": FORMAS_PAGO,
        "clientes_facturacion": _empresas_cliente(),
        "cliente_facturacion_default_id": (
            config.cliente_facturacion_default_id
        ),
        "certificado_info": certificado_info(config),
        "secuencia": estado_secuencia(
            config,
            ambiente_secuencia,
            config.estab or "001",
            config.pto_emi or "001",
        ),
        "ambiente_secuencia": ambiente_secuencia,
        "secuencia_ambientes": AMBIENTES,
        "puede_editar_secuencia": bool(config.id),
    }


def _texto_form(nombre, max_len=None):
    value = (request.form.get(nombre) or "").strip()
    if not value:
        return None
    if max_len:
        value = value[:max_len]
    return value


def _normalizar_si_no(value, default="NO"):
    if value is None:
        return default
    texto = str(value).strip().upper()
    if texto in {"SI", "SÍ", "S", "1", "TRUE", "ON", "YES"}:
        return "SI"
    return "NO"


def _normalizar_opcional_sri(value):
    value = (value or "").strip()
    if not value:
        return None
    if value.upper() in {"NO", "0", "FALSE", "OFF", "NINGUNO"}:
        return None
    return value


def _aplicar_config_form(config):
    ruc = _texto_form("ruc", 13)
    razon_social = _texto_form("razon_social", 300)
    nombre_comercial = _texto_form("nombre_comercial", 300)
    dir_matriz = _texto_form("dir_matriz", 300)
    dir_establecimiento = _texto_form("dir_establecimiento", 300)

    raw_estab = (request.form.get("estab") or "").strip()
    raw_pto = (request.form.get("pto_emi") or "").strip()
    if not raw_estab and config.id is not None:
        raw_estab = config.estab or "001"
    if not raw_pto and config.id is not None:
        raw_pto = config.pto_emi or "001"
    raw_estab = raw_estab or "001"
    raw_pto = raw_pto or "001"
    if raw_estab.isdigit() and len(raw_estab) < 3:
        raw_estab = raw_estab.zfill(3)
    if raw_pto.isdigit() and len(raw_pto) < 3:
        raw_pto = raw_pto.zfill(3)
    if len(raw_estab) != 3 or not raw_estab.isdigit():
        return "El establecimiento debe tener exactamente 3 dígitos."
    if len(raw_pto) != 3 or not raw_pto.isdigit():
        return "El punto de emisión debe tener exactamente 3 dígitos."

    ambiente = (request.form.get("ambiente") or (config.ambiente if config.id else "1") or "1").strip()
    if ambiente not in ("1", "2"):
        return "El ambiente SRI debe ser 1 (pruebas) o 2 (producción)."

    version = (request.form.get("version") or (config.version if config.id else "2.1.0") or "2.1.0").strip()
    if version not in ("1.1.0", "2.1.0"):
        return "La versión de factura SRI debe ser 1.1.0 o 2.1.0."

    raw_iva = (
        request.form.get("iva_codigo_porcentaje")
        or (config.iva_codigo_porcentaje if config.id else "0")
        or "0"
    )
    try:
        iva = normalizar_iva_codigo(raw_iva)
    except ValueError as error:
        return str(error)

    cliente_default_id = config.cliente_facturacion_default_id
    if "cliente_facturacion_default_id" in request.form:
        raw_cliente = (
            request.form.get("cliente_facturacion_default_id") or ""
        ).strip()
        if not raw_cliente:
            cliente_default_id = None
        else:
            valor_cliente = parse_int(raw_cliente)
            cliente = (
                db.session.get(Empresa, valor_cliente)
                if valor_cliente
                else None
            )
            if (
                cliente is None
                or not cliente.activo
                or cliente.tipo not in ("cliente", "ambos")
            ):
                return (
                    "El cliente de facturación por defecto debe ser una "
                    "empresa cliente activa."
                )
            cliente_default_id = cliente.id

    config.ruc = ruc
    config.razon_social = razon_social
    config.nombre_comercial = nombre_comercial
    config.dir_matriz = dir_matriz
    config.dir_establecimiento = dir_establecimiento
    if "obligado_contabilidad" in request.form:
        config.obligado_contabilidad = _normalizar_si_no(
            request.form.get("obligado_contabilidad")
        )
    elif config.id is None:
        config.obligado_contabilidad = "NO"
    config.contribuyente_especial = _normalizar_opcional_sri(
        _texto_form("contribuyente_especial", 20)
    )
    config.contribuyente_rimpe = _normalizar_opcional_sri(
        _texto_form("contribuyente_rimpe", 60)
    )
    config.agente_retencion = _normalizar_opcional_sri(
        _texto_form("agente_retencion", 20)
    )
    config.estab = raw_estab
    config.pto_emi = raw_pto
    config.ambiente = ambiente
    config.version = version
    config.iva_codigo_porcentaje = iva
    config.cliente_facturacion_default_id = cliente_default_id
    if "activo" in request.form:
        config.activo = truthy(request.form.get("activo"))
    elif config.id is None:
        config.activo = True
    return None


# ---------------------------------------------------------------------------
# Configuración y certificado
# ---------------------------------------------------------------------------


@bp.route("/configuracion/sri", methods=["GET", "POST"])
@login_required
@admin_required
def configuracion():
    config = obtener_configuracion()
    if request.method == "POST":
        if config is None:
            config = SriConfiguracion(
                obligado_contabilidad="NO",
                estab="001",
                pto_emi="001",
                ambiente="1",
                version="2.1.0",
                iva_codigo_porcentaje="0",
                activo=True,
            )
        error = _aplicar_config_form(config)
        if error:
            flash(error, "danger")
            return _render(
                "sri/configuracion.html",
                **_config_context(
                    config, request.args.get("ambiente_secuencia")
                ),
            )
        try:
            if config.id is None:
                db.session.add(config)
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            flash(
                "No se pudo guardar la configuración SRI. Revise los datos.",
                "danger",
            )
            return _render(
                "sri/configuracion.html",
                **_config_context(
                    config, request.args.get("ambiente_secuencia")
                ),
            )
        flash("Configuración SRI guardada.", "success")
        return redirect(url_for("sri.configuracion"))

    return _render(
        "sri/configuracion.html",
        **_config_context(
            config, request.args.get("ambiente_secuencia")
        ),
    )


@bp.route("/configuracion/sri/secuencia", methods=["POST"])
@login_required
@admin_required
def secuencia():
    config = obtener_configuracion()
    ambiente = (request.form.get("ambiente") or "").strip()
    ultima_secuencia = (request.form.get("ultima_secuencia") or "").strip()
    try:
        configurar_ultima_secuencia(
            config,
            ambiente,
            config.estab if config is not None else None,
            config.pto_emi if config is not None else None,
            ultima_secuencia,
            current_user.username,
        )
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    else:
        flash("Secuencia SRI actualizada.", "success")

    if ambiente not in ("1", "2"):
        ambiente_actual = str(
            (config.ambiente if config is not None else None) or "1"
        ).strip()
        ambiente = (
            ambiente_actual if ambiente_actual in ("1", "2") else "1"
        )
    return redirect(
        url_for("sri.configuracion", ambiente_secuencia=ambiente)
    )


@bp.route("/configuracion/sri/certificado", methods=["POST"])
@login_required
@admin_required
def certificado():
    archivo = request.files.get("archivo")
    password = request.form.get("password") or ""
    if archivo is None or not archivo.filename:
        flash("Seleccione un archivo de certificado .p12 o .pfx.", "danger")
        return redirect(url_for("sri.configuracion"))

    extension = os.path.splitext(archivo.filename)[1].lower()
    if extension not in (".p12", ".pfx"):
        flash("El certificado debe tener extensión .p12 o .pfx.", "danger")
        return redirect(url_for("sri.configuracion"))

    data = archivo.read()
    max_bytes = int(
        current_app.config.get("MAX_SRI_CERT_BYTES") or 10 * 1024 * 1024
    )
    if len(data) > max_bytes:
        flash("El certificado supera el tamaño máximo permitido (10 MB).", "danger")
        return redirect(url_for("sri.configuracion"))

    config = obtener_configuracion()
    es_nueva = config is None
    if config is None:
        config = SriConfiguracion(
            obligado_contabilidad="NO",
            estab="001",
            pto_emi="001",
            ambiente="1",
            version="2.1.0",
            iva_codigo_porcentaje="0",
            activo=True,
        )
    try:
        guardar_certificado_config(
            config, data, password, extension.lstrip(".")
        )
        if es_nueva:
            db.session.add(config)
        db.session.commit()
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
        return redirect(url_for("sri.configuracion"))
    except SQLAlchemyError:
        db.session.rollback()
        flash("No se pudo guardar el certificado digital.", "danger")
        return redirect(url_for("sri.configuracion"))

    flash("Certificado digital cargado y contraseña cifrada.", "success")
    return redirect(url_for("sri.configuracion"))


# ---------------------------------------------------------------------------
# Facturas
# ---------------------------------------------------------------------------


def _empresas_cliente():
    return (
        Empresa.query.filter(
            Empresa.tipo.in_(("cliente", "ambos")),
            Empresa.activo.is_(True),
        )
        .order_by(Empresa.nombre)
        .all()
    )


def _documentos_elegibles(empresa_id):
    if not empresa_id:
        return []
    facturados = db.session.query(SriFacturaDetalle.documento_id)
    return (
        Documento.query.filter(
            Documento.tipo == "cobro",
            Documento.anulado.is_(False),
            Documento.monto_total > 0,
            Documento.empresa_id == empresa_id,
            ~Documento.id.in_(facturados),
        )
        .order_by(Documento.fecha_emision.desc(), Documento.id.desc())
        .all()
    )


def _bruto_retencion_comision(documento):
    viaje = documento.viaje
    if documento.monto_bruto is not None:
        bruto = documento.monto_bruto
    elif viaje is not None:
        bruto = (
            (viaje.tarifa or 0)
            + (viaje.estiva_chofer or 0)
            + (viaje.estiba_ayudante or 0)
        )
    else:
        bruto = documento.monto_total
    retencion = viaje.retencion_monto if viaje is not None else 0
    comision = viaje.comision_monto if viaje is not None else 0
    return bruto, retencion, comision


def _documento_a_dict(documento):
    viaje = documento.viaje
    ruta = None
    num_guia = None
    if viaje is not None:
        num_guia = viaje.num_guia
        if viaje.ruta is not None:
            ruta = viaje.ruta.nombre
        elif viaje.destino_texto:
            ruta = viaje.destino_texto
    bruto, retencion, comision = _bruto_retencion_comision(documento)
    fecha = documento.fecha_emision.isoformat() if documento.fecha_emision else None
    return {
        "id": documento.id,
        "documento_id": documento.id,
        "fecha": fecha,
        "fecha_emision": fecha,
        "viaje_id": documento.viaje_id,
        "viaje": documento.viaje_id,
        "ruta": ruta,
        "num_guia": num_guia,
        "concepto": documento.concepto,
        "monto_bruto": float(bruto or 0),
        "monto_neto": float(documento.monto_total or 0),
        "monto_total": float(documento.monto_total or 0),
        "retencion_monto": float(retencion or 0),
        "comision_monto": float(comision or 0),
    }


def _defaults_formulario(empresa, config):
    forma = None
    plazo = None
    unidad = None
    iva = None
    precio_incluye = False
    if empresa is not None:
        forma = empresa.forma_pago_default
        plazo = empresa.plazo_default
        unidad = empresa.unidad_tiempo_default
        iva = empresa.iva_codigo_porcentaje
        precio_incluye = bool(empresa.precio_incluye_iva)
    if not iva and config is not None:
        iva = config.iva_codigo_porcentaje
    return {
        "iva_codigo_porcentaje": iva or "0",
        "incluir_retencion_comision": False,
        "forma_pago": forma or "01",
        "plazo": plazo,
        "unidad_tiempo": unidad,
        "precio_incluye_iva": precio_incluye,
    }


def _seleccionar_ids(args):
    ids = []
    for raw in args.getlist("documento_id") + args.getlist("documento_ids"):
        for chunk in str(raw).split(","):
            valor = parse_int(chunk)
            if valor and valor not in ids:
                ids.append(valor)
    return ids


@bp.route("/facturas")
@login_required
def facturas():
    query = SriFactura.query

    filtro_secuencial = (request.args.get("secuencial") or "").strip()
    if filtro_secuencial:
        if filtro_secuencial.isdigit():
            if len(filtro_secuencial) <= 9:
                filtro_secuencial = filtro_secuencial.zfill(9)
            query = query.filter(
                SriFactura.secuencial == filtro_secuencial
            )
        else:
            filtro_secuencial = None
    else:
        filtro_secuencial = None

    filtro_ambiente = (request.args.get("ambiente") or "").strip() or None
    if filtro_ambiente not in ("1", "2"):
        filtro_ambiente = None
    if filtro_ambiente:
        query = query.filter(SriFactura.ambiente == filtro_ambiente)

    filtro_estado = (
        (request.args.get("sri_estado") or "").strip().lower() or None
    )
    if filtro_estado not in ESTADOS_SRI:
        filtro_estado = None
    if filtro_estado:
        query = query.filter(SriFactura.sri_estado == filtro_estado)

    items = query.order_by(
        SriFactura.created_at.desc(), SriFactura.id.desc()
    ).all()
    return _render(
        "sri/facturas.html",
        facturas=items,
        items=items,
        configurada=configuracion_lista(obtener_configuracion()),
        filtro_secuencial=filtro_secuencial,
        filtro_ambiente=filtro_ambiente,
        filtro_estado=filtro_estado,
        estados_sri=ESTADOS_SRI,
        total_resultados=len(items),
    )


@bp.route("/facturas/documentos")
@login_required
def documentos():
    empresa_id = parse_int(request.args.get("empresa_id"))
    return jsonify(
        [_documento_a_dict(documento) for documento in _documentos_elegibles(empresa_id)]
    )


def _url_nueva(
    empresa_facturacion_id=None,
    empresa_id=None,
    documento_ids=None,
):
    params = {}
    if empresa_facturacion_id:
        params["empresa_facturacion_id"] = empresa_facturacion_id
    if empresa_id:
        params["empresa_id"] = empresa_id
    if documento_ids:
        params["documento_id"] = list(documento_ids)
    return url_for("sri.nueva", **params)


@bp.route("/facturas/nueva", methods=["GET", "POST"])
@login_required
def nueva():
    if request.method == "POST":
        empresa_facturacion_id = parse_int(
            request.form.get("empresa_facturacion_id")
        )
        empresa_id = parse_int(request.form.get("empresa_id"))
        documento_ids = _seleccionar_ids(request.form)
        empresa_facturacion = (
            db.session.get(Empresa, empresa_facturacion_id)
            if empresa_facturacion_id
            else None
        )
        empresa_servida = (
            db.session.get(Empresa, empresa_id) if empresa_id else None
        )
        if empresa_facturacion is None or empresa_servida is None:
            flash(
                "Debe seleccionar el comprador de la factura y la empresa "
                "servida.",
                "danger",
            )
            return redirect(
                _url_nueva(
                    empresa_facturacion_id,
                    empresa_id,
                    documento_ids,
                )
            )

        documentos = []
        faltantes = []
        for documento_id in documento_ids:
            documento = db.session.get(Documento, documento_id)
            if documento is None:
                faltantes.append(str(documento_id))
            else:
                documentos.append(documento)
        if faltantes:
            flash(
                "No existen las cuentas por cobrar seleccionadas: "
                + ", ".join(faltantes),
                "danger",
            )
            return redirect(
                _url_nueva(
                    empresa_facturacion_id,
                    empresa_id,
                    documento_ids,
                )
            )

        try:
            factura = generar_factura(
                empresa_facturacion,
                documentos,
                current_user,
                iva_codigo=request.form.get("iva_codigo_porcentaje") or None,
                incluir_retencion_comision=truthy(
                    request.form.get("incluir_retencion_comision")
                ),
                forma_pago=request.form.get("forma_pago") or None,
                plazo=request.form.get("plazo") or None,
                unidad_tiempo=request.form.get("unidad_tiempo") or None,
                empresa_servida=empresa_servida,
            )
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(
                _url_nueva(
                    empresa_facturacion_id,
                    empresa_id,
                    documento_ids,
                )
            )

        flash("Factura electrónica generada correctamente.", "success")
        return redirect(url_for("sri.detalle", id=factura.id))

    empresas_facturacion = _empresas_cliente()
    empresa_id = parse_int(request.args.get("empresa_id"))
    selected_empresa_id = None
    empresa_servida = None
    if empresa_id:
        empresa_servida = db.session.get(Empresa, empresa_id)
        if empresa_servida is not None:
            selected_empresa_id = empresa_servida.id

    config = obtener_configuracion()
    raw_facturacion_id = parse_int(
        request.args.get("empresa_facturacion_id")
    )
    empresa_facturacion = None
    if raw_facturacion_id:
        empresa_facturacion = db.session.get(Empresa, raw_facturacion_id)
    elif config is not None:
        default = cliente_facturacion_default(config)
        option_ids = {empresa.id for empresa in empresas_facturacion}
        if default is not None and default.id in option_ids:
            empresa_facturacion = default

    selected_ids = _seleccionar_ids(request.args)
    return _render(
        "sri/nueva.html",
        empresas_facturacion=empresas_facturacion,
        empresas=empresas_facturacion,
        empresa_facturacion_id=(
            empresa_facturacion.id if empresa_facturacion else None
        ),
        empresa_facturacion=empresa_facturacion,
        empresa_id=selected_empresa_id,
        empresa_servida=empresa_servida,
        documentos=_documentos_elegibles(selected_empresa_id),
        selected_empresa_id=selected_empresa_id,
        selected_ids=selected_ids,
        iva_opciones=_iva_opciones(),
        formas_pago=FORMAS_PAGO,
        configurada=configuracion_lista(config),
        defaults=_defaults_formulario(empresa_facturacion, config),
    )


@bp.route("/facturas/<int:id>")
@login_required
def detalle(id):
    factura = db.get_or_404(SriFactura, id)
    return _render(
        "sri/detalle.html",
        factura=factura,
        detalles=factura.detalles,
        permitir_produccion=bool(
            current_app.config.get("SRI_PERMITIR_PRODUCCION", False)
        ),
    )


@bp.route("/facturas/<int:id>/xml")
@login_required
def descargar_xml(id):
    factura = db.get_or_404(SriFactura, id)
    path = resolver_ruta_factura(factura.xml_firmado_path)
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype="application/xml",
        as_attachment=True,
        download_name=f"factura_{factura.clave_acceso or factura.id}.xml",
    )


@bp.route("/facturas/<int:id>/ride")
@login_required
def descargar_ride(id):
    factura = db.get_or_404(SriFactura, id)
    path = resolver_ruta_factura(factura.ride_path)
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"ride_{factura.clave_acceso or factura.id}.pdf",
    )


def _flash_estado_sri(factura):
    estado = str(factura.sri_estado or "").strip().lower()
    if estado == "autorizada":
        numero = factura.numero_autorizacion
        detalle = f" Número: {numero}." if numero else ""
        flash(f"Factura autorizada por el SRI.{detalle}", "success")
    elif estado == "recibida":
        flash(
            "Factura recibida por el SRI. Consulte la autorización.",
            "info",
        )
    elif estado == "en_proceso":
        flash(
            "Factura recibida por el SRI; autorización en proceso.",
            "info",
        )
    elif estado == "devuelta":
        flash(
            "Recepción devuelta por el SRI. Revise los mensajes.",
            "danger",
        )
    elif estado == "no_autorizada":
        flash(
            "El SRI no autorizó la factura. Revise los mensajes.",
            "danger",
        )
    elif estado == "error":
        flash(
            "No se pudo completar la operación con el SRI. Revise el mensaje.",
            "danger",
        )
    else:
        flash(
            f"Estado SRI actualizado: {factura.sri_estado or 'sin estado'}.",
            "info",
        )


@bp.route("/facturas/<int:id>/enviar", methods=["POST"])
@login_required
def enviar(id):
    factura = db.get_or_404(SriFactura, id)
    permitir_produccion = truthy(
        request.form.get("permitir_produccion")
    )
    try:
        factura = enviar_factura(
            factura,
            current_user,
            permitir_produccion=permitir_produccion,
        )
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
        return redirect(url_for("sri.detalle", id=factura.id))
    _flash_estado_sri(factura)
    return redirect(url_for("sri.detalle", id=factura.id))


@bp.route("/facturas/<int:id>/consultar", methods=["POST"])
@login_required
def consultar(id):
    factura = db.get_or_404(SriFactura, id)
    permitir_produccion = truthy(
        request.form.get("permitir_produccion")
    )
    try:
        factura = consultar_autorizacion(
            factura, permitir_produccion=permitir_produccion
        )
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
        return redirect(url_for("sri.detalle", id=factura.id))
    _flash_estado_sri(factura)
    return redirect(url_for("sri.detalle", id=factura.id))


@bp.route("/facturas/<int:id>/autorizacion")
@login_required
def descargar_autorizacion(id):
    factura = db.get_or_404(SriFactura, id)
    path = resolver_ruta_factura(factura.autorizacion_path)
    if not path or not os.path.isfile(path):
        abort(404)
    return send_file(
        path,
        mimetype="application/xml",
        as_attachment=True,
        download_name=(
            f"autorizacion_{factura.clave_acceso or factura.id}.xml"
        ),
    )
