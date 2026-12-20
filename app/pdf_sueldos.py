from io import BytesIO

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from app.utils import format_date, format_money

MESES = [
    "Enero",
    "Febrero",
    "Marzo",
    "Abril",
    "Mayo",
    "Junio",
    "Julio",
    "Agosto",
    "Septiembre",
    "Octubre",
    "Noviembre",
    "Diciembre",
]


def _money(value):
    return format_money(value if value is not None else 0)


def _date(value):
    return format_date(value) if value else "-"


def _tabla(data, col_widths, right_cols=None):
    table = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1f4e79")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
        ("FONTSIZE", (0, 0), (-1, -1), 8),
        ("LEADING", (0, 0), (-1, -1), 10),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#b7c3d0")),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]
    for col in right_cols or []:
        style.append(("ALIGN", (col, 1), (col, -1), "RIGHT"))
    table.setStyle(TableStyle(style))
    return table


def _footer(canvas, doc):
    if getattr(doc, "_anulada", False):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 70)
        canvas.setFillColor(colors.Color(1, 0, 0, alpha=0.10))
        canvas.translate(105 * mm, 150 * mm)
        canvas.rotate(35)
        canvas.drawCentredString(0, 0, "ANULADA")
        canvas.restoreState()

    canvas.saveState()
    canvas.setFont("Helvetica", 8)
    canvas.setFillColor(colors.HexColor("#555555"))
    canvas.drawString(15 * mm, 10 * mm, "Constancia por pago recibido")
    canvas.drawRightString(195 * mm, 10 * mm, f"Página {doc.page}")
    canvas.restoreState()


def _watermark(canvas, doc):
    return None


