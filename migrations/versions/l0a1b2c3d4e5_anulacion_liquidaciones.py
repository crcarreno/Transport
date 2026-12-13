"""anulacion de liquidaciones y snapshot de viajes

Revision ID: l0a1b2c3d4e5
Revises: k9f0a1b2c3d4
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa

revision = "l0a1b2c3d4e5"
down_revision = "k9f0a1b2c3d4"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "liquidaciones_sueldo",
        sa.Column("anulada", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "liquidaciones_sueldo", sa.Column("anulada_at", sa.DateTime(), nullable=True)
    )
    op.add_column(
        "liquidaciones_sueldo",
        sa.Column("anulada_motivo", sa.Text(), nullable=True),
    )
    op.create_index(
        "ix_liquidaciones_sueldo_chofer_id",
        "liquidaciones_sueldo",
        ["chofer_id"],
    )
    op.drop_constraint(
        "uq_liquidacion_sueldo_periodo",
        "liquidaciones_sueldo",
        type_="unique",
    )

    op.add_column(
        "liquidacion_detalles",
        sa.Column("prestamo_id", sa.Integer(), nullable=True),
    )
    op.add_column(
        "liquidacion_detalles",
        sa.Column("adelanto_id", sa.Integer(), nullable=True),
    )
    op.create_foreign_key(
        "fk_liquidacion_detalle_prestamo",
        "liquidacion_detalles",
        "prestamos_chofer",
        ["prestamo_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_liquidacion_detalle_adelanto",
        "liquidacion_detalles",
        "adelantos_sueldo",
        ["adelanto_id"],
        ["id"],
    )

    op.create_table(
        "liquidacion_viajes",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column(
            "liquidacion_id",
            sa.Integer(),
            sa.ForeignKey("liquidaciones_sueldo.id"),
            nullable=False,
        ),
        sa.Column("viaje_id", sa.Integer(), sa.ForeignKey("viajes.id"), nullable=True),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("empresa", sa.String(160), nullable=True),
        sa.Column("ruta", sa.String(160), nullable=True),
        sa.Column("tarifa", sa.Numeric(12, 2), nullable=False),
        sa.Column("pct_chofer", sa.Numeric(5, 2), nullable=True),
        sa.Column("valor_chofer", sa.Numeric(12, 2), nullable=False),
        sa.Column("viatico", sa.Numeric(12, 2), nullable=False),
        sa.Column("estiva_chofer", sa.Numeric(12, 2), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
    )


def downgrade():
    op.drop_table("liquidacion_viajes")
    op.drop_constraint(
        "fk_liquidacion_detalle_adelanto",
        "liquidacion_detalles",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_liquidacion_detalle_prestamo",
        "liquidacion_detalles",
        type_="foreignkey",
    )
    op.drop_column("liquidacion_detalles", "adelanto_id")
    op.drop_column("liquidacion_detalles", "prestamo_id")
    op.create_unique_constraint(
        "uq_liquidacion_sueldo_periodo",
        "liquidaciones_sueldo",
        ["chofer_id", "anio", "mes", "quincena"],
    )
    op.drop_index(
        "ix_liquidaciones_sueldo_chofer_id",
        table_name="liquidaciones_sueldo",
    )
    op.drop_column("liquidaciones_sueldo", "anulada_motivo")
    op.drop_column("liquidaciones_sueldo", "anulada_at")
    op.drop_column("liquidaciones_sueldo", "anulada")
