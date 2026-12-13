"""liquidaciones de sueldo, prestamos y adelantos

Revision ID: k9f0a1b2c3d4
Revises: j8e9f0a1b2c3
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa

revision = "k9f0a1b2c3d4"
down_revision = "j8e9f0a1b2c3"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "liquidaciones_sueldo",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chofer_id", sa.Integer(), nullable=False),
        sa.Column("anio", sa.Integer(), nullable=False),
        sa.Column("mes", sa.Integer(), nullable=False),
        sa.Column("quincena", sa.Integer(), nullable=False),
        sa.Column("fecha_inicio", sa.Date(), nullable=False),
        sa.Column("fecha_fin", sa.Date(), nullable=False),
        sa.Column("fecha_pago", sa.Date(), nullable=False),
        sa.Column("base", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("viaticos", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("estivas", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "otros_ingresos", sa.Numeric(precision=12, scale=2), nullable=False
        ),
        sa.Column("adelantos", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("prestamos", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "otros_descuentos", sa.Numeric(precision=12, scale=2), nullable=False
        ),
        sa.Column(
            "total_devengado", sa.Numeric(precision=12, scale=2), nullable=False
        ),
        sa.Column(
            "total_deducciones", sa.Numeric(precision=12, scale=2), nullable=False
        ),
        sa.Column("neto", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("gasto_id", sa.Integer(), nullable=True),
        sa.Column("documento_id", sa.Integer(), nullable=True),
        sa.Column("documento_estiva_id", sa.Integer(), nullable=True),
        sa.Column(
            "estado",
            sa.Enum(
                "generada", "pagada", name="liquidacion_sueldo_estado"
            ),
            nullable=False,
        ),
        sa.Column("notas", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chofer_id"], ["choferes.id"]),
        sa.ForeignKeyConstraint(["gasto_id"], ["gastos.id"]),
        sa.ForeignKeyConstraint(["documento_id"], ["documentos.id"]),
        sa.ForeignKeyConstraint(
            ["documento_estiva_id"], ["documentos.id"]
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "chofer_id",
            "anio",
            "mes",
            "quincena",
            name="uq_liquidacion_sueldo_periodo",
        ),
    )

    op.create_table(
        "prestamos_chofer",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chofer_id", sa.Integer(), nullable=False),
        sa.Column("concepto", sa.String(length=200), nullable=False),
        sa.Column(
            "monto_total", sa.Numeric(precision=12, scale=2), nullable=False
        ),
        sa.Column("cuota", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("numero_cuotas", sa.Integer(), nullable=False),
        sa.Column("cuotas_pagadas", sa.Integer(), nullable=False),
        sa.Column("fecha_inicio", sa.Date(), nullable=False),
        sa.Column(
            "aplica_en",
            sa.Enum(
                "quincena", "fin_mes", "ambas", name="prestamo_aplica_en"
            ),
            nullable=False,
        ),
        sa.Column("activo", sa.Boolean(), nullable=False),
        sa.Column("notas", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chofer_id"], ["choferes.id"]),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "adelantos_sueldo",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("chofer_id", sa.Integer(), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("concepto", sa.String(length=200), nullable=False),
        sa.Column("monto", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column(
            "aplica_en",
            sa.Enum(
                "quincena", "fin_mes", "ambas", name="adelanto_aplica_en"
            ),
            nullable=False,
        ),
        sa.Column(
            "estado",
            sa.Enum("pendiente", "aplicado", name="adelanto_estado"),
            nullable=False,
        ),
        sa.Column("liquidacion_id", sa.Integer(), nullable=True),
        sa.Column("notas", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["chofer_id"], ["choferes.id"]),
        sa.ForeignKeyConstraint(
            ["liquidacion_id"], ["liquidaciones_sueldo.id"]
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "liquidacion_detalles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("liquidacion_id", sa.Integer(), nullable=False),
        sa.Column(
            "tipo",
            sa.Enum(
                "ingreso", "descuento", name="liquidacion_detalle_tipo"
            ),
            nullable=False,
        ),
        sa.Column(
            "origen",
            sa.Enum(
                "base",
                "viatico",
                "estiva",
                "adelanto",
                "prestamo",
                "otro",
                name="liquidacion_detalle_origen",
            ),
            nullable=False,
        ),
        sa.Column("concepto", sa.String(length=200), nullable=False),
        sa.Column("monto", sa.Numeric(precision=12, scale=2), nullable=False),
        sa.Column("referencia", sa.String(length=160), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["liquidacion_id"], ["liquidaciones_sueldo.id"]
        ),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade():
    op.drop_table("liquidacion_detalles")
    op.drop_table("adelantos_sueldo")
    op.drop_table("prestamos_chofer")
    op.drop_table("liquidaciones_sueldo")
