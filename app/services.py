import calendar
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_

from app.extensions import db
from app.models import (
    Abono,
    AdelantoSueldo,
    AjusteCobro,
    CostoFijo,
    Documento,
    Empresa,
    Gasto,
    LiquidacionDetalle,
    LiquidacionSueldo,
    LiquidacionViaje,
    Parametro,
    PrestamoChofer,
    Ruta,
    SriFacturaDetalle,
    Tarifa,
    Viaje,
)

TIPOS_COBRO = (
    ("extracosto", "Extracosto"),
    ("desvios", "Desvíos"),
    ("estivas_autorizadas", "Estivas autorizadas"),
    ("otros", "Otros"),
    ("viajes", "Viajes"),
)
TIPOS_COBRO_LABELS = dict(TIPOS_COBRO)


def _dec(value):
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _last_day(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


def _next_payment_day(fecha, spec):
    """Siguiente día de pago configurado en empresa.dias_de_pago.

    Acepta nombres de semana ("viernes") o días del mes ("15,30"). Si el día
    del mes no existe en el mes actual se usa el primer día válido posterior.
    """
    text = unicodedata.normalize("NFKD", (spec or "").lower())
    text = "".join(c for c in text if not unicodedata.combining(c))

    weekdays = {
        "lunes": 0,
        "martes": 1,
        "miercoles": 2,
        "jueves": 3,
        "viernes": 4,
        "sabado": 5,
        "domingo": 6,
    }
    for name, index in weekdays.items():
        if name in text:
            return fecha + timedelta(days=(index - fecha.weekday()) % 7)

    days = sorted({int(n) for n in re.findall(r"\d{1,2}", text) if 1 <= int(n) <= 31})
    if not days:
        return None

    year, month = fecha.year, fecha.month
    valid = [d for d in days if d >= fecha.day and d <= calendar.monthrange(year, month)[1]]
    if valid:
        return date(year, month, valid[0])

    year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    for offset in range(24):
        limit = calendar.monthrange(year, month)[1]
        candidates = [d for d in days if d <= limit]
        if candidates:
            return date(year, month, candidates[0])
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)
    return None


def calcular_vencimiento(fecha, empresa):
    if not fecha:
        return None
    if empresa is None:
        return fecha

    dias_credito = int(empresa.dias_credito or 0)
    pago_programado = _next_payment_day(fecha, empresa.dias_de_pago)
    if pago_programado is not None:
        return pago_programado + timedelta(days=dias_credito)

    ciclo = empresa.ciclo_pago or "mensual"
    if ciclo == "por_viaje":
        base = fecha
    elif ciclo == "semanal":
        base = fecha + timedelta(days=(6 - fecha.weekday()))
    elif ciclo == "quincenal":
        if fecha.day <= 15:
            base = date(fecha.year, fecha.month, 15)
        else:
            base = _last_day(fecha.year, fecha.month)
    elif ciclo == "mensual":
        base = _last_day(fecha.year, fecha.month)
    else:
        base = fecha
    return base + timedelta(days=dias_credito)


def tarifa_para(empresa_id, ruta_id, categoria_id):
    if not empresa_id or not ruta_id or not categoria_id:
        return None
    tarifa = Tarifa.query.filter_by(
        empresa_id=int(empresa_id),
        ruta_id=int(ruta_id),
        categoria_id=int(categoria_id),
    ).first()
    return tarifa.valor if tarifa else None


def recalcular_estado_documento(documento):
    pagado = documento.monto_pagado
    saldo = documento.saldo
    if saldo <= Decimal("0.005"):
        documento.estado = "pagado"
    elif pagado > Decimal("0"):
        documento.estado = "parcial"
    else:
        documento.estado = "pendiente"
    return documento.estado


def parsear_tipo_cobro(valor, default="otros"):
    """Valida el tipo de cobro de una CxC; vacío usa ``default``."""
    if valor is None:
        texto = ""
    elif isinstance(valor, str):
        texto = valor.strip()
    else:
        texto = str(valor).strip()
    if not texto:
        if default is None:
            return None
        texto = default
    if texto not in TIPOS_COBRO_LABELS:
        raise ValueError("Tipo de cobro no válido.")
    return texto


def etiqueta_tipo_cobro(valor):
    """Etiqueta legible del tipo de cobro; sin valor devuelve 'Sin tipo'."""
    if not valor:
        return "Sin tipo"
    return TIPOS_COBRO_LABELS.get(valor, valor)


def resolver_viaje_vinculado(codigo):
    """Resuelve un viaje vinculado opcional desde ``249`` o ``#249``."""
    if codigo is None:
        texto = ""
    elif isinstance(codigo, str):
        texto = codigo.strip()
    else:
        texto = str(codigo).strip()
    if not texto:
        return None
    if texto.startswith("#"):
        texto = texto[1:].strip()
    if not texto.isdigit():
        raise ValueError(
            "El viaje vinculado debe indicarse como número, por ejemplo 249 o #249."
        )
    viaje = db.session.get(Viaje, int(texto))
    if viaje is None:
        raise ValueError(f"El viaje vinculado #{texto} no existe.")
    return viaje


def limpiar_campo_factura(valor, max_len=300):
    """Normaliza un campo de facturación: strip y vacío -> None."""
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    return texto[:max_len]


def documento_facturado_sri(documento_id):
    """Indica si la CxC ya está incluida en una factura electrónica SRI."""
    if not documento_id:
        return False
    return (
        db.session.query(SriFacturaDetalle.id)
        .filter(SriFacturaDetalle.documento_id == documento_id)
        .first()
        is not None
    )


def cuenta_cobro_vigente(viaje_id):
    if not viaje_id:
        return None
    return Documento.query.filter_by(
        viaje_id=viaje_id, tipo="cobro", anulado=False
    ).first()


def _concepto_cuenta(viaje):
    ruta = viaje.ruta.nombre if viaje.ruta else (viaje.destino_texto or "Sin ruta")
    return f"Servicio de transporte - Viaje #{viaje.id} - {ruta}"


def calcular_descuentos_viaje(tarifa, retencion_pct=None, comision_pct=None):
    """Calcula retención, comisión y neto sobre la tarifa (sin estiva)."""
    tarifa = _dec(tarifa)
    retencion_pct = _dec(retencion_pct)
    comision_pct = _dec(comision_pct)
    retencion = _q2(tarifa * retencion_pct / Decimal("100"))
    comision = _q2(tarifa * comision_pct / Decimal("100"))
    return {
        "retencion_pct": retencion_pct,
        "retencion_monto": retencion,
        "comision_pct": comision_pct,
        "comision_monto": comision,
        "bruto": tarifa,
        "neto_tarifa": _q2(tarifa - retencion - comision),
    }


def _total_cuenta_viaje(viaje):
    estiva = (viaje.estiva_chofer or Decimal("0")) + (
        viaje.estiba_ayudante or Decimal("0")
    )
    bruto = _dec(viaje.tarifa) + estiva
    neto = viaje.neto_cobrar
    if neto is None or (
        _dec(neto) == 0
        and bruto > 0
        and _dec(viaje.retencion_monto) == 0
        and _dec(viaje.comision_monto) == 0
    ):
        neto = bruto - _dec(viaje.retencion_monto) - _dec(viaje.comision_monto)
    return _q2(neto)


def crear_cuenta_viaje(viaje):
    if cuenta_cobro_vigente(viaje.id) is not None:
        raise ValueError("El viaje ya tiene una cuenta por cobrar vigente.")
    total = _total_cuenta_viaje(viaje)
    if not viaje.empresa_id:
        raise ValueError("El viaje no tiene empresa asignada.")
    if total <= 0:
        raise ValueError("El viaje no tiene tarifa ni estiva para cobrar.")

    estiva = (viaje.estiva_chofer or Decimal("0")) + (
        viaje.estiba_ayudante or Decimal("0")
    )
    documento = Documento(
        tipo="cobro",
        viaje=viaje,
        tipo_cobro="viajes",
        viaje_vinculado_id=None,
        empresa_id=viaje.empresa_id,
        monto_bruto=_q2(_dec(viaje.tarifa) + estiva),
        monto_total=total,
        fecha_emision=viaje.fecha,
        fecha_vencimiento=calcular_vencimiento(viaje.fecha, viaje.empresa),
        concepto=_concepto_cuenta(viaje),
        estado="pendiente",
    )
    db.session.add(documento)
    db.session.flush()
    recalcular_estado_documento(documento)
    viaje.fecha_vencimiento = documento.fecha_vencimiento
    return documento


