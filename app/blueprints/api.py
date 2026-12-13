from flask import Blueprint, jsonify, request
from flask_login import login_required
from sqlalchemy import or_

from app.extensions import db
from app.models import Categoria, Empresa, Ruta, Tarifa, Viaje
from app.services import tarifa_para
from app.utils import parse_date, parse_int

bp = Blueprint("api", __name__, url_prefix="/api")


def _valor(value):
    return float(value) if value is not None else None


@bp.route("/rutas")
@login_required
def rutas():
    empresa_id = parse_int(request.args.get("empresa_id"))
    categoria_id = parse_int(request.args.get("categoria_id"))
    texto = (request.args.get("q") or "").strip()

    if not empresa_id:
        return jsonify([])

    query = Ruta.query.filter(Ruta.empresa_id == empresa_id)
    if texto:
        like = f"%{texto}%"
        query = query.filter(
            or_(
                Ruta.nombre.ilike(like),
                Ruta.codigo.ilike(like),
                Ruta.descripcion.ilike(like),
            )
        )
    rutas_empresa = query.order_by(Ruta.nombre).all()

    valores = {}
    tarifas = Tarifa.query.filter_by(empresa_id=empresa_id)
    if categoria_id:
        tarifas = tarifas.filter_by(categoria_id=categoria_id)
    for tarifa in tarifas.order_by(Tarifa.id):
        valores.setdefault(tarifa.ruta_id, tarifa.valor)

    items = []
    for ruta in rutas_empresa:
        item = ruta.to_dict()
        item["valor"] = _valor(valores.get(ruta.id))
        items.append(item)
    return jsonify(items)


@bp.route("/tarifa")
@login_required
def tarifa():
    empresa_id = parse_int(request.args.get("empresa_id"))
    ruta_id = parse_int(request.args.get("ruta_id"))
    categoria_id = parse_int(request.args.get("categoria_id"))

    if empresa_id and ruta_id and categoria_id:
        ruta = db.session.get(Ruta, ruta_id)
        categoria = db.session.get(Categoria, categoria_id)
        if (
            ruta is None
            or categoria is None
            or ruta.empresa_id != empresa_id
            or categoria.empresa_id != empresa_id
        ):
            return jsonify({"valor": None})

    return jsonify({"valor": _valor(tarifa_para(empresa_id, ruta_id, categoria_id))})


@bp.route("/empresas")
@login_required
def empresas():
    texto = (request.args.get("q") or "").strip()
    query = Empresa.query.filter(
        Empresa.activo.is_(True), Empresa.tipo.in_(("cliente", "ambos"))
    )
    if texto:
        query = query.filter(Empresa.nombre.ilike(f"%{texto}%"))
    items = query.order_by(Empresa.nombre).limit(20).all()
    return jsonify([{"id": empresa.id, "nombre": empresa.nombre} for empresa in items])


@bp.route("/viatico-dia")
@login_required
def viatico_dia():
    chofer_id = parse_int(request.args.get("chofer_id"))
    fecha = parse_date(request.args.get("fecha"))
    viaje_id = parse_int(request.args.get("viaje_id"))

    if not chofer_id or fecha is None:
        return jsonify({"total": 0.0, "cantidad": 0, "viajes": []})

    query = Viaje.query.filter(
        Viaje.chofer_id == chofer_id,
        Viaje.fecha == fecha,
        Viaje.viatico > 0,
    )
    if viaje_id:
        query = query.filter(Viaje.id != viaje_id)

    viajes = query.order_by(Viaje.id).all()

    items = []
    total = 0.0
    for viaje in viajes:
        viatico = float(viaje.viatico or 0)
        total += viatico
        empresa = viaje.empresa.nombre if viaje.empresa else None
        ruta = viaje.ruta.nombre if viaje.ruta else viaje.destino_texto
        items.append(
            {
                "id": viaje.id,
                "empresa": empresa or "Sin empresa",
                "ruta": ruta or "Sin ruta",
                "viatico": viatico,
            }
        )

    return jsonify({"total": total, "cantidad": len(items), "viajes": items})


@bp.route("/categorias")
@login_required
def categorias():
    empresa_id = parse_int(request.args.get("empresa_id"))
    ruta_id = parse_int(request.args.get("ruta_id"))
    if not empresa_id:
        return jsonify([])

    categorias_empresa = (
        Categoria.query.filter_by(empresa_id=empresa_id)
        .order_by(Categoria.codigo)
        .all()
    )

    valores = {}
    if ruta_id:
        for tarifa in Tarifa.query.filter_by(
            empresa_id=empresa_id, ruta_id=ruta_id
        ).order_by(Tarifa.id):
            valores.setdefault(tarifa.categoria_id, tarifa.valor)

    return jsonify(
        [
            {
                "id": categoria.id,
                "codigo": categoria.codigo,
                "descripcion": categoria.descripcion,
                "valor": _valor(valores.get(categoria.id)),
            }
            for categoria in categorias_empresa
        ]
    )
