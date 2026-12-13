from decimal import Decimal, ROUND_HALF_UP

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import login_required
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import Camion, Empresa, Gasto, Viaje
from app.services import (
    consumo_combustible,
    detalle_combustible,
    eliminar_gasto,
    precio_galon_referencia,
    rendimiento_referencia,
    sync_documento_gasto,
    vecinos_navegacion,
)
from app.urls import current_return, safe_return
from app.utils import parse_date, parse_decimal, parse_int

bp = Blueprint("gastos", __name__)

TIPOS_GASTO = (
    "combustible",
    "mantenimiento",
    "peaje",
    "viatico",
    "sueldo",
    "comida",
    "otros",
)
ESTADOS_PAGO = ("pendiente", "pagado")


def _money(value):
    return (value or Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _gasto_from_form(gasto):
    fecha = parse_date(request.form.get("fecha"))
    if fecha is None:
        flash("La fecha del gasto es obligatoria y debe ser válida.", "danger")
        return False

    gasto.fecha = fecha
    gasto.tipo = request.form.get("tipo") or "otros"
    gasto.vehiculo_id = parse_int(request.form.get("vehiculo_id"))
    gasto.proveedor_id = parse_int(request.form.get("proveedor_id"))
    gasto.viaje_id = None
    viaje_id = parse_int(request.form.get("viaje_id"))
    if viaje_id:
        if db.session.get(Viaje, viaje_id):
            gasto.viaje_id = viaje_id
        else:
            flash("El viaje seleccionado no existe.", "warning")
    gasto.descripcion = (request.form.get("descripcion") or "").strip() or None
    gasto.comprobante = (request.form.get("comprobante") or "").strip() or None
    gasto.galones = parse_decimal(request.form.get("galones"))
    gasto.odometro = parse_decimal(request.form.get("odometro"))
    gasto.rendimiento_km_gal = parse_decimal(
        request.form.get("rendimiento_km_gal")
    )
    gasto.monto = _money(parse_decimal(request.form.get("monto"), 0))
    if gasto.tipo == "combustible":
        if not gasto.galones and gasto.monto > 0:
            precio = precio_galon_referencia()
            if precio > 0:
                gasto.galones = (gasto.monto / precio).quantize(
                    Decimal("0.01"), rounding=ROUND_HALF_UP
                )
        if not gasto.rendimiento_km_gal:
            camion = db.session.get(Camion, gasto.vehiculo_id) if gasto.vehiculo_id else None
            gasto.rendimiento_km_gal = rendimiento_referencia(camion)
    else:
        gasto.galones = None
        gasto.odometro = None
        gasto.rendimiento_km_gal = None
    gasto.estado_pago = request.form.get("estado_pago") or "pendiente"
    gasto.fecha_vencimiento = parse_date(request.form.get("fecha_vencimiento"))
    gasto.fecha_pago = parse_date(request.form.get("fecha_pago"))
    if gasto.estado_pago == "pagado" and gasto.fecha_pago is None:
        gasto.fecha_pago = gasto.fecha
    if gasto.estado_pago == "pendiente":
        gasto.fecha_pago = None
    gasto.notas = (request.form.get("notas") or "").strip() or None
    return True


def _save(gasto, message):
    try:
        if gasto.id is None:
            db.session.add(gasto)
        db.session.flush()
        sync_documento_gasto(gasto)
        db.session.commit()
        flash(message, "success")
        return True
    except IntegrityError:
        db.session.rollback()
        flash("No se pudo guardar el gasto: revise los datos ingresados.", "danger")
        return False


def _form_context(gasto):
    return {
        "gasto": gasto,
        "tipos": TIPOS_GASTO,
        "estados_pago": ESTADOS_PAGO,
        "camiones": Camion.query.filter_by(activo=True).order_by(Camion.placa).all(),
        "empresas": Empresa.query.filter(
            Empresa.activo.is_(True), Empresa.tipo.in_(("proveedor", "ambos"))
        )
        .order_by(Empresa.nombre)
        .all(),
        "viajes": Viaje.query.order_by(Viaje.fecha.desc(), Viaje.id.desc()).all(),
        "precio_diesel": precio_galon_referencia(),
        "rendimiento_default": rendimiento_referencia(),
    }


@bp.route("/gastos")
@login_required
def index():
    tipo = request.args.get("tipo")
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))

    query = Gasto.query
    if tipo in TIPOS_GASTO:
        query = query.filter(Gasto.tipo == tipo)
    if desde:
        query = query.filter(Gasto.fecha >= desde)
    if hasta:
        query = query.filter(Gasto.fecha <= hasta)

    items = query.order_by(Gasto.fecha.desc(), Gasto.id.desc()).all()

    combustible_info = {}
    combustibles = [g for g in items if g.tipo == "combustible"]
    if combustibles:
        inicio = desde or min(g.fecha for g in combustibles)
        fin = hasta or max(g.fecha for g in combustibles)
        for row in consumo_combustible(inicio, fin):
            combustible_info[row["gasto"].id] = {
                "km": row["km"],
                "rendimiento": row["rendimiento"],
            }

    return render_template(
        "gastos/index.html",
        items=items,
        gastos=items,
        tipos=TIPOS_GASTO,
        tipo=tipo,
        desde=desde,
        hasta=hasta,
        return_to=current_return(),
        combustible_info=combustible_info,
        total_monto=sum((g.monto or Decimal("0") for g in items), Decimal("0")),
    )


@bp.route("/gastos/<int:id>")
@login_required
def detalle(id):
    return_to = safe_return(request.values.get("return_to"))
    gasto = db.get_or_404(Gasto, id)
    nav_prev_id, nav_next_id = vecinos_navegacion(
        Gasto.query, gasto, Gasto.fecha, Gasto.id
    )
    return render_template(
        "gastos/detalle.html",
        gasto=gasto,
        combustible=detalle_combustible(gasto),
        return_to=return_to,
        nav_prev_id=nav_prev_id,
        nav_next_id=nav_next_id,
    )


@bp.route("/gastos/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    return_to = safe_return(request.values.get("return_to"))
    gasto = Gasto(estado_pago="pendiente")
    if request.method == "POST":
        if _gasto_from_form(gasto) and _save(gasto, "Gasto registrado."):
            return redirect(return_to or url_for("gastos.index"))
        destino = url_for("gastos.nuevo")
        if return_to:
            destino = url_for("gastos.nuevo", return_to=return_to)
        return redirect(destino)
    return render_template(
        "gastos/form.html", **_form_context(gasto), return_to=return_to
    )


@bp.route("/gastos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def editar(id):
    return_to = safe_return(request.values.get("return_to"))
    gasto = db.get_or_404(Gasto, id)
    if request.method == "POST":
        if _gasto_from_form(gasto) and _save(gasto, "Gasto actualizado."):
            return redirect(return_to or url_for("gastos.index"))
        destino = url_for("gastos.editar", id=gasto.id)
        if return_to:
            destino = url_for("gastos.editar", id=gasto.id, return_to=return_to)
        return redirect(destino)
    return render_template(
        "gastos/form.html", **_form_context(gasto), return_to=return_to
    )


@bp.route("/gastos/<int:id>/eliminar", methods=["POST"])
@login_required
def eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    gasto = db.get_or_404(Gasto, id)
    try:
        eliminar_gasto(gasto)
        db.session.commit()
        flash("Gasto eliminado.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    return redirect(return_to or url_for("gastos.index"))
