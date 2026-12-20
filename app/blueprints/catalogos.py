from datetime import date, datetime
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import login_required
from jinja2 import TemplateNotFound
from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import (
    Camion,
    Categoria,
    Chofer,
    CostoFijo,
    Documento,
    Empresa,
    Gasto,
    Parametro,
    Ruta,
    Tarifa,
    Viaje,
)
from app.utils import parse_decimal, parse_int, truthy
from app.urls import current_return, safe_return
from app.services import generar_costos_fijos_mes

bp = Blueprint("catalogos", __name__)

TIPOS_EMPRESA = ("cliente", "proveedor", "ambos")
CICLOS_PAGO = ("por_viaje", "semanal", "quincenal", "mensual")
TIPOS_RUTA = ("Interna", "Externa")
PERIODICIDADES = ("semanal", "quincenal", "mensual")


def _render_form(entity, singular, **context):
    names = (f"catalogos/{entity}_form.html", f"catalogos/{singular}_form.html")
    for name in names:
        try:
            return render_template(name, **context)
        except TemplateNotFound:
            continue
    return render_template(names[0], **context)


def _commit(message):
    try:
        db.session.commit()
        flash(message, "success")
        return True
    except IntegrityError:
        db.session.rollback()
        flash(
            "No se pudo guardar: hay datos duplicados o referencias inválidas.",
            "danger",
        )
        return False


def _get(model, entity_id):
    return db.get_or_404(model, entity_id)


def _empresa_from_form(empresa):
    nombre = (request.form.get("nombre") or "").strip()
    if not nombre:
        flash("El nombre de la empresa es obligatorio.", "danger")
        return False
    empresa.nombre = nombre
    empresa.tipo = request.form.get("tipo") or "cliente"
    empresa.ruc = (request.form.get("ruc") or "").strip() or None
    empresa.contacto = (request.form.get("contacto") or "").strip() or None
    empresa.telefono = (request.form.get("telefono") or "").strip() or None
    empresa.email = (request.form.get("email") or "").strip() or None
    empresa.direccion = (request.form.get("direccion") or "").strip() or None
    empresa.notas = (request.form.get("notas") or "").strip() or None
    empresa.retencion_pct = parse_decimal(
        request.form.get("retencion_pct"),
        empresa.retencion_pct if empresa.retencion_pct is not None else Decimal("0"),
    )
    empresa.comision_pct = parse_decimal(
        request.form.get("comision_pct"),
        empresa.comision_pct if empresa.comision_pct is not None else Decimal("0"),
    )
    empresa.pct_chofer_default = parse_decimal(
        request.form.get("pct_chofer_default"),
        empresa.pct_chofer_default
        if empresa.pct_chofer_default is not None
        else Decimal("0"),
    )
    empresa.ciclo_pago = request.form.get("ciclo_pago") or "mensual"
    empresa.dias_credito = parse_int(request.form.get("dias_credito"), 0) or 0
    empresa.dias_de_pago = (request.form.get("dias_de_pago") or "").strip()
    empresa.dia_corte = parse_int(request.form.get("dia_corte"))

    tipo_identificacion = (
        request.form.get("tipo_identificacion") or "04"
    ).strip()
    if tipo_identificacion not in ("04", "05", "06", "07"):
        tipo_identificacion = "04"
    empresa.tipo_identificacion = tipo_identificacion
    empresa.razon_social = (
        request.form.get("razon_social") or ""
    ).strip() or None

    iva_codigo = (request.form.get("iva_codigo_porcentaje") or "0").strip()
    if iva_codigo not in ("0", "2", "3", "4", "5", "6", "7", "8", "10"):
        iva_codigo = "0"
    empresa.iva_codigo_porcentaje = iva_codigo
    empresa.precio_incluye_iva = truthy(
        request.form.get("precio_incluye_iva")
    )

    forma_pago = (request.form.get("forma_pago_default") or "01").strip()
    if forma_pago not in (
        "01",
        "15",
        "16",
        "17",
        "18",
        "19",
        "20",
        "21",
    ):
        forma_pago = "01"
    empresa.forma_pago_default = forma_pago
    empresa.plazo_default = parse_int(request.form.get("plazo_default"))
    unidad = (request.form.get("unidad_tiempo_default") or "").strip().lower()
    if unidad not in ("", "dias", "meses"):
        unidad = ""
    empresa.unidad_tiempo_default = unidad or None
    empresa.activo = truthy(request.form.get("activo"))
    return True