def _sync_viaje_documento(viaje, crear_si_falta=True):
    documento = cuenta_cobro_vigente(viaje.id)
    total = _total_cuenta_viaje(viaje)

    if not viaje.empresa_id or total <= 0:
        if documento is not None and not any(
            not a.anulado for a in documento.abonos
        ):
            db.session.delete(documento)
        elif documento is not None:
            documento.monto_total = total
            recalcular_estado_documento(documento)
        return documento

    if documento is None:
        if not crear_si_falta:
            return None
        documento = Documento(
            tipo="cobro",
            viaje=viaje,
            tipo_cobro="viajes",
            viaje_vinculado_id=None,
        )
        db.session.add(documento)

    if (
        documento.id is not None
        and total + Decimal("0.005") < documento.monto_pagado
    ):
        raise ValueError(
            "Los descuentos dejarían la cuenta por cobrar por debajo de lo "
            "ya cobrado. Ajuste primero los abonos."
        )

    estiva = (viaje.estiva_chofer or Decimal("0")) + (
        viaje.estiba_ayudante or Decimal("0")
    )
    documento.empresa_id = viaje.empresa_id
    documento.monto_bruto = _q2(_dec(viaje.tarifa) + estiva)
    documento.monto_total = total
    documento.fecha_emision = viaje.fecha
    if not documento.vencimiento_manual:
        documento.fecha_vencimiento = calcular_vencimiento(
            viaje.fecha, viaje.empresa
        )
    documento.concepto = _concepto_cuenta(viaje)
    recalcular_estado_documento(documento)
    return documento


def sync_documento_viaje(viaje, crear_si_falta=True):
    documento = _sync_viaje_documento(viaje, crear_si_falta=crear_si_falta)
    _sync_viaje_viatico(viaje)
    if documento is not None:
        viaje.fecha_vencimiento = documento.fecha_vencimiento
    return documento


def _sync_viaje_viatico(viaje):
    """Mantiene un Gasto de viatico pagado ligado al viaje."""
    gasto = Gasto.query.filter_by(viaje_id=viaje.id, tipo="viatico").first()
    monto = _dec(viaje.viatico)

    if monto <= 0:
        if gasto is not None:
            documento = Documento.query.filter_by(
                gasto_id=gasto.id, tipo="pago"
            ).first()
            if documento is not None:
                if documento.abonos:
                    documento.monto_total = Decimal("0")
                    recalcular_estado_documento(documento)
                else:
                    db.session.delete(documento)
            db.session.delete(gasto)
        return None

    if gasto is None:
        gasto = Gasto(tipo="viatico", viaje_id=viaje.id)
        db.session.add(gasto)
    gasto.fecha = viaje.fecha
    gasto.vehiculo_id = viaje.camion_id
    gasto.descripcion = f"Viatico viaje #{viaje.id}"
    gasto.monto = monto
    gasto.estado_pago = "pagado"
    gasto.fecha_pago = viaje.fecha
    gasto.notas = "Viático del viaje (pagado al chofer)."
    sync_documento_gasto(gasto)
    return gasto


def _sync_gasto_documento(gasto):
    if gasto.id is None:
        db.session.flush()
    documento = Documento.query.filter_by(gasto_id=gasto.id, tipo="pago").first()
    monto = _dec(gasto.monto)

    if gasto.estado_pago == "pendiente" and monto > 0:
        # Resolver el proveedor antes de agregar un documento nuevo evita que
        # el autoflush inserte el documento con montos/fechas aun nulos.
        proveedor = gasto.proveedor if gasto.proveedor_id else None
        if documento is None:
            documento = Documento(tipo="pago", gasto=gasto)
            db.session.add(documento)
        documento.empresa_id = gasto.proveedor_id
        documento.acreedor_nombre = proveedor.nombre if proveedor else None
        documento.monto_total = monto
        documento.fecha_emision = gasto.fecha
        if not documento.vencimiento_manual:
            documento.fecha_vencimiento = gasto.fecha_vencimiento
        documento.concepto = gasto.descripcion or f"Gasto #{gasto.id}"
        recalcular_estado_documento(documento)
        return documento

    if documento is not None:
        vinculado = LiquidacionSueldo.query.filter(
            or_(
                LiquidacionSueldo.documento_id == documento.id,
                LiquidacionSueldo.documento_estiva_id == documento.id,
            )
        ).first()
        if vinculado is not None:
            # Un documento de liquidacion no debe borrarse desde el gasto.
            recalcular_estado_documento(documento)
            return documento
        if any(not a.anulado for a in documento.abonos):
            recalcular_estado_documento(documento)
        else:
            db.session.delete(documento)
            documento = None
    return documento


def sync_documento_gasto(gasto):
    return _sync_gasto_documento(gasto)


def eliminar_viaje(viaje):
    # Las CxC vinculadas de forma opcional (viaje_vinculado_id) no son
    # propietarias del viaje: se desvinculan y no se borran ni bloquean.
    vinculadas = Documento.query.filter_by(viaje_vinculado_id=viaje.id).all()
    for documento in vinculadas:
        documento.viaje_vinculado = None
    if vinculadas:
        db.session.flush()
    documentos = Documento.query.filter_by(viaje_id=viaje.id, tipo="cobro").all()
    for documento in documentos:
        if any(not a.anulado for a in documento.abonos):
            raise ValueError(
                "El viaje tiene pagos registrados; elimine primero los abonos."
            )
    gasto = Gasto.query.filter_by(viaje_id=viaje.id, tipo="viatico").first()
    if gasto is not None:
        documento_pago = Documento.query.filter_by(
            gasto_id=gasto.id, tipo="pago"
        ).first()
        if documento_pago is not None and any(
            not a.anulado for a in documento_pago.abonos
        ):
            raise ValueError(
                "El viático del viaje tiene pagos registrados; elimine primero los abonos."
            )
        if documento_pago is not None:
            db.session.delete(documento_pago)
        db.session.delete(gasto)
    db.session.delete(viaje)


def eliminar_gasto(gasto):
    documento = Documento.query.filter_by(gasto_id=gasto.id, tipo="pago").first()
    if documento is not None:
        vinculado = LiquidacionSueldo.query.filter(
            or_(
                LiquidacionSueldo.documento_id == documento.id,
                LiquidacionSueldo.documento_estiva_id == documento.id,
            )
        ).first()
        if vinculado is not None:
            raise ValueError(
                "El gasto está vinculado a una liquidación de sueldo; "
                "anule la liquidación primero."
            )
        if any(not a.anulado for a in documento.abonos):
            raise ValueError(
                "El gasto tiene pagos registrados; elimine primero los abonos."
            )
        db.session.delete(documento)
    db.session.delete(gasto)


def abonar_documento(documento, monto, fecha, metodo="efectivo", referencia=None, notas=None):
    monto = _dec(monto)
    if documento.anulado:
        raise ValueError("La cuenta está anulada; no admite abonos.")
    if monto <= 0:
        raise ValueError("El monto del abono debe ser mayor que cero.")
    if monto > documento.saldo:
        raise ValueError(
            f"El abono ({monto}) supera el saldo pendiente ({documento.saldo})."
        )

    abono = Abono(
        documento=documento,
        fecha=fecha,
        monto=monto,
        metodo=metodo or "efectivo",
        referencia=referencia,
        notas=notas,
    )
    db.session.add(abono)
    db.session.flush()

    recalcular_estado_documento(documento)

    if documento.tipo == "cobro" and documento.viaje is not None:
        viaje = documento.viaje
        viaje.estado_cobro = {
            "pagado": "cobrado",
            "parcial": "parcial",
            "pendiente": "pendiente",
        }[documento.estado]
        viaje.fecha_cobro = fecha if documento.estado == "pagado" else None

    return abono


def _sync_estado_viaje(documento):
    if documento.viaje is None:
        return
    viaje = documento.viaje
    viaje.estado_cobro = {
        "pagado": "cobrado",
        "parcial": "parcial",
        "pendiente": "pendiente",
    }.get(documento.estado, "pendiente")
    if documento.estado != "pagado":
        viaje.fecha_cobro = None


def anular_abono(abono, motivo):
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValueError("Debe indicar el motivo de la anulación.")
    if abono.anulado:
        raise ValueError("El abono ya está anulado.")
    abono.anulado = True
    abono.anulado_at = datetime.utcnow()
    abono.anulado_motivo = motivo
    documento = abono.documento
    recalcular_estado_documento(documento)
    _sync_estado_viaje(documento)
    return abono


