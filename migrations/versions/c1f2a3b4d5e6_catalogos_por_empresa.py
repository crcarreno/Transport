"""catalogos por empresa

Revision ID: c1f2a3b4d5e6
Revises: 6f99e2fca098
Create Date: 2026-12-09
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import text

revision = "c1f2a3b4d5e6"
down_revision = "6f99e2fca098"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()

    op.add_column("categorias", sa.Column("empresa_id", sa.Integer(), nullable=True))
    op.add_column("rutas", sa.Column("empresa_id", sa.Integer(), nullable=True))

    # Los unicos globales impiden crear copias por empresa con mismo codigo/nombre.
    op.drop_index("codigo", table_name="categorias")
    op.drop_index("nombre", table_name="rutas")

    # Renombrar Unitransport -> Grupasa (duena del tarifario importado).
    conn.execute(
        text("UPDATE empresas SET nombre = 'Grupasa' WHERE nombre = 'Unitransport'")
    )

    empresas = {row[1]: row[0] for row in conn.execute(text("SELECT id, nombre FROM empresas"))}
    grupasa_id = empresas.get("Grupasa")
    laar_id = empresas.get("LaarCourier")

    cat_tpl = [
        dict(row._mapping)
        for row in conn.execute(
            text("SELECT id, codigo, descripcion, activo FROM categorias ORDER BY id")
        )
    ]
    ruta_tpl = [
        dict(row._mapping)
        for row in conn.execute(
            text(
                "SELECT id, nombre, codigo, uen, tipo_ruta, descripcion, activo "
                "FROM rutas ORDER BY id"
            )
        )
    ]
    cat_by_id = {t["id"]: t for t in cat_tpl}
    ruta_by_id = {t["id"]: t for t in ruta_tpl}

    def create_cat(empresa_id, tpl):
        res = conn.execute(
            text(
                "INSERT INTO categorias (empresa_id, codigo, descripcion, activo) "
                "VALUES (:e, :c, :d, :a)"
            ),
            {"e": empresa_id, "c": tpl["codigo"], "d": tpl["descripcion"], "a": tpl["activo"]},
        )
        return res.lastrowid

    def create_ruta(empresa_id, tpl):
        res = conn.execute(
            text(
                "INSERT INTO rutas (empresa_id, nombre, codigo, uen, tipo_ruta, descripcion, activo) "
                "VALUES (:e, :n, :c, :u, :t, :d, :a)"
            ),
            {
                "e": empresa_id,
                "n": tpl["nombre"],
                "c": tpl["codigo"],
                "u": tpl["uen"],
                "t": tpl["tipo_ruta"],
                "d": tpl["descripcion"],
                "a": tpl["activo"],
            },
        )
        return res.lastrowid

    cat_map = {}
    ruta_map = {}

    def ensure_cat(empresa_id, old_id):
        if not empresa_id or not old_id:
            return None
        key = (empresa_id, old_id)
        if key in cat_map:
            return cat_map[key]
        tpl = cat_by_id.get(old_id)
        if tpl is None:
            return None
        new_id = create_cat(empresa_id, tpl)
        cat_map[key] = new_id
        return new_id

    def ensure_ruta(empresa_id, old_id):
        if not empresa_id or not old_id:
            return None
        key = (empresa_id, old_id)
        if key in ruta_map:
            return ruta_map[key]
        tpl = ruta_by_id.get(old_id)
        if tpl is None:
            return None
        new_id = create_ruta(empresa_id, tpl)
        ruta_map[key] = new_id
        return new_id

    # Empresas que deben tener catalogo.
    company_ids = {
        row[0]
        for row in conn.execute(
            text(
                "SELECT DISTINCT empresa_id FROM tarifas WHERE empresa_id IS NOT NULL "
                "UNION SELECT DISTINCT empresa_id FROM viajes WHERE empresa_id IS NOT NULL"
            )
        )
    }
    for cid in (grupasa_id, laar_id):
        if cid:
            company_ids.add(cid)

    for eid in company_ids:
        if eid == grupasa_id:
            cat_ids = {t["id"] for t in cat_tpl}
            ruta_ids = {t["id"] for t in ruta_tpl}
        else:
            cat_ids = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT DISTINCT categoria_id FROM tarifas WHERE empresa_id=:e AND categoria_id IS NOT NULL "
                        "UNION SELECT DISTINCT categoria_id FROM viajes WHERE empresa_id=:e AND categoria_id IS NOT NULL"
                    ),
                    {"e": eid},
                )
            }
            ruta_ids = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT DISTINCT ruta_id FROM tarifas WHERE empresa_id=:e AND ruta_id IS NOT NULL "
                        "UNION SELECT DISTINCT ruta_id FROM viajes WHERE empresa_id=:e AND ruta_id IS NOT NULL"
                    ),
                    {"e": eid},
                )
            }
            if eid == laar_id:
                b18 = next((t for t in cat_tpl if t["codigo"] == "B18"), None)
                if b18:
                    cat_ids.add(b18["id"])
                for name in ("DURAN", "GYE", "YAGUACHI"):
                    rt = next((t for t in ruta_tpl if t["nombre"] == name), None)
                    if rt:
                        ruta_ids.add(rt["id"])
        for old_id in cat_ids:
            ensure_cat(eid, old_id)
        for old_id in ruta_ids:
            ensure_ruta(eid, old_id)

    # Reapuntar tarifas.
    for tid, eid, rid, cid in conn.execute(
        text("SELECT id, empresa_id, ruta_id, categoria_id FROM tarifas")
    ).fetchall():
        nrid = ensure_ruta(eid, rid)
        ncid = ensure_cat(eid, cid)
        conn.execute(
            text("UPDATE tarifas SET ruta_id=:r, categoria_id=:c WHERE id=:i"),
            {"r": nrid, "c": ncid, "i": tid},
        )

    # Reapuntar viajes (y emparejar destinos por nombre cuando falte ruta).
    for vid, eid, rid, cid, destino in conn.execute(
        text(
            "SELECT id, empresa_id, ruta_id, categoria_id, destino_texto FROM viajes"
        )
    ).fetchall():
        nrid = ensure_ruta(eid, rid)
        ncid = ensure_cat(eid, cid)
        if nrid is None and eid and destino:
            row = conn.execute(
                text(
                    "SELECT id FROM rutas WHERE empresa_id=:e AND UPPER(nombre)=:n LIMIT 1"
                ),
                {"e": eid, "n": destino.strip().upper()},
            ).fetchone()
            if row:
                nrid = row[0]
        if nrid is not None or ncid is not None:
            conn.execute(
                text("UPDATE viajes SET ruta_id=:r, categoria_id=:c WHERE id=:i"),
                {"r": nrid, "c": ncid, "i": vid},
            )

    # Limpiar plantillas globales.
    if cat_tpl:
        conn.execute(
            text("DELETE FROM categorias WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": [t["id"] for t in cat_tpl]},
        )
    if ruta_tpl:
        conn.execute(
            text("DELETE FROM rutas WHERE id IN :ids").bindparams(
                sa.bindparam("ids", expanding=True)
            ),
            {"ids": [t["id"] for t in ruta_tpl]},
        )

    # Aclarar la ruta GYE de LaarCourier.
    if laar_id:
        conn.execute(
            text(
                "UPDATE rutas SET nombre='GUAYAQUIL', codigo=COALESCE(codigo,'GYE') "
                "WHERE empresa_id=:e AND UPPER(nombre)='GYE'"
            ),
            {"e": laar_id},
        )

    op.alter_column(
        "categorias", "empresa_id", existing_type=sa.Integer(), nullable=False
    )
    op.alter_column("rutas", "empresa_id", existing_type=sa.Integer(), nullable=False)

    op.create_foreign_key(
        "fk_categorias_empresa", "categorias", "empresas", ["empresa_id"], ["id"]
    )
    op.create_foreign_key(
        "fk_rutas_empresa", "rutas", "empresas", ["empresa_id"], ["id"]
    )
    op.create_unique_constraint(
        "uq_categoria_empresa_codigo", "categorias", ["empresa_id", "codigo"]
    )
    op.create_unique_constraint(
        "uq_ruta_empresa_nombre", "rutas", ["empresa_id", "nombre"]
    )


def downgrade():
    conn = op.get_bind()
    op.drop_constraint("uq_ruta_empresa_nombre", "rutas", type_="unique")
    op.drop_constraint("uq_categoria_empresa_codigo", "categorias", type_="unique")
    op.drop_constraint("fk_rutas_empresa", "rutas", type_="foreignkey")
    op.drop_constraint("fk_categorias_empresa", "categorias", type_="foreignkey")
    op.drop_column("rutas", "empresa_id")
    op.drop_column("categorias", "empresa_id")
    op.create_index("codigo", "categorias", ["codigo"], unique=True)
    op.create_index("nombre", "rutas", ["nombre"], unique=True)
