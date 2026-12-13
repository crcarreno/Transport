import calendar
from datetime import date, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import login_required

from app.extensions import db
from app.models import Documento, PeriodoCierre
from app.services import resumen_periodo, resumen_por_ruta
from app.utils import parse_date

bp = Blueprint("balances", __name__)

PERIODOS = ("momento", "semanal", "quincenal", "mensual", "personalizado")
TIPOS_CIERRE = ("semanal", "quincenal", "mensual", "personalizado")


def _last_day(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


def _resolve_range(periodo, fecha_ref, desde, hasta):
    today = date.today()
    ref = fecha_ref or today
    year, month = ref.year, ref.month

    if periodo == "momento":
        return ref, ref
    if periodo == "semanal":
        start = ref - timedelta(days=ref.weekday())
        return start, start + timedelta(days=6)
    if periodo == "quincenal":
        if ref.day <= 15:
            return date(year, month, 1), date(year, month, 15)
        return date(year, month, 16), _last_day(year, month)
    if periodo == "personalizado":
        start = desde or date(year, month, 1)
        end = hasta or _last_day(year, month)
        return start, end
    return date(year, month, 1), _last_day(year, month)


@bp.route("/balances")
@login_required
def index():
    periodo = request.args.get("periodo") or "mensual"
    if periodo not in PERIODOS:
        periodo = "mensual"
    fecha_ref = parse_date(request.args.get("fecha"))
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))

    start, end = _resolve_range(periodo, fecha_ref, desde, hasta)
    resumen = resumen_periodo(start, end)
    por_ruta = resumen_por_ruta(start, end)

    vencimientos = (
        Documento.query.filter(Documento.estado != "pagado")
        .order_by(Documento.fecha_vencimiento.is_(None), Documento.fecha_vencimiento)
        .all()
    )

    chart = {
        "labels": [item["tipo"] for item in resumen["gastos_por_tipo"]],
        "values": [float(item["total"]) for item in resumen["gastos_por_tipo"]],
    }

    context = {
        "periodo": periodo,
        "periodos": PERIODOS,
        "fecha_ref": fecha_ref or date.today(),
        "desde": start,
        "hasta": end,
        "resumen": resumen,
        "por_ruta": por_ruta,
        "por_empresa": resumen["por_empresa"],
        "gastos_por_tipo": resumen["gastos_por_tipo"],
        "vencimientos": vencimientos,
        "chart": chart,
        "tipos_cierre": TIPOS_CIERRE,
        "periodos_cierre": PeriodoCierre.query.order_by(
            PeriodoCierre.fecha_fin.desc(), PeriodoCierre.id.desc()
        ).limit(12).all(),
    }
    context.update(resumen)
    return render_template("balances/index.html", **context)


@bp.route("/balances/cerrar", methods=["POST"])
@login_required
def cerrar():
    nombre = (request.form.get("nombre") or "").strip()
    tipo = request.form.get("tipo") or "personalizado"
    if tipo not in TIPOS_CIERRE:
        tipo = "personalizado"

    desde = parse_date(request.form.get("desde"))
    hasta = parse_date(request.form.get("hasta"))
    if desde is None or hasta is None:
        flash("Debe indicar el rango de fechas del cierre.", "danger")
        return redirect(url_for("balances.index"))

    if not nombre:
        nombre = f"Cierre {desde.strftime('%d/%m/%Y')} - {hasta.strftime('%d/%m/%Y')}"

    resumen = resumen_periodo(desde, hasta)
    cierre = PeriodoCierre(
        nombre=nombre,
        tipo=tipo,
        fecha_inicio=desde,
        fecha_fin=hasta,
        total_ingresos=resumen["ingresos"],
        total_gastos=resumen["gastos"],
        utilidad=resumen["utilidad"],
        total_cxc=resumen["cxc"],
        total_cxp=resumen["cxp"],
        saldo_caja=resumen["saldo_caja"],
        notas=(request.form.get("notas") or "").strip() or None,
    )
    db.session.add(cierre)
    db.session.commit()
    flash("Período cerrado y guardado.", "success")

    return redirect(
        url_for(
            "balances.index",
            periodo="personalizado",
            desde=desde.isoformat(),
            hasta=hasta.isoformat(),
        )
    )