########## Empresas ##########


@bp.route("/empresas")
@login_required
def empresas():
    items = Empresa.query.order_by(Empresa.nombre).all()
    return render_template("catalogos/empresas_index.html", items=items, empresas=items)


@bp.route("/empresas/nuevo", methods=["GET", "POST"])
@login_required
def empresa_nuevo():
    empresa = Empresa(tipo="cliente", ciclo_pago="mensual", activo=True)
    if request.method == "POST":
        if _empresa_from_form(empresa):
            db.session.add(empresa)
            if _commit("Empresa creada."):
                return redirect(url_for("catalogos.empresas"))
        return redirect(url_for("catalogos.empresas"))
    return _render_form(
        "empresas",
        "empresa",
        empresa=empresa,
        tipos=TIPOS_EMPRESA,
        ciclos=CICLOS_PAGO,
    )


@bp.route("/empresas/<int:id>/editar", methods=["GET", "POST"])
@login_required
def empresa_editar(id):
    empresa = _get(Empresa, id)
    if request.method == "POST":
        if _empresa_from_form(empresa) and _commit("Empresa actualizada."):
            return redirect(url_for("catalogos.empresas"))
        return redirect(url_for("catalogos.empresas"))
    return _render_form(
        "empresas",
        "empresa",
        empresa=empresa,
        tipos=TIPOS_EMPRESA,
        ciclos=CICLOS_PAGO,
    )


@bp.route("/empresas/<int:id>/eliminar", methods=["POST"])
@login_required
def empresa_eliminar(id):
    empresa = _get(Empresa, id)
    dependencies = (
        Tarifa.query.filter_by(empresa_id=id).count()
        + Viaje.query.filter_by(empresa_id=id).count()
        + Documento.query.filter_by(empresa_id=id).count()
        + Gasto.query.filter_by(proveedor_id=id).count()
        + CostoFijo.query.filter_by(empresa_id=id).count()
    )
    if dependencies:
        flash(
            "No se puede eliminar la empresa: tiene tarifas, viajes, documentos o gastos asociados.",
            "danger",
        )
    else:
        db.session.delete(empresa)
        _commit("Empresa eliminada.")
    return redirect(url_for("catalogos.empresas"))


########## Choferes ##########


@bp.route("/choferes")
@login_required
def choferes():
    items = Chofer.query.order_by(Chofer.nombre).all()
    return render_template("catalogos/choferes_index.html", items=items, choferes=items)


def _chofer_from_form(chofer):
    nombre = (request.form.get("nombre") or "").strip()
    if not nombre:
        flash("El nombre del chofer es obligatorio.", "danger")
        return False
    chofer.nombre = nombre
    chofer.cedula = (request.form.get("cedula") or "").strip() or None
    chofer.licencia = (request.form.get("licencia") or "").strip() or None
    chofer.telefono = (request.form.get("telefono") or "").strip() or None
    chofer.email = (request.form.get("email") or "").strip() or None
    chofer.pct_conductor = parse_decimal(
        request.form.get("pct_conductor"),
        chofer.pct_conductor if chofer.pct_conductor is not None else Decimal("21.00"),
    )
    chofer.activo = truthy(request.form.get("activo"))
    chofer.notas = (request.form.get("notas") or "").strip() or None
    return True


@bp.route("/choferes/nuevo", methods=["GET", "POST"])
@login_required
def chofer_nuevo():
    chofer = Chofer(activo=True)
    if request.method == "POST":
        if _chofer_from_form(chofer):
            db.session.add(chofer)
            if _commit("Chofer creado."):
                return redirect(url_for("catalogos.choferes"))
        return redirect(url_for("catalogos.choferes"))
    return _render_form("choferes", "chofer", chofer=chofer)


