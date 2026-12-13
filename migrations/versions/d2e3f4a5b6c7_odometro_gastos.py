"""odometro en gastos de combustible

Revision ID: d2e3f4a5b6c7
Revises: c1f2a3b4d5e6
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa

revision = "d2e3f4a5b6c7"
down_revision = "c1f2a3b4d5e6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("gastos", sa.Column("odometro", sa.Numeric(12, 2), nullable=True))


def downgrade():
    op.drop_column("gastos", "odometro")