def anular_documento(documento, motivo):
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValueError("Debe indicar el motivo de la anulación.")
    if documento.anulado:
        raise ValueError("La cuenta ya está anulada.")
    documento.anulado = True
    documento.anulado_at = datetime.utcnow()
    documento.anulado_motivo = motivo
    return documento


def _movimientos_subquery():
    abonos = db.session.query(
        Abono.documento_id.label("documento_id"),
        Abono.monto.label("monto"),
        Abono.fecha.label("fecha"),
    ).filter(Abono.anulado.is_(False))
    ajustes = db.session.query(
        AjusteCobro.documento_id.label("documento_id"),
        AjusteCobro.monto.label("monto"),
        AjusteCobro.fecha.label("fecha"),
    ).filter(AjusteCobro.anulado.is_(False))
    return abonos.union_all(ajustes).subquery()


def _abonos_por_documento_subquery():
    movimientos = _movimientos_subquery()
    return (
        db.session.query(
            movimientos.c.documento_id.label("documento_id"),
            func.coalesce(func.sum(movimientos.c.monto), 0).label("total"),
        )
        .group_by(movimientos.c.documento_id)
        .subquery()
    )


def _saldo_documentos(tipo, hasta, vencidos=False):
    abonos_sub = _abonos_por_documento_subquery()
    saldo_expr = Documento.monto_total - func.coalesce(abonos_sub.c.total, 0)
    query = (
        db.session.query(func.coalesce(func.sum(saldo_expr), 0))
        .outerjoin(abonos_sub, abonos_sub.c.documento_id == Documento.id)
        .filter(Documento.tipo == tipo, Documento.anulado.is_(False))
    )
    if vencidos:
        query = query.filter(
            Documento.fecha_vencimiento.isnot(None),
            Documento.fecha_vencimiento < date.today(),
            Documento.estado != "pagado",
        )
    else:
        query = query.filter(Documento.fecha_emision <= hasta)
    return _dec(query.scalar())


def _abonos_en_rango(tipo, desde, hasta):
    movimientos = _movimientos_subquery()
    return _dec(
        db.session.query(func.coalesce(func.sum(movimientos.c.monto), 0))
        .join(Documento, movimientos.c.documento_id == Documento.id)
        .filter(
            Documento.tipo == tipo,
            Documento.anulado.is_(False),
            movimientos.c.fecha >= desde,
            movimientos.c.fecha <= hasta,
        )
        .scalar()
    )


def _por_empresa(desde, hasta):
    facturado_rows = (
        db.session.query(
            Viaje.empresa_id,
            func.coalesce(func.sum(Viaje.tarifa), 0).label("facturado"),
            func.coalesce(func.sum(Viaje.retencion_monto), 0).label("retencion"),
            func.coalesce(func.sum(Viaje.comision_monto), 0).label("comision"),
            func.count(Viaje.id).label("cantidad"),
        )
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .group_by(Viaje.empresa_id)
        .all()
    )
    movimientos = _movimientos_subquery()
    cobrado_rows = (
        db.session.query(
            Documento.empresa_id,
            func.coalesce(func.sum(movimientos.c.monto), 0).label("cobrado"),
        )
        .join(Documento, movimientos.c.documento_id == Documento.id)
        .filter(
            Documento.tipo == "cobro",
            Documento.anulado.is_(False),
            movimientos.c.fecha >= desde,
            movimientos.c.fecha <= hasta,
        )
        .group_by(Documento.empresa_id)
        .all()
    )
    abonos_sub = _abonos_por_documento_subquery()
    pendiente_rows = (
        db.session.query(
            Documento.empresa_id,
            func.coalesce(
                func.sum(Documento.monto_total - func.coalesce(abonos_sub.c.total, 0)),
                0,
            ).label("pendiente"),
        )
        .outerjoin(abonos_sub, abonos_sub.c.documento_id == Documento.id)
        .filter(
            Documento.tipo == "cobro",
            Documento.anulado.is_(False),
            Documento.fecha_emision <= hasta,
        )
        .group_by(Documento.empresa_id)
        .all()
    )

    data = {}

    def entry(empresa_id):
        key = empresa_id
        if key not in data:
            data[key] = {
                "empresa_id": empresa_id,
                "empresa": None,
                "facturado": Decimal("0"),
                "retencion": Decimal("0"),
                "comision": Decimal("0"),
                "ingreso_neto": Decimal("0"),
                "cobrado": Decimal("0"),
                "pendiente": Decimal("0"),
                "viajes": 0,
            }
        return data[key]

    for row in facturado_rows:
        item = entry(row.empresa_id)
        item["facturado"] = _dec(row.facturado)
        item["retencion"] = _dec(row.retencion)
        item["comision"] = _dec(row.comision)
        item["viajes"] = int(row.cantidad or 0)
    for row in cobrado_rows:
        entry(row.empresa_id)["cobrado"] = _dec(row.cobrado)
    for row in pendiente_rows:
        entry(row.empresa_id)["pendiente"] = _dec(row.pendiente)

    names = {
        empresa.id: empresa.nombre
        for empresa in Empresa.query.filter(
            Empresa.id.in_([k for k in data if k is not None])
        ).all()
    } if data else {}

    result = []
    for key, item in data.items():
        item["empresa"] = names.get(key, "Sin empresa" if key is None else f"Empresa #{key}")
        item["ingreso_neto"] = _q2(
            item["facturado"] - item["retencion"] - item["comision"]
        )
        result.append(item)
    result.sort(key=lambda x: x["pendiente"], reverse=True)
    return result


def resumen_periodo(desde, hasta):
    if desde is None or hasta is None:
        raise ValueError("El período requiere fecha inicial y final.")
    if desde > hasta:
        desde, hasta = hasta, desde

    ingresos = _dec(
        db.session.query(func.coalesce(func.sum(Viaje.tarifa), 0))
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .scalar()
    )
    gastos_operativos = _dec(
        db.session.query(func.coalesce(func.sum(Gasto.monto), 0))
        .filter(Gasto.fecha >= desde, Gasto.fecha <= hasta)
        .scalar()
    )
    gastos_rows = (
        db.session.query(
            Gasto.tipo,
            func.coalesce(func.sum(Gasto.monto), 0).label("total"),
        )
        .filter(Gasto.fecha >= desde, Gasto.fecha <= hasta)
        .group_by(Gasto.tipo)
        .all()
    )
    gastos_por_tipo = [
        {"tipo": row.tipo, "total": _dec(row.total)} for row in gastos_rows
    ]

    cobrado = _abonos_en_rango("cobro", desde, hasta)
    pagado = _abonos_en_rango("pago", desde, hasta)
    retenciones = _dec(
        db.session.query(func.coalesce(func.sum(Viaje.retencion_monto), 0))
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .scalar()
    )
    comisiones = _dec(
        db.session.query(func.coalesce(func.sum(Viaje.comision_monto), 0))
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .scalar()
    )
    # La comisión es un gasto para efectos de utilidad, pero no se registra
    # como Gasto: se agrega como fila sintética para no duplicarla.
    gastos_por_tipo.append({"tipo": "comision", "total": comisiones})
    gastos_por_tipo.sort(key=lambda x: x["total"], reverse=True)

    gastos = gastos_operativos + comisiones
    ingreso_neto = ingresos - retenciones - comisiones
    utilidad = ingresos - gastos - retenciones

    return {
        "desde": desde,
        "hasta": hasta,
        "ingresos": ingresos,
        "gastos_operativos": gastos_operativos,
        "retenciones": retenciones,
        "comisiones": comisiones,
        "gastos": gastos,
        "ingreso_neto": ingreso_neto,
        "utilidad": utilidad,
        "gastos_por_tipo": gastos_por_tipo,
        "cxc": _saldo_documentos("cobro", hasta),
        "cxp": _saldo_documentos("pago", hasta),
        "vencido_cxc": _saldo_documentos("cobro", hasta, vencidos=True),
        "vencido_cxp": _saldo_documentos("pago", hasta, vencidos=True),
        "cobrado": cobrado,
        "pagado": pagado,
        "saldo_caja": cobrado - pagado,
        "por_empresa": _por_empresa(desde, hasta),
        "viajes": int(
            db.session.query(func.count(Viaje.id))
            .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
            .scalar()
            or 0
        ),
    }