@bp.route("/choferes/<int:id>/editar", methods=["GET", "POST"])
@login_required
def chofer_editar(id):
    chofer = _get(Chofer, id)
    if request.method == "POST":
        if _chofer_from_form(chofer) and _commit("Chofer actualizado."):
            return redirect(url_for("catalogos.choferes"))
        return redirect(url_for("catalogos.choferes"))
    return _render_form("choferes", "chofer", chofer=chofer)


@bp.route("/choferes/<int:id>/eliminar", methods=["POST"])
@login_required
def chofer_eliminar(id):
    chofer = _get(Chofer, id)
    if Viaje.query.filter_by(chofer_id=id).count():
        flash("No se puede eliminar el chofer: tiene viajes asociados.", "danger")
    else:
        db.session.delete(chofer)
        _commit("Chofer eliminado.")
    return redirect(url_for("catalogos.choferes"))


########## Camiones ##########


@bp.route("/camiones")
@login_required
def camiones():
    items = Camion.query.order_by(Camion.placa).all()
    return render_template("catalogos/camiones_index.html", items=items, camiones=items)


def _camion_from_form(camion):
    placa = (request.form.get("placa") or "").strip()
    if not placa:
        flash("La placa del camión es obligatoria.", "danger")
        return False
    camion.placa = placa
    camion.marca = (request.form.get("marca") or "").strip() or None
    camion.modelo = (request.form.get("modelo") or "").strip() or None
    camion.anio = parse_int(request.form.get("anio"))
    camion.capacidad = (request.form.get("capacidad") or "").strip() or None
    camion.cuota_mensual = parse_decimal(
        request.form.get("cuota_mensual"),
        camion.cuota_mensual if camion.cuota_mensual is not None else Decimal("0"),
    )
    camion.rendimiento_km_gal = parse_decimal(
        request.form.get("rendimiento_km_gal"),
        camion.rendimiento_km_gal
        if camion.rendimiento_km_gal is not None
        else Decimal("10"),
    )
    camion.activo = truthy(request.form.get("activo"))
    camion.notas = (request.form.get("notas") or "").strip() or None
    return True


@bp.route("/camiones/nuevo", methods=["GET", "POST"])
@login_required
def camion_nuevo():
    camion = Camion(activo=True)
    if request.method == "POST":
        if _camion_from_form(camion):
            db.session.add(camion)
            if _commit("Camión creado."):
                return redirect(url_for("catalogos.camiones"))
        return redirect(url_for("catalogos.camiones"))
    return _render_form("camiones", "camion", camion=camion)


@bp.route("/camiones/<int:id>/editar", methods=["GET", "POST"])
@login_required
def camion_editar(id):
    camion = _get(Camion, id)
    if request.method == "POST":
        if _camion_from_form(camion) and _commit("Camión actualizado."):
            return redirect(url_for("catalogos.camiones"))
        return redirect(url_for("catalogos.camiones"))
    return _render_form("camiones", "camion", camion=camion)


@bp.route("/camiones/<int:id>/eliminar", methods=["POST"])
@login_required
def camion_eliminar(id):
    camion = _get(Camion, id)
    if (
        Viaje.query.filter_by(camion_id=id).count()
        or Gasto.query.filter_by(vehiculo_id=id).count()
    ):
        flash(
            "No se puede eliminar el camión: tiene viajes o gastos asociados.",
            "danger",
        )
    else:
        db.session.delete(camion)
        _commit("Camión eliminado.")
    return redirect(url_for("catalogos.camiones"))


########## Rutas ##########


@bp.route("/rutas")
@login_required
def rutas():
    empresa_id = parse_int(request.args.get("empresa_id"))
    query = Ruta.query
    if empresa_id:
        query = query.filter(Ruta.empresa_id == empresa_id)
    items = query.order_by(Ruta.nombre).all()
    return render_template(
        "catalogos/rutas_index.html",
        items=items,
        rutas=items,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        empresa_id=empresa_id,
        return_to=current_return(),
    )


