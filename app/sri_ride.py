"""Renderer propio del RIDE (Representación Impresa del Documento Electrónico).

Adaptado de ``sri_einvoice.ride.render_ride`` para no modificar la librería
instalada en ``site-packages``. Mantiene la firma
``render_ride(xml: bytes, out_path: str) -> str`` y genera el PDF con
ReportLab a partir del XML de factura o del XML de autorización del SRI.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from xml.sax.saxutils import escape

from lxml import etree

AMBIENTES = {"1": "PRUEBAS", "2": "PRODUCCION"}
EMISION = {"1": "NORMAL", "2": "INDISPONIBILIDAD"}
IVA_LABEL = {
    "0": "IVA 0%",
    "2": "IVA 12%",
    "3": "IVA 14%",
    "4": "IVA 15%",
    "5": "IVA 5%",
    "6": "No objeto de IVA",
    "7": "Exento de IVA",
    "8": "IVA diferenciado",
    "10": "IVA 13%",
}
FORMA_PAGO = {
    "01": "SIN UTILIZACION DEL SISTEMA FINANCIERO",
    "15": "COMPENSACION DE DEUDAS",
    "16": "TARJETA DE DEBITO",
    "17": "DINERO ELECTRONICO",
    "18": "TARJETA PREPAGO",
    "19": "TARJETA DE CREDITO",
    "20": "OTROS CON UTILIZACION DEL SISTEMA FINANCIERO",
    "21": "ENDOSO DE TITULOS",
}

_TELEFONO_CAMPOS = {"telefono": "Teléfono"}
_EMAIL_CAMPOS = {"email": "Email"}


@dataclass
class RideData:
    factura: etree._Element
    numero_autorizacion: str | None = None
    fecha_autorizacion: str | None = None
    extra: dict[str, str] = field(default_factory=dict)


def load_ride_data(xml: bytes) -> RideData:
    parser = etree.XMLParser(
        resolve_entities=False, no_network=True, strip_cdata=False
    )
    root = etree.fromstring(xml, parser)
    if root.tag == "autorizacion":
        comp = root.findtext("comprobante") or ""
        inner = etree.fromstring(comp.strip().encode(), parser)
        return RideData(
            inner,
            root.findtext("numeroAutorizacion"),
            root.findtext("fechaAutorizacion"),
        )
    if root.tag != "factura":
        raise ValueError(
            f"expected <factura> or <autorizacion>, got <{root.tag}>"
        )
    return RideData(root)


def formatear_fecha_autorizacion(valor) -> str:
    """Formatea la fecha de autorización ISO como ``dd/mm/yyyy hh:mm:ss``.

    Conserva la hora local tal como viene en el texto (no convierte zona
    horaria). Vacío/None devuelve ``PENDIENTE``; si no se puede parsear,
    devuelve el texto original.
    """
    if valor is None:
        return "PENDIENTE"
    texto = str(valor).strip()
    if not texto:
        return "PENDIENTE"
    candidato = texto
    if candidato.endswith(("Z", "z")):
        candidato = candidato[:-1] + "+00:00"
    try:
        fecha = datetime.fromisoformat(candidato)
    except (TypeError, ValueError):
        return texto
    return fecha.strftime("%d/%m/%Y %H:%M:%S")


def extraer_detalle_adicional(detalle: etree._Element | None) -> str:
    """Concatena los valores de ``detallesAdicionales/detAdicional`` con ``; ``."""
    if detalle is None:
        return ""
    valores = []
    for nodo in detalle.findall("detallesAdicionales/detAdicional"):
        valor = nodo.get("valor")
        if valor is None:
            valor = nodo.text or ""
        valor = str(valor).strip()
        if valor:
            valores.append(valor)
    return "; ".join(valores)


def _normalizar_nombre_campo(nombre) -> str:
    texto = unicodedata.normalize("NFKD", str(nombre or ""))
    texto = "".join(c for c in texto if not unicodedata.combining(c))
    texto = texto.strip().lower()
    return re.sub(r"[^a-z0-9]", "", texto)


def extraer_info_adicional(factura: etree._Element) -> dict[str, str]:
    """Devuelve solo Teléfono y Email presentes en ``infoAdicional``.

    Normaliza los nombres sin acentos/mayúsculas y acepta ``Teléfono``/
    ``Telefono`` y ``Email``/``E-mail``. Oculta cualquier otro campo (como
    ``CxC #...``) aunque venga en el XML.
    """
    datos: dict[str, str] = {}
    for campo in factura.iterfind("infoAdicional/campoAdicional"):
        nombre = _normalizar_nombre_campo(campo.get("nombre"))
        etiqueta = _TELEFONO_CAMPOS.get(nombre) or _EMAIL_CAMPOS.get(nombre)
        if etiqueta is None or etiqueta in datos:
            continue
        valor = (campo.text or "").strip()
        if valor:
            datos[etiqueta] = valor
    return datos


def render_ride(xml: bytes, out_path: str) -> str:
    try:
        from reportlab.graphics.barcode import code128
        from reportlab.lib import colors
        from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
        from reportlab.lib.pagesizes import A4
        from reportlab.lib.styles import getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.platypus import (
            Paragraph,
            SimpleDocTemplate,
            Spacer,
            Table,
            TableStyle,
        )
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError(
            "RIDE necesita reportlab instalado para generar el PDF."
        ) from exc

    data = load_ride_data(xml)
    f = data.factura
    it = f.find("infoTributaria")
    inf = f.find("infoFactura")
    g = lambda el, tag: (el.findtext(tag) or "") if el is not None else ""  # noqa: E731

    styles = getSampleStyleSheet()
    base = styles["BodyText"]
    small = base.clone("ride_small", fontSize=8, leading=10)
    bold = base.clone(
        "ride_bold", fontSize=9, leading=11, fontName="Helvetica-Bold"
    )
    small_left = small.clone("ride_small_left", alignment=TA_LEFT)
    small_center = small.clone("ride_small_center", alignment=TA_CENTER)
    small_right = small.clone("ride_small_right", alignment=TA_RIGHT)
    bold_center = bold.clone("ride_bold_center", alignment=TA_CENTER)
    # escape: reportlab interpreta el texto de Paragraph como markup.
    P = lambda t, s=small: Paragraph(escape(str(t)), s)  # noqa: E731

    clave = g(it, "claveAcceso")
    numero = (
        f"{g(it, 'estab')}-{g(it, 'ptoEmi')}-{g(it, 'secuencial')}"
    )

    left = [
        P(g(it, "razonSocial"), bold),
        P(g(it, "nombreComercial")),
        P(f"Dirección Matriz: {g(it, 'dirMatriz')}"),
        P(
            "Dirección Establecimiento: "
            f"{g(inf, 'dirEstablecimiento')}"
        ),
        P(
            "Obligado a llevar contabilidad: "
            f"{g(inf, 'obligadoContabilidad') or 'NO'}"
        ),
    ]
    if g(it, "contribuyenteRimpe"):
        left.append(P(g(it, "contribuyenteRimpe")))
    if g(it, "agenteRetencion"):
        left.append(
            P(
                "Agente de Retención Resolución No. "
                f"{g(it, 'agenteRetencion')}"
            )
        )

    barcode = code128.Code128(clave, barHeight=12 * mm, barWidth=0.62)
    barcode.hAlign = "CENTER"
    # Tabla anidada para centrar el código de barras en la columna derecha.
    barcode_tabla = Table(
        [[barcode]], colWidths=[95 * mm - 12], hAlign="CENTER"
    )
    barcode_tabla.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    fecha_autorizacion = formatear_fecha_autorizacion(data.fecha_autorizacion)
    right = [
        P(f"R.U.C.: {g(it, 'ruc')}", bold),
        P("FACTURA", bold),
        P(f"No. {numero}"),
        P("NÚMERO DE AUTORIZACIÓN:"),
        P(data.numero_autorizacion or clave),
        P(f"FECHA Y HORA DE AUTORIZACIÓN: {fecha_autorizacion}"),
        P(
            "AMBIENTE: "
            f"{AMBIENTES.get(g(it, 'ambiente'), g(it, 'ambiente'))}"
        ),
        P(
            "EMISIÓN: "
            f"{EMISION.get(g(it, 'tipoEmision'), g(it, 'tipoEmision'))}"
        ),
        P("CLAVE DE ACCESO:", small_center),
        barcode_tabla,
        P(clave, small_center),
    ]
    header = Table([[left, right]], colWidths=[85 * mm, 95 * mm])
    header.setStyle(
        TableStyle(
            [
                ("BOX", (0, 0), (0, 0), 0.5, colors.black),
                ("BOX", (1, 0), (1, 0), 0.5, colors.black),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )

    buyer = Table(
        [
            [
                P(f"Razón Social / Nombres: {g(inf, 'razonSocialComprador')}"),
                P(f"Identificación: {g(inf, 'identificacionComprador')}"),
            ],
            [
                P(f"Fecha Emisión: {g(inf, 'fechaEmision')}"),
                P(f"Guía de Remisión: {g(inf, 'guiaRemision')}"),
            ],
            [P(f"Dirección: {g(inf, 'direccionComprador')}"), ""],
        ],
        colWidths=[110 * mm, 70 * mm],
    )
    buyer.setStyle(
        TableStyle([("BOX", (0, 0), (-1, -1), 0.5, colors.black)])
    )

    headers = (
        "Cod.",
        "Cant.",
        "Descripción",
        "Detalle adicional",
        "P. Unit.",
        "Desc.",
        "P. Total",
    )
    rows = [[P(h, bold_center) for h in headers]]
    for d in f.iterfind("detalles/detalle"):
        rows.append(
            [
                P(g(d, "codigoPrincipal"), small_center),
                P(g(d, "cantidad"), small_center),
                P(g(d, "descripcion"), small_left),
                P(extraer_detalle_adicional(d), small_left),
                P(g(d, "precioUnitario"), small_right),
                P(g(d, "descuento"), small_right),
                P(g(d, "precioTotalSinImpuesto"), small_right),
            ]
        )
    det = Table(
        rows,
        colWidths=[
            18 * mm,
            14 * mm,
            53 * mm,
            35 * mm,
            20 * mm,
            16 * mm,
            24 * mm,
        ],
        repeatRows=1,
    )
    det.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#eeeeee")),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ]
        )
    )

    totals = [["SUBTOTAL SIN IMPUESTOS", g(inf, "totalSinImpuestos")]]
    for ti in inf.iterfind("totalConImpuestos/totalImpuesto"):
        label = IVA_LABEL.get(
            g(ti, "codigoPorcentaje"), f"Impuesto {g(ti, 'codigo')}"
        )
        totals.append([f"SUBTOTAL {label}", g(ti, "baseImponible")])
        if g(ti, "valor") not in ("", "0.00"):
            totals.append([label, g(ti, "valor")])
    totals += [
        ["TOTAL DESCUENTO", g(inf, "totalDescuento")],
        ["PROPINA", g(inf, "propina") or "0.00"],
        ["VALOR TOTAL", g(inf, "importeTotal")],
    ]
    tot = Table(totals, colWidths=[55 * mm, 25 * mm], hAlign="RIGHT")
    tot.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
            ]
        )
    )

    info_adicional = extraer_info_adicional(f)
    extras = [
        [P("Información Adicional", bold), ""]
    ] + [
        [P(etiqueta, bold), P(valor)]
        for etiqueta, valor in info_adicional.items()
    ]
    pagos = [
        [P("Forma de pago", bold), P("Valor", bold)]
    ] + [
        [
            P(
                f"{g(p, 'formaPago')} - "
                f"{FORMA_PAGO.get(g(p, 'formaPago'), '')}"
            ),
            P(g(p, "total")),
        ]
        for p in inf.iterfind("pagos/pago")
    ]

    story = [
        header,
        Spacer(1, 4 * mm),
        buyer,
        Spacer(1, 4 * mm),
        det,
        Spacer(1, 4 * mm),
    ]
    bottom_left = []
    if info_adicional:
        t = Table(extras, colWidths=[35 * mm, 60 * mm])
        t.setStyle(
            TableStyle([("BOX", (0, 0), (-1, -1), 0.5, colors.black)])
        )
        bottom_left += [t, Spacer(1, 3 * mm)]
    pt = Table(pagos, colWidths=[60 * mm, 35 * mm])
    pt.setStyle(
        TableStyle([("GRID", (0, 0), (-1, -1), 0.25, colors.grey)])
    )
    bottom_left.append(pt)
    story.append(
        Table(
            [[bottom_left, tot]],
            colWidths=[100 * mm, 80 * mm],
            style=[("VALIGN", (0, 0), (-1, -1), "TOP")],
        )
    )

    doc = SimpleDocTemplate(
        out_path,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        title=f"RIDE Factura {numero}",
        author=g(it, "razonSocial"),
    )
    doc.build(story)
    return out_path
