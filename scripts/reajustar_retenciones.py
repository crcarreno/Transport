"""Reajusta retenciones y comisiones históricas de viajes y CxC.

Uso:
    python scripts/reajustar_retenciones.py --dry-run
    python scripts/reajustar_retenciones.py --apply --lote RET-2026-01
    python scripts/reajustar_retenciones.py --rollback-lote RET-2026-01

El modo por defecto es dry-run. No modifica abonos: cuando un abono histórico
está por el bruto, crea ajustes negativos para dejar la CxC en el neto.
"""

import argparse
import csv
import sys
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import create_app
from app.extensions import db
from app.models import (
    AjusteCobro,
    Documento,
    Empresa,
    ReajusteDetalle,
    ReajusteLote,
    Viaje,
)
from app.services import recalcular_estado_documento


def _q2(value):
    return (value or Decimal("0")).quantize(
        Decimal("0.01"), rounding=ROUND_HALF_UP
    )


def _dec(value):
    if value is None:
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def _fecha(value):
    if not value:
        return None
    return date.fromisoformat(str(value))


def _texto(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return f"{value:.2f}"
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value)


def _detalle(lote, entidad, entidad_id, campo, anterior, nuevo):
    if _texto(anterior) == _texto(nuevo):
        return
    lote.detalles.append(
        ReajusteDetalle(
            entidad=entidad,
            entidad_id=entidad_id,
            campo=campo,
            valor_anterior=_texto(anterior),
            valor_nuevo=_texto(nuevo),
        )
    )


def _calcular(viaje, empresa):
    tarifa = _dec(viaje.tarifa)
    estiva = _dec(viaje.estiva_chofer) + _dec(viaje.estiba_ayudante)
    bruto = _q2(tarifa + estiva)
    ret_pct = _dec(empresa.retencion_pct)
    com_pct = _dec(empresa.comision_pct)
    retencion = _q2(tarifa * ret_pct / Decimal("100"))
    comision = _q2(tarifa * com_pct / Decimal("100"))
    neto = _q2(bruto - retencion - comision)
    return {
        "tarifa": tarifa,
        "estiva": estiva,
        "bruto": bruto,
        "ret_pct": ret_pct,
        "retencion": retencion,
        "com_pct": com_pct,
        "comision": comision,
        "neto": neto,
    }


