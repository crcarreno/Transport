"""anulaciones de abonos y cuentas

Revision ID: g5b6c7d8e9f0
Revises: f4a5b6c7d8e9
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa

revision = "g5b6c7d8e9f0"
down_revision = "f4a5b6c7d8e9"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "documentos",
        sa.Column("anulado", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("documentos", sa.Column("anulado_at", sa.DateTime(), nullable=True))
    op.add_column("documentos", sa.Column("anulado_motivo", sa.Text(), nullable=True))

    op.add_column(
        "abonos",
        sa.Column("anulado", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("abonos", sa.Column("anulado_at", sa.DateTime(), nullable=True))
    op.add_column("abonos", sa.Column("anulado_motivo", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("abonos", "anulado_motivo")
    op.drop_column("abonos", "anulado_at")
    op.drop_column("abonos", "anulado")
    op.drop_column("documentos", "anulado_motivo")
    op.drop_column("documentos", "anulado_at")
    op.drop_column("documentos", "anulado")