def _ruta_from_form(ruta):
    nombre = (request.form.get("nombre") or "").strip()
    empresa_id = parse_int(request.form.get("empresa_id"))
    if not empresa_id:
        flash("Debe seleccionar la empresa de la ruta.", "danger")
        return False
    if not nombre:
        flash("El nombre de la ruta es obligatorio.", "danger")
        return False
    with db.session.no_autoflush:
        duplicate = Ruta.query.filter_by(empresa_id=empresa_id, nombre=nombre)
        if ruta.id is not None:
            duplicate = duplicate.filter(Ruta.id != ruta.id)
        if duplicate.first() is not None:
            flash("Ya existe una ruta con ese nombre para esa empresa.", "danger")
            return False
    ruta.empresa_id = empresa_id
    ruta.nombre = nombre
    ruta.codigo = (request.form.get("codigo") or "").strip() or None
    ruta.uen = (request.form.get("uen") or "").strip() or None
    ruta.tipo_ruta = request.form.get("tipo_ruta") or "Interna"
    ruta.descripcion = (request.form.get("descripcion") or "").strip() or None
    ruta.activo = truthy(request.form.get("activo"))
    return True


def _ruta_context(ruta, return_to=None):
    return {
        "ruta": ruta,
        "tipos_ruta": TIPOS_RUTA,
        "empresas": Empresa.query.order_by(Empresa.nombre).all(),
        "return_to": return_to,
    }


@bp.route("/rutas/nuevo", methods=["GET", "POST"])
@login_required
def ruta_nuevo():
    return_to = safe_return(request.values.get("return_to"))
    ruta = Ruta(tipo_ruta="Interna", activo=True)
    if request.method == "POST":
        if _ruta_from_form(ruta):
            db.session.add(ruta)
            if _commit("Ruta creada."):
                return redirect(return_to or url_for("catalogos.rutas"))
        destino = url_for("catalogos.ruta_nuevo")
        if return_to:
            destino = url_for("catalogos.ruta_nuevo", return_to=return_to)
        return redirect(destino)
    return _render_form("rutas", "ruta", **_ruta_context(ruta, return_to))


@bp.route("/rutas/<int:id>/editar", methods=["GET", "POST"])
@login_required
def ruta_editar(id):
    return_to = safe_return(request.values.get("return_to"))
    ruta = _get(Ruta, id)
    if request.method == "POST":
        if _ruta_from_form(ruta) and _commit("Ruta actualizada."):
            return redirect(return_to or url_for("catalogos.rutas"))
        destino = url_for("catalogos.ruta_editar", id=ruta.id)
        if return_to:
            destino = url_for("catalogos.ruta_editar", id=ruta.id, return_to=return_to)
        return redirect(destino)
    return _render_form("rutas", "ruta", **_ruta_context(ruta, return_to))


@bp.route("/rutas/<int:id>/eliminar", methods=["POST"])
@login_required
def ruta_eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    ruta = _get(Ruta, id)
    if (
        Tarifa.query.filter_by(ruta_id=id).count()
        or Viaje.query.filter_by(ruta_id=id).count()
    ):
        flash("No se puede eliminar la ruta: tiene tarifas o viajes asociados.", "danger")
    else:
        db.session.delete(ruta)
        _commit("Ruta eliminada.")
    return redirect(return_to or url_for("catalogos.rutas"))


########## Categorias ##########


@bp.route("/categorias")
@login_required
def categorias():
    empresa_id = parse_int(request.args.get("empresa_id"))
    query = Categoria.query
    if empresa_id:
        query = query.filter(Categoria.empresa_id == empresa_id)
    items = query.order_by(Categoria.codigo).all()
    return render_template(
        "catalogos/categorias_index.html",
        items=items,
        categorias=items,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        empresa_id=empresa_id,
        return_to=current_return(),
    )


