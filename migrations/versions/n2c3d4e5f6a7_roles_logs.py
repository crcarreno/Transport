"""roles de usuario y logs del sistema

Revision ID: n2c3d4e5f6a7
Revises: m1b2c3d4e5f6
Create Date: 2026-12-13
"""

from alembic import op
import sqlalchemy as sa

revision = "n2c3d4e5f6a7"
down_revision = "m1b2c3d4e5f6"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "usuarios",
        sa.Column(
            "rol",
            sa.Enum("admin", "operador", name="usuario_rol"),
            nullable=False,
            server_default="operador",
        ),
    )
    op.execute("UPDATE usuarios SET rol='admin' WHERE username='admin'")

    op.create_table(
        "logs_sistema",
        sa.Column("id", sa.Integer(), primary_key=True, nullable=False),
        sa.Column(
            "fecha", sa.DateTime(), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("nivel", sa.String(20), nullable=False),
        sa.Column("logger", sa.String(100), nullable=True),
        sa.Column("mensaje", sa.Text(), nullable=False),
        sa.Column("ruta", sa.String(255), nullable=True),
        sa.Column("metodo", sa.String(10), nullable=True),
        sa.Column("usuario", sa.String(80), nullable=True),
        sa.Column("ip", sa.String(45), nullable=True),
        sa.Column("traceback", sa.Text(), nullable=True),
    )
    op.create_index("ix_logs_sistema_fecha", "logs_sistema", ["fecha"])
    op.create_index("ix_logs_sistema_nivel", "logs_sistema", ["nivel"])


def downgrade():
    op.drop_index("ix_logs_sistema_nivel", table_name="logs_sistema")
    op.drop_index("ix_logs_sistema_fecha", table_name="logs_sistema")
    op.drop_table("logs_sistema")
    op.drop_column("usuarios", "rol")
