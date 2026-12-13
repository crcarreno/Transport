"""vencimiento manual en documentos

Revision ID: i7d8e9f0a1b2
Revises: h6c7d8e9f0a1
Create Date: 2026-12-12
"""

from alembic import op
import sqlalchemy as sa

revision = "i7d8e9f0a1b2"
down_revision = "h6c7d8e9f0a1"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "documentos",
        sa.Column(
            "vencimiento_manual",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )


def downgrade():
    op.drop_column("documentos", "vencimiento_manual")
