"""porcentaje chofer por defecto en empresas

Revision ID: m1b2c3d4e5f6
Revises: l0a1b2c3d4e5
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa

revision = "m1b2c3d4e5f6"
down_revision = "l0a1b2c3d4e5"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "empresas",
        sa.Column("pct_chofer_default", sa.Numeric(5, 2), nullable=True),
    )


def downgrade():
    op.drop_column("empresas", "pct_chofer_default")
