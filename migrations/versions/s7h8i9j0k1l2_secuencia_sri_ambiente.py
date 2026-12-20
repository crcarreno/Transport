"""secuencia SRI independiente por ambiente

Revision ID: s7h8i9j0k1l2
Revises: r6g7h8i9j0k1
Create Date: 2026-12-16
"""

from alembic import op
import sqlalchemy as sa


revision = "s7h8i9j0k1l2"
down_revision = "r6g7h8i9j0k1"
branch_labels = None
depends_on = None

UQ_SECUENCIA_VIEJO = "uq_sri_secuencia_config_estab_pto"
UQ_SECUENCIA_NUEVO = "uq_sri_secuencia_config_estab_pto_ambiente"
UQ_FACTURA_NUMERO_AMBIENTE = "uq_sri_factura_numero_ambiente"


def _buscar_facturas_duplicadas():
    bind = op.get_bind()
    filas = bind.execute(
        sa.text(
            "SELECT configuracion_id, estab, pto_emi, secuencial, ambiente, "
            "COUNT(*) AS total "
            "FROM sri_facturas "
            "GROUP BY configuracion_id, estab, pto_emi, secuencial, ambiente "
            "HAVING COUNT(*) > 1"
        )
    ).fetchall()
    return [
        (
            fila.configuracion_id,
            fila.estab,
            fila.pto_emi,
            fila.secuencial,
            fila.ambiente,
            fila.total,
        )
        for fila in filas
    ]


def upgrade():
    duplicadas = _buscar_facturas_duplicadas()
    if duplicadas:
        detalle = ", ".join(
            "(configuracion_id=%s, estab=%s, pto_emi=%s, secuencial=%s, "
            "ambiente=%s, filas=%s)" % clave
            for clave in duplicadas
        )
        raise RuntimeError(
            "No se puede aplicar la migración: existen facturas duplicadas "
            "por (configuracion_id, estab, pto_emi, secuencial, ambiente): "
            + detalle
        )

    op.add_column(
        "sri_secuencias",
        sa.Column(
            "ambiente",
            sa.String(1),
            nullable=False,
            server_default="1",
        ),
    )

    # Backfill con el ambiente de la configuración de cada secuencia.
    op.execute(
        "UPDATE sri_secuencias s "
        "JOIN sri_configuracion c ON c.id = s.configuracion_id "
        "SET s.ambiente = CASE "
        "WHEN c.ambiente IN ('1', '2') THEN c.ambiente ELSE '1' END"
    )

    op.drop_constraint(
        UQ_SECUENCIA_VIEJO, "sri_secuencias", type_="unique"
    )
    op.create_unique_constraint(
        UQ_SECUENCIA_NUEVO,
        "sri_secuencias",
        ["configuracion_id", "estab", "pto_emi", "ambiente"],
    )
    op.create_unique_constraint(
        UQ_FACTURA_NUMERO_AMBIENTE,
        "sri_facturas",
        ["configuracion_id", "estab", "pto_emi", "secuencial", "ambiente"],
    )


def downgrade():
    op.drop_constraint(
        UQ_FACTURA_NUMERO_AMBIENTE, "sri_facturas", type_="unique"
    )
    op.drop_constraint(
        UQ_SECUENCIA_NUEVO, "sri_secuencias", type_="unique"
    )

    # Consolidar filas duplicadas por (configuracion_id, estab, pto_emi),
    # conservando la de mayor ultimo_secuencial.
    bind = op.get_bind()
    filas = bind.execute(
        sa.text(
            "SELECT id, configuracion_id, estab, pto_emi, ultimo_secuencial "
            "FROM sri_secuencias "
            "ORDER BY configuracion_id, estab, pto_emi, "
            "ultimo_secuencial DESC, id ASC"
        )
    ).fetchall()
    conservados = set()
    for fila in filas:
        clave = (fila.configuracion_id, fila.estab, fila.pto_emi)
        if clave in conservados:
            bind.execute(
                sa.text("DELETE FROM sri_secuencias WHERE id = :id"),
                {"id": fila.id},
            )
        else:
            conservados.add(clave)

    op.drop_column("sri_secuencias", "ambiente")
    op.create_unique_constraint(
        UQ_SECUENCIA_VIEJO,
        "sri_secuencias",
        ["configuracion_id", "estab", "pto_emi"],
    )
