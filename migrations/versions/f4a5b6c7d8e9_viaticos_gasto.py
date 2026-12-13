"""viaticos como gasto ligado al viaje

Revision ID: f4a5b6c7d8e9
Revises: e3f4a5b6c7d8
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "f4a5b6c7d8e9"
down_revision = "e3f4a5b6c7d8"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("gastos", sa.Column("viaje_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_gastos_viaje", "gastos", "viajes", ["viaje_id"], ["id"])

    op.get_bind().execute(
        text(
            "INSERT INTO gastos "
            "(fecha, tipo, vehiculo_id, descripcion, monto, estado_pago, "
            " fecha_pago, notas, created_at, viaje_id) "
            "SELECT v.fecha, 'viatico', v.camion_id, "
            "       CONCAT('Viatico viaje #', v.id), v.viatico, 'pagado', "
            "       v.fecha, 'IMPORT:viatico', NOW(), v.id "
            "FROM viajes v "
            "WHERE v.viatico > 0 AND NOT EXISTS ("
            "  SELECT 1 FROM gastos g WHERE g.viaje_id = v.id AND g.tipo = 'viatico'"
            ")"
        )
    )


def downgrade():
    conn = op.get_bind()
    conn.execute(
        text("DELETE FROM gastos WHERE viaje_id IS NOT NULL AND tipo = 'viatico'")
    )
    op.drop_constraint("fk_gastos_viaje", "gastos", type_="foreignkey")
    op.drop_column("gastos", "viaje_id")
