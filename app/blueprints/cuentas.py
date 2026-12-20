from datetime import date
from decimal import Decimal

from flask import Blueprint, flash, redirect, render_template, request, url_for
from flask_login import login_required

from app.extensions import db
from app.models import (
    Abono,
    Documento,
    Empresa,
    SriFactura,
    SriFacturaDetalle,
    Viaje,
)
from app.services import (
    TIPOS_COBRO,
    TIPOS_COBRO_LABELS,
    abonar_documento,
    anular_abono,
    anular_documento,
    calcular_vencimiento,
    crear_cuenta_viaje,
    documento_facturado_sri,
    etiqueta_tipo_cobro,
    limpiar_campo_factura,
    parsear_tipo_cobro,
    resolver_viaje_vinculado,
    vecinos_navegacion,
)
from app.urls import current_return, safe_return
from app.utils import parse_date, parse_decimal, parse_int

bp = Blueprint("cuentas", __name__)

ESTADOS_DOC = ("pendiente", "parcial", "pagado")
METODOS = ("efectivo", "transferencia", "cheque", "otro")
TIPOS_DOC = ("cobro", "pago")


def _group_by_empresa(documentos):
    groups = {}
    for documento in documentos:
        key = documento.empresa_id
        label = documento.empresa.nombre if documento.empresa else (
            documento.acreedor_nombre or "Sin empresa"
        )
        if key not in groups:
            groups[key] = {"empresa": label, "documentos": [], "saldo": 0}
        groups[key]["documentos"].append(documento)
        groups[key]["saldo"] += documento.saldo
    return sorted(groups.values(), key=lambda g: g["saldo"], reverse=True)


def _documentos(tipo, tipo_cobro=None):
    empresa_id = parse_int(request.args.get("empresa_id"))
    estado = request.args.get("estado")
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))
    if desde and hasta and desde > hasta:
        desde, hasta = hasta, desde

    query = Documento.query.filter(
        Documento.tipo == tipo, Documento.anulado.is_(False)
    )
    if empresa_id:
        query = query.filter(Documento.empresa_id == empresa_id)
    if estado in ESTADOS_DOC:
        query = query.filter(Documento.estado == estado)
    if tipo == "cobro" and tipo_cobro:
        query = query.filter(Documento.tipo_cobro == tipo_cobro)
    if desde:
        query = query.filter(Documento.fecha_emision >= desde)
    if hasta:
        query = query.filter(Documento.fecha_emision <= hasta)

    items = query.order_by(
        Documento.fecha_emision.desc(), Documento.id.desc()
    ).all()
    return (
        items,
        empresa_id,
        estado,
        desde,
        hasta,
        sum((d.saldo for d in items), 0),
        _group_by_empresa(items),
    )


def _facturas_por_documento(documentos, tipo="cobro"):
    """Devuelve {documento_id: SriFactura} para documentos de cobro."""
    if tipo != "cobro":
        return {}
    ids = [
        documento.id
        for documento in documentos or []
        if getattr(documento, "id", None) is not None
    ]
    if not ids:
        return {}
    filas = (
        db.session.query(SriFacturaDetalle.documento_id, SriFactura)
        .join(SriFactura, SriFactura.id == SriFacturaDetalle.factura_id)
        .filter(SriFacturaDetalle.documento_id.in_(ids))
        .all()
    )
    return {
        documento_id: factura
        for documento_id, factura in filas
    }


@bp.route("/por-cobrar")
@login_required
def por_cobrar():
    tipo_cobro_arg = (request.args.get("tipo_cobro") or "").strip()
    tipo_cobro = (
        tipo_cobro_arg if tipo_cobro_arg in TIPOS_COBRO_LABELS else None
    )
    items, empresa_id, estado, desde, hasta, total_saldo, agrupados = _documentos(
        "cobro", tipo_cobro=tipo_cobro
    )
    return render_template(
        "cuentas/por_cobrar.html",
        items=items,
        documentos=items,
        agrupados=agrupados,
        total_saldo=total_saldo,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        empresa_id=empresa_id,
        estado=estado,
        estados=ESTADOS_DOC,
        tipos_cobro=TIPOS_COBRO,
        tipo_cobro=tipo_cobro,
        desde=desde,
        hasta=hasta,
        today=date.today(),
        return_to=current_return(),
        facturas_por_documento=_facturas_por_documento(items, "cobro"),
    )


