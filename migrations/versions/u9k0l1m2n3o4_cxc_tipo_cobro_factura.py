"""CxC: tipo de cobro, viaje vinculado y campos de facturación

Revision ID: u9k0l1m2n3o4
Revises: t8i9j0k1l2m3
Create Date: 2026-12-17
"""

from alembic import op
import sqlalchemy as sa


revision = "u9k0l1m2n3o4"
down_revision = "t8i9j0k1l2m3"
branch_labels = None
depends_on = None

FK_VIAJE_VINCULADO = "fk_documentos_viaje_vinculado_id_viajes"
IX_VIAJE_VINCULADO = "ix_documentos_viaje_vinculado_id"


def upgrade():
    op.add_column(
        "documentos",
        sa.Column("tipo_cobro", sa.String(length=30), nullable=True),
    )
    op.add_column(
        "documentos",
        sa.Column("viaje_vinculado_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        IX_VIAJE_VINCULADO,
        "documentos",
        ["viaje_vinculado_id"],
    )
    op.create_foreign_key(
        FK_VIAJE_VINCULADO,
        "documentos",
        "viajes",
        ["viaje_vinculado_id"],
        ["id"],
    )
    op.add_column(
        "documentos",
        sa.Column("descripcion_factura", sa.String(length=300), nullable=True),
    )
    op.add_column(
        "documentos",
        sa.Column(
            "detalle_adicional_factura", sa.String(length=300), nullable=True
        ),
    )

    # Backfill: las CxC existentes de viaje quedan como 'viajes' y las
    # manuales como 'otros'. Las CxP permanecen con tipo_cobro NULL.
    op.execute(
        "UPDATE documentos SET tipo_cobro = 'viajes' "
        "WHERE tipo = 'cobro' AND viaje_id IS NOT NULL"
    )
    op.execute(
        "UPDATE documentos SET tipo_cobro = 'otros' "
        "WHERE tipo = 'cobro' AND viaje_id IS NULL"
    )


def downgrade():
    op.drop_constraint(
        FK_VIAJE_VINCULADO, "documentos", type_="foreignkey"
    )
    op.drop_index(IX_VIAJE_VINCULADO, table_name="documentos")
    op.drop_column("documentos", "detalle_adicional_factura")
    op.drop_column("documentos", "descripcion_factura")
    op.drop_column("documentos", "viaje_vinculado_id")
    op.drop_column("documentos", "tipo_cobro")
