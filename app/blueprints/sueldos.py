from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from io import BytesIO
from itertools import zip_longest

from flask import (
    Blueprint,
    flash,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import login_required
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import AdelantoSueldo, Chofer, LiquidacionSueldo, PrestamoChofer
from app.pdf_sueldos import generar_pdf_liquidacion
from app.services import (
    anular_liquidacion_sueldo,
    calcular_liquidacion_sueldo,
    generar_liquidacion_sueldo,
    pagado_del_mes,
    quincena_fechas,
    vecinos_navegacion,
)
from app.urls import current_return, safe_return
from app.utils import parse_date, parse_decimal, parse_int, truthy

bp = Blueprint("sueldos", __name__, url_prefix="/sueldos")

APLICACIONES = ("quincena", "fin_mes", "ambas")
QUINCENAS = ((1, "Q1 1-15"), (2, "Q2 16-fin"))


def _money(value):
    return (value or Decimal("0")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _extras_from_form():
    tipos = request.form.getlist("extra_tipo[]")
    conceptos = request.form.getlist("extra_concepto[]")
    montos = request.form.getlist("extra_monto[]")

    extras = []
    for tipo, concepto, monto in zip_longest(
        tipos, conceptos, montos, fillvalue=""
    ):
        concepto = (concepto or "").strip()
        if not concepto:
            continue
        monto_dec = parse_decimal(monto)
        if monto_dec is None or monto_dec <= 0:
            continue
        tipo = (tipo or "ingreso").strip().lower()
        if tipo not in ("ingreso", "descuento"):
            tipo = "ingreso"
        extras.append(
            {"tipo": tipo, "concepto": concepto, "monto": monto_dec}
        )
    return extras


def _commit(message):
    try:
        db.session.commit()
        flash(message, "success")
        return True
    except IntegrityError:
        db.session.rollback()
        flash("No se pudo guardar: revise los datos ingresados.", "danger")
        return False


def _redirect_form(endpoint, **values):
    return redirect(url_for(endpoint, **values) if values else url_for(endpoint))


# ---------------------------------------------------------------------------
# Liquidaciones
# ---------------------------------------------------------------------------


@bp.route("/")
@login_required
def index():
    anio = parse_int(request.args.get("anio"))
    mes = parse_int(request.args.get("mes"))
    chofer_id = parse_int(request.args.get("chofer_id"))
    incluir_anuladas = request.args.get("incluir_anuladas") == "1"

    query = LiquidacionSueldo.query
    if not incluir_anuladas:
        query = query.filter(LiquidacionSueldo.anulada.is_(False))
    if anio:
        query = query.filter(LiquidacionSueldo.anio == anio)
    if mes:
        query = query.filter(LiquidacionSueldo.mes == mes)
    if chofer_id:
        query = query.filter(LiquidacionSueldo.chofer_id == chofer_id)

    liquidaciones = query.order_by(
        LiquidacionSueldo.fecha_pago.desc(), LiquidacionSueldo.id.desc()
    ).all()

    hoy = date.today()
    return render_template(
        "sueldos/index.html",
        liquidaciones=liquidaciones,
        choferes=Chofer.query.order_by(Chofer.nombre).all(),
        prestamos=PrestamoChofer.query.filter(
            PrestamoChofer.activo.is_(True)
        )
        .order_by(PrestamoChofer.fecha_inicio.desc(), PrestamoChofer.id.desc())
        .all(),
        adelantos=AdelantoSueldo.query.filter_by(estado="pendiente")
        .order_by(AdelantoSueldo.fecha.desc(), AdelantoSueldo.id.desc())
        .all(),
        anio_actual=hoy.year,
        mes_actual=hoy.month,
        anio=anio,
        mes=mes,
        chofer_id=chofer_id,
        incluir_anuladas=incluir_anuladas,
        return_to=current_return(),
    )


@bp.route("/generar", methods=["GET", "POST"])
@login_required
def generar():
    return_to = safe_return(request.values.get("return_to"))
    hoy = date.today()

    if request.method == "POST":
        raw_chofer = (request.form.get("chofer_id") or "").strip()
        chofer_id = parse_int(raw_chofer)
        anio = parse_int(request.form.get("anio"), hoy.year)
        mes = parse_int(request.form.get("mes"), hoy.month)
        quincena = parse_int(request.form.get("quincena"))
        notas = (request.form.get("notas") or "").strip() or None
        extras = _extras_from_form()

        try:
            quincena_fechas(anio, mes, quincena)
        except ValueError as error:
            flash(str(error), "danger")
            return redirect(url_for("sueldos.generar"))

        if raw_chofer and not chofer_id:
            flash("El chofer seleccionado no es válido.", "danger")
            return redirect(url_for("sueldos.generar"))

        if chofer_id:
            chofer = db.session.get(Chofer, chofer_id)
            if chofer is None:
                flash("El chofer seleccionado no existe.", "danger")
                return redirect(url_for("sueldos.generar"))
            choferes = [chofer]
        else:
            choferes = Chofer.query.filter_by(activo=True).order_by(
                Chofer.nombre
            ).all()

        if not choferes:
            flash("No hay choferes activos para generar liquidaciones.", "warning")
            return redirect(return_to or url_for("sueldos.index"))

        generadas = 0
        omitidas = 0
        errores = 0
        for chofer in choferes:
            try:
                with db.session.begin_nested():
                    generar_liquidacion_sueldo(
                        chofer,
                        anio,
                        mes,
                        quincena,
                        extras=extras,
                        notas=notas,
                    )
                generadas += 1
            except ValueError:
                omitidas += 1
            except Exception:
                errores += 1

        db.session.commit()

        partes = []
        if generadas:
            partes.append(f"{generadas} generada(s)")
        if omitidas:
            partes.append(f"{omitidas} omitida(s)")
        if errores:
            partes.append(f"{errores} con error")
        resumen = ", ".join(partes) if partes else "sin cambios"
        categoria = "danger" if errores else ("warning" if omitidas else "success")
        flash(f"Liquidaciones: {resumen}.", categoria)
        return redirect(return_to or url_for("sueldos.index"))

    return render_template(
        "sueldos/generar.html",
        choferes=Chofer.query.filter_by(activo=True).order_by(Chofer.nombre).all(),
        anio_actual=hoy.year,
        mes_actual=hoy.month,
        quincenas=QUINCENAS,
        anio=parse_int(request.args.get("anio"), hoy.year),
        mes=parse_int(request.args.get("mes"), hoy.month),
        quincena=parse_int(request.args.get("quincena"), 1),
        chofer_id=parse_int(request.args.get("chofer_id")),
        return_to=return_to,
    )


@bp.route("/preview", methods=["POST"])
@login_required
def preview():
    hoy = date.today()
    chofer_id = parse_int(request.form.get("chofer_id"))
    anio = parse_int(request.form.get("anio"), hoy.year)
    mes = parse_int(request.form.get("mes"), hoy.month)
    quincena = parse_int(request.form.get("quincena"), 1)
    extras = _extras_from_form()

    if chofer_id:
        chofer = db.session.get(Chofer, chofer_id)
        choferes = [chofer] if chofer is not None else []
        if not choferes:
            return render_template(
                "sueldos/_preview.html", previews=[], error="Chofer no válido."
            )
    else:
        choferes = Chofer.query.filter_by(activo=True).order_by(
            Chofer.nombre
        ).all()

    previews = []
    for chofer in choferes:
        try:
            calculo = calcular_liquidacion_sueldo(
                chofer, anio, mes, quincena, extras=extras
            )
            previews.append({"chofer": chofer, "calculo": calculo})
        except ValueError as error:
            previews.append({"chofer": chofer, "error": str(error)})

    return render_template(
        "sueldos/_preview.html",
        previews=previews,
        anio=anio,
        mes=mes,
        quincena=quincena,
    )


@bp.route("/<int:id>/anular", methods=["GET", "POST"])
@login_required
def anular(id):
    return_to = safe_return(request.values.get("return_to"))
    liquidacion = db.get_or_404(LiquidacionSueldo, id)
    if request.method == "POST":
        try:
            anular_liquidacion_sueldo(liquidacion, request.form.get("motivo"))
            db.session.commit()
            flash("Liquidación anulada.", "success")
            return redirect(return_to or url_for("sueldos.index"))
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
    return render_template(
        "sueldos/anular.html",
        liquidacion=liquidacion,
        return_to=return_to,
    )


@bp.route("/<int:id>/pdf")
@login_required
def pdf(id):
    liquidacion = db.get_or_404(LiquidacionSueldo, id)
    contenido = generar_pdf_liquidacion(liquidacion)
    return send_file(
        BytesIO(contenido),
        mimetype="application/pdf",
        as_attachment=True,
        download_name=f"liquidacion_sueldo_{liquidacion.id}.pdf",
    )


@bp.route("/<int:id>")
@login_required
def detalle(id):
    return_to = safe_return(request.values.get("return_to"))
    liquidacion = db.get_or_404(LiquidacionSueldo, id)
    pagado_mes = pagado_del_mes(
        liquidacion.chofer_id,
        liquidacion.anio,
        liquidacion.mes,
        excluir_id=liquidacion.id,
    )
    nav_prev_id, nav_next_id = vecinos_navegacion(
        LiquidacionSueldo.query,
        liquidacion,
        LiquidacionSueldo.fecha_pago,
        LiquidacionSueldo.id,
    )
    return render_template(
        "sueldos/detalle.html",
        liquidacion=liquidacion,
        detalles=liquidacion.detalles,
        viajes=liquidacion.viajes,
        pagado_mes=pagado_mes,
        return_to=return_to,
        nav_prev_id=nav_prev_id,
        nav_next_id=nav_next_id,
    )


# ---------------------------------------------------------------------------
# Prestamos
# ---------------------------------------------------------------------------


def _prestamo_context(prestamo):
    return {
        "prestamo": prestamo,
        "choferes": Chofer.query.order_by(Chofer.nombre).all(),
        "aplicaciones": APLICACIONES,
    }


def _prestamo_from_form(prestamo):
    chofer_id = parse_int(request.form.get("chofer_id"))
    if not chofer_id or db.session.get(Chofer, chofer_id) is None:
        flash("Debe seleccionar un chofer válido.", "danger")
        return False

    concepto = (request.form.get("concepto") or "").strip()
    if not concepto:
        flash("El concepto del préstamo es obligatorio.", "danger")
        return False

    fecha_inicio = parse_date(request.form.get("fecha_inicio"))
    if fecha_inicio is None:
        flash("La fecha de inicio es obligatoria y debe ser válida.", "danger")
        return False

    numero_cuotas = parse_int(request.form.get("numero_cuotas"))
    if not numero_cuotas or numero_cuotas <= 0:
        flash("El número de cuotas debe ser mayor que cero.", "danger")
        return False

    monto_total = _money(parse_decimal(request.form.get("monto_total"), 0))
    cuota = _money(parse_decimal(request.form.get("cuota"), 0))
    if monto_total <= 0:
        flash("El monto total del préstamo debe ser mayor que cero.", "danger")
        return False
    if cuota <= 0:
        flash("La cuota del préstamo debe ser mayor que cero.", "danger")
        return False

    aplica_en = request.form.get("aplica_en")
    if aplica_en not in APLICACIONES:
        aplica_en = "fin_mes"

    prestamo.chofer_id = chofer_id
    prestamo.concepto = concepto
    prestamo.monto_total = monto_total
    prestamo.cuota = cuota
    prestamo.numero_cuotas = numero_cuotas
    prestamo.fecha_inicio = fecha_inicio
    prestamo.aplica_en = aplica_en
    prestamo.activo = truthy(request.form.get("activo"))
    prestamo.notas = (request.form.get("notas") or "").strip() or None
    return True


@bp.route("/prestamos")
@login_required
def prestamos():
    items = PrestamoChofer.query.order_by(
        PrestamoChofer.fecha_inicio.desc(), PrestamoChofer.id.desc()
    ).all()
    return render_template(
        "sueldos/prestamos_index.html",
        items=items,
        prestamos=items,
        choferes=Chofer.query.order_by(Chofer.nombre).all(),
        return_to=current_return(),
    )


@bp.route("/prestamos/nuevo", methods=["GET", "POST"])
@login_required
def prestamo_nuevo():
    return_to = safe_return(request.values.get("return_to"))
    prestamo = PrestamoChofer(
        activo=True, aplica_en="fin_mes", cuotas_pagadas=0
    )
    if request.method == "POST":
        if _prestamo_from_form(prestamo):
            db.session.add(prestamo)
            if _commit("Préstamo registrado."):
                return redirect(return_to or url_for("sueldos.prestamos"))
        return _redirect_form(
            "sueldos.prestamo_nuevo",
            **({"return_to": return_to} if return_to else {}),
        )
    return render_template(
        "sueldos/prestamo_form.html",
        **_prestamo_context(prestamo),
        return_to=return_to,
    )


@bp.route("/prestamos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def prestamo_editar(id):
    return_to = safe_return(request.values.get("return_to"))
    prestamo = db.get_or_404(PrestamoChofer, id)
    if request.method == "POST":
        if _prestamo_from_form(prestamo) and _commit("Préstamo actualizado."):
            return redirect(return_to or url_for("sueldos.prestamos"))
        return _redirect_form(
            "sueldos.prestamo_editar",
            **(
                {"id": prestamo.id, "return_to": return_to}
                if return_to
                else {"id": prestamo.id}
            ),
        )
    return render_template(
        "sueldos/prestamo_form.html",
        **_prestamo_context(prestamo),
        return_to=return_to,
    )


@bp.route("/prestamos/<int:id>/eliminar", methods=["POST"])
@login_required
def prestamo_eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    prestamo = db.get_or_404(PrestamoChofer, id)
    if int(prestamo.cuotas_pagadas or 0) > 0:
        flash(
            "No se puede eliminar un préstamo que ya tiene cuotas aplicadas.",
            "danger",
        )
        return redirect(return_to or url_for("sueldos.prestamos"))
    try:
        db.session.delete(prestamo)
        db.session.commit()
        flash("Préstamo eliminado.", "success")
    except IntegrityError:
        db.session.rollback()
        flash("No se pudo eliminar el préstamo.", "danger")
    return redirect(return_to or url_for("sueldos.prestamos"))


# ---------------------------------------------------------------------------
# Adelantos
# ---------------------------------------------------------------------------


def _adelanto_context(adelanto):
    return {
        "adelanto": adelanto,
        "choferes": Chofer.query.order_by(Chofer.nombre).all(),
        "aplicaciones": APLICACIONES,
    }


def _adelanto_from_form(adelanto):
    chofer_id = parse_int(request.form.get("chofer_id"))
    if not chofer_id or db.session.get(Chofer, chofer_id) is None:
        flash("Debe seleccionar un chofer válido.", "danger")
        return False

    fecha = parse_date(request.form.get("fecha"))
    if fecha is None:
        flash("La fecha del adelanto es obligatoria y debe ser válida.", "danger")
        return False

    concepto = (request.form.get("concepto") or "").strip()
    if not concepto:
        flash("El concepto del adelanto es obligatorio.", "danger")
        return False

    monto = _money(parse_decimal(request.form.get("monto"), 0))
    if monto <= 0:
        flash("El monto del adelanto debe ser mayor que cero.", "danger")
        return False

    aplica_en = request.form.get("aplica_en")
    if aplica_en not in APLICACIONES:
        aplica_en = "quincena"

    adelanto.chofer_id = chofer_id
    adelanto.fecha = fecha
    adelanto.concepto = concepto
    adelanto.monto = monto
    adelanto.aplica_en = aplica_en
    adelanto.notas = (request.form.get("notas") or "").strip() or None
    return True


@bp.route("/adelantos")
@login_required
def adelantos():
    items = AdelantoSueldo.query.order_by(
        AdelantoSueldo.fecha.desc(), AdelantoSueldo.id.desc()
    ).all()
    return render_template(
        "sueldos/adelantos_index.html",
        items=items,
        adelantos=items,
        choferes=Chofer.query.order_by(Chofer.nombre).all(),
        return_to=current_return(),
    )


@bp.route("/adelantos/nuevo", methods=["GET", "POST"])
@login_required
def adelanto_nuevo():
    return_to = safe_return(request.values.get("return_to"))
    adelanto = AdelantoSueldo(
        estado="pendiente", aplica_en="quincena", fecha=date.today()
    )
    if request.method == "POST":
        if _adelanto_from_form(adelanto):
            db.session.add(adelanto)
            if _commit("Adelanto registrado."):
                return redirect(return_to or url_for("sueldos.adelantos"))
        return _redirect_form(
            "sueldos.adelanto_nuevo",
            **({"return_to": return_to} if return_to else {}),
        )
    return render_template(
        "sueldos/adelanto_form.html",
        **_adelanto_context(adelanto),
        return_to=return_to,
    )


@bp.route("/adelantos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def adelanto_editar(id):
    return_to = safe_return(request.values.get("return_to"))
    adelanto = db.get_or_404(AdelantoSueldo, id)
    if adelanto.estado == "aplicado":
        flash(
            "Un adelanto ya aplicado no se puede editar.", "danger"
        )
        return redirect(return_to or url_for("sueldos.adelantos"))
    if request.method == "POST":
        if _adelanto_from_form(adelanto) and _commit("Adelanto actualizado."):
            return redirect(return_to or url_for("sueldos.adelantos"))
        return _redirect_form(
            "sueldos.adelanto_editar",
            **(
                {"id": adelanto.id, "return_to": return_to}
                if return_to
                else {"id": adelanto.id}
            ),
        )
    return render_template(
        "sueldos/adelanto_form.html",
        **_adelanto_context(adelanto),
        return_to=return_to,
    )


@bp.route("/adelantos/<int:id>/eliminar", methods=["POST"])
@login_required
def adelanto_eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    adelanto = db.get_or_404(AdelantoSueldo, id)
    if adelanto.estado == "aplicado":
        flash(
            "No se puede eliminar un adelanto que ya fue aplicado.", "danger"
        )
        return redirect(return_to or url_for("sueldos.adelantos"))
    try:
        db.session.delete(adelanto)
        db.session.commit()
        flash("Adelanto eliminado.", "success")
    except IntegrityError:
        db.session.rollback()
        flash("No se pudo eliminar el adelanto.", "danger")
    return redirect(return_to or url_for("sueldos.adelantos"))