def resumen_por_ruta(desde, hasta, combustible_por_ruta=None):
    costos = (
        func.coalesce(Viaje.peaje, 0)
        + func.coalesce(Viaje.viatico, 0)
        + func.coalesce(Viaje.otros_gastos, 0)
        + func.coalesce(Viaje.valor_chofer, 0)
    )
    estivas = func.coalesce(Viaje.estiva_chofer, 0) + func.coalesce(
        Viaje.estiba_ayudante, 0
    )
    rows = (
        db.session.query(
            Viaje.ruta_id,
            func.count(Viaje.id).label("viajes"),
            func.coalesce(func.sum(Viaje.tarifa), 0).label("ingresos"),
            func.coalesce(func.sum(costos), 0).label("costos"),
            func.coalesce(func.sum(estivas), 0).label("estivas"),
            func.coalesce(func.sum(Viaje.retencion_monto), 0).label("retencion"),
            func.coalesce(func.sum(Viaje.comision_monto), 0).label("comision"),
        )
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .group_by(Viaje.ruta_id)
        .all()
    )
    names = {ruta.id: ruta.nombre for ruta in Ruta.query.all()}
    combustible_por_ruta = combustible_por_ruta or {}
    result = []
    for row in rows:
        ingresos = _dec(row.ingresos)
        costos_base = _dec(row.costos)
        combustible_est = _dec(combustible_por_ruta.get(row.ruta_id, 0))
        gastos_operativos = costos_base + combustible_est
        retencion = _dec(row.retencion)
        comision = _dec(row.comision)
        gastos = gastos_operativos + comision
        result.append(
            {
                "ruta_id": row.ruta_id,
                "ruta": names.get(row.ruta_id, "Sin ruta"),
                "viajes": int(row.viajes or 0),
                "ingresos": ingresos,
                "costos": gastos_operativos,
                "gastos_operativos": gastos_operativos,
                "retencion": retencion,
                "comision": comision,
                "gastos": gastos,
                "costos_base": costos_base,
                "combustible_estimado": _q2(combustible_est),
                "estiva_recuperable": _q2(_dec(row.estivas)),
                "utilidad": ingresos - gastos - retencion,
            }
        )
    result.sort(key=lambda x: x["ingresos"], reverse=True)
    return result


def resumen_por_mes(desde, hasta):
    viajes_rows = (
        db.session.query(
            func.year(Viaje.fecha).label("anio"),
            func.month(Viaje.fecha).label("mes"),
            func.coalesce(func.sum(Viaje.tarifa), 0).label("ingresos"),
            func.coalesce(func.sum(Viaje.retencion_monto), 0).label("retencion"),
            func.coalesce(func.sum(Viaje.comision_monto), 0).label("comision"),
        )
        .filter(Viaje.fecha >= desde, Viaje.fecha <= hasta)
        .group_by(func.year(Viaje.fecha), func.month(Viaje.fecha))
        .all()
    )
    gastos_rows = (
        db.session.query(
            func.year(Gasto.fecha).label("anio"),
            func.month(Gasto.fecha).label("mes"),
            func.coalesce(func.sum(Gasto.monto), 0).label("gastos_operativos"),
        )
        .filter(Gasto.fecha >= desde, Gasto.fecha <= hasta)
        .group_by(func.year(Gasto.fecha), func.month(Gasto.fecha))
        .all()
    )
    data = {}

    def entry(anio, mes):
        key = (int(anio), int(mes))
        if key not in data:
            data[key] = {
                "anio": key[0],
                "mes": key[1],
                "label": f"{key[1]:02d}/{key[0]}",
                "ingresos": Decimal("0"),
                "retencion": Decimal("0"),
                "comision": Decimal("0"),
                "gastos_operativos": Decimal("0"),
                "gastos": Decimal("0"),
                "utilidad": Decimal("0"),
            }
        return data[key]

    for row in viajes_rows:
        item = entry(row.anio, row.mes)
        item["ingresos"] = _dec(row.ingresos)
        item["retencion"] = _dec(row.retencion)
        item["comision"] = _dec(row.comision)
    for row in gastos_rows:
        entry(row.anio, row.mes)["gastos_operativos"] = _dec(
            row.gastos_operativos
        )
    for item in data.values():
        item["gastos"] = item["gastos_operativos"] + item["comision"]
        item["utilidad"] = item["ingresos"] - item["gastos"] - item["retencion"]
    return [data[key] for key in sorted(data)]


def resumen_por_empresa(desde, hasta):
    return _por_empresa(desde, hasta)


def dashboard_series(months=6):
    today = date.today()
    year, month = today.year, today.month
    keys = []
    for _ in range(months):
        keys.append((year, month))
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    keys.reverse()

    start = date(keys[0][0], keys[0][1], 1)
    viajes_rows = (
        db.session.query(
            func.year(Viaje.fecha).label("anio"),
            func.month(Viaje.fecha).label("mes"),
            func.coalesce(func.sum(Viaje.tarifa), 0).label("ingresos"),
            func.coalesce(func.sum(Viaje.retencion_monto), 0).label("retencion"),
            func.coalesce(func.sum(Viaje.comision_monto), 0).label("comision"),
        )
        .filter(Viaje.fecha >= start)
        .group_by(func.year(Viaje.fecha), func.month(Viaje.fecha))
        .all()
    )
    gastos_rows = (
        db.session.query(
            func.year(Gasto.fecha).label("anio"),
            func.month(Gasto.fecha).label("mes"),
            func.coalesce(func.sum(Gasto.monto), 0).label("gastos_operativos"),
        )
        .filter(Gasto.fecha >= start)
        .group_by(func.year(Gasto.fecha), func.month(Gasto.fecha))
        .all()
    )
    viajes_map = {
        (int(r.anio), int(r.mes)): {
            "ingresos": _dec(r.ingresos),
            "retencion": _dec(r.retencion),
            "comision": _dec(r.comision),
        }
        for r in viajes_rows
    }
    gastos_map = {
        (int(r.anio), int(r.mes)): _dec(r.gastos_operativos) for r in gastos_rows
    }

    result = []
    for key in keys:
        datos = viajes_map.get(
            key,
            {
                "ingresos": Decimal("0"),
                "retencion": Decimal("0"),
                "comision": Decimal("0"),
            },
        )
        ingresos = datos["ingresos"]
        retencion = datos["retencion"]
        comision = datos["comision"]
        gastos_operativos = gastos_map.get(key, Decimal("0"))
        gastos = gastos_operativos + comision
        result.append(
            {
                "label": f"{key[1]:02d}/{key[0]}",
                "ingresos": ingresos,
                "retencion": retencion,
                "comision": comision,
                "gastos_operativos": gastos_operativos,
                "gastos": gastos,
                "utilidad": ingresos - gastos - retencion,
            }
        )
    return result


def proyeccion_mes(hoy=None):
    """Proyección de caja del mes en curso usando movimientos reales.

    Considera abonos y ajustes no anulados de documentos no anulados, desde el
    día 1 hasta ``hoy`` (inclusive), separando cobros (``tipo='cobro'``) y pagos
    (``tipo='pago'``). El promedio diario incluye los días transcurridos con
    cero movimiento y se usa para proyectar el cierre del mes.
    """
    hoy = hoy or date.today()
    if isinstance(hoy, datetime):
        hoy = hoy.date()
    year, month = hoy.year, hoy.month
    dias_mes = calendar.monthrange(year, month)[1]
    desde = date(year, month, 1)
    hasta = date(year, month, dias_mes)
    corte = hoy
    dia_corte = hoy.day

    movimientos = _movimientos_subquery()
    rows = (
        db.session.query(
            movimientos.c.fecha,
            Documento.tipo,
            func.coalesce(func.sum(movimientos.c.monto), 0).label("total"),
        )
        .join(Documento, movimientos.c.documento_id == Documento.id)
        .filter(
            Documento.anulado.is_(False),
            movimientos.c.fecha >= desde,
            movimientos.c.fecha <= corte,
        )
        .group_by(movimientos.c.fecha, Documento.tipo)
        .all()
    )

    por_dia = {
        dia: {"cobro": Decimal("0"), "pago": Decimal("0")}
        for dia in range(1, dias_mes + 1)
    }
    for row in rows:
        if row.tipo in por_dia[row.fecha.day]:
            por_dia[row.fecha.day][row.tipo] = _dec(row.total)

    cobros_reales = []
    pagos_reales = []
    acum_cobros = Decimal("0")
    acum_pagos = Decimal("0")
    for dia in range(1, dia_corte + 1):
        acum_cobros += por_dia[dia]["cobro"]
        acum_pagos += por_dia[dia]["pago"]
        cobros_reales.append(_q2(acum_cobros))
        pagos_reales.append(_q2(acum_pagos))
    cobros_reales.extend([None] * (dias_mes - dia_corte))
    pagos_reales.extend([None] * (dias_mes - dia_corte))

    dias_transcurridos = dia_corte
    if dias_transcurridos > 0:
        promedio_cobros = _q2(acum_cobros / dias_transcurridos)
        promedio_pagos = _q2(acum_pagos / dias_transcurridos)
    else:
        promedio_cobros = Decimal("0")
        promedio_pagos = Decimal("0")

    proyeccion_cobros = _q2(promedio_cobros * dias_mes)
    proyeccion_pagos = _q2(promedio_pagos * dias_mes)

    def _proyectados(acum_corte, promedio):
        valores = []
        for dia in range(1, dias_mes + 1):
            if dia < dia_corte:
                valores.append(None)
            elif dia == dia_corte:
                valores.append(_q2(acum_corte))
            else:
                valores.append(_q2(promedio * dia))
        return valores

    return {
        "labels": [f"{dia:02d}" for dia in range(1, dias_mes + 1)],
        "dias_mes": dias_mes,
        "dia_corte": dia_corte,
        "cobros_reales": cobros_reales,
        "pagos_reales": pagos_reales,
        "cobros_proyectados": _proyectados(acum_cobros, promedio_cobros),
        "pagos_proyectados": _proyectados(acum_pagos, promedio_pagos),
        "proyeccion_cobros": proyeccion_cobros,
        "proyeccion_pagos": proyeccion_pagos,
        "proyeccion_neto": _q2(proyeccion_cobros - proyeccion_pagos),
        "promedio_cobros": promedio_cobros,
        "promedio_pagos": promedio_pagos,
        "sin_datos": not rows,
        "desde": desde,
        "hasta": hasta,
        "corte": corte,
    }