def _categoria_from_form(categoria):
    codigo = (request.form.get("codigo") or "").strip()
    empresa_id = parse_int(request.form.get("empresa_id"))
    if not empresa_id:
        flash("Debe seleccionar la empresa de la categoría.", "danger")
        return False
    if not codigo:
        flash("El código de la categoría es obligatorio.", "danger")
        return False
    with db.session.no_autoflush:
        duplicate = Categoria.query.filter_by(empresa_id=empresa_id, codigo=codigo)
        if categoria.id is not None:
            duplicate = duplicate.filter(Categoria.id != categoria.id)
        if duplicate.first() is not None:
            flash("Ya existe una categoría con ese código para esa empresa.", "danger")
            return False
    categoria.empresa_id = empresa_id
    categoria.codigo = codigo
    categoria.descripcion = (request.form.get("descripcion") or "").strip() or None
    categoria.activo = truthy(request.form.get("activo"))
    return True


def _categoria_context(categoria, return_to=None):
    return {
        "categoria": categoria,
        "empresas": Empresa.query.order_by(Empresa.nombre).all(),
        "return_to": return_to,
    }


@bp.route("/categorias/nuevo", methods=["GET", "POST"])
@login_required
def categoria_nuevo():
    return_to = safe_return(request.values.get("return_to"))
    categoria = Categoria(activo=True)
    if request.method == "POST":
        if _categoria_from_form(categoria):
            db.session.add(categoria)
            if _commit("Categoría creada."):
                return redirect(return_to or url_for("catalogos.categorias"))
        destino = url_for("catalogos.categoria_nuevo")
        if return_to:
            destino = url_for("catalogos.categoria_nuevo", return_to=return_to)
        return redirect(destino)
    return _render_form(
        "categorias", "categoria", **_categoria_context(categoria, return_to)
    )


@bp.route("/categorias/<int:id>/editar", methods=["GET", "POST"])
@login_required
def categoria_editar(id):
    return_to = safe_return(request.values.get("return_to"))
    categoria = _get(Categoria, id)
    if request.method == "POST":
        if _categoria_from_form(categoria) and _commit("Categoría actualizada."):
            return redirect(return_to or url_for("catalogos.categorias"))
        destino = url_for("catalogos.categoria_editar", id=categoria.id)
        if return_to:
            destino = url_for(
                "catalogos.categoria_editar", id=categoria.id, return_to=return_to
            )
        return redirect(destino)
    return _render_form(
        "categorias", "categoria", **_categoria_context(categoria, return_to)
    )


@bp.route("/categorias/<int:id>/eliminar", methods=["POST"])
@login_required
def categoria_eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    categoria = _get(Categoria, id)
    if (
        Tarifa.query.filter_by(categoria_id=id).count()
        or Viaje.query.filter_by(categoria_id=id).count()
    ):
        flash(
            "No se puede eliminar la categoría: tiene tarifas o viajes asociados.",
            "danger",
        )
    else:
        db.session.delete(categoria)
        _commit("Categoría eliminada.")
    return redirect(return_to or url_for("catalogos.categorias"))


########## Tarifas ##########


@bp.route("/tarifas")
@login_required
def tarifas():
    empresa_id = parse_int(request.args.get("empresa_id"))
    query = Tarifa.query
    if empresa_id:
        query = query.filter(Tarifa.empresa_id == empresa_id)
    items = query.all()
    items.sort(key=lambda t: ((t.empresa.nombre if t.empresa else ""), t.id))
    return render_template(
        "catalogos/tarifas_index.html",
        items=items,
        tarifas=items,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        empresa_id=empresa_id,
        return_to=current_return(),
    )


def _tarifa_from_form(tarifa):
    tarifa.empresa_id = parse_int(request.form.get("empresa_id"))
    tarifa.ruta_id = parse_int(request.form.get("ruta_id"))
    tarifa.categoria_id = parse_int(request.form.get("categoria_id"))
    tarifa.valor = parse_decimal(request.form.get("valor"), 0)

    if not (tarifa.empresa_id and tarifa.ruta_id and tarifa.categoria_id):
        flash("Debe seleccionar empresa, ruta y categoría.", "danger")
        return False

    ruta = db.session.get(Ruta, tarifa.ruta_id)
    categoria = db.session.get(Categoria, tarifa.categoria_id)
    if (
        ruta is None
        or categoria is None
        or ruta.empresa_id != tarifa.empresa_id
        or categoria.empresa_id != tarifa.empresa_id
    ):
        flash(
            "La ruta y la categoría deben pertenecer a la empresa seleccionada.",
            "danger",
        )
        return False

    # Evitar que el autoflush inserte la tarifa recién creada antes de comprobar
    # duplicados: de lo contrario la consulta encontraría la propia fila nueva.
    with db.session.no_autoflush:
        duplicate = Tarifa.query.filter_by(
            empresa_id=tarifa.empresa_id,
            ruta_id=tarifa.ruta_id,
            categoria_id=tarifa.categoria_id,
        )
        if tarifa.id is not None:
            duplicate = duplicate.filter(Tarifa.id != tarifa.id)
        if duplicate.first() is not None:
            flash("Ya existe una tarifa para esa empresa, ruta y categoría.", "danger")
            return False
    return True


