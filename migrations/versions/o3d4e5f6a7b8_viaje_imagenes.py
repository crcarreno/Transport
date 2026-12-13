"""imagenes de guia por viaje

Revision ID: o3d4e5f6a7b8
Revises: n2c3d4e5f6a7
Create Date: 2026-12-13
"""

from alembic import op
import sqlalchemy as sa


revision = "o3d4e5f6a7b8"
down_revision = "n2c3d4e5f6a7"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "viaje_imagenes",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("viaje_id", sa.Integer(), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=False),
        sa.Column("original_name", sa.String(length=255), nullable=False),
        sa.Column("mimetype", sa.String(length=100), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("original_size", sa.Integer(), nullable=False),
        sa.Column("comprimida", sa.Boolean(), nullable=False),
        sa.Column("supera_limite", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["viaje_id"], ["viajes.id"]),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_viaje_imagenes_viaje_id", "viaje_imagenes", ["viaje_id"]
    )


def downgrade():
    op.drop_index("ix_viaje_imagenes_viaje_id", table_name="viaje_imagenes")
    op.drop_table("viaje_imagenes")
