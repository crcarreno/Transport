from decimal import Decimal, ROUND_HALF_UP

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Camion, Categoria, Chofer, Documento, Empresa, Ruta, Viaje
from app.services import (
    crear_cuenta_viaje,
    cuenta_cobro_vigente,
    eliminar_viaje,
    estimacion_para_viajes,
    sync_documento_viaje,
    tarifa_para,
)
from app.urls import current_return, safe_return
from app.utils import format_date, format_money, parse_date, parse_decimal, parse_int

bp = Blueprint("viajes", __name__)

ESTADOS_COBRO = ("pendiente", "parcial", "cobrado")
_DOC_TO_VIAJE = {"pagado": "cobrado", "parcial": "parcial", "pendiente": "pendiente"}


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


def _viaje_from_form(viaje):
    fecha = parse_date(request.form.get("fecha"))
    if fecha is None:
        flash("La fecha del viaje es obligatoria y debe ser válida.", "danger")
        return False

    viaje.fecha = fecha
    viaje.empresa_id = parse_int(request.form.get("empresa_id"))
    viaje.chofer_id = parse_int(request.form.get("chofer_id"))
    viaje.camion_id = parse_int(request.form.get("camion_id"))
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

    tarifa = parse_decimal(request.form.get("tarifa"))
    if tarifa is None:
        tarifa = tarifa_para(viaje.empresa_id, viaje.ruta_id, viaje.categoria_id)
    viaje.tarifa = _money(tarifa)

    viaje.peaje = _money(parse_decimal(request.form.get("peaje"), 0))
    viaje.viatico = _money(parse_decimal(request.form.get("viatico"), 0))
    viaje.combustible = _money(parse_decimal(request.form.get("combustible"), 0))
    viaje.otros_gastos = _money(parse_decimal(request.form.get("otros_gastos"), 0))
    viaje.estiva_chofer = _money(parse_decimal(request.form.get("estiva_chofer"), 0))
    viaje.estiba_ayudante = _money(
        parse_decimal(request.form.get("estiba_ayudante"), 0)
    )

    pct = parse_decimal(request.form.get("pct_chofer"))
    if pct is None and viaje.empresa_id:
        empresa = db.session.get(Empresa, viaje.empresa_id)
        if (
            empresa is not None
            and empresa.pct_chofer_default is not None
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
    try:
        if es_nuevo:
            db.session.add(viaje)
        db.session.flush()
        documento = sync_documento_viaje(viaje, crear_si_falta=es_nuevo)
        if documento is not None:
            viaje.estado_cobro = _DOC_TO_VIAJE[documento.estado]
            if documento.estado != "pagado":
                viaje.fecha_cobro = None
        db.session.commit()
        flash(message, "success")
        _aviso_viatico_dia(viaje)
        return True
    except IntegrityError:
        db.session.rollback()
        flash("No se pudo guardar el viaje: revise los datos ingresados.", "danger")
        return False


def _form_context(viaje):
    return {
        "viaje": viaje,
        "cuenta_vigente": cuenta_cobro_vigente(viaje.id),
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
        return (viaje.tarifa or Decimal("0")) - costos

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
        return_to=current_return(),
        total_tarifa=sum((v.tarifa or Decimal("0") for v in items), Decimal("0")),
        total_estiva=sum((v.estiva_total for v in items), Decimal("0")),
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
        if _viaje_from_form(viaje) and _save(viaje, "Viaje actualizado."):
            return redirect(return_to or url_for("viajes.index"))
        destino = url_for("viajes.editar", id=viaje.id)
        if return_to:
            destino = url_for("viajes.editar", id=viaje.id, return_to=return_to)
        return redirect(destino)
    return render_template(
        "viajes/form.html", **_form_context(viaje), return_to=return_to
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
    try:
        eliminar_viaje(viaje)
        db.session.commit()
        flash("Viaje eliminado.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(return_to or url_for("viajes.index"))