@bp.route("/por-pagar")
@login_required
def por_pagar():
    items, empresa_id, estado, desde, hasta, total_saldo, agrupados = _documentos(
        "pago"
    )
    return render_template(
        "cuentas/por_pagar.html",
        items=items,
        documentos=items,
        agrupados=agrupados,
        total_saldo=total_saldo,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        empresa_id=empresa_id,
        estado=estado,
        estados=ESTADOS_DOC,
        desde=desde,
        hasta=hasta,
        today=date.today(),
        return_to=current_return(),
    )


@bp.route("/documentos/<int:id>/editar", methods=["GET", "POST"])
@login_required
def editar(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    if documento.anulado:
        flash("La cuenta está anulada; no se puede editar.", "warning")
        return redirect(return_to or url_for("cuentas.detalle", id=documento.id))

    facturado = documento_facturado_sri(documento.id)

    def _render_editar():
        return render_template(
            "cuentas/editar.html",
            documento=documento,
            return_to=return_to,
            tipos_cobro=TIPOS_COBRO,
            facturado=facturado,
            tipo_cobro_label=etiqueta_tipo_cobro(documento.tipo_cobro),
        )

    if request.method == "POST":
        texto = (request.form.get("fecha_vencimiento") or "").strip()
        fecha = parse_date(texto) if texto else None
        if texto and fecha is None:
            flash("La fecha de vencimiento no es válida.", "danger")
            return _render_editar()

        puede_vincular = (
            documento.tipo == "cobro"
            and documento.tipo_cobro != "viajes"
            and "viaje_vinculado_codigo" in request.form
        )
        aviso_facturada = False
        nuevo_viaje_vinculado_id = documento.viaje_vinculado_id

        if facturado:
            if documento.tipo == "cobro":
                for campo in (
                    "descripcion_factura",
                    "detalle_adicional_factura",
                ):
                    if campo in request.form:
                        valor = limpiar_campo_factura(request.form.get(campo))
                        if valor != getattr(documento, campo):
                            aviso_facturada = True
                if puede_vincular:
                    try:
                        viaje = resolver_viaje_vinculado(
                            request.form.get("viaje_vinculado_codigo")
                        )
                        candidato_id = viaje.id if viaje else None
                        if candidato_id != documento.viaje_vinculado_id:
                            aviso_facturada = True
                    except ValueError:
                        aviso_facturada = True
        elif puede_vincular:
            try:
                viaje = resolver_viaje_vinculado(
                    request.form.get("viaje_vinculado_codigo")
                )
                nuevo_viaje_vinculado_id = viaje.id if viaje else None
            except ValueError as error:
                flash(str(error), "danger")
                return _render_editar()

        documento.fecha_vencimiento = fecha
        documento.vencimiento_manual = fecha is not None
        documento.notas = (request.form.get("notas") or "").strip() or None

        if documento.tipo == "cobro" and not facturado:
            if "descripcion_factura" in request.form:
                documento.descripcion_factura = limpiar_campo_factura(
                    request.form.get("descripcion_factura")
                )
            if "detalle_adicional_factura" in request.form:
                documento.detalle_adicional_factura = limpiar_campo_factura(
                    request.form.get("detalle_adicional_factura")
                )
            if puede_vincular:
                documento.viaje_vinculado_id = nuevo_viaje_vinculado_id

        # El tipo de cobro nunca se modifica desde la edición.
        db.session.commit()
        if facturado and aviso_facturada:
            flash(
                "La cuenta ya está facturada; no se modificaron los datos de "
                "facturación ni el viaje vinculado.",
                "warning",
            )
        flash("Fecha de vencimiento actualizada.", "success")
        return redirect(
            return_to or url_for("cuentas.detalle", id=documento.id)
        )

    return _render_editar()


@bp.route("/documentos/<int:id>")
@login_required
def detalle(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    # Navegación del mismo tipo de documento, incluyendo anulados para poder
    # recorrer el historial completo en el orden del listado.
    nav_prev_id, nav_next_id = vecinos_navegacion(
        Documento.query.filter(Documento.tipo == documento.tipo),
        documento,
        Documento.fecha_emision,
        Documento.id,
    )
    factura_sri = _facturas_por_documento(
        [documento], documento.tipo
    ).get(documento.id)
    return render_template(
        "cuentas/detalle.html",
        documento=documento,
        abonos=documento.abonos,
        metodos=METODOS,
        today=date.today(),
        return_to=return_to,
        nav_prev_id=nav_prev_id,
        nav_next_id=nav_next_id,
        factura_sri=factura_sri,
        tipo_cobro_label=etiqueta_tipo_cobro(documento.tipo_cobro),
    )


@bp.route("/documentos/<int:id>/abonar", methods=["POST"])
@login_required
def abonar(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    monto = parse_decimal(request.form.get("monto"))
    fecha = parse_date(request.form.get("fecha"), date.today())
    metodo = request.form.get("metodo") or "efectivo"
    if metodo not in METODOS:
        metodo = "efectivo"

    try:
        abonar_documento(
            documento,
            monto if monto is not None else 0,
            fecha,
            metodo=metodo,
            referencia=(request.form.get("referencia") or "").strip() or None,
            notas=(request.form.get("notas") or "").strip() or None,
        )
        db.session.commit()
        flash("Abono registrado.", "success")
    except ValueError as error:
        db.session.rollback()
        flash(str(error), "danger")
    destino = url_for("cuentas.detalle", id=documento.id)
    if return_to:
        destino = url_for("cuentas.detalle", id=documento.id, return_to=return_to)
    return redirect(destino)


@bp.route("/documentos/<int:id>/saldar", methods=["POST"])
@login_required
def saldar(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    saldo = documento.saldo
    if saldo <= Decimal("0.005"):
        flash("La cuenta ya está pagada.", "info")
    else:
        try:
            abonar_documento(
                documento,
                saldo,
                date.today(),
                metodo="efectivo",
                notas="Saneo de deuda",
            )
            db.session.commit()
            flash(f"Deuda saneada por {saldo}.", "success")
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
    if return_to:
        return redirect(return_to)
    return redirect(url_for("cuentas.detalle", id=documento.id))


@bp.route("/abonos/<int:id>/anular", methods=["GET", "POST"])
@login_required
def anular_abono_form(id):
    return_to = safe_return(request.values.get("return_to"))
    abono = db.get_or_404(Abono, id)
    if request.method == "POST":
        try:
            anular_abono(abono, request.form.get("motivo"))
            db.session.commit()
            flash("Abono anulado.", "success")
            return redirect(return_to or url_for("cuentas.pagos"))
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
    return render_template(
        "cuentas/anular.html",
        objeto=abono,
        tipo_objeto="abono",
        return_to=return_to,
    )


@bp.route("/documentos/<int:id>/anular", methods=["GET", "POST"])
@login_required
def anular_documento_form(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    if request.method == "POST":
        try:
            anular_documento(documento, request.form.get("motivo"))
            db.session.commit()
            flash("Cuenta anulada.", "success")
            target = (
                "cuentas.por_cobrar"
                if documento.tipo == "cobro"
                else "cuentas.por_pagar"
            )
            return redirect(return_to or url_for(target))
        except ValueError as error:
            db.session.rollback()
            flash(str(error), "danger")
    return render_template(
        "cuentas/anular.html",
        objeto=documento,
        tipo_objeto="cuenta",
        return_to=return_to,
    )


@bp.route("/anulaciones")
@login_required
def anulaciones():
    abonos = (
        Abono.query.filter(Abono.anulado.is_(True))
        .order_by(Abono.anulado_at.desc(), Abono.id.desc())
        .all()
    )
    documentos = (
        Documento.query.filter(Documento.anulado.is_(True))
        .order_by(Documento.anulado_at.desc(), Documento.id.desc())
        .all()
    )
    return render_template(
        "cuentas/anulaciones.html",
        abonos=abonos,
        documentos=documentos,
    )


@bp.route("/pagos")
@login_required
def pagos():
    tipo = request.args.get("tipo")
    desde = parse_date(request.args.get("desde"))
    hasta = parse_date(request.args.get("hasta"))

    query = Abono.query.join(Documento, Abono.documento_id == Documento.id)
    if tipo in TIPOS_DOC:
        query = query.filter(Documento.tipo == tipo)
    if desde:
        query = query.filter(Abono.fecha >= desde)
    if hasta:
        query = query.filter(Abono.fecha <= hasta)

    items = query.order_by(Abono.fecha.desc(), Abono.id.desc()).all()
    return render_template(
        "cuentas/pagos.html",
        items=items,
        abonos=items,
        tipos=TIPOS_DOC,
        tipo=tipo,
        desde=desde,
        hasta=hasta,
        return_to=current_return(),
        total_monto=sum(
            (a.monto or 0 for a in items if not a.anulado), 0
        ),
    )


def _url_nuevo(return_to):
    if return_to:
        return url_for("cuentas.nuevo", return_to=return_to)
    return url_for("cuentas.nuevo")


@bp.route("/documentos/nuevo", methods=["GET", "POST"])
@login_required
def nuevo():
    return_to = safe_return(request.values.get("return_to"))
    if request.method == "POST":
        tipo = request.form.get("tipo")
        if tipo not in TIPOS_DOC:
            flash("Debe indicar si el documento es de cobro o de pago.", "danger")
            return redirect(_url_nuevo(return_to))

        viaje_id = parse_int(request.form.get("viaje_id"))
        if viaje_id:
            if tipo != "cobro":
                flash("Solo las cuentas por cobrar pueden vincularse a un viaje.", "danger")
                return redirect(_url_nuevo(return_to))
            viaje = db.get_or_404(Viaje, viaje_id)
            try:
                crear_cuenta_viaje(viaje)
                db.session.commit()
                flash("Cuenta por cobrar generada.", "success")
                if return_to:
                    return redirect(return_to)
                return redirect(url_for("cuentas.por_cobrar"))
            except ValueError as error:
                db.session.rollback()
                flash(str(error), "danger")
                return redirect(_url_nuevo(return_to))

        tipo_cobro = None
        viaje_vinculado_id = None
        descripcion_factura = None
        detalle_adicional_factura = None
        if tipo == "cobro":
            try:
                tipo_cobro = parsear_tipo_cobro(
                    request.form.get("tipo_cobro")
                )
            except ValueError as error:
                flash(str(error), "danger")
                return redirect(_url_nuevo(return_to))
            if tipo_cobro == "viajes":
                flash(
                    "El tipo Viajes requiere seleccionar un viaje sin cuenta "
                    "por cobrar vigente.",
                    "danger",
                )
                return redirect(_url_nuevo(return_to))
            try:
                viaje_vinculado = resolver_viaje_vinculado(
                    request.form.get("viaje_vinculado_codigo")
                )
            except ValueError as error:
                flash(str(error), "danger")
                return redirect(_url_nuevo(return_to))
            viaje_vinculado_id = (
                viaje_vinculado.id if viaje_vinculado is not None else None
            )
            descripcion_factura = limpiar_campo_factura(
                request.form.get("descripcion_factura")
            )
            detalle_adicional_factura = limpiar_campo_factura(
                request.form.get("detalle_adicional_factura")
            )

        monto = parse_decimal(request.form.get("monto_total"))
        fecha_emision = parse_date(request.form.get("fecha_emision"), date.today())
        if monto is None or monto <= 0:
            flash("El monto del documento debe ser mayor que cero.", "danger")
            return redirect(_url_nuevo(return_to))

        documento = Documento(
            tipo=tipo,
            empresa_id=parse_int(request.form.get("empresa_id")),
            acreedor_nombre=(request.form.get("acreedor_nombre") or "").strip()
            or None,
            concepto=(request.form.get("concepto") or "").strip() or None,
            monto_total=monto,
            fecha_emision=fecha_emision,
            fecha_vencimiento=parse_date(request.form.get("fecha_vencimiento")),
            notas=(request.form.get("notas") or "").strip() or None,
            estado="pendiente",
            tipo_cobro=tipo_cobro,
            viaje_vinculado_id=viaje_vinculado_id,
            descripcion_factura=descripcion_factura,
            detalle_adicional_factura=detalle_adicional_factura,
        )
        if documento.empresa_id is None and not documento.acreedor_nombre:
            flash(
                "Indique una empresa o el nombre del acreedor del documento.",
                "danger",
            )
            return redirect(_url_nuevo(return_to))

        db.session.add(documento)
        db.session.commit()
        flash("Documento creado.", "success")
        if return_to:
            return redirect(return_to)
        return redirect(
            url_for("cuentas.por_cobrar" if tipo == "cobro" else "cuentas.por_pagar")
        )

    activos = {
        row[0]
        for row in db.session.query(Documento.viaje_id)
        .filter(
            Documento.tipo == "cobro",
            Documento.anulado.is_(False),
            Documento.viaje_id.isnot(None),
        )
        .all()
    }
    viajes_sin_cuenta = []
    for viaje in Viaje.query.filter(Viaje.empresa_id.isnot(None)).order_by(
        Viaje.fecha.desc(), Viaje.id.desc()
    ):
        if viaje.id in activos:
            continue
        total = (viaje.tarifa or Decimal("0")) + viaje.estiva_total
        if total <= 0:
            continue
        ruta = viaje.ruta.nombre if viaje.ruta else (
            viaje.destino_texto or "Sin ruta"
        )
        viajes_sin_cuenta.append(
            {
                "id": viaje.id,
                "fecha": viaje.fecha,
                "empresa": viaje.empresa.nombre,
                "empresa_id": viaje.empresa_id,
                "ruta": ruta,
                "monto": total,
                "concepto": f"Servicio de transporte - Viaje #{viaje.id} - {ruta}",
                "emision": viaje.fecha,
                "vencimiento": calcular_vencimiento(viaje.fecha, viaje.empresa),
            }
        )

    return render_template(
        "cuentas/form.html",
        documento=None,
        empresas=Empresa.query.order_by(Empresa.nombre).all(),
        tipos=TIPOS_DOC,
        tipos_cobro=TIPOS_COBRO,
        today=date.today(),
        return_to=return_to,
        viajes_sin_cuenta=viajes_sin_cuenta,
    )


@bp.route("/documentos/<int:id>/eliminar", methods=["POST"])
@login_required
def eliminar(id):
    return_to = safe_return(request.values.get("return_to"))
    documento = db.get_or_404(Documento, id)
    if any(not a.anulado for a in documento.abonos):
        flash(
            "No se puede eliminar la cuenta: tiene abonos vigentes.",
            "danger",
        )
        destino = url_for("cuentas.detalle", id=documento.id)
        if return_to:
            destino = url_for("cuentas.detalle", id=documento.id, return_to=return_to)
        return redirect(destino)

    tipo = documento.tipo
    db.session.delete(documento)
    db.session.commit()
    flash("Documento eliminado.", "success")
    if return_to:
        return redirect(return_to)
    target = "cuentas.por_cobrar" if tipo == "cobro" else "cuentas.por_pagar"
    return redirect(url_for(target))
