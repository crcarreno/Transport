"""autonomia km/gal en gastos de combustible

Revision ID: h6c7d8e9f0a1
Revises: g5b6c7d8e9f0
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa

revision = "h6c7d8e9f0a1"
down_revision = "g5b6c7d8e9f0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "gastos", sa.Column("rendimiento_km_gal", sa.Numeric(6, 2), nullable=True)
    )


def downgrade():
    op.drop_column("gastos", "rendimiento_km_gal")
