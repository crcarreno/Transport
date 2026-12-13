"""gastos generados desde costos fijos

Revision ID: j8e9f0a1b2c3
Revises: i7d8e9f0a1b2
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa

revision = "j8e9f0a1b2c3"
down_revision = "i7d8e9f0a1b2"
branch_labels = None
depends_on = None


GASTO_TIPO_ANTERIOR = sa.Enum(
    "combustible",
    "mantenimiento",
    "peaje",
    "viatico",
    "sueldo",
    "comida",
    "otros",
    name="gasto_tipo",
)

GASTO_TIPO_NUEVO = sa.Enum(
    "combustible",
    "mantenimiento",
    "peaje",
    "viatico",
    "sueldo",
    "comida",
    "otros",
    "costo_fijo",
    name="gasto_tipo",
)


def upgrade():
    op.add_column("gastos", sa.Column("costo_fijo_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_gastos_costo_fijo_id",
        "gastos",
        "costos_fijos",
        ["costo_fijo_id"],
        ["id"],
    )
    op.create_unique_constraint(
        "uq_gasto_costo_fijo_fecha",
        "gastos",
        ["costo_fijo_id", "fecha"],
    )
    op.alter_column(
        "gastos",
        "tipo",
        existing_type=GASTO_TIPO_ANTERIOR,
        type_=GASTO_TIPO_NUEVO,
        existing_nullable=False,
    )


def downgrade():
    gastos = sa.table("gastos", sa.column("tipo", sa.String()))
    op.execute(
        gastos.update()
        .where(gastos.c.tipo == "costo_fijo")
        .values(tipo="otros")
    )
    op.alter_column(
        "gastos",
        "tipo",
        existing_type=GASTO_TIPO_NUEVO,
        type_=GASTO_TIPO_ANTERIOR,
        existing_nullable=False,
    )
    op.drop_constraint("uq_gasto_costo_fijo_fecha", "gastos", type_="unique")
    op.drop_constraint("fk_gastos_costo_fijo_id", "gastos", type_="foreignkey")
    op.drop_column("gastos", "costo_fijo_id")