def _procesar_empresa(empresa, lote, args, writer, dry_run):
    viajes = Viaje.query.filter(Viaje.empresa_id == empresa.id)
    if args.desde:
        viajes = viajes.filter(Viaje.fecha >= args.desde)
    if args.hasta:
        viajes = viajes.filter(Viaje.fecha <= args.hasta)
    viajes = viajes.order_by(Viaje.id).all()

    total_viajes = 0
    total_cxc = 0
    total_ret = Decimal("0")
    total_com = Decimal("0")
    excepciones = []

    for viaje in viajes:
        calc = _calcular(viaje, empresa)
        if calc["neto"] < 0:
            excepciones.append(
                f"Viaje #{viaje.id}: neto negativo ({calc['neto']})"
            )
            continue

        documentos = Documento.query.filter_by(
            viaje_id=viaje.id, tipo="cobro", anulado=False
        ).all()
        if len(documentos) > 1:
            excepciones.append(
                f"Viaje #{viaje.id}: más de una CxC vigente"
            )
            continue
        documento = documentos[0] if documentos else None

        abonos = documento.monto_abonado if documento else Decimal("0")
        ajustes_previos = documento.monto_ajustes if documento else Decimal("0")
        pagado = documento.monto_pagado if documento else Decimal("0")
        saldo_antes = documento.saldo if documento else None
        ajuste_ret = Decimal("0")
        ajuste_com = Decimal("0")
        saldo_despues = None
        accion = "viaje"
        excepcion = ""

        if documento is not None:
            ya_ajustado = any(
                not ajuste.anulado
                and ajuste.tipo in ("retencion", "comision")
                for ajuste in documento.ajustes
            )
            excedente = pagado - calc["neto"]
            if not ya_ajustado and excedente > Decimal("0.005"):
                ajuste_ret = min(excedente, calc["retencion"])
                ajuste_com = min(
                    excedente - ajuste_ret, calc["comision"]
                )
                remanente = excedente - ajuste_ret - ajuste_com
                if remanente > Decimal("0.005"):
                    excepcion = (
                        f"CxC #{documento.id}: sobrepago no cubierto "
                        f"({_q2(remanente)})"
                    )
            saldo_despues = _q2(
                calc["neto"]
                - (pagado - ajuste_ret - ajuste_com)
            )
            if saldo_despues < Decimal("-0.005"):
                excepcion = (
                    excepcion + " " if excepcion else ""
                ) + f"CxC #{documento.id}: saldo negativo ({saldo_despues})"
            accion = "cxc" if documento else "viaje"

        if excepcion:
            excepciones.append(excepcion)
            if not args.permitir_excepciones:
                if not dry_run:
                    raise ValueError(excepcion)
                # En dry-run se reporta, pero no se modifica nada.
            accion = "excepcion"

        writer.writerow(
            [
                empresa.id,
                empresa.nombre,
                viaje.id,
                documento.id if documento else "",
                _texto(calc["tarifa"]),
                _texto(calc["estiva"]),
                _texto(calc["bruto"]),
                _texto(calc["ret_pct"]),
                _texto(calc["retencion"]),
                _texto(calc["com_pct"]),
                _texto(calc["comision"]),
                _texto(calc["neto"]),
                _texto(abonos),
                _texto(ajustes_previos),
                _texto(pagado),
                _texto(-ajuste_ret),
                _texto(-ajuste_com),
                _texto(saldo_antes),
                _texto(saldo_despues),
                accion,
                excepcion,
            ]
        )

        if dry_run:
            continue

        _detalle(
            lote, "Viaje", viaje.id, "retencion_pct",
            viaje.retencion_pct, calc["ret_pct"]
        )
        _detalle(
            lote, "Viaje", viaje.id, "retencion_monto",
            viaje.retencion_monto, calc["retencion"]
        )
        _detalle(
            lote, "Viaje", viaje.id, "comision_pct",
            viaje.comision_pct, calc["com_pct"]
        )
        _detalle(
            lote, "Viaje", viaje.id, "comision_monto",
            viaje.comision_monto, calc["comision"]
        )
        _detalle(
            lote, "Viaje", viaje.id, "neto_cobrar",
            viaje.neto_cobrar, calc["neto"]
        )
        viaje.retencion_pct = calc["ret_pct"]
        viaje.retencion_monto = calc["retencion"]
        viaje.comision_pct = calc["com_pct"]
        viaje.comision_monto = calc["comision"]
        viaje.neto_cobrar = calc["neto"]
        total_viajes += 1
        total_ret += calc["retencion"]
        total_com += calc["comision"]

        if documento is not None:
            _detalle(
                lote, "Documento", documento.id, "monto_bruto",
                documento.monto_bruto, calc["bruto"]
            )
            _detalle(
                lote, "Documento", documento.id, "monto_total",
                documento.monto_total, calc["neto"]
            )
            _detalle(
                lote, "Documento", documento.id, "reajuste_lote_id",
                documento.reajuste_lote_id, lote.codigo
            )
            documento.monto_bruto = calc["bruto"]
            documento.monto_total = calc["neto"]
            documento.reajuste_lote_id = lote.codigo
            documento.reajuste_at = datetime.utcnow()
            total_cxc += 1

            if ajuste_ret > 0:
                ajuste = AjusteCobro(
                    documento=documento,
                    tipo="retencion",
                    monto=-ajuste_ret,
                    fecha=viaje.fecha,
                    motivo="Reajuste histórico de retención",
                    lote_id=lote.codigo,
                )
                db.session.add(ajuste)
            if ajuste_com > 0:
                ajuste = AjusteCobro(
                    documento=documento,
                    tipo="comision",
                    monto=-ajuste_com,
                    fecha=viaje.fecha,
                    motivo="Reajuste histórico de comisión",
                    lote_id=lote.codigo,
                )
                db.session.add(ajuste)
            if ajuste_ret > 0 or ajuste_com > 0:
                db.session.flush()
            recalcular_estado_documento(documento)

    if lote is not None:
        lote.total_viajes += total_viajes
        lote.total_cxc += total_cxc
        lote.total_retencion += total_ret
        lote.total_comision += total_com
    return excepciones