def generar_pdf_liquidacion(liquidacion):
    buffer = BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=15 * mm,
        bottomMargin=18 * mm,
        title=f"Liquidación de pago #{liquidacion.id}",
    )
    doc._anulada = bool(liquidacion.anulada)

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "Titulo",
        parent=styles["Title"],
        fontName="Helvetica-Bold",
        fontSize=16,
        leading=20,
        textColor=colors.HexColor("#1f4e79"),
        spaceAfter=4,
    )
    subtitle_style = ParagraphStyle(
        "Subtitulo",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9,
        leading=12,
        textColor=colors.HexColor("#555555"),
    )
    section_style = ParagraphStyle(
        "Seccion",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=10,
        leading=13,
        textColor=colors.HexColor("#1f4e79"),
        spaceBefore=8,
        spaceAfter=4,
    )
    small_style = ParagraphStyle(
        "Pequeno",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8,
        leading=10,
    )

    story = []
    story.append(Paragraph("CONSTANCIA POR PAGO RECIBIDO", title_style))
    chofer = liquidacion.chofer.nombre if liquidacion.chofer else "Chofer"
    periodo = f"{MESES[liquidacion.mes - 1]} {liquidacion.anio} · Q{liquidacion.quincena}"
    story.append(
        Paragraph(
            f"{chofer} · {periodo} · {_date(liquidacion.fecha_inicio)} al "
            f"{_date(liquidacion.fecha_fin)}",
            subtitle_style,
        )
    )
    if liquidacion.anulada:
        story.append(
            Paragraph(
                f"<b>ANULADA</b> · Motivo: {liquidacion.anulada_motivo or '-'}",
                ParagraphStyle(
                    "Anulada",
                    parent=small_style,
                    textColor=colors.HexColor("#c00000"),
                    fontName="Helvetica-Bold",
                    spaceBefore=4,
                ),
            )
        )
    story.append(Spacer(1, 6))

    resumen = [
        ["Concepto", "Monto"],
        ["Base de viajes", _money(liquidacion.base)],
        ["Viáticos del período", _money(liquidacion.viaticos)],
        ["(-) Viáticos pagados por adelantado", _money(liquidacion.viaticos)],
        ["Estiva del chofer", _money(liquidacion.estivas)],
        ["Otros ingresos", _money(liquidacion.otros_ingresos)],
        ["Total devengado", _money(liquidacion.total_devengado)],
    ]
    if (liquidacion.adelantos or 0) > 0:
        resumen.append(["Adelantos", _money(liquidacion.adelantos)])
    if (liquidacion.prestamos or 0) > 0:
        resumen.append(["Cuotas de préstamos", _money(liquidacion.prestamos)])
    if (liquidacion.otros_descuentos or 0) > 0:
        resumen.append(["Otros descuentos", _money(liquidacion.otros_descuentos)])
    resumen.extend(
        [
            ["Total deducciones", _money(liquidacion.total_deducciones)],
            ["Neto a pagar", _money(liquidacion.neto)],
            [
                "CxP transporte",
                _money(liquidacion.documento.monto_total if liquidacion.documento else 0),
            ],
            [
                "CxP estiva",
                _money(
                    liquidacion.documento_estiva.monto_total
                    if liquidacion.documento_estiva
                    else 0
                ),
            ],
        ]
    )
    story.append(Paragraph("Cálculo del pago", section_style))
    story.append(_tabla(resumen, [120 * mm, 60 * mm], right_cols=[1]))

    if liquidacion.viajes:
        story.append(Paragraph("Viajes del período", section_style))
        data = [["Fecha", "Empresa", "Ruta", "Tarifa", "%", "Pago chofer", "Viático", "Estiva"]]
        for viaje in liquidacion.viajes:
            data.append(
                [
                    _date(viaje.fecha),
                    Paragraph(str(viaje.empresa or "-"), small_style),
                    Paragraph(str(viaje.ruta or "-"), small_style),
                    _money(viaje.tarifa),
                    f"{viaje.pct_chofer or 0:.2f}%",
                    _money(viaje.valor_chofer),
                    _money(viaje.viatico),
                    _money(viaje.estiva_chofer),
                ]
            )
        story.append(
            _tabla(
                data,
                [18 * mm, 38 * mm, 42 * mm, 20 * mm, 12 * mm, 22 * mm, 18 * mm, 18 * mm],
                right_cols=[3, 4, 5, 6, 7],
            )
        )

    ingresos = [d for d in liquidacion.detalles if d.tipo == "ingreso"]
    descuentos = [d for d in liquidacion.detalles if d.tipo == "descuento"]

    story.append(Paragraph("Ingresos", section_style))
    data = [["Concepto", "Origen", "Monto"]]
    for detalle in ingresos:
        data.append(
            [
                Paragraph(str(detalle.concepto), small_style),
                str(detalle.origen).replace("_", " "),
                _money(detalle.monto),
            ]
        )
    story.append(_tabla(data, [120 * mm, 35 * mm, 25 * mm], right_cols=[2]))

    story.append(Paragraph("Descuentos", section_style))
    data = [["Concepto", "Origen", "Monto"]]
    for detalle in descuentos:
        data.append(
            [
                Paragraph(str(detalle.concepto), small_style),
                str(detalle.origen).replace("_", " "),
                _money(detalle.monto),
            ]
        )
    story.append(_tabla(data, [120 * mm, 35 * mm, 25 * mm], right_cols=[2]))

    from app.services import pagado_del_mes

    pagado = pagado_del_mes(
        liquidacion.chofer_id,
        liquidacion.anio,
        liquidacion.mes,
        excluir_id=liquidacion.id,
    )
    story.append(Paragraph("Resumen", section_style))
    resumen_final = [
        ["Total devengado", _money(liquidacion.total_devengado)],
        ["Total deducciones", _money(liquidacion.total_deducciones)],
        ["Neto", _money(liquidacion.neto)],
        ["Pagado del mes (otras liquidaciones)", _money(pagado)],
        ["Pago actual", _money(liquidacion.neto)],
    ]
    story.append(_tabla([["Concepto", "Monto"]] + resumen_final, [120 * mm, 60 * mm], right_cols=[1]))

    story.append(Spacer(1, 18))
    firma = Table(
        [
            ["_____________________________", "_____________________________"],
            [f"Firma del chofer\n{chofer}", "Firma de la empresa\nRecibí conforme"],
        ],
        colWidths=[90 * mm, 90 * mm],
    )
    firma.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), "Helvetica"),
                ("FONTSIZE", (0, 0), (-1, -1), 8),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 4),
            ]
        )
    )
    story.append(firma)

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    return buffer.getvalue()
