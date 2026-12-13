import calendar
from datetime import date

from flask import Blueprint, render_template
from flask_login import login_required

from app.services import (
    dashboard_series,
    proyeccion_mes,
    proximos_vencimientos,
    resumen_periodo,
    top_deudores,
    vencimientos_vencidos,
)
from app.version import get_version_info

bp = Blueprint("dashboard", __name__)


@bp.route("/")
@login_required
def index():
    today = date.today()
    desde = date(today.year, today.month, 1)
    hasta = date(
        today.year, today.month, calendar.monthrange(today.year, today.month)[1]
    )

    resumen = resumen_periodo(desde, hasta)
    series = dashboard_series(6)
    chart = {
        "labels": [item["label"] for item in series],
        "ingresos": [float(item["ingresos"]) for item in series],
        "gastos": [float(item["gastos"]) for item in series],
        "utilidad": [float(item["utilidad"]) for item in series],
    }

    return render_template(
        "dashboard.html",
        today=today,
        mes_desde=desde,
        mes_hasta=hasta,
        resumen=resumen,
        ingresos=resumen["ingresos"],
        gastos=resumen["gastos"],
        utilidad=resumen["utilidad"],
        cxc=resumen["cxc"],
        cxp=resumen["cxp"],
        series=series,
        chart=chart,
        proyeccion=proyeccion_mes(),
        vencimientos_7=proximos_vencimientos(7),
        vencimientos_30=proximos_vencimientos(30),
        vencidos=vencimientos_vencidos(),
        top_empresas=top_deudores(5),
        version_info=get_version_info(),
    )