def vecinos_navegacion(query, actual, fecha_col, id_col):
    """Devuelve ``(prev_id, next_id)`` en una lista ordenada por fecha/id desc.

    ``prev_id`` es el vecino inmediatamente anterior en la lista (más reciente)
    y ``next_id`` el siguiente (más antiguo), replicando el orden
    ``ORDER BY fecha_col DESC, id_col DESC``. ``query`` puede traer filtros
    propios; su orden se descarta. En los extremos, o si el registro no está en
    el conjunto, el vecino correspondiente es ``None``.
    """
    base = query.order_by(None)
    fecha_actual = getattr(actual, fecha_col.key)
    id_actual = getattr(actual, id_col.key)

    prev_id = (
        base.filter(
            or_(
                fecha_col > fecha_actual,
                and_(fecha_col == fecha_actual, id_col > id_actual),
            )
        )
        .order_by(fecha_col.asc(), id_col.asc())
        .with_entities(id_col)
        .limit(1)
        .scalar()
    )
    next_id = (
        base.filter(
            or_(
                fecha_col < fecha_actual,
                and_(fecha_col == fecha_actual, id_col < id_actual),
            )
        )
        .order_by(fecha_col.desc(), id_col.desc())
        .with_entities(id_col)
        .limit(1)
        .scalar()
    )
    return prev_id, next_id


def proximos_vencimientos(days):
    today = date.today()
    limit = today + timedelta(days=days)
    return (
        Documento.query.filter(
            Documento.estado != "pagado",
            Documento.anulado.is_(False),
            Documento.fecha_vencimiento.isnot(None),
            Documento.fecha_vencimiento >= today,
            Documento.fecha_vencimiento <= limit,
        )
        .order_by(Documento.fecha_vencimiento)
        .all()
    )


def vencimientos_vencidos():
    return (
        Documento.query.filter(
            Documento.estado != "pagado",
            Documento.anulado.is_(False),
            Documento.fecha_vencimiento.isnot(None),
            Documento.fecha_vencimiento < date.today(),
        )
        .order_by(Documento.fecha_vencimiento)
        .all()
    )


def top_deudores(limit=5):
    abonos_sub = _abonos_por_documento_subquery()
    rows = (
        db.session.query(
            Documento.empresa_id,
            func.coalesce(
                func.sum(Documento.monto_total - func.coalesce(abonos_sub.c.total, 0)),
                0,
            ).label("pendiente"),
        )
        .outerjoin(abonos_sub, abonos_sub.c.documento_id == Documento.id)
        .filter(
            Documento.tipo == "cobro",
            Documento.anulado.is_(False),
            Documento.estado != "pagado",
        )
        .group_by(Documento.empresa_id)
        .order_by(func.coalesce(
            func.sum(Documento.monto_total - func.coalesce(abonos_sub.c.total, 0)), 0
        ).desc())
        .limit(limit)
        .all()
    )
    names = {empresa.id: empresa.nombre for empresa in Empresa.query.all()}
    return [
        {
            "empresa_id": row.empresa_id,
            "empresa": names.get(row.empresa_id, "Sin empresa"),
            "pendiente": _dec(row.pendiente),
        }
        for row in rows
    ]


def costo_fijo_total():
    return _dec(
        db.session.query(func.coalesce(func.sum(CostoFijo.monto), 0))
        .filter(CostoFijo.activo.is_(True))
        .scalar()
    )


def _ocurrencias_costo_fijo(costo, anio, mes):
    """Fechas de cobro/pago de un costo fijo dentro de un mes."""
    ultimo = _last_day(anio, mes).day
    if costo.periodicidad == "semanal":
        dias = [dia for dia in (1, 8, 15, 22, 29) if dia <= ultimo]
    elif costo.periodicidad == "quincenal":
        dias = sorted({15, ultimo})
    else:
        dia = costo.dia_vencimiento
        if dia is None or not (1 <= dia <= ultimo):
            dia = ultimo
        dias = [dia]
    return [date(anio, mes, dia) for dia in dias]


def generar_costos_fijos_mes(anio, mes):
    """Genera los gastos/CxP de los costos fijos activos de un mes.

    La operación es idempotente por ``(costo_fijo_id, fecha)`` y no confirma la
    transacción: el llamador debe hacer ``commit`` (o ``rollback`` si falla).
    """
    try:
        anio = int(anio)
        mes = int(mes)
    except (TypeError, ValueError):
        raise ValueError("El año y el mes deben ser numéricos.")
    if not (1 <= mes <= 12):
        raise ValueError("El mes debe estar entre 1 y 12.")

    generados = 0
    omitidos = 0
    costos = (
        CostoFijo.query.filter(CostoFijo.activo.is_(True))
        .order_by(CostoFijo.id)
        .all()
    )
    for costo in costos:
        for fecha in _ocurrencias_costo_fijo(costo, anio, mes):
            existente = Gasto.query.filter_by(
                costo_fijo_id=costo.id, fecha=fecha
            ).first()
            if existente is not None:
                omitidos += 1
                continue

            gasto = Gasto(
                tipo="costo_fijo",
                fecha=fecha,
                fecha_vencimiento=fecha,
                proveedor_id=costo.empresa_id,
                descripcion=f"{costo.concepto} ({fecha:%d/%m/%Y})",
                monto=costo.monto,
                estado_pago="pendiente",
                costo_fijo_id=costo.id,
                notas=f"Generado desde costo fijo #{costo.id}",
            )
            db.session.add(gasto)
            db.session.flush()
            sync_documento_gasto(gasto)

            if costo.empresa_id is None and costo.acreedor_nombre:
                documento = Documento.query.filter_by(
                    gasto_id=gasto.id, tipo="pago"
                ).first()
                if documento is not None:
                    documento.acreedor_nombre = costo.acreedor_nombre
            generados += 1

    return {"generados": generados, "omitidos": omitidos}


# ---------------------------------------------------------------------------
# Combustible: rendimiento real (odometro) y estimacion por viaje/ruta
# ---------------------------------------------------------------------------


def _q2(value):
    return _dec(value).quantize(Decimal("0.01"))


def _meses_entre(desde, hasta):
    year, month = desde.year, desde.month
    while (year, month) <= (hasta.year, hasta.month):
        yield year, month
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def _parametro_decimal(clave, default):
    parametro = Parametro.query.filter_by(clave=clave).first()
    if parametro and parametro.valor:
        try:
            return Decimal(str(parametro.valor).replace(",", ".").strip())
        except Exception:
            return Decimal(str(default))
    return Decimal(str(default))


def precio_galon_referencia():
    return _parametro_decimal("precio_diesel", "3.20")


def rendimiento_referencia(camion=None):
    if camion is not None and camion.rendimiento_km_gal is not None:
        valor = _dec(camion.rendimiento_km_gal)
        if valor > 0:
            return valor
    return _parametro_decimal("rendimiento_km_gal", "10")