def _tarifa_context(tarifa, return_to=None):
    return {
        "tarifa": tarifa,
        "empresas": Empresa.query.order_by(Empresa.nombre).all(),
        "rutas": Ruta.query.order_by(Ruta.nombre).all(),
        "categorias": Categoria.query.order_by(Categoria.codigo).all(),
        "return_to": return_to,
    }


@bp.route("/tarifas/nuevo", methods=["GET", "POST"])
@login_required
def tarifa_nuevo():
    return_to = safe_return(request.values.get("return_to"))
    tarifa = Tarifa(valor=0)
    if request.method == "POST":
        if _tarifa_from_form(tarifa):
            db.session.add(tarifa)
            if _commit("Tarifa creada."):
                return redirect(return_to or url_for("catalogos.tarifas"))
        destino = url_for("catalogos.tarifa_nuevo")
        if return_to:
            destino = url_for("catalogos.tarifa_nuevo", return_to=return_to)
        return redirect(destino)
    return _render_form("tarifas", "tarifa", **_tarifa_context(tarifa, return_to))


@bp.route("/tarifas/<int:id>/editar", methods=["GET", "POST"])
@login_required
def tarifa_editar(id):
    return_to = safe_return(request.values.get("return_to"))
    tarifa = _get(Tarifa, id)
    if request.method == "POST":
        if _tarifa_from_form(tarifa) and _commit("Tarifa actualizada."):
            return redirect(return_to or url_for("catalogos.tarifas"))
        destino = url_for("catalogos.tarifa_editar", id=tarifa.id)
        if return_to:
            destino = url_for(
                "catalogos.tarifa_editar", id=tarifa.id, return_to=return_to
            )
        return redirect(destino)
    return _render_form("tarifas", "tarifa", **_tarifa_context(tarifa, return_to))


@bp.route("/tarifas/<int:id>/eliminar", methods=["POST"])
@login_required
def tarifa_eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    tarifa = _get(Tarifa, id)
    db.session.delete(tarifa)
    _commit("Tarifa eliminada.")
    return redirect(return_to or url_for("catalogos.tarifas"))


########## Parametros ##########


@bp.route("/parametros")
@login_required
def parametros():
    items = Parametro.query.order_by(Parametro.clave).all()
    return render_template(
        "catalogos/parametros_index.html", items=items, parametros=items
    )


def _parametro_from_form(parametro):
    clave = (request.form.get("clave") or "").strip()
    if not clave:
        flash("La clave del parámetro es obligatoria.", "danger")
        return False
    parametro.clave = clave
    parametro.valor = (request.form.get("valor") or "").strip() or None
    parametro.descripcion = (request.form.get("descripcion") or "").strip() or None
    return True


@bp.route("/parametros/nuevo", methods=["GET", "POST"])
@login_required
def parametro_nuevo():
    parametro = Parametro()
    if request.method == "POST":
        if _parametro_from_form(parametro):
            db.session.add(parametro)
            if _commit("Parámetro creado."):
                return redirect(url_for("catalogos.parametros"))
        return redirect(url_for("catalogos.parametros"))
    return _render_form("parametros", "parametro", parametro=parametro)


