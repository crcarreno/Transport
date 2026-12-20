"""Servicio de dominio para facturación electrónica SRI.

Genera XML, firma XAdES-BES, RIDE y persiste la trazabilidad local; además
gestiona el envío a recepción y la consulta de autorización del SRI.
"""

import os
import secrets
import shutil
import uuid
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP

from flask import current_app
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from sri_einvoice.ids import CONSUMIDOR_FINAL, validate_comprador_id
from sri_einvoice.models import (
    IVA_RATES,
    Comprador,
    Detalle,
    Emisor,
    Factura,
    Pago,
)
from sri_einvoice.soap import SriClient, SriSoapError, autorizacion_to_xml
from sri_einvoice.xades import SigningIdentity, sign_xml, verify_xml
from sri_einvoice.xmlbuild import build_factura_xml, to_bytes

from app.extensions import db
from app.logging_db import registrar_log
from app.models import (
    Documento,
    Empresa,
    SriConfiguracion,
    SriFactura,
    SriFacturaDetalle,
    SriSecuencia,
)
from app.sri_ride import render_ride
from app.sri_security import cifrar_password, descifrar_password

TWO = Decimal("0.01")
IVA_ALIAS = {"15": "4", "12": "2", "14": "3", "13": "10"}
AMBIENTES_SRI = ("1", "2")
MAX_SECUENCIAL = 999999999


def _q2(value):
    return Decimal(value or 0).quantize(TWO, rounding=ROUND_HALF_UP)


def normalizar_iva_codigo(value):
    codigo = str(value if value is not None else "0").strip()
    if codigo == "":
        codigo = "0"
    if codigo not in IVA_RATES and codigo in IVA_ALIAS:
        codigo = IVA_ALIAS[codigo]
    if codigo not in IVA_RATES:
        raise ValueError(f"Código de IVA no válido: {value!r}.")
    return codigo


def _as_bool(value):
    if isinstance(value, str):
        return value.strip().lower() in {
            "1",
            "true",
            "on",
            "yes",
            "si",
            "sí",
        }
    return bool(value)


# ---------------------------------------------------------------------------
# Configuración, rutas y certificado
# ---------------------------------------------------------------------------


def obtener_configuracion():
    return SriConfiguracion.query.order_by(SriConfiguracion.id.asc()).first()


def cliente_facturacion_default(config):
    """Devuelve la empresa compradora por defecto configurada, si es válida."""
    if config is None:
        return None
    empresa_id = getattr(config, "cliente_facturacion_default_id", None)
    if not empresa_id:
        return None
    empresa = db.session.get(Empresa, empresa_id)
    if empresa is None or not empresa.activo:
        return None
    if empresa.tipo not in ("cliente", "ambos"):
        return None
    return empresa


def configuracion_lista(config):
    return bool(
        config
        and config.activo
        and (config.ruc or "").strip()
        and (config.razon_social or "").strip()
        and config.certificado_path
        and config.certificado_password_encrypted
    )


def sri_folder():
    folder = current_app.config.get("SRI_FOLDER") or os.path.join(
        current_app.instance_path, "sri"
    )
    return os.path.abspath(folder)


def sri_cert_folder():
    folder = current_app.config.get("SRI_CERT_FOLDER") or os.path.join(
        sri_folder(), "certs"
    )
    return os.path.abspath(folder)


def guardar_ruta_relativa(abs_path, base_alterna):
    """Guarda la ruta relativa a instance; si es otra unidad, relativa a SRI."""
    abs_path = os.path.abspath(abs_path)
    try:
        rel = os.path.relpath(abs_path, os.path.abspath(current_app.instance_path))
        if not os.path.isabs(rel):
            return rel.replace(os.sep, "/")
    except ValueError:
        pass
    try:
        rel = os.path.relpath(abs_path, os.path.abspath(base_alterna))
        if not os.path.isabs(rel):
            return rel.replace(os.sep, "/")
    except ValueError:
        pass
    return os.path.basename(abs_path)


def _resolver_stored(stored, extra_bases):
    if not stored:
        return None
    if os.path.isabs(stored):
        return stored
    bases = [os.path.abspath(current_app.instance_path)] + [
        os.path.abspath(base) for base in extra_bases if base
    ]
    candidates = []
    for base in bases:
        candidates.append(os.path.join(base, stored))
    # Si la ruta guardada incluía "sri/" pero SRI_FOLDER apunta a otra carpeta.
    for base in bases:
        normalized = stored.replace("\\", "/")
        if normalized.startswith("sri/"):
            candidates.append(os.path.join(base, normalized[4:]))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return candidates[0]


def resolver_ruta_certificado(config):
    if not config or not config.certificado_path:
        return None
    return _resolver_stored(
        config.certificado_path,
        [current_app.config.get("SRI_CERT_FOLDER"), sri_cert_folder()],
    )


def resolver_ruta_factura(stored):
    if not stored:
        return None
    return _resolver_stored(
        stored, [current_app.config.get("SRI_FOLDER"), sri_folder()]
    )


def certificado_info(config):
    if not config or not config.certificado_path:
        return None
    path = resolver_ruta_certificado(config)
    stored = (config.certificado_path or "").replace("\\", "/")
    return {
        "filename": os.path.basename(stored),
        "path": config.certificado_path,
        "subject": config.certificado_subject,
        "expira": config.certificado_expira,
        "cargado_at": config.certificado_cargado_at,
        "existe": bool(path and os.path.isfile(path)),
    }


