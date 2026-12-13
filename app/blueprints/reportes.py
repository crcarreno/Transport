import calendar
from datetime import date

from flask import Blueprint, render_template, request
from flask_login import login_required

from app.services import (
    resumen_combustible,
    resumen_periodo,
    resumen_por_empresa,
    resumen_por_mes,
    resumen_por_ruta,
)
from app.utils import parse_date

bp = Blueprint("reportes", __name__)


@bp.route("/reportes")
@login_required
def index():
    today = date.today()
    default_start = date(today.year, today.month, 1)
    default_end = date(
        today.year, today.month, calendar.monthrange(today.year, today.month)[1]
    )

    desde = parse_date(request.args.get("desde")) or default_start
    hasta = parse_date(request.args.get("hasta")) or default_end
    if desde > hasta:
        desde, hasta = hasta, desde

    resumen = resumen_periodo(desde, hasta)
    combustible = resumen_combustible(desde, hasta)
    combustible_por_ruta = {
        item["ruta_id"]: item["costo_est"] for item in combustible["por_ruta"]
    }
    context = {
        "desde": desde,
        "hasta": hasta,
        "resumen": resumen,
        "por_empresa": resumen_por_empresa(desde, hasta),
        "por_ruta": resumen_por_ruta(desde, hasta, combustible_por_ruta),
        "por_mes": resumen_por_mes(desde, hasta),
        "combustible": combustible,
    }
    context.update(resumen)
    return render_template("reportes/index.html", **context)