def consumo_combustible(desde, hasta, camion_id=None):
    """Cargas de combustible hasta ``hasta`` con km/rendimiento por odometro.

    El odometro se compara contra la carga anterior del mismo camion, por lo que
    se consultan tambien cargas previas a ``desde``. Solo se devuelven las cargas
    cuyo fecha esta dentro del rango solicitado.
    """
    query = Gasto.query.filter(Gasto.tipo == "combustible", Gasto.fecha <= hasta)
    if camion_id:
        query = query.filter(Gasto.vehiculo_id == camion_id)
    query = query.order_by(Gasto.vehiculo_id, Gasto.fecha, Gasto.id)

    anterior = {}
    rows = []
    for gasto in query.all():
        key = gasto.vehiculo_id or 0
        odometro = _dec(gasto.odometro) if gasto.odometro is not None else None
        km = None
        rendimiento = None
        if odometro is not None:
            previo = anterior.get(key)
            if previo is not None and odometro > previo:
                km = odometro - previo
                galones = _dec(gasto.galones)
                if galones > 0:
                    rendimiento = km / galones
            anterior[key] = odometro
        if gasto.fecha >= desde:
            rows.append(
                {"gasto": gasto, "km": km, "rendimiento": rendimiento}
            )
    return rows


def rendimiento_periodo(desde, hasta, camion_id=None):
    rows = consumo_combustible(desde, hasta, camion_id)
    km = Decimal("0")
    galones = Decimal("0")
    con_dato = 0
    sin_dato = 0
    for row in rows:
        if row["km"] is None:
            sin_dato += 1
            continue
        uso = _dec(row["gasto"].galones)
        if uso <= 0:
            sin_dato += 1
            continue
        km += row["km"]
        galones += uso
        con_dato += 1
    return {
        "km": _q2(km),
        "galones": _q2(galones),
        "rendimiento": (km / galones) if galones > 0 else None,
        "cargas": len(rows),
        "cargas_con_dato": con_dato,
        "sin_dato": sin_dato,
    }


def detalle_combustible(gasto):
    if gasto is None or gasto.tipo != "combustible":
        return None
    galones = _dec(gasto.galones)
    monto = _dec(gasto.monto)
    precio_galon = (monto / galones) if galones > 0 else precio_galon_referencia()
    autonomia = (
        _dec(gasto.rendimiento_km_gal)
        if gasto.rendimiento_km_gal is not None
        else rendimiento_referencia(gasto.vehiculo)
    )
    km_estimados = galones * autonomia

    km_reales = None
    rendimiento_real = None
    if gasto.id is not None:
        for row in consumo_combustible(date(1900, 1, 1), gasto.fecha):
            if row["gasto"].id == gasto.id:
                km_reales = row["km"]
                rendimiento_real = row["rendimiento"]
                break

    return {
        "galones": _q2(galones),
        "monto": _q2(monto),
        "precio_galon": _q2(precio_galon),
        "autonomia": _q2(autonomia),
        "km_estimados": _q2(km_estimados),
        "km_reales": _q2(km_reales) if km_reales is not None else None,
        "rendimiento_real": _q2(rendimiento_real)
        if rendimiento_real is not None
        else None,
    }


def estimacion_combustible_mes(anio, mes):
    desde = date(anio, mes, 1)
    hasta = _last_day(anio, mes)

    compras = Gasto.query.filter(
        Gasto.tipo == "combustible",
        Gasto.fecha >= desde,
        Gasto.fecha <= hasta,
    ).all()
    total_costo = sum((_dec(g.monto) for g in compras), Decimal("0"))
    galones = sum(
        (_dec(g.galones) for g in compras if g.galones is not None), Decimal("0")
    )
    precio_ref = precio_galon_referencia()
    precio_galon = (total_costo / galones) if galones > 0 else precio_ref

    galones_reparto = galones
    if galones_reparto <= 0 and total_costo > 0 and precio_ref > 0:
        galones_reparto = total_costo / precio_ref

    rend = rendimiento_periodo(desde, hasta)
    km_real = rend["km"]
    viajes = Viaje.query.filter(
        Viaje.fecha >= desde, Viaje.fecha <= hasta
    ).all()
    suma_tarifas = sum((_dec(v.tarifa) for v in viajes), Decimal("0"))

    if km_real > 0:
        total_km = km_real
        fuente_km = "odometro"
    else:
        total_km = galones_reparto * rendimiento_referencia()
        fuente_km = "estimado"

    estimados = {}
    costo_asignado = Decimal("0")
    for viaje in viajes:
        if suma_tarifas > 0:
            peso = _dec(viaje.tarifa) / suma_tarifas
        elif viajes:
            peso = Decimal("1") / Decimal(len(viajes))
        else:
            peso = Decimal("0")
        costo_est = total_costo * peso
        galones_est = galones_reparto * peso
        km_est = total_km * peso
        costo_asignado += costo_est
        ruta = viaje.ruta.nombre if viaje.ruta else (viaje.destino_texto or "Sin ruta")
        estimados[viaje.id] = {
            "viaje_id": viaje.id,
            "ruta_id": viaje.ruta_id,
            "ruta": ruta,
            "fecha": viaje.fecha,
            "tarifa": _dec(viaje.tarifa),
            "peso": peso,
            "galones_est": _q2(galones_est),
            "km_est": _q2(km_est),
            "costo_est": _q2(costo_est),
        }

    return {
        "anio": anio,
        "mes": mes,
        "desde": desde,
        "hasta": hasta,
        "total_costo": _q2(total_costo),
        "galones": _q2(galones),
        "precio_galon": _q2(precio_galon),
        "galones_reparto": _q2(galones_reparto),
        "km_real": _q2(km_real),
        "total_km": _q2(total_km),
        "fuente_km": fuente_km,
        "rendimiento": rend["rendimiento"],
        "viajes": len(viajes),
        "costo_asignado": _q2(costo_asignado),
        "no_asignado": _q2(total_costo - costo_asignado),
        "estimados": estimados,
    }


def estimacion_para_viajes(viajes):
    meses = {(v.fecha.year, v.fecha.month) for v in viajes if v.fecha}
    resultado = {}
    for anio, mes in meses:
        resultado.update(estimacion_combustible_mes(anio, mes)["estimados"])
    return resultado


def resumen_combustible(desde, hasta):
    por_mes = []
    por_ruta = {}
    alertas = []
    total_costo = Decimal("0")
    total_galones = Decimal("0")
    total_km_est = Decimal("0")
    total_km_real = Decimal("0")
    total_costo_asignado = Decimal("0")
    total_viajes = 0

    for anio, mes in _meses_entre(desde, hasta):
        est = estimacion_combustible_mes(anio, mes)
        por_mes.append(
            {
                "anio": anio,
                "mes": mes,
                "label": f"{mes:02d}/{anio}",
                "total_costo": est["total_costo"],
                "galones": est["galones"],
                "precio_galon": est["precio_galon"],
                "km_real": est["km_real"],
                "total_km": est["total_km"],
                "fuente_km": est["fuente_km"],
                "rendimiento": est["rendimiento"],
                "viajes": est["viajes"],
                "costo_asignado": est["costo_asignado"],
                "no_asignado": est["no_asignado"],
            }
        )
        total_costo += est["total_costo"]
        total_galones += est["galones"]
        total_km_est += est["total_km"]
        total_km_real += est["km_real"]
        total_costo_asignado += est["costo_asignado"]
        total_viajes += est["viajes"]

        if est["total_costo"] > 0 and est["viajes"] == 0:
            alertas.append(
                f"{mes:02d}/{anio}: hay compras de combustible pero no hay viajes."
            )
        if est["total_costo"] == 0 and est["viajes"] > 0:
            alertas.append(
                f"{mes:02d}/{anio}: hay viajes pero no hay compras de combustible."
            )
        if est["viajes"] > 0 and est["km_real"] == 0:
            alertas.append(
                f"{mes:02d}/{anio}: sin odometro; los km son estimados."
            )

        for item in est["estimados"].values():
            key = item["ruta_id"] or 0
            agg = por_ruta.get(key)
            if agg is None:
                agg = {
                    "ruta_id": item["ruta_id"],
                    "ruta": item["ruta"],
                    "viajes": 0,
                    "tarifa": Decimal("0"),
                    "peso": Decimal("0"),
                    "galones_est": Decimal("0"),
                    "km_est": Decimal("0"),
                    "costo_est": Decimal("0"),
                }
                por_ruta[key] = agg
            agg["viajes"] += 1
            agg["tarifa"] += item["tarifa"]
            agg["peso"] += item["peso"]
            agg["galones_est"] += item["galones_est"]
            agg["km_est"] += item["km_est"]
            agg["costo_est"] += item["costo_est"]

    rutas = list(por_ruta.values())
    rutas.sort(key=lambda item: item["costo_est"], reverse=True)
    for item in rutas:
        for clave in ("tarifa", "peso", "galones_est", "km_est", "costo_est"):
            item[clave] = _q2(item[clave])

    rend = rendimiento_periodo(desde, hasta)
    cargas = consumo_combustible(desde, hasta)

    return {
        "desde": desde,
        "hasta": hasta,
        "total_costo": _q2(total_costo),
        "total_galones": _q2(total_galones),
        "precio_galon": (total_costo / total_galones)
        if total_galones > 0
        else precio_galon_referencia(),
        "total_km_real": _q2(total_km_real),
        "total_km_est": _q2(total_km_est),
        "costo_asignado": _q2(total_costo_asignado),
        "no_asignado": _q2(total_costo - total_costo_asignado),
        "viajes": total_viajes,
        "rendimiento": rend,
        "por_mes": por_mes,
        "por_ruta": rutas,
        "cargas": cargas,
        "alertas": alertas,
    }