def guardar_certificado_config(config, data, password, extension):
    """Valida un .p12/.pfx, cifra su contraseña y guarda el archivo."""
    if not data:
        raise ValueError("El archivo del certificado está vacío.")
    try:
        identity = SigningIdentity.from_p12(data, password or "")
    except Exception as exc:
        raise ValueError(
            "No se pudo abrir el certificado. Verifique que sea un archivo "
            ".p12/.pfx válido y que la contraseña sea correcta."
        ) from exc

    # Cifra antes de escribir para no dejar archivos si falta SRI_CERT_KEY.
    token = cifrar_password(password or "")

    extension = (extension or "p12").lower().lstrip(".")
    if extension not in ("p12", "pfx"):
        raise ValueError("El certificado debe ser un archivo .p12 o .pfx.")
    folder = sri_cert_folder()
    os.makedirs(folder, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.{extension}"
    abs_path = os.path.join(folder, filename)
    try:
        with open(abs_path, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise ValueError("No se pudo guardar el certificado digital.") from exc

    cert = identity.certificate
    expira = getattr(cert, "not_valid_after_utc", None)
    if expira is not None:
        expira = expira.replace(tzinfo=None)
    else:
        expira = cert.not_valid_after

    config.certificado_path = guardar_ruta_relativa(abs_path, folder)
    config.certificado_password_encrypted = token
    config.certificado_subject = cert.subject.rfc4514_string()
    config.certificado_expira = expira
    config.certificado_cargado_at = datetime.utcnow()
    return config


# ---------------------------------------------------------------------------
# Validaciones y cálculo de líneas
# ---------------------------------------------------------------------------


def _resolver_comprador(empresa):
    if empresa is None or getattr(empresa, "id", None) is None:
        raise ValueError(
            "Debe seleccionar una empresa compradora válida para la factura."
        )
    tipo = (empresa.tipo_identificacion or "04").strip() or "04"
    identificacion = (empresa.ruc or "").strip()
    if tipo == "07" and not identificacion:
        identificacion = CONSUMIDOR_FINAL
    if not identificacion:
        raise ValueError(
            "El cliente no tiene RUC o identificación fiscal configurada."
        )
    try:
        validate_comprador_id(tipo, identificacion)
    except ValueError as exc:
        raise ValueError(
            f"Identificación fiscal del cliente no válida: {exc}"
        ) from exc
    razon_social = (empresa.razon_social or empresa.nombre or "").strip()
    if not razon_social:
        raise ValueError("El cliente no tiene razón social configurada.")
    return Comprador(
        tipo_identificacion=tipo,
        identificacion=identificacion,
        razon_social=razon_social,
        direccion=(empresa.direccion or "").strip() or None,
        email=(empresa.email or "").strip() or None,
    )


def _documentos_validos(empresa_servida, documentos):
    if empresa_servida is None or getattr(empresa_servida, "id", None) is None:
        raise ValueError("Debe seleccionar una empresa servida válida.")
    if not documentos:
        raise ValueError("Seleccione al menos una cuenta por cobrar para facturar.")

    docs = []
    seen = set()
    for item in documentos:
        if isinstance(item, Documento):
            documento = item
        elif isinstance(item, int):
            documento = db.session.get(Documento, item)
        else:
            documento = item
        if documento is None or getattr(documento, "id", None) is None:
            raise ValueError("Una de las cuentas por cobrar seleccionadas no existe.")
        if documento.id in seen:
            continue
        seen.add(documento.id)
        docs.append(documento)

    for documento in docs:
        if documento.empresa_id != empresa_servida.id:
            raise ValueError(
                "Todas las cuentas por cobrar deben pertenecer a la misma "
                "empresa servida."
            )
        if documento.tipo != "cobro":
            raise ValueError("Solo se pueden facturar cuentas por cobrar.")
        if documento.anulado:
            raise ValueError(
                f"La cuenta por cobrar #{documento.id} está anulada y no se puede facturar."
            )
        if documento.monto_total is None or documento.monto_total <= 0:
            raise ValueError(
                f"La cuenta por cobrar #{documento.id} debe tener un monto mayor que cero."
            )
    return docs


def _separar_iva(total, codigo, precio_incluye_iva):
    tarifa_pct = IVA_RATES[codigo]
    total = _q2(total)
    if tarifa_pct == 0:
        return total, Decimal("0.00"), total
    factor = Decimal("1") + tarifa_pct / Decimal("100")
    if precio_incluye_iva:
        base = _q2(total / factor)
        iva = _q2(base * tarifa_pct / Decimal("100"))
        for _ in range(4):
            diferencia = _q2(total - (base + iva))
            if diferencia == 0:
                break
            base = _q2(base + diferencia)
            iva = _q2(base * tarifa_pct / Decimal("100"))
        return base, iva, _q2(base + iva)
    base = total
    iva = _q2(base * tarifa_pct / Decimal("100"))
    return base, iva, _q2(base + iva)


def _descripcion_documento(
    documento, empresa_servida=None, empresa_facturacion=None
):
    descripcion_factura = (
        getattr(documento, "descripcion_factura", None) or ""
    ).strip()
    if descripcion_factura:
        return descripcion_factura[:300]

    concepto = (documento.concepto or "").strip()
    if concepto:
        base = concepto
    else:
        viaje = documento.viaje
        if viaje is not None:
            ruta = ""
            if viaje.ruta is not None:
                ruta = viaje.ruta.nombre or ""
            elif viaje.destino_texto:
                ruta = viaje.destino_texto
            partes = ["Servicio de transporte", f"Viaje #{viaje.id}"]
            if ruta:
                partes.append(ruta)
            base = " - ".join(partes)
        else:
            base = f"Servicio de transporte - Cuenta por cobrar #{documento.id}"

    servida_id = getattr(empresa_servida, "id", None)
    facturacion_id = getattr(empresa_facturacion, "id", None)
    if (
        servida_id is not None
        and facturacion_id is not None
        and servida_id != facturacion_id
    ):
        nombre = (
            (empresa_servida.razon_social or empresa_servida.nombre or "")
            .strip()
            or f"Empresa #{servida_id}"
        )
        sufijo = f" - Cliente final: {nombre}"
        if len(sufijo) >= 300:
            return sufijo[:300]
        return (base[: 300 - len(sufijo)].rstrip() + sufijo)[:300]
    return base[:300]


def _calcular_detalle(
    documento,
    codigo_iva,
    precio_incluye_iva,
    incluir_retencion_comision,
    empresa_servida=None,
    empresa_facturacion=None,
):
    viaje = documento.viaje
    neto = _q2(documento.monto_total)
    if documento.monto_bruto is not None:
        bruto = _q2(documento.monto_bruto)
    elif viaje is not None:
        bruto = _q2(
            (viaje.tarifa or 0)
            + (viaje.estiva_chofer or 0)
            + (viaje.estiba_ayudante or 0)
        )
    else:
        bruto = neto
    if viaje is not None:
        retencion = _q2(viaje.retencion_monto)
        comision = _q2(viaje.comision_monto)
    else:
        retencion = Decimal("0.00")
        comision = Decimal("0.00")

    base, iva, total = _separar_iva(neto, codigo_iva, precio_incluye_iva)
    tarifa_pct = IVA_RATES[codigo_iva]
    factor = Decimal("1") + tarifa_pct / Decimal("100")

    if _as_bool(incluir_retencion_comision):
        if bruto <= 0:
            bruto = neto
        bruto_linea = _q2(bruto / factor) if precio_incluye_iva else bruto
        if bruto_linea < base:
            bruto_linea = base
        descuento = _q2(bruto_linea - base)
        precio_unitario = bruto_linea
    else:
        descuento = Decimal("0.00")
        precio_unitario = base

    descripcion = _descripcion_documento(
        documento,
        empresa_servida=empresa_servida,
        empresa_facturacion=empresa_facturacion,
    )
    detalle_adicional = (
        getattr(documento, "detalle_adicional_factura", None) or ""
    ).strip()
    extra_detalle = {}
    if detalle_adicional:
        extra_detalle["detalles_adicionales"] = {
            "Detalle adicional": detalle_adicional[:300]
        }
    detalle_sri = Detalle(
        descripcion=descripcion,
        cantidad=Decimal("1"),
        precio_unitario=precio_unitario,
        descuento=descuento,
        codigo_principal=f"CXC-{documento.id}"[:25],
        iva_codigo_porcentaje=codigo_iva,
        **extra_detalle,
    )
    return {
        "documento": documento,
        "detalle_sri": detalle_sri,
        "descripcion": descripcion,
        "cantidad": Decimal("1"),
        "precio_unitario": precio_unitario,
        "bruto": bruto,
        "retencion_monto": retencion,
        "comision_monto": comision,
        "neto": neto,
        "iva_codigo_porcentaje": codigo_iva,
        "base_imponible": base,
        "iva": iva,
        "total": total,
    }


def _info_adicional(empresa_facturacion=None, empresa=None, comprador=None):
    """Campos de infoAdicional para facturas nuevas: solo Teléfono.

    El Email lo agrega automáticamente ``sri_einvoice.xmlbuild`` desde
    ``comprador.email`` (no se duplica aquí). No se incluyen referencias a
    CxC, viajes ni rutas.
    """
    info = {}
    telefono = ""
    for origen in (empresa_facturacion, empresa):
        if origen is None:
            continue
        telefono = (getattr(origen, "telefono", None) or "").strip()
        if telefono:
            break
    if telefono:
        info["Teléfono"] = telefono[:300]
    return info


def _resolver_pago(empresa, forma_pago, plazo, unidad_tiempo):
    forma = str(forma_pago or empresa.forma_pago_default or "01").strip()
    if forma and forma.isdigit() and len(forma) == 1:
        forma = forma.zfill(2)
    if forma not in {
        "01",
        "15",
        "16",
        "17",
        "18",
        "19",
        "20",
        "21",
    }:
        raise ValueError("Forma de pago SRI no válida.")

    if plazo in (None, ""):
        plazo_valor = empresa.plazo_default
    else:
        try:
            plazo_valor = int(str(plazo).strip())
        except (TypeError, ValueError) as exc:
            raise ValueError("El plazo de pago debe ser un número entero.") from exc
        if plazo_valor < 0:
            raise ValueError("El plazo de pago no puede ser negativo.")
    if plazo_valor == 0:
        plazo_valor = None

    unidad = unidad_tiempo
    if unidad in (None, ""):
        unidad = empresa.unidad_tiempo_default
    if unidad:
        unidad = str(unidad).strip().lower()
        if unidad.startswith("d"):
            unidad = "dias"
        elif unidad.startswith("m"):
            unidad = "meses"
        else:
            raise ValueError("Unidad de tiempo debe ser dias o meses.")
    if plazo_valor is not None and not unidad:
        unidad = "dias"
    if plazo_valor is None:
        unidad = unidad or None
    return forma, plazo_valor, unidad


# ---------------------------------------------------------------------------
# Secuencia por ambiente
# ---------------------------------------------------------------------------


def _validar_ambiente_sri(ambiente):
    valor = str(ambiente if ambiente is not None else "").strip()
    if valor not in AMBIENTES_SRI:
        raise ValueError(
            "El ambiente SRI debe ser 1 (pruebas) o 2 (producción)."
        )
    return valor


def _validar_estab_pto(estab, pto_emi):
    estab_txt = str(estab if estab is not None else "").strip()
    pto_txt = str(pto_emi if pto_emi is not None else "").strip()
    if (
        len(estab_txt) != 3
        or not estab_txt.isdigit()
        or len(pto_txt) != 3
        or not pto_txt.isdigit()
    ):
        raise ValueError(
            "El establecimiento y punto de emisión SRI deben tener 3 dígitos."
        )
    return estab_txt, pto_txt


def _max_secuencia_local(config_id, estab, pto_emi, ambiente):
    """Devuelve el mayor secuencial local (int) del ambiente; 0 si no hay."""
    if config_id is None:
        return 0
    fila = (
        db.session.query(SriFactura.secuencial)
        .filter(
            SriFactura.configuracion_id == config_id,
            SriFactura.estab == estab,
            SriFactura.pto_emi == pto_emi,
            SriFactura.ambiente == ambiente,
        )
        .order_by(SriFactura.secuencial.desc())
        .first()
    )
    if not fila:
        return 0
    try:
        return int(str(fila[0] or "").strip())
    except (TypeError, ValueError):
        return 0


def _ultima_factura_local(config_id, estab, pto_emi, ambiente):
    if config_id is None:
        return None
    factura = (
        SriFactura.query.filter_by(
            configuracion_id=config_id,
            estab=estab,
            pto_emi=pto_emi,
            ambiente=ambiente,
        )
        .order_by(SriFactura.secuencial.desc(), SriFactura.id.desc())
        .first()
    )
    if factura is None:
        return None
    return {
        "id": factura.id,
        "secuencial": factura.secuencial,
        "fecha_emision": (
            factura.fecha_emision.isoformat()
            if factura.fecha_emision
            else None
        ),
        "estado": factura.estado,
        "sri_estado": factura.sri_estado,
        "total": (
            float(factura.total) if factura.total is not None else None
        ),
    }


def estado_secuencia(config, ambiente, estab, pto_emi):
    """Calcula el estado de la secuencia sin modificar filas."""
    ambiente = _validar_ambiente_sri(ambiente)
    estab_txt = str(estab or "001").strip() or "001"
    pto_txt = str(pto_emi or "001").strip() or "001"

    if config is None or getattr(config, "id", None) is None:
        return {
            "ambiente": ambiente,
            "estab": estab_txt,
            "pto_emi": pto_txt,
            "ultimo_guardado": 0,
            "max_local": 0,
            "ultima_efectiva": 0,
            "proximo": 1,
            "proximo_secuencial": "000000001",
            "desactualizado": False,
            "ultima_factura": None,
            "sin_config": True,
        }

    fila = SriSecuencia.query.filter_by(
        configuracion_id=config.id,
        estab=estab_txt,
        pto_emi=pto_txt,
        ambiente=ambiente,
    ).first()
    ultimo_guardado = (
        int(fila.ultimo_secuencial or 0) if fila is not None else 0
    )
    max_local = _max_secuencia_local(
        config.id, estab_txt, pto_txt, ambiente
    )
    ultima_efectiva = max(ultimo_guardado, max_local)
    proximo = ultima_efectiva + 1
    if proximo > MAX_SECUENCIAL:
        raise ValueError(
            "La secuencia SRI alcanzó el máximo de 999999999; no hay "
            "secuenciales disponibles en este ambiente."
        )
    return {
        "ambiente": ambiente,
        "estab": estab_txt,
        "pto_emi": pto_txt,
        "ultimo_guardado": ultimo_guardado,
        "max_local": max_local,
        "ultima_efectiva": ultima_efectiva,
        "proximo": proximo,
        "proximo_secuencial": f"{proximo:09d}",
        "desactualizado": ultimo_guardado < max_local,
        "ultima_factura": _ultima_factura_local(
            config.id, estab_txt, pto_txt, ambiente
        ),
        "sin_config": False,
    }


def configurar_ultima_secuencia(
    config, ambiente, estab, pto_emi, ultima, usuario
):
    """Ajusta la última secuencia usada de un ambiente, sin retroceder."""
    if config is None or getattr(config, "id", None) is None:
        raise ValueError(
            "Guarde primero la configuración SRI antes de ajustar la secuencia."
        )
    ambiente = _validar_ambiente_sri(ambiente)
    estab_txt, pto_txt = _validar_estab_pto(estab, pto_emi)

    if isinstance(ultima, bool):
        raise ValueError(
            "La última secuencia debe ser un número entero entre 0 y 999999999."
        )
    try:
        valor = int(str(ultima).strip())
    except (TypeError, ValueError) as exc:
        raise ValueError(
            "La última secuencia debe ser un número entero entre 0 y 999999999."
        ) from exc
    if valor < 0 or valor > MAX_SECUENCIAL:
        raise ValueError(
            "La última secuencia debe estar entre 0 y 999999999."
        )

    max_local = _max_secuencia_local(
        config.id, estab_txt, pto_txt, ambiente
    )
    if valor < max_local:
        raise ValueError(
            "La última secuencia no puede ser menor a la secuencia local "
            f"máxima ya emitida en este ambiente ({max_local:09d})."
        )

    fila = (
        db.session.query(SriSecuencia)
        .filter_by(
            configuracion_id=config.id,
            estab=estab_txt,
            pto_emi=pto_txt,
            ambiente=ambiente,
        )
        .with_for_update()
        .first()
    )
    if fila is None:
        try:
            with db.session.begin_nested():
                fila = SriSecuencia(
                    configuracion_id=config.id,
                    estab=estab_txt,
                    pto_emi=pto_txt,
                    ambiente=ambiente,
                    ultimo_secuencial=0,
                )
                db.session.add(fila)
                db.session.flush()
        except IntegrityError:
            fila = (
                db.session.query(SriSecuencia)
                .filter_by(
                    configuracion_id=config.id,
                    estab=estab_txt,
                    pto_emi=pto_txt,
                    ambiente=ambiente,
                )
                .with_for_update()
                .one()
            )

    anterior = int(fila.ultimo_secuencial or 0)
    fila.ultimo_secuencial = valor
    try:
        db.session.commit()
    except SQLAlchemyError as exc:
        db.session.rollback()
        raise ValueError("No se pudo guardar la secuencia SRI.") from exc

    usuario_txt = getattr(usuario, "username", usuario)
    registrar_log(
        "INFO",
        (
            f"Secuencia SRI ajustada: ambiente={ambiente} estab={estab_txt} "
            f"pto_emi={pto_txt} anterior={anterior} nuevo={valor} "
            f"usuario={usuario_txt}"
        ),
        logger="sri",
        usuario=usuario_txt,
    )
    return estado_secuencia(config, ambiente, estab_txt, pto_txt)


# ---------------------------------------------------------------------------
# Generación idempotente
# ---------------------------------------------------------------------------


def _factura_existente(doc_ids):
    """Devuelve la factura que contiene exactamente estas CxC.

    Si hay una mezcla de CxC facturadas y no facturadas, lanza ValueError.
    """
    existentes = (
        db.session.query(SriFacturaDetalle)
        .filter(SriFacturaDetalle.documento_id.in_(doc_ids))
        .all()
    )
    if not existentes:
        return None
    factura_ids = {detalle.factura_id for detalle in existentes}
    if len(existentes) == len(doc_ids) and len(factura_ids) == 1:
        factura_existente = db.session.get(
            SriFactura, next(iter(factura_ids))
        )
        if factura_existente is not None:
            return factura_existente
    raise ValueError(
        "Algunas cuentas por cobrar ya fueron facturadas electrónicamente. "
        "Seleccione únicamente cuentas pendientes de facturar."
    )


def generar_factura(
    empresa,
    documentos,
    usuario,
    iva_codigo=None,
    incluir_retencion_comision=False,
    forma_pago=None,
    plazo=None,
    unidad_tiempo=None,
    empresa_servida=None,
):
    """Genera (o devuelve si ya existe) la factura SRI de una o varias CxC.

    ``empresa`` es el comprador de la factura (datos fiscales y condiciones de
    pago). ``empresa_servida`` es la dueña de las CxC; si se omite se usa la
    misma empresa por compatibilidad.
    """
    if empresa_servida is None:
        empresa_servida = empresa
    docs = _documentos_validos(empresa_servida, documentos)
    doc_ids = [documento.id for documento in docs]

    # Idempotencia: todas las CxC ya pertenecen a una misma factura.
    factura_existente = _factura_existente(doc_ids)
    if factura_existente is not None:
        return factura_existente

    config = obtener_configuracion()
    if config is None or not config.activo:
        raise ValueError(
            "La configuración SRI no está disponible. Configure los datos del "
            "emisor y cargue el certificado digital."
        )
    if not (config.ruc or "").strip() or not (config.razon_social or "").strip():
        raise ValueError(
            "Complete el RUC y la razón social del emisor en la configuración SRI."
        )
    if not config.certificado_path or not config.certificado_password_encrypted:
        raise ValueError(
            "Cargue el certificado digital .p12/.pfx antes de generar facturas."
        )
    cert_path = resolver_ruta_certificado(config)
    if not cert_path or not os.path.isfile(cert_path):
        raise ValueError(
            "No se encontró el archivo del certificado digital configurado. "
            "Vuelva a cargarlo en la configuración SRI."
        )

    comprador = _resolver_comprador(empresa)
    iva_comprador = (getattr(empresa, "iva_codigo_porcentaje", None) or "").strip()
    codigo_iva = normalizar_iva_codigo(
        iva_codigo
        if iva_codigo not in (None, "")
        else (
            iva_comprador
            or (config.iva_codigo_porcentaje or "0")
        )
    )
    incluir_descuentos = _as_bool(incluir_retencion_comision)
    forma, plazo_valor, unidad = _resolver_pago(
        empresa, forma_pago, plazo, unidad_tiempo
    )

    ambiente = str(config.ambiente or "1").strip()
    if ambiente not in ("1", "2"):
        raise ValueError("El ambiente SRI debe ser 1 (pruebas) o 2 (producción).")
    version = (config.version or "2.1.0").strip()
    estab = str(config.estab or "001").strip()
    pto_emi = str(config.pto_emi or "001").strip()
    if (
        len(estab) != 3
        or not estab.isdigit()
        or len(pto_emi) != 3
        or not pto_emi.isdigit()
    ):
        raise ValueError(
            "El establecimiento y punto de emisión SRI deben tener 3 dígitos."
        )

    lineas = [
        _calcular_detalle(
            documento,
            codigo_iva,
            bool(empresa.precio_incluye_iva),
            incluir_descuentos,
            empresa_servida=empresa_servida,
            empresa_facturacion=empresa,
        )
        for documento in docs
    ]
    detalles_sri = [linea["detalle_sri"] for linea in lineas]
    subtotal = _q2(sum((linea["base_imponible"] for linea in lineas), Decimal("0")))
    iva_total = _q2(sum((linea["iva"] for linea in lineas), Decimal("0")))
    total = _q2(subtotal + iva_total)

    emisor = Emisor(
        ruc=(config.ruc or "").strip(),
        razon_social=(config.razon_social or "").strip(),
        dir_matriz=(config.dir_matriz or config.dir_establecimiento or "").strip(),
        nombre_comercial=(config.nombre_comercial or "").strip() or None,
        dir_establecimiento=(
            config.dir_establecimiento or config.dir_matriz or ""
        ).strip()
        or None,
        obligado_contabilidad=(
            (config.obligado_contabilidad or "NO").strip().upper()
            if (config.obligado_contabilidad or "NO").strip().upper()
            in ("SI", "NO")
            else "NO"
        ),
        contribuyente_especial=(config.contribuyente_especial or "").strip() or None,
        contribuyente_rimpe=(config.contribuyente_rimpe or "").strip() or None,
        agente_retencion=(config.agente_retencion or "").strip() or None,
    )
    if not emisor.dir_matriz:
        raise ValueError("Configure la dirección matriz del emisor SRI.")

    pago_sri = Pago(
        forma_pago=forma,
        total=total,
        plazo=Decimal(plazo_valor) if plazo_valor is not None else None,
        unidad_tiempo=unidad if plazo_valor is not None else None,
    )
    fecha_emision = date.today()
    codigo_numerico = f"{secrets.randbelow(10**8):08d}"

    password = descifrar_password(config.certificado_password_encrypted)
    try:
        with open(cert_path, "rb") as handle:
            p12_bytes = handle.read()
        identity = SigningIdentity.from_p12(p12_bytes, password)
    except Exception as exc:
        raise ValueError(
            "No se pudo cargar el certificado digital para firmar. Verifique "
            "el archivo y la contraseña en la configuración SRI."
        ) from exc

    usuario_txt = getattr(usuario, "username", usuario)
    usuario_txt = str(usuario_txt) if usuario_txt is not None else None

    carpeta_factura = None
    try:
        secuencia = (
            db.session.query(SriSecuencia)
            .filter_by(
                configuracion_id=config.id,
                estab=estab,
                pto_emi=pto_emi,
                ambiente=ambiente,
            )
            .with_for_update()
            .first()
        )
        if secuencia is None:
            try:
                with db.session.begin_nested():
                    secuencia = SriSecuencia(
                        configuracion_id=config.id,
                        estab=estab,
                        pto_emi=pto_emi,
                        ambiente=ambiente,
                        ultimo_secuencial=0,
                    )
                    db.session.add(secuencia)
                    db.session.flush()
            except IntegrityError:
                secuencia = (
                    db.session.query(SriSecuencia)
                    .filter_by(
                        configuracion_id=config.id,
                        estab=estab,
                        pto_emi=pto_emi,
                        ambiente=ambiente,
                    )
                    .with_for_update()
                    .one()
                )
        # Revalidar después de obtener el bloqueo: otra petición pudo haber
        # terminado de facturar las mismas CxC mientras esperábamos el lock.
        factura_existente = _factura_existente(doc_ids)
        if factura_existente is not None:
            return factura_existente

        max_local = _max_secuencia_local(
            config.id, estab, pto_emi, ambiente
        )
        actual = int(secuencia.ultimo_secuencial or 0)
        if actual < max_local:
            actual = max_local
        if actual >= MAX_SECUENCIAL:
            raise ValueError(
                "La secuencia SRI alcanzó el máximo de 999999999; no hay "
                "secuenciales disponibles en este ambiente."
            )
        secuencia.ultimo_secuencial = actual + 1
        secuencial = f"{secuencia.ultimo_secuencial:09d}"
        db.session.flush()

        try:
            factura_sri = Factura(
                emisor=emisor,
                comprador=comprador,
                fecha_emision=fecha_emision,
                estab=estab,
                pto_emi=pto_emi,
                secuencial=secuencial,
                detalles=detalles_sri,
                ambiente=ambiente,
                version=version,
                codigo_numerico=codigo_numerico,
                pagos=[pago_sri],
                info_adicional=_info_adicional(
                    empresa_facturacion=empresa,
                    empresa=empresa_servida,
                    comprador=comprador,
                ),
            )
        except ValueError as exc:
            raise ValueError(f"No se pudo construir la factura: {exc}") from exc

        if _q2(factura_sri.importe_total) != total:
            raise ValueError("Los totales de la factura no coinciden con las líneas.")

        factura_obj = SriFactura(
            configuracion_id=config.id,
            empresa_id=empresa_servida.id,
            empresa_facturacion_id=empresa.id,
            usuario=usuario_txt,
            fecha_emision=fecha_emision,
            ambiente=ambiente,
            version=version,
            estab=estab,
            pto_emi=pto_emi,
            secuencial=secuencial,
            codigo_numerico=codigo_numerico,
            clave_acceso=factura_sri.clave_acceso,
            estado="firmada",
            subtotal=subtotal,
            iva=iva_total,
            total=total,
            moneda="DOLAR",
            forma_pago=forma,
            plazo=plazo_valor,
            unidad_tiempo=unidad,
            incluir_retencion_comision=incluir_descuentos,
            error=None,
        )
        db.session.add(factura_obj)
        db.session.flush()

        for linea in lineas:
            documento = linea["documento"]
            db.session.add(
                SriFacturaDetalle(
                    factura_id=factura_obj.id,
                    documento_id=documento.id,
                    descripcion=linea["descripcion"],
                    cantidad=linea["cantidad"],
                    precio_unitario=linea["precio_unitario"],
                    bruto=linea["bruto"],
                    retencion_monto=linea["retencion_monto"],
                    comision_monto=linea["comision_monto"],
                    neto=linea["neto"],
                    iva_codigo_porcentaje=linea["iva_codigo_porcentaje"],
                    base_imponible=linea["base_imponible"],
                    iva=linea["iva"],
                    total=linea["total"],
                )
            )

        xml_bytes = to_bytes(build_factura_xml(factura_sri))
        try:
            xml_firmado = sign_xml(xml_bytes, identity)
            verificacion = verify_xml(xml_firmado)
            if not verificacion.valid:
                raise ValueError(
                    "La firma del XML no es válida: "
                    + "; ".join(verificacion.errors)
                )
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(
                "No se pudo firmar el XML de la factura electrónica."
            ) from exc

        carpeta_factura = os.path.join(
            sri_folder(), "facturas", str(factura_obj.id)
        )
        os.makedirs(carpeta_factura, exist_ok=True)
        xml_abs = os.path.join(carpeta_factura, "factura.xml")
        xml_firmado_abs = os.path.join(carpeta_factura, "factura.firmada.xml")
        ride_abs = os.path.join(carpeta_factura, "ride.pdf")
        try:
            with open(xml_abs, "wb") as handle:
                handle.write(xml_bytes)
            with open(xml_firmado_abs, "wb") as handle:
                handle.write(xml_firmado)
            render_ride(xml_firmado, ride_abs)
        except Exception as exc:
            raise ValueError(
                "No se pudieron generar los archivos XML/RIDE de la factura."
            ) from exc

        factura_obj.xml_path = guardar_ruta_relativa(xml_abs, sri_folder())
        factura_obj.xml_firmado_path = guardar_ruta_relativa(
            xml_firmado_abs, sri_folder()
        )
        factura_obj.ride_path = guardar_ruta_relativa(ride_abs, sri_folder())
        db.session.commit()
    except Exception as exc:
        db.session.rollback()
        if carpeta_factura:
            shutil.rmtree(carpeta_factura, ignore_errors=True)
        if isinstance(exc, ValueError):
            raise
        current_app.logger.exception("Error generando factura electrónica SRI")
        raise ValueError(
            "No se pudo guardar la factura electrónica. Intente nuevamente."
        ) from exc

    return factura_obj


# ---------------------------------------------------------------------------
# Envío a recepción y consulta de autorización SRI
# ---------------------------------------------------------------------------


def _cliente_sri(config, permitir_produccion=False):
    """Construye el cliente SOAP del SRI respetando el bloqueo de producción."""
    if config is None:
        raise ValueError("La configuración SRI no está disponible.")
    ambiente = str(config.ambiente or "1").strip()
    if ambiente not in ("1", "2"):
        raise ValueError("El ambiente SRI debe ser 1 (pruebas) o 2 (producción).")
    if ambiente == "2":
        habilitado = _as_bool(
            current_app.config.get("SRI_PERMITIR_PRODUCCION", False)
        )
        confirmado = _as_bool(permitir_produccion)
        if not (habilitado and confirmado):
            raise ValueError(
                "Envío a producción bloqueado. Habilite SRI_PERMITIR_PRODUCCION "
                "y confirme la operación."
            )
        return SriClient("produccion")
    return SriClient("pruebas")


def formatear_mensajes(mensajes):
    """Concatena los mensajes de recepción/autorización del SRI."""
    if not mensajes:
        return ""
    if isinstance(mensajes, bytes):
        return mensajes.decode("utf-8", errors="replace")
    if isinstance(mensajes, str):
        return mensajes
    return "\n".join(str(mensaje) for mensaje in mensajes if mensaje is not None)


def _combinar_mensaje(base, extra):
    base = (base or "").strip()
    extra = (extra or "").strip()
    if not base:
        return extra or None
    if not extra:
        return base
    return f"{base}\n{extra}"


def _carpeta_factura(factura):
    return os.path.join(sri_folder(), "facturas", str(factura.id))


def _guardar_autorizacion_xml(factura, autorizacion):
    """Guarda autorizacion.xml y devuelve el XML generado (o None si falla)."""
    try:
        aut_xml = autorizacion_to_xml(autorizacion)
        carpeta = _carpeta_factura(factura)
        os.makedirs(carpeta, exist_ok=True)
        aut_abs = os.path.join(carpeta, "autorizacion.xml")
        with open(aut_abs, "wb") as handle:
            handle.write(aut_xml)
        factura.autorizacion_path = guardar_ruta_relativa(aut_abs, sri_folder())
        return aut_xml
    except Exception:
        current_app.logger.exception(
            "No se pudo guardar autorizacion.xml de la factura SRI %s",
            getattr(factura, "id", None),
        )
        return None


def _regenerar_ride_autorizacion(factura, aut_xml):
    """Regenera ride.pdf a partir del XML de autorización."""
    try:
        carpeta = _carpeta_factura(factura)
        os.makedirs(carpeta, exist_ok=True)
        ride_abs = os.path.join(carpeta, "ride.pdf")
        render_ride(aut_xml, ride_abs)
        factura.ride_path = guardar_ruta_relativa(ride_abs, sri_folder())
        return None
    except Exception as exc:
        current_app.logger.exception(
            "No se pudo regenerar el RIDE de la factura SRI %s",
            getattr(factura, "id", None),
        )
        return f"No se pudo regenerar el RIDE con la autorización: {exc}"


def _texto_autorizacion(valor, max_len):
    if valor is None:
        return None
    texto = str(valor).strip()
    if not texto:
        return None
    return texto[:max_len]


def _procesar_respuesta_autorizacion(factura, respuesta):
    """Aplica al modelo la respuesta de autorización y confirma la sesión."""
    autorizaciones = list(getattr(respuesta, "autorizaciones", None) or [])
    aut_autorizada = next(
        (
            aut
            for aut in autorizaciones
            if str(aut.estado or "").strip().upper() == "AUTORIZADO"
        ),
        None,
    )
    aut_no_autorizada = next(
        (
            aut
            for aut in autorizaciones
            if str(aut.estado or "").strip().upper() == "NO AUTORIZADO"
        ),
        None,
    )
    aut_en_proceso = next(
        (
            aut
            for aut in autorizaciones
            if str(aut.estado or "").strip().upper() == "EN PROCESO"
        ),
        None,
    )

    estado_actual = str(factura.sri_estado or "firmada").strip().lower()

    if aut_autorizada is not None:
        aut = aut_autorizada
        factura.numero_autorizacion = _texto_autorizacion(
            aut.numero_autorizacion, 60
        )
        factura.fecha_autorizacion = _texto_autorizacion(
            aut.fecha_autorizacion, 40
        )
        factura.sri_estado = "autorizada"
        mensaje = formatear_mensajes(aut.mensajes) or None
        aut_xml = _guardar_autorizacion_xml(factura, aut)
        if aut_xml is not None:
            error_ride = _regenerar_ride_autorizacion(factura, aut_xml)
            mensaje = _combinar_mensaje(mensaje, error_ride)
        else:
            mensaje = _combinar_mensaje(
                mensaje,
                "No se pudo guardar el XML de autorización de la factura.",
            )
        factura.sri_mensaje = mensaje
        db.session.commit()
        return factura

    if aut_no_autorizada is not None:
        aut = aut_no_autorizada
        factura.numero_autorizacion = _texto_autorizacion(
            aut.numero_autorizacion, 60
        )
        factura.fecha_autorizacion = _texto_autorizacion(
            aut.fecha_autorizacion, 40
        )
        factura.sri_estado = "no_autorizada"
        mensaje = (
            formatear_mensajes(aut.mensajes)
            or "El SRI no autorizó la factura."
        )
        aut_xml = _guardar_autorizacion_xml(factura, aut)
        if aut_xml is None:
            mensaje = _combinar_mensaje(
                mensaje,
                "No se pudo guardar el XML de autorización de la factura.",
            )
        factura.sri_mensaje = mensaje
        db.session.commit()
        return factura

    if aut_en_proceso is not None:
        mensaje = formatear_mensajes(aut_en_proceso.mensajes) or None
        if estado_actual in ("recibida", "en_proceso", "error"):
            factura.sri_estado = "en_proceso"
        if mensaje:
            factura.sri_mensaje = mensaje
        elif estado_actual == "error":
            factura.sri_mensaje = factura.sri_mensaje or (
                "Autorización en proceso en el SRI."
            )
        else:
            factura.sri_mensaje = (
                factura.sri_mensaje or "Autorización en proceso en el SRI."
            )
        db.session.commit()
        return factura

    # Sin autorizaciones o con estados no concluyentes.
    mensajes = []
    for aut in autorizaciones:
        mensajes.extend(aut.mensajes or [])
    mensaje = formatear_mensajes(mensajes) or None
    if estado_actual in ("recibida", "en_proceso"):
        factura.sri_estado = "en_proceso"
        factura.sri_mensaje = (
            mensaje or "Autorización en proceso en el SRI."
        )
    elif estado_actual == "error":
        # Mantener el error para permitir el reenvío controlado.
        if mensaje:
            factura.sri_mensaje = mensaje
    else:
        if mensaje:
            factura.sri_mensaje = mensaje
    db.session.commit()
    return factura


def enviar_factura(factura, usuario, permitir_produccion=False):
    """Envía una factura firmada a recepción del SRI.

    Idempotente: no reenvía facturas autorizadas, recibidas ni en proceso.
    Devuelve la factura con el estado actualizado. En errores de red/SOAP
    persiste ``sri_estado='error'`` y lanza ``ValueError`` controlado.
    """
    if factura is None:
        raise ValueError("La factura SRI no existe.")

    estado = str(factura.sri_estado or "firmada").strip().lower()
    if estado in ("autorizada", "recibida", "en_proceso"):
        return factura
    if estado in ("devuelta", "no_autorizada"):
        raise ValueError(
            f"La factura está en estado '{estado}' y no se reenvía "
            "automáticamente. Revise los mensajes y el comprobante antes de "
            "emitir uno nuevo."
        )
    if estado not in ("firmada", "error"):
        raise ValueError(f"Estado SRI no válido para envío: {estado}.")

    config = obtener_configuracion()
    if config is None or not config.activo:
        raise ValueError(
            "La configuración SRI no está disponible o está inactiva."
        )

    client = _cliente_sri(
        config, permitir_produccion=permitir_produccion
    )

    if estado == "error":
        # Antes de reenviar, verificar si el SRI ya recibió/autorizó el
        # comprobante para evitar duplicados.
        factura = consultar_autorizacion(
            factura, permitir_produccion=permitir_produccion, client=client
        )
        if str(factura.sri_estado or "").strip().lower() != "error":
            return factura

    xml_firmado_path = resolver_ruta_factura(factura.xml_firmado_path)
    if not xml_firmado_path or not os.path.isfile(xml_firmado_path):
        raise ValueError(
            "No se encontró el XML firmado de la factura. Genere nuevamente "
            "la factura antes de enviarla al SRI."
        )
    try:
        with open(xml_firmado_path, "rb") as handle:
            xml_firmado = handle.read()
    except OSError as exc:
        raise ValueError(
            "No se pudo leer el XML firmado de la factura."
        ) from exc

    factura.ultimo_intento_at = datetime.utcnow()
    factura.intentos_envio = (factura.intentos_envio or 0) + 1
    db.session.commit()

    usuario_txt = getattr(usuario, "username", usuario)
    current_app.logger.info(
        "Enviando factura SRI id=%s clave=%s usuario=%s ambiente=%s intento=%s",
        factura.id,
        factura.clave_acceso,
        usuario_txt,
        factura.ambiente,
        factura.intentos_envio,
    )

    try:
        respuesta = client.enviar(xml_firmado)
    except Exception as exc:
        factura.sri_estado = "error"
        factura.sri_mensaje = f"Error de comunicación con el SRI: {exc}"
        db.session.commit()
        current_app.logger.warning(
            "Error enviando factura SRI id=%s: %s", factura.id, exc
        )
        raise ValueError(
            "No se pudo enviar la factura al SRI. Se registró el error para "
            "reintentar."
        ) from exc

    estado_recepcion = str(getattr(respuesta, "estado", "") or "").strip().upper()
    mensajes_recepcion = formatear_mensajes(
        getattr(respuesta, "mensajes", None)
    )

    if estado_recepcion == "DEVUELTA":
        factura.sri_estado = "devuelta"
        factura.sri_mensaje = (
            mensajes_recepcion or "Recepción devuelta por el SRI."
        )
        db.session.commit()
        return factura

    if estado_recepcion != "RECIBIDA":
        factura.sri_estado = "error"
        factura.sri_mensaje = _combinar_mensaje(
            mensajes_recepcion,
            f"Respuesta de recepción SRI no reconocida: {estado_recepcion or 'vacía'}.",
        )
        db.session.commit()
        raise ValueError(
            "El SRI devolvió una respuesta de recepción no reconocida. "
            "Revise el mensaje registrado."
        )

    factura.sri_estado = "recibida"
    factura.enviada_at = datetime.utcnow()
    factura.sri_mensaje = mensajes_recepcion or None
    db.session.commit()

    # Una sola consulta de autorización inmediata, sin polling largo.
    try:
        respuesta_autorizacion = client.autorizar(factura.clave_acceso)
    except Exception as exc:
        factura.sri_mensaje = _combinar_mensaje(
            factura.sri_mensaje,
            f"Error al consultar autorización en el SRI: {exc}",
        )
        db.session.commit()
        current_app.logger.warning(
            "Error consultando autorización SRI id=%s: %s", factura.id, exc
        )
        return factura

    return _procesar_respuesta_autorizacion(
        factura, respuesta_autorizacion
    )


def consultar_autorizacion(factura, permitir_produccion=False, client=None):
    """Consulta la autorización de una factura ya enviada al SRI.

    Solo consulta en estados recibida, en_proceso o error. Los estados
    terminales se devuelven sin llamada de red. No envía comprobantes.
    """
    if factura is None:
        raise ValueError("La factura SRI no existe.")

    estado = str(factura.sri_estado or "firmada").strip().lower()
    if estado in ("autorizada", "no_autorizada", "devuelta"):
        return factura
    if estado not in ("recibida", "en_proceso", "error"):
        raise ValueError(
            "Solo se puede consultar la autorización de facturas enviadas al SRI."
        )
    if not factura.clave_acceso:
        raise ValueError("La factura no tiene clave de acceso configurada.")

    if client is None:
        config = obtener_configuracion()
        if config is None or not config.activo:
            raise ValueError(
                "La configuración SRI no está disponible o está inactiva."
            )
        client = _cliente_sri(
            config, permitir_produccion=permitir_produccion
        )

    try:
        respuesta = client.autorizar(factura.clave_acceso)
    except Exception as exc:
        # No perder el estado recibida/en_proceso/error ante fallos de red.
        factura.sri_mensaje = f"Error al consultar autorización en el SRI: {exc}"
        db.session.commit()
        current_app.logger.warning(
            "Error consultando autorización SRI id=%s: %s", factura.id, exc
        )
        raise ValueError(
            "No se pudo consultar la autorización en el SRI. Se conservó el "
            "estado actual de la factura."
        ) from exc

    return _procesar_respuesta_autorizacion(factura, respuesta)
