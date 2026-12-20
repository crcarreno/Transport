"""envío y autorización SRI de facturas electrónicas

Revision ID: r6g7h8i9j0k1
Revises: q5f6a7b8c9d0
Create Date: 2026-12-15
"""

from alembic import op
import sqlalchemy as sa


revision = "r6g7h8i9j0k1"
down_revision = "q5f6a7b8c9d0"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "sri_facturas",
        sa.Column(
            "sri_estado",
            sa.String(20),
            nullable=False,
            server_default="firmada",
        ),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("sri_mensaje", sa.Text(), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("numero_autorizacion", sa.String(60), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("fecha_autorizacion", sa.String(40), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("autorizacion_path", sa.String(255), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("enviada_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column("ultimo_intento_at", sa.DateTime(), nullable=True),
    )
    op.add_column(
        "sri_facturas",
        sa.Column(
            "intentos_envio",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
    )


def downgrade():
    op.drop_column("sri_facturas", "intentos_envio")
    op.drop_column("sri_facturas", "ultimo_intento_at")
    op.drop_column("sri_facturas", "enviada_at")
    op.drop_column("sri_facturas", "autorizacion_path")
    op.drop_column("sri_facturas", "fecha_autorizacion")
    op.drop_column("sri_facturas", "numero_autorizacion")
    op.drop_column("sri_facturas", "sri_mensaje")
    op.drop_column("sri_facturas", "sri_estado")