@bp.route("/parametros/<int:id>/editar", methods=["GET", "POST"])
@login_required
def parametro_editar(id):
    parametro = _get(Parametro, id)
    if request.method == "POST":
        if _parametro_from_form(parametro) and _commit("Parámetro actualizado."):
            return redirect(url_for("catalogos.parametros"))
        return redirect(url_for("catalogos.parametros"))
    return _render_form("parametros", "parametro", parametro=parametro)


@bp.route("/parametros/<int:id>/eliminar", methods=["POST"])
@login_required
def parametro_eliminar(id):
    parametro = _get(Parametro, id)
    db.session.delete(parametro)
    _commit("Parámetro eliminado.")
    return redirect(url_for("catalogos.parametros"))


########## Costos fijos ##########


@bp.route("/costos-fijos")
@login_required
def costos_fijos():
    items = CostoFijo.query.order_by(CostoFijo.concepto).all()
    return render_template(
        "catalogos/costos_fijos_index.html",
        items=items,
        costos_fijos=items,
        periodo_actual=date.today().strftime("%Y-%m"),
        return_to=current_return(),
    )


@bp.route("/costos-fijos/generar", methods=["POST"])
@login_required
def generar_costos_fijos():
    return_to = safe_return(request.values.get("return_to"))
    periodo = (request.form.get("periodo") or "").strip()
    try:
        fecha = datetime.strptime(periodo, "%Y-%m")
    except (TypeError, ValueError):
        flash("El período debe tener el formato AAAA-MM.", "danger")
        return redirect(return_to or url_for("catalogos.costos_fijos"))

    try:
        resultado = generar_costos_fijos_mes(fecha.year, fecha.month)
        db.session.commit()
        flash(
            "Costos fijos generados: {}. Omitidos: {}.".format(
                resultado["generados"], resultado["omitidos"]
            ),
            "success",
        )
    except Exception:
        db.session.rollback()
        flash("No se pudieron generar los costos fijos.", "danger")
    return redirect(return_to or url_for("catalogos.costos_fijos"))


def _costo_fijo_from_form(costo):
    concepto = (request.form.get("concepto") or "").strip()
    if not concepto:
        flash("El concepto del costo fijo es obligatorio.", "danger")
        return False
    costo.concepto = concepto
    costo.empresa_id = parse_int(request.form.get("empresa_id"))
    costo.acreedor_nombre = (
        (request.form.get("acreedor_nombre") or "").strip() or None
    )
    costo.monto = parse_decimal(request.form.get("monto"), 0)
    costo.periodicidad = request.form.get("periodicidad") or "mensual"
    costo.dia_vencimiento = parse_int(request.form.get("dia_vencimiento"))
    costo.activo = truthy(request.form.get("activo"))
    costo.notas = (request.form.get("notas") or "").strip() or None
    return True


def _costo_context(costo):
    return {
        "costo_fijo": costo,
        "empresas": Empresa.query.order_by(Empresa.nombre).all(),
        "periodicidades": PERIODICIDADES,
    }


@bp.route("/costos-fijos/nuevo", methods=["GET", "POST"])
@login_required
def costo_fijo_nuevo():
    costo = CostoFijo(periodicidad="mensual", activo=True, monto=0)
    if request.method == "POST":
        if _costo_fijo_from_form(costo):
            db.session.add(costo)
            if _commit("Costo fijo creado."):
                return redirect(url_for("catalogos.costos_fijos"))
        return redirect(url_for("catalogos.costos_fijos"))
    return _render_form("costos_fijos", "costo_fijo", **_costo_context(costo))


@bp.route("/costos-fijos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def costo_fijo_editar(id):
    costo = _get(CostoFijo, id)
    if request.method == "POST":
        if _costo_fijo_from_form(costo) and _commit("Costo fijo actualizado."):
            return redirect(url_for("catalogos.costos_fijos"))
        return redirect(url_for("catalogos.costos_fijos"))
    return _render_form("costos_fijos", "costo_fijo", **_costo_context(costo))


@bp.route("/costos-fijos/<int:id>/eliminar", methods=["POST"])
@login_required
def costo_fijo_eliminar(id):
    costo = _get(CostoFijo, id)
    db.session.delete(costo)
    _commit("Costo fijo eliminado.")
    return redirect(url_for("catalogos.costos_fijos"))
