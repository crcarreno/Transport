"""facturación electrónica SRI

Revision ID: q5f6a7b8c9d0
Revises: p4e5f6a7b8c9
Create Date: 2026-12-14
"""

from alembic import op
import sqlalchemy as sa


revision = "q5f6a7b8c9d0"
down_revision = "p4e5f6a7b8c9"
branch_labels = None
depends_on = None


def upgrade():
    # Datos fiscales del cliente para facturación electrónica.
    op.add_column(
        "empresas",
        sa.Column(
            "tipo_identificacion",
            sa.String(2),
            nullable=False,
            server_default="04",
        ),
    )
    op.add_column(
        "empresas", sa.Column("razon_social", sa.String(160), nullable=True)
    )
    op.add_column(
        "empresas",
        sa.Column(
            "iva_codigo_porcentaje",
            sa.String(2),
            nullable=False,
            server_default="0",
        ),
    )
    op.add_column(
        "empresas",
        sa.Column(
            "precio_incluye_iva",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "empresas",
        sa.Column(
            "forma_pago_default",
            sa.String(2),
            nullable=False,
            server_default="01",
        ),
    )
    op.add_column(
        "empresas", sa.Column("plazo_default", sa.Integer(), nullable=True)
    )
    op.add_column(
        "empresas",
        sa.Column("unidad_tiempo_default", sa.String(20), nullable=True),
    )

    op.create_table(
        "sri_configuracion",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("ruc", sa.String(13), nullable=True),
        sa.Column("razon_social", sa.String(300), nullable=True),
        sa.Column("nombre_comercial", sa.String(300), nullable=True),
        sa.Column("dir_matriz", sa.String(300), nullable=True),
        sa.Column("dir_establecimiento", sa.String(300), nullable=True),
        sa.Column(
            "obligado_contabilidad",
            sa.String(2),
            nullable=False,
            server_default="NO",
        ),
        sa.Column("contribuyente_especial", sa.String(20), nullable=True),
        sa.Column("contribuyente_rimpe", sa.String(60), nullable=True),
        sa.Column("agente_retencion", sa.String(20), nullable=True),
        sa.Column(
            "estab", sa.String(3), nullable=False, server_default="001"
        ),
        sa.Column(
            "pto_emi", sa.String(3), nullable=False, server_default="001"
        ),
        sa.Column(
            "ambiente", sa.String(1), nullable=False, server_default="1"
        ),
        sa.Column(
            "version", sa.String(10), nullable=False, server_default="2.1.0"
        ),
        sa.Column(
            "iva_codigo_porcentaje",
            sa.String(2),
            nullable=False,
            server_default="0",
        ),
        sa.Column("certificado_path", sa.String(255), nullable=True),
        sa.Column(
            "certificado_password_encrypted", sa.Text(), nullable=True
        ),
        sa.Column("certificado_subject", sa.String(255), nullable=True),
        sa.Column("certificado_expira", sa.DateTime(), nullable=True),
        sa.Column("certificado_cargado_at", sa.DateTime(), nullable=True),
        sa.Column(
            "activo",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "sri_secuencias",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("configuracion_id", sa.Integer(), nullable=False),
        sa.Column("estab", sa.String(3), nullable=False),
        sa.Column("pto_emi", sa.String(3), nullable=False),
        sa.Column(
            "ultimo_secuencial",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.ForeignKeyConstraint(["configuracion_id"], ["sri_configuracion.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "configuracion_id",
            "estab",
            "pto_emi",
            name="uq_sri_secuencia_config_estab_pto",
        ),
    )
    op.create_index(
        "ix_sri_secuencias_configuracion_id",
        "sri_secuencias",
        ["configuracion_id"],
    )

    op.create_table(
        "sri_facturas",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("configuracion_id", sa.Integer(), nullable=False),
        sa.Column("empresa_id", sa.Integer(), nullable=False),
        sa.Column("usuario", sa.String(80), nullable=True),
        sa.Column("fecha_emision", sa.Date(), nullable=False),
        sa.Column("ambiente", sa.String(1), nullable=False),
        sa.Column(
            "version", sa.String(10), nullable=False, server_default="2.1.0"
        ),
        sa.Column("estab", sa.String(3), nullable=False),
        sa.Column("pto_emi", sa.String(3), nullable=False),
        sa.Column("secuencial", sa.String(9), nullable=False),
        sa.Column("codigo_numerico", sa.String(8), nullable=False),
        sa.Column("clave_acceso", sa.String(49), nullable=False),
        sa.Column(
            "estado", sa.String(20), nullable=False, server_default="firmada"
        ),
        sa.Column(
            "subtotal",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "iva",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "total",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "moneda", sa.String(10), nullable=False, server_default="DOLAR"
        ),
        sa.Column(
            "forma_pago", sa.String(2), nullable=False, server_default="01"
        ),
        sa.Column("plazo", sa.Integer(), nullable=True),
        sa.Column("unidad_tiempo", sa.String(20), nullable=True),
        sa.Column(
            "incluir_retencion_comision",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("xml_path", sa.String(255), nullable=True),
        sa.Column("xml_firmado_path", sa.String(255), nullable=True),
        sa.Column("ride_path", sa.String(255), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["configuracion_id"], ["sri_configuracion.id"]),
        sa.ForeignKeyConstraint(["empresa_id"], ["empresas.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("clave_acceso", name="uq_sri_facturas_clave_acceso"),
    )
    op.create_index(
        "ix_sri_facturas_configuracion_id",
        "sri_facturas",
        ["configuracion_id"],
    )
    op.create_index(
        "ix_sri_facturas_empresa_id", "sri_facturas", ["empresa_id"]
    )

    op.create_table(
        "sri_factura_detalles",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("factura_id", sa.Integer(), nullable=False),
        sa.Column("documento_id", sa.Integer(), nullable=False),
        sa.Column("descripcion", sa.String(300), nullable=False),
        sa.Column(
            "cantidad",
            sa.Numeric(12, 4),
            nullable=False,
            server_default="1.0000",
        ),
        sa.Column(
            "precio_unitario",
            sa.Numeric(16, 6),
            nullable=False,
            server_default="0.000000",
        ),
        sa.Column(
            "bruto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "retencion_monto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "comision_monto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "neto",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "iva_codigo_porcentaje",
            sa.String(2),
            nullable=False,
            server_default="0",
        ),
        sa.Column(
            "base_imponible",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "iva",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "total",
            sa.Numeric(12, 2),
            nullable=False,
            server_default="0.00",
        ),
        sa.Column(
            "created_at",
            sa.DateTime(),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(["factura_id"], ["sri_facturas.id"]),
        sa.ForeignKeyConstraint(["documento_id"], ["documentos.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "documento_id",
            name="uq_sri_factura_detalles_documento_id",
        ),
    )
    op.create_index(
        "ix_sri_factura_detalles_factura_id",
        "sri_factura_detalles",
        ["factura_id"],
    )


def downgrade():
    op.drop_index(
        "ix_sri_factura_detalles_factura_id",
        table_name="sri_factura_detalles",
    )
    op.drop_table("sri_factura_detalles")
    op.drop_index("ix_sri_facturas_empresa_id", table_name="sri_facturas")
    op.drop_index(
        "ix_sri_facturas_configuracion_id", table_name="sri_facturas"
    )
    op.drop_table("sri_facturas")
    op.drop_index(
        "ix_sri_secuencias_configuracion_id", table_name="sri_secuencias"
    )
    op.drop_table("sri_secuencias")
    op.drop_table("sri_configuracion")

    op.drop_column("empresas", "unidad_tiempo_default")
    op.drop_column("empresas", "plazo_default")
    op.drop_column("empresas", "forma_pago_default")
    op.drop_column("empresas", "precio_incluye_iva")
    op.drop_column("empresas", "iva_codigo_porcentaje")
    op.drop_column("empresas", "razon_social")
    op.drop_column("empresas", "tipo_identificacion")
