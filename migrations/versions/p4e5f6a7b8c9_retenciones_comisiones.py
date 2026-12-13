"""retenciones, comisiones y ajustes de cobro

Revision ID: p4e5f6a7b8c9
Revises: o3d4e5f6a7b8
Create Date: 2026-12-13
"""

from alembic import op
import sqlalchemy as sa


revision = "p4e5f6a7b8c9"
down_revision = "o3d4e5f6a7b8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "viajes",
        sa.Column(
            "retencion_pct",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes",
        sa.Column(
            "retencion_monto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes",
        sa.Column(
            "comision_pct",
            sa.Numeric(5, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes",
        sa.Column(
            "comision_monto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes",
        sa.Column(
            "neto_cobrar",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes",
        sa.Column(
            "retencion_recuperada_monto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
    )
    op.add_column(
        "viajes", sa.Column("retencion_recuperada_at", sa.DateTime())
    )
    op.add_column(
        "viajes", sa.Column("retencion_recuperada_por", sa.String(80))
    )
    op.add_column(
        "viajes", sa.Column("retencion_recuperada_notas", sa.Text())
    )

    op.add_column(
        "documentos", sa.Column("monto_bruto", sa.Numeric(12, 2))
    )
    op.add_column(
        "documentos", sa.Column("reajuste_lote_id", sa.String(40))
    )
    op.add_column("documentos", sa.Column("reajuste_at", sa.DateTime()))
    op.create_index(
        "ix_documentos_reajuste_lote_id",
        "documentos",
        ["reajuste_lote_id"],
    )

    op.create_table(
        "ajustes_cobro",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("abono_id", sa.Integer(), nullable=True),
        sa.Column(
            "tipo",
            sa.Enum(
                "retencion",
                "comision",
                "reclasificacion",
                name="ajuste_cobro_tipo",
            ),
            nullable=False,
        ),
        sa.Column("monto", sa.Numeric(12, 2), nullable=False),
        sa.Column("fecha", sa.Date(), nullable=False),
        sa.Column("motivo", sa.String(255), nullable=True),
        sa.Column("lote_id", sa.String(40), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column(
            "anulado", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("anulado_at", sa.DateTime(), nullable=True),
        sa.Column("anulado_motivo", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["abono_id"], ["abonos.id"]),
        sa.ForeignKeyConstraint(["documento_id"], ["documentos.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_ajustes_cobro_documento_id",
        "ajustes_cobro",
        ["documento_id"],
    )
    op.create_index(
        "ix_ajustes_cobro_lote_id", "ajustes_cobro", ["lote_id"]
    )

    op.create_table(
        "reajuste_lotes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("codigo", sa.String(40), nullable=False),
        sa.Column("usuario", sa.String(80), nullable=True),
        sa.Column("fecha", sa.DateTime(), nullable=False),
        sa.Column("alcance", sa.Text(), nullable=True),
        sa.Column(
            "estado",
            sa.String(20),
            nullable=False,
            server_default="aplicado",
        ),
        sa.Column(
            "total_viajes",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "total_cxc", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column(
            "total_retencion",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "total_comision",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column("notas", sa.Text(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("codigo"),
    )

    op.create_table(
        "reajuste_detalles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("lote_id", sa.Integer(), nullable=False),
        sa.Column("entidad", sa.String(30), nullable=False),
        sa.Column("entidad_id", sa.Integer(), nullable=False),
        sa.Column("campo", sa.String(60), nullable=False),
        sa.Column("valor_anterior", sa.Text(), nullable=True),
        sa.Column("valor_nuevo", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["lote_id"], ["reajuste_lotes.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_reajuste_detalles_lote_id",
        "reajuste_detalles",
        ["lote_id"],
    )


def downgrade():
    op.drop_index(
        "ix_reajuste_detalles_lote_id", table_name="reajuste_detalles"
    )
    op.drop_table("reajuste_detalles")
    op.drop_table("reajuste_lotes")
    op.drop_index("ix_ajustes_cobro_lote_id", table_name="ajustes_cobro")
    op.drop_index(
        "ix_ajustes_cobro_documento_id", table_name="ajustes_cobro"
    )
    op.drop_table("ajustes_cobro")
    op.drop_index(
        "ix_documentos_reajuste_lote_id", table_name="documentos"
    )
    op.drop_column("documentos", "reajuste_at")
    op.drop_column("documentos", "reajuste_lote_id")
    op.drop_column("documentos", "monto_bruto")
    op.drop_column("viajes", "retencion_recuperada_notas")
    op.drop_column("viajes", "retencion_recuperada_por")
    op.drop_column("viajes", "retencion_recuperada_at")
    op.drop_column("viajes", "retencion_recuperada_monto")
    op.drop_column("viajes", "neto_cobrar")
    op.drop_column("viajes", "comision_monto")
    op.drop_column("viajes", "comision_pct")
    op.drop_column("viajes", "retencion_monto")
    op.drop_column("viajes", "retencion_pct")