# ---------------------------------------------------------------------------
# Sueldos: liquidaciones quincenales, adelantos y prestamos
# ---------------------------------------------------------------------------


def quincena_fechas(anio, mes, quincena):
    """Devuelve ``(fecha_inicio, fecha_fin, fecha_pago)`` de una quincena.

    Q1 comprende del día 1 al 15 (pago el 15) y Q2 del 16 al último día del
    mes (pago el último día).
    """
    try:
        anio = int(anio)
        mes = int(mes)
        quincena = int(quincena)
    except (TypeError, ValueError):
        raise ValueError("El año, mes y quincena deben ser numéricos.")
    if not (1 <= mes <= 12):
        raise ValueError("El mes debe estar entre 1 y 12.")
    if quincena not in (1, 2):
        raise ValueError("La quincena debe ser 1 o 2.")

    if quincena == 1:
        inicio = date(anio, mes, 1)
        fin = date(anio, mes, 15)
        pago = fin
    else:
        inicio = date(anio, mes, 16)
        fin = _last_day(anio, mes)
        pago = fin
    return inicio, fin, pago


def _aplica_en_periodo(aplica_en, quincena):
    """Indica si un adelanto/prestamo aplica en la quincena solicitada."""
    if aplica_en == "ambas":
        return True
    if aplica_en == "quincena":
        return int(quincena) == 1
    if aplica_en == "fin_mes":
        return int(quincena) == 2
    return False


def _normalizar_extras(extras):
    """Normaliza ingresos/descuentos extra a ``{tipo, concepto, monto}``."""
    normalized = []
    for extra in extras or []:
        if not extra:
            continue
        if hasattr(extra, "get"):
            tipo = extra.get("tipo")
            concepto = extra.get("concepto")
            monto = extra.get("monto")
        else:
            tipo = getattr(extra, "tipo", None)
            concepto = getattr(extra, "concepto", None)
            monto = getattr(extra, "monto", None)

        tipo = str(tipo or "ingreso").strip().lower()
        if tipo not in ("ingreso", "descuento"):
            tipo = "ingreso"
        concepto = str(concepto or "").strip()
        try:
            monto = _q2(monto)
        except (TypeError, ValueError, ArithmeticError):
            continue
        if not concepto or monto <= 0:
            continue
        normalized.append(
            {"tipo": tipo, "concepto": concepto, "monto": monto}
        )
    return normalized


def calcular_liquidacion_sueldo(chofer, anio, mes, quincena, extras=None):
    """Calcula los montos de la liquidacion de un chofer sin persistirla."""
    inicio, fin, pago = quincena_fechas(anio, mes, quincena)

    viajes = (
        Viaje.query.filter(
            Viaje.chofer_id == chofer.id,
            Viaje.fecha >= inicio,
            Viaje.fecha <= fin,
        )
        .order_by(Viaje.fecha, Viaje.id)
        .all()
    )

    pct_chofer = _dec(chofer.pct_conductor)
    base = Decimal("0")
    viaticos = Decimal("0")
    estivas = Decimal("0")
    viajes_detalle = []
    for viaje in viajes:
        valor = _dec(viaje.valor_chofer)
        pct = viaje.pct_chofer if viaje.pct_chofer is not None else pct_chofer
        if valor <= 0:
            valor = _dec(viaje.tarifa) * _dec(pct) / Decimal("100")
        base += valor
        viaticos += _dec(viaje.viatico)
        estivas += _dec(viaje.estiva_chofer)
        viajes_detalle.append(
            {
                "viaje": viaje,
                "fecha": viaje.fecha,
                "empresa": viaje.empresa.nombre if viaje.empresa else None,
                "ruta": (
                    viaje.ruta.nombre
                    if viaje.ruta
                    else (viaje.destino_texto or "Sin ruta")
                ),
                "tarifa": _dec(viaje.tarifa),
                "pct_chofer": _dec(pct),
                "valor_chofer": _q2(valor),
                "viatico": _dec(viaje.viatico),
                "estiva_chofer": _dec(viaje.estiva_chofer),
            }
        )

    extras_normalizados = _normalizar_extras(extras)
    otros_ingresos = sum(
        (e["monto"] for e in extras_normalizados if e["tipo"] == "ingreso"),
        Decimal("0"),
    )
    otros_descuentos = sum(
        (e["monto"] for e in extras_normalizados if e["tipo"] == "descuento"),
        Decimal("0"),
    )

    adelantos_candidatos = [
        adelanto
        for adelanto in (
            AdelantoSueldo.query.filter_by(
                chofer_id=chofer.id, estado="pendiente"
            )
            .order_by(AdelantoSueldo.fecha, AdelantoSueldo.id)
            .all()
        )
        if _aplica_en_periodo(adelanto.aplica_en, quincena)
    ]
    prestamos_candidatos = [
        prestamo
        for prestamo in (
            PrestamoChofer.query.filter(
                PrestamoChofer.chofer_id == chofer.id,
                PrestamoChofer.activo.is_(True),
                PrestamoChofer.cuotas_pagadas < PrestamoChofer.numero_cuotas,
            )
            .order_by(PrestamoChofer.fecha_inicio, PrestamoChofer.id)
            .all()
        )
        if _aplica_en_periodo(prestamo.aplica_en, quincena)
    ]

    # Solo se aplican descuentos que el devengado pueda cubrir. Si no alcanza,
    # el adelanto sigue pendiente y la cuota del prestamo se difiere.
    disponible = _dec(
        base + estivas + otros_ingresos - otros_descuentos
    )
    adelantos_detalle = []
    for adelanto in adelantos_candidatos:
        monto = _dec(adelanto.monto)
        if monto <= disponible:
            adelantos_detalle.append(adelanto)
            disponible -= monto
    prestamos_detalle = []
    for prestamo in prestamos_candidatos:
        cuota = _dec(prestamo.cuota)
        if cuota <= disponible:
            prestamos_detalle.append(prestamo)
            disponible -= cuota

    adelantos = sum(
        (_dec(adelanto.monto) for adelanto in adelantos_detalle), Decimal("0")
    )
    prestamos = sum(
        (_dec(prestamo.cuota) for prestamo in prestamos_detalle), Decimal("0")
    )

    base = _q2(base)
    viaticos = _q2(viaticos)
    estivas = _q2(estivas)
    otros_ingresos = _q2(otros_ingresos)
    adelantos = _q2(adelantos)
    prestamos = _q2(prestamos)
    otros_descuentos = _q2(otros_descuentos)

    total_devengado = _q2(base + viaticos + estivas + otros_ingresos)
    # Los viaticos ya fueron entregados al chofer, por eso tambien se descuentan.
    total_deducciones = _q2(
        viaticos + adelantos + prestamos + otros_descuentos
    )
    neto = _q2(total_devengado - total_deducciones)
    cxp_sueldo = _q2(max(neto - estivas, Decimal("0")))
    cxp_estiva = _q2(estivas)

    return {
        "viajes": viajes,
        "viajes_detalle": viajes_detalle,
        "anio": int(anio),
        "mes": int(mes),
        "quincena": int(quincena),
        "fecha_inicio": inicio,
        "fecha_fin": fin,
        "fecha_pago": pago,
        "base": base,
        "viaticos": viaticos,
        "estivas": estivas,
        "otros_ingresos": otros_ingresos,
        "adelantos": adelantos,
        "prestamos": prestamos,
        "otros_descuentos": otros_descuentos,
        "total_devengado": total_devengado,
        "total_deducciones": total_deducciones,
        "neto": neto,
        "cxp_sueldo": cxp_sueldo,
        "cxp_estiva": cxp_estiva,
        "adelantos_detalle": adelantos_detalle,
        "prestamos_detalle": prestamos_detalle,
        "extras": extras_normalizados,
    }


