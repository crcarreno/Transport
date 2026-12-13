"""estiva recuperable en documento de cobro

Revision ID: e3f4a5b6c7d8
Revises: d2e3f4a5b6c7
Create Date: 2026-12-09
"""

from alembic import op
from sqlalchemy import text

revision = "e3f4a5b6c7d8"
down_revision = "d2e3f4a5b6c7"
branch_labels = None
depends_on = None


def _recalcular(conn):
    conn.execute(
        text(
            "UPDATE documentos d "
            "LEFT JOIN (SELECT documento_id, COALESCE(SUM(monto),0) AS tot "
            "FROM abonos GROUP BY documento_id) a ON a.documento_id = d.id "
            "SET d.estado = CASE "
            "WHEN COALESCE(a.tot,0) >= d.monto_total - 0.005 THEN 'pagado' "
            "WHEN COALESCE(a.tot,0) > 0 THEN 'parcial' "
            "ELSE 'pendiente' END "
            "WHERE d.tipo='cobro' AND d.viaje_id IS NOT NULL"
        )
    )
    conn.execute(
        text(
            "UPDATE viajes v JOIN documentos d "
            "ON d.viaje_id=v.id AND d.tipo='cobro' "
            "SET v.estado_cobro = CASE d.estado "
            "WHEN 'pagado' THEN 'cobrado' "
            "WHEN 'parcial' THEN 'parcial' "
            "ELSE 'pendiente' END, "
            "v.fecha_cobro = CASE WHEN d.estado='pagado' THEN v.fecha_cobro ELSE NULL END"
        )
    )


def upgrade():
    conn = op.get_bind()
    conn.execute(
        text(
            "UPDATE documentos d JOIN viajes v ON v.id = d.viaje_id "
            "SET d.monto_total = COALESCE(v.tarifa,0) "
            "+ COALESCE(v.estiva_chofer,0) + COALESCE(v.estiba_ayudante,0) "
            "WHERE d.tipo='cobro' AND d.viaje_id IS NOT NULL"
        )
    )
    _recalcular(conn)


def downgrade():
    conn = op.get_bind()
    conn.execute(
        text(
            "UPDATE documentos d JOIN viajes v ON v.id = d.viaje_id "
            "SET d.monto_total = COALESCE(v.tarifa,0) "
            "WHERE d.tipo='cobro' AND d.viaje_id IS NOT NULL"
        )
    )
    _recalcular(conn)