def _parsear_anterior(campo, valor):
    if valor in (None, "None", ""):
        return None
    if campo.endswith("_at"):
        return datetime.fromisoformat(valor)
    if (
        campo.endswith("_pct")
        or campo.endswith("_monto")
        or campo == "neto_cobrar"
        or campo == "monto_bruto"
        or campo == "monto_total"
    ):
        return Decimal(valor)
    return valor


def rollback(codigo):
    lote = ReajusteLote.query.filter_by(codigo=codigo).one_or_none()
    if lote is None:
        raise ValueError(f"No existe el lote {codigo}.")
    AjusteCobro.query.filter_by(lote_id=codigo).delete(
        synchronize_session=False
    )
    documentos = set()
    for detalle in lote.detalles:
        if detalle.entidad == "Viaje":
            obj = db.session.get(Viaje, detalle.entidad_id)
        elif detalle.entidad == "Documento":
            obj = db.session.get(Documento, detalle.entidad_id)
            documentos.add(detalle.entidad_id)
        else:
            continue
        if obj is None:
            continue
        setattr(
            obj,
            detalle.campo,
            _parsear_anterior(detalle.campo, detalle.valor_anterior),
        )
    for documento_id in documentos:
        documento = db.session.get(Documento, documento_id)
        if documento is not None:
            recalcular_estado_documento(documento)
    lote.estado = "revertido"
    db.session.commit()


def main():
    parser = argparse.ArgumentParser(
        description="Reajusta retenciones/comisiones históricas"
    )
    parser.add_argument("--apply", action="store_true", help="Aplica cambios")
    parser.add_argument("--dry-run", action="store_true", help="Solo simula")
    parser.add_argument("--empresa", type=int, help="ID de empresa")
    parser.add_argument("--desde", type=_fecha, help="Fecha inicial ISO")
    parser.add_argument("--hasta", type=_fecha, help="Fecha final ISO")
    parser.add_argument("--lote", help="Código de lote")
    parser.add_argument("--usuario", default="script")
    parser.add_argument(
        "--permitir-excepciones",
        action="store_true",
        help="Continúa aunque haya excepciones",
    )
    parser.add_argument("--output", help="CSV de salida")
    parser.add_argument(
        "--rollback-lote", help="Revierte un lote aplicado"
    )
    args = parser.parse_args()

    app = create_app()
    with app.app_context():
        if args.rollback_lote:
            rollback(args.rollback_lote)
            print(f"Lote {args.rollback_lote} revertido.")
            return

        dry_run = not args.apply or args.dry_run
        codigo = args.lote or datetime.now().strftime("RET-%Y%m%d%H%M%S")
        output = Path(
            args.output
            or f"instance/reajuste_retenciones_{codigo}.csv"
        )
        output.parent.mkdir(parents=True, exist_ok=True)

        lote = None
        if not dry_run:
            lote = ReajusteLote(
                codigo=codigo,
                usuario=args.usuario,
                alcance=(
                    f"empresa={args.empresa or 'todas'}, "
                    f"desde={args.desde}, hasta={args.hasta}"
                ),
                estado="aplicado",
            )
            db.session.add(lote)
            db.session.flush()

        empresas = Empresa.query.order_by(Empresa.id)
        if args.empresa:
            empresas = empresas.filter(Empresa.id == args.empresa)
        empresas = empresas.all()

        total_excepciones = []
        with output.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                [
                    "empresa_id", "empresa", "viaje_id", "documento_id",
                    "tarifa", "estiva", "bruto", "retencion_pct",
                    "retencion", "comision_pct", "comision", "neto",
                    "abonos", "ajustes_previos", "pagado",
                    "ajuste_retencion", "ajuste_comision",
                    "saldo_antes", "saldo_despues", "accion", "excepcion",
                ]
            )
            for empresa in empresas:
                try:
                    total_excepciones.extend(
                        _procesar_empresa(
                            empresa, lote, args, writer, dry_run
                        )
                    )
                except Exception:
                    db.session.rollback()
                    raise

        if not dry_run:
            db.session.commit()
            print(
                f"Lote {codigo} aplicado: viajes={lote.total_viajes}, "
                f"CxC={lote.total_cxc}, retención={lote.total_retencion}, "
                f"comisión={lote.total_comision}"
            )
        else:
            print(f"Dry-run completado: {output}")
            print(f"Excepciones: {len(total_excepciones)}")
            for item in total_excepciones:
                print(f"  - {item}")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"ERROR: {error}", file=sys.stderr)
        raise