def _porcentaje_texto(valor):
    texto = f"{_dec(valor):.2f}".rstrip("0").rstrip(".")
    return texto or "0"


def generar_liquidacion_sueldo(
    chofer, anio, mes, quincena, extras=None, notas=None
):
    """Genera y persiste una liquidacion quincenal de sueldo.

    No confirma la transaccion: el llamador debe hacer ``commit``.
    """
    anio = int(anio)
    mes = int(mes)
    quincena = int(quincena)

    existente = LiquidacionSueldo.query.filter_by(
        chofer_id=chofer.id,
        anio=anio,
        mes=mes,
        quincena=quincena,
        anulada=False,
    ).first()
    if existente is not None:
        raise ValueError("Ya existe una liquidación para este período.")

    calculo = calcular_liquidacion_sueldo(
        chofer, anio, mes, quincena, extras=extras
    )

    liquidacion = LiquidacionSueldo(
        chofer_id=chofer.id,
        anio=anio,
        mes=mes,
        quincena=quincena,
        fecha_inicio=calculo["fecha_inicio"],
        fecha_fin=calculo["fecha_fin"],
        fecha_pago=calculo["fecha_pago"],
        base=calculo["base"],
        viaticos=calculo["viaticos"],
        estivas=calculo["estivas"],
        otros_ingresos=calculo["otros_ingresos"],
        adelantos=calculo["adelantos"],
        prestamos=calculo["prestamos"],
        otros_descuentos=calculo["otros_descuentos"],
        total_devengado=calculo["total_devengado"],
        total_deducciones=calculo["total_deducciones"],
        neto=calculo["neto"],
        estado="generada",
        notas=notas,
    )
    db.session.add(liquidacion)
    db.session.flush()

    for item in calculo["viajes_detalle"]:
        liquidacion.viajes.append(
            LiquidacionViaje(
                viaje_id=item["viaje"].id,
                fecha=item["fecha"],
                empresa=item["empresa"],
                ruta=item["ruta"],
                tarifa=item["tarifa"],
                pct_chofer=item["pct_chofer"],
                valor_chofer=item["valor_chofer"],
                viatico=item["viatico"],
                estiva_chofer=item["estiva_chofer"],
            )
        )

    def _detalle(
        tipo,
        origen,
        concepto,
        monto,
        referencia=None,
        prestamo_id=None,
        adelanto_id=None,
    ):
        liquidacion.detalles.append(
            LiquidacionDetalle(
                tipo=tipo,
                origen=origen,
                concepto=str(concepto)[:200],
                monto=_q2(monto),
                referencia=str(referencia)[:160] if referencia else None,
                prestamo_id=prestamo_id,
                adelanto_id=adelanto_id,
            )
        )

    pct_texto = _porcentaje_texto(chofer.pct_conductor)
    _detalle(
        "ingreso",
        "base",
        f"Base {pct_texto}% viajes",
        calculo["base"],
    )
    _detalle(
        "ingreso",
        "viatico",
        "Viáticos del período",
        calculo["viaticos"],
    )
    _detalle(
        "descuento",
        "viatico",
        "Viáticos pagados por adelantado",
        calculo["viaticos"],
    )
    _detalle(
        "ingreso",
        "estiva",
        "Estiva del chofer",
        calculo["estivas"],
    )
    for extra in calculo["extras"]:
        _detalle(
            extra["tipo"],
            "otro",
            extra["concepto"],
            extra["monto"],
        )
    for adelanto in calculo["adelantos_detalle"]:
        _detalle(
            "descuento",
            "adelanto",
            f"Adelanto #{adelanto.id}: {adelanto.concepto}",
            adelanto.monto,
            f"Adelanto #{adelanto.id}",
            adelanto_id=adelanto.id,
        )
        adelanto.estado = "aplicado"
        adelanto.liquidacion_id = liquidacion.id
    for prestamo in calculo["prestamos_detalle"]:
        _detalle(
            "descuento",
            "prestamo",
            (
                f"Préstamo #{prestamo.id}: {prestamo.concepto} "
                f"(cuota {int(prestamo.cuotas_pagadas or 0) + 1}/"
                f"{prestamo.numero_cuotas})"
            ),
            prestamo.cuota,
            f"Préstamo #{prestamo.id}",
            prestamo_id=prestamo.id,
        )
        prestamo.cuotas_pagadas = int(prestamo.cuotas_pagadas or 0) + 1

    if calculo["cxp_sueldo"] > 0:
        gasto = Gasto(
            fecha=calculo["fecha_pago"],
            tipo="sueldo",
            descripcion=(
                f"Sueldo {chofer.nombre} {anio}-{mes:02d} Q{quincena}"
            ),
            monto=calculo["cxp_sueldo"],
            estado_pago="pendiente",
            fecha_vencimiento=calculo["fecha_pago"],
            notas=(
                f"Liquidación de sueldo #{liquidacion.id} - {chofer.nombre}"
            ),
        )
        db.session.add(gasto)
        db.session.flush()
        documento_sueldo = sync_documento_gasto(gasto)
        if documento_sueldo is not None and not documento_sueldo.empresa_id:
            documento_sueldo.acreedor_nombre = chofer.nombre
        liquidacion.gasto = gasto
        liquidacion.documento = documento_sueldo

    if calculo["cxp_estiva"] > 0:
        documento_estiva = Documento(
            tipo="pago",
            acreedor_nombre=chofer.nombre,
            concepto=(
                f"Estiva recuperable - {chofer.nombre} "
                f"{anio}-{mes:02d} Q{quincena}"
            ),
            monto_total=calculo["cxp_estiva"],
            fecha_emision=calculo["fecha_pago"],
            fecha_vencimiento=calculo["fecha_pago"],
            estado="pendiente",
        )
        db.session.add(documento_estiva)
        liquidacion.documento_estiva = documento_estiva

    db.session.flush()
    return liquidacion


def pagado_del_mes(chofer_id, anio, mes, excluir_id=None):
    """Suma el neto de las liquidaciones del chofer en el mes indicado."""
    query = db.session.query(
        func.coalesce(func.sum(LiquidacionSueldo.neto), 0)
    ).filter(
        LiquidacionSueldo.chofer_id == chofer_id,
        LiquidacionSueldo.anio == int(anio),
        LiquidacionSueldo.mes == int(mes),
        LiquidacionSueldo.anulada.is_(False),
    )
    if excluir_id is not None:
        query = query.filter(LiquidacionSueldo.id != excluir_id)
    return _dec(query.scalar())


def anular_liquidacion_sueldo(liquidacion, motivo):
    """Anula una liquidación y revierte sus efectos, conservando historial."""
    motivo = (motivo or "").strip()
    if not motivo:
        raise ValueError("Debe indicar el motivo de la anulación.")
    if liquidacion.anulada:
        raise ValueError("La liquidación ya está anulada.")

    documentos = [liquidacion.documento, liquidacion.documento_estiva]
    for documento in documentos:
        if documento is not None and any(
            not abono.anulado for abono in documento.abonos
        ):
            raise ValueError(
                "La liquidación tiene abonos vigentes; anule primero los abonos."
            )

    if liquidacion.gasto is not None:
        gasto = liquidacion.gasto
        for documento in documentos:
            if documento is not None and documento.gasto_id == gasto.id:
                documento.gasto_id = None
        db.session.delete(gasto)
        liquidacion.gasto = None

    ahora = datetime.utcnow()
    for documento in documentos:
        if documento is not None:
            documento.anulado = True
            documento.anulado_at = ahora
            documento.anulado_motivo = motivo

    for detalle in liquidacion.detalles:
        if detalle.prestamo_id and detalle.prestamo is not None:
            prestamo = detalle.prestamo
            prestamo.cuotas_pagadas = max(
                int(prestamo.cuotas_pagadas or 0) - 1, 0
            )
        if detalle.adelanto_id and detalle.adelanto is not None:
            adelanto = detalle.adelanto
            adelanto.estado = "pendiente"
            adelanto.liquidacion_id = None

    liquidacion.anulada = True
    liquidacion.anulada_at = ahora
    liquidacion.anulada_motivo = motivo
    db.session.flush()
    return liquidacion
