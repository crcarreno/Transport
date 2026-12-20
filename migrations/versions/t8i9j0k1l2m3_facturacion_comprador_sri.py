"""comprador de facturación SRI separado de la empresa servida

Revision ID: t8i9j0k1l2m3
Revises: s7h8i9j0k1l2
Create Date: 2026-12-16
"""

from alembic import op
import sqlalchemy as sa


revision = "t8i9j0k1l2m3"
down_revision = "s7h8i9j0k1l2"
branch_labels = None
depends_on = None

FK_FACTURA_COMPRADOR = "fk_sri_facturas_empresa_facturacion_id_empresas"
IX_FACTURA_COMPRADOR = "ix_sri_facturas_empresa_facturacion_id"
FK_CONFIG_DEFAULT = (
    "fk_sri_configuracion_cliente_facturacion_default_id_empresas"
)


def upgrade():
    op.add_column(
        "sri_facturas",
        sa.Column("empresa_facturacion_id", sa.Integer(), nullable=True),
    )
    op.create_index(
        IX_FACTURA_COMPRADOR,
        "sri_facturas",
        ["empresa_facturacion_id"],
    )
    op.create_foreign_key(
        FK_FACTURA_COMPRADOR,
        "sri_facturas",
        "empresas",
        ["empresa_facturacion_id"],
        ["id"],
    )

    # Compatibilidad: las facturas existentes conservan la misma empresa como
    # compradora; la empresa servida sigue siendo empresa_id.
    op.execute(
        "UPDATE sri_facturas SET empresa_facturacion_id = empresa_id"
    )
    op.alter_column(
        "sri_facturas",
        "empresa_facturacion_id",
        existing_type=sa.Integer(),
        nullable=False,
    )

    op.add_column(
        "sri_configuracion",
        sa.Column(
            "cliente_facturacion_default_id", sa.Integer(), nullable=True
        ),
    )
    op.create_foreign_key(
        FK_CONFIG_DEFAULT,
        "sri_configuracion",
        "empresas",
        ["cliente_facturacion_default_id"],
        ["id"],
    )


def downgrade():
    op.drop_constraint(
        FK_CONFIG_DEFAULT, "sri_configuracion", type_="foreignkey"
    )
    op.drop_column("sri_configuracion", "cliente_facturacion_default_id")

    op.drop_constraint(
        FK_FACTURA_COMPRADOR, "sri_facturas", type_="foreignkey"
    )
    op.drop_index(IX_FACTURA_COMPRADOR, table_name="sri_facturas")
    op.drop_column("sri_facturas", "empresa_facturacion_id")
