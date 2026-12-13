"""Suite de pruebas (unittest, sin pytest) para la app Flask "Transporte".

Las pruebas de la primera parte usan una base de datos de pruebas dedicada
(``transporte_test``): ``db.create_all()`` en ``setUp`` y ``db.drop_all()`` en
``tearDown`` para garantizar aislamiento total.

La última clase solo LEE de la base de datos real (``transporte``) para validar
que los datos migrados (categorías/rutas por empresa) están presentes y son
coherentes.
"""

import calendar
import gzip
import html as html_lib
import io
import os
import re
import shutil
import tempfile
import unittest
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from app import backup as backup_module

from app import create_app, services
from app.config import Config
from app.extensions import db
from app.logging_db import registrar_log
from app.models import (
    Abono,
    AjusteCobro,
    Camion,
    Categoria,
    Chofer,
    Documento,
    Empresa,
    Gasto,
    LiquidacionSueldo,
    LogSistema,
    Ruta,
    Tarifa,
    Usuario,
    Viaje,
    ViajeImagen,
)
from flask import template_rendered


TEST_DATABASE_URI = os.getenv(
    "TEST_DATABASE_URL",
    "mysql+pymysql://appuser:root@127.0.0.1:3306/transporte_test?charset=utf8mb4",
)
TEST_UPLOAD_FOLDER = tempfile.mkdtemp(prefix="transporte_test_uploads_")
TEST_BACKUP_FOLDER = tempfile.mkdtemp(prefix="transporte_test_backups_")


class TestConfig(Config):
    SQLALCHEMY_DATABASE_URI = TEST_DATABASE_URI
    TESTING = True
    SECRET_KEY = "test"
    UPLOAD_FOLDER = TEST_UPLOAD_FOLDER
    BACKUP_FOLDER = TEST_BACKUP_FOLDER
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024


def _last_day(year, month):
    return date(year, month, calendar.monthrange(year, month)[1])


@contextmanager
def capturar_templates(app):
    """Captura los contextos pasados a ``render_template`` durante el bloque."""
    contextos = []

    def _record(sender, template, context, **extra):
        contextos.append(context)

    template_rendered.connect(_record, app)
    try:
        yield contextos
    finally:
        template_rendered.disconnect(_record, app)


class BaseAppTestCase(unittest.TestCase):
    """Base con app de pruebas, datos mínimos y helpers de aislamiento."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app(TestConfig)

    def setUp(self):
        self.ctx = self.app.app_context()
        self.ctx.push()
        db.create_all()

        admin = Usuario(
            username="admin",
            nombre="Administrador",
            activo=True,
            rol="admin",
        )
        admin.set_password("clave-segura")

        empresa = Empresa(
            nombre="Empresa Base",
            tipo="cliente",
            ciclo_pago="mensual",
            dias_credito=0,
            dias_de_pago="",
            activo=True,
        )
        db.session.add(empresa)
        db.session.flush()

        # Categoría y ruta pertenecen obligatoriamente a la empresa.
        categoria = Categoria(
            empresa_id=empresa.id,
            codigo="B18",
            descripcion="B18",
            activo=True,
        )
        ruta = Ruta(
            empresa_id=empresa.id,
            nombre="Ruta Base",
            codigo="R1",
            tipo_ruta="Interna",
            activo=True,
        )
        chofer = Chofer(
            nombre="Chofer Base",
            cedula="0102030405",
            pct_conductor=Decimal("21.00"),
            activo=True,
        )
        camion = Camion(placa="ABC-123", marca="Chevrolet", activo=True)

        db.session.add_all([admin, categoria, ruta, chofer, camion])
        db.session.flush()

        tarifa = Tarifa(
            empresa_id=empresa.id,
            ruta_id=ruta.id,
            categoria_id=categoria.id,
            valor=Decimal("1000.00"),
        )
        db.session.add(tarifa)
        db.session.flush()

        # Guardar ids ANTES del commit para no abrir una nueva transacción.
        self.admin_id = admin.id
        self.empresa_id = empresa.id
        self.categoria_id = categoria.id
        self.ruta_id = ruta.id
        self.chofer_id = chofer.id
        self.camion_id = camion.id
        self.tarifa_id = tarifa.id

        db.session.commit()
        self.client = self.app.test_client()

    def tearDown(self):
        db.session.remove()
        db.drop_all()
        shutil.rmtree(TEST_UPLOAD_FOLDER, ignore_errors=True)
        shutil.rmtree(TEST_BACKUP_FOLDER, ignore_errors=True)
        self.ctx.pop()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def login(self):
        with self.client.session_transaction() as session:
            session["_user_id"] = str(self.admin_id)
            session["_fresh"] = True

    def reload_db(self):
        """Cierra la transacción del contexto de prueba (snapshot MySQL).

        Así las consultas de verificación ven los datos ya confirmados por las
        sesiones de las peticiones HTTP.
        """
        db.session.rollback()

    def crear_empresa(self, nombre, tipo="cliente"):
        empresa = Empresa(
            nombre=nombre,
            tipo=tipo,
            ciclo_pago="mensual",
            dias_credito=0,
            dias_de_pago="",
            activo=True,
        )
        db.session.add(empresa)
        db.session.flush()
        return empresa

    def crear_categoria(self, empresa_id, codigo, descripcion=None):
        categoria = Categoria(
            empresa_id=empresa_id,
            codigo=codigo,
            descripcion=descripcion or codigo,
            activo=True,
        )
        db.session.add(categoria)
        db.session.flush()
        return categoria

    def crear_ruta(self, empresa_id, nombre, codigo=None):
        ruta = Ruta(
            empresa_id=empresa_id,
            nombre=nombre,
            codigo=codigo,
            tipo_ruta="Interna",
            activo=True,
        )
        db.session.add(ruta)
        db.session.flush()
        return ruta

    def post_viaje(self, tarifa="1000.00", num_guia="G-001", fecha=None, pct_chofer=None):
        fecha = fecha or date.today()
        datos = {
            "fecha": fecha.isoformat(),
            "empresa_id": self.empresa_id,
            "chofer_id": self.chofer_id,
            "camion_id": self.camion_id,
            "ruta_id": self.ruta_id,
            "categoria_id": self.categoria_id,
            "num_guia": num_guia,
            "tarifa": tarifa,
        }
        if pct_chofer is not None:
            datos["pct_chofer"] = pct_chofer
        respuesta = self.client.post(
            "/viajes/nuevo", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = Viaje.query.filter_by(num_guia=num_guia).first()
        self.assertIsNotNone(viaje)
        return viaje.id

    def datos_viaje(self, num_guia, tarifa="1000.00", fecha=None, return_to=None):
        fecha = fecha or date.today()
        datos = {
            "fecha": fecha.isoformat(),
            "empresa_id": self.empresa_id,
            "chofer_id": self.chofer_id,
            "camion_id": self.camion_id,
            "ruta_id": self.ruta_id,
            "categoria_id": self.categoria_id,
            "num_guia": num_guia,
            "tarifa": tarifa,
        }
        if return_to is not None:
            datos["return_to"] = return_to
        return datos

    def crear_viaje_directo(
        self, fecha, tarifa, num_guia=None, combustible="0.00"
    ):
        """Crea un viaje sin pasar por HTTP (útil para estimaciones)."""
        viaje = Viaje(
            fecha=fecha,
            empresa_id=self.empresa_id,
            chofer_id=self.chofer_id,
            camion_id=self.camion_id,
            ruta_id=self.ruta_id,
            categoria_id=self.categoria_id,
            num_guia=num_guia,
            tarifa=Decimal(str(tarifa)),
            combustible=Decimal(str(combustible)),
        )
        db.session.add(viaje)
        db.session.flush()
        viaje_id = viaje.id
        db.session.commit()
        return viaje_id

    def crear_gasto_combustible(
        self, fecha, galones, monto, odometro=None, vehiculo_id=None
    ):
        """Carga real de combustible con odómetro opcional."""
        gasto = Gasto(
            fecha=fecha,
            tipo="combustible",
            vehiculo_id=vehiculo_id or self.camion_id,
            galones=None if galones is None else Decimal(str(galones)),
            monto=Decimal(str(monto)),
            odometro=None if odometro is None else Decimal(str(odometro)),
            estado_pago="pagado",
        )
        db.session.add(gasto)
        db.session.flush()
        gasto_id = gasto.id
        db.session.commit()
        return gasto_id

    def crear_gasto_directo(self, fecha, descripcion, monto="100.00"):
        gasto = Gasto(
            fecha=fecha,
            tipo="otros",
            descripcion=descripcion,
            monto=Decimal(str(monto)),
            estado_pago="pagado",
        )
        db.session.add(gasto)
        db.session.flush()
        gasto_id = gasto.id
        db.session.commit()
        return gasto_id


class AuthTest(BaseAppTestCase):
    def test_01_pagina_protegida_redirige_a_login(self):
        respuesta = self.client.get("/")
        self.assertEqual(302, respuesta.status_code)
        self.assertIn("/login", respuesta.headers["Location"])

    def test_02_login_credenciales_correctas(self):
        respuesta = self.client.post(
            "/login",
            data={"username": "admin", "password": "clave-segura"},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        with self.client.session_transaction() as session:
            self.assertEqual(str(self.admin_id), session.get("_user_id"))

        self.assertEqual(200, self.client.get("/").status_code)

    def test_03_login_credenciales_incorrectas(self):
        respuesta = self.client.post(
            "/login",
            data={"username": "admin", "password": "incorrecta"},
            follow_redirects=False,
        )
        self.assertEqual(200, respuesta.status_code)
        with self.client.session_transaction() as session:
            self.assertNotIn("_user_id", session)
        # Sigue sin autenticarse.
        self.assertEqual(302, self.client.get("/").status_code)


class PagesRenderTest(BaseAppTestCase):
    PAGINAS = (
        "/",
        "/empresas",
        "/empresas/nuevo",
        "/choferes",
        "/camiones",
        "/rutas",
        "/categorias",
        "/tarifas",
        "/parametros",
        "/costos-fijos",
        "/viajes",
        "/viajes/nuevo",
        "/gastos",
        "/gastos/nuevo",
        "/por-cobrar",
        "/por-pagar",
        "/pagos",
        "/balances",
        "/reportes",
        "/documentos/nuevo",
        "/configuracion/backups",
    )

    def test_todas_las_paginas_responden_200(self):
        self.login()
        for ruta in self.PAGINAS:
            with self.subTest(ruta=ruta):
                respuesta = self.client.get(ruta)
                self.assertEqual(200, respuesta.status_code, msg=f"GET {ruta}")

    def test_botones_sidebar_ocultable(self):
        self.login()
        respuesta = self.client.get("/")
        self.assertIn(b'id="sidebarHideToggle"', respuesta.data)
        self.assertIn(b'id="sidebarShowToggle"', respuesta.data)
        js_respuesta = self.client.get("/static/js/app.js")
        js = js_respuesta.data
        js_respuesta.close()
        self.assertIn(b"transporte.sidebar.collapsed", js)

    def test_formulario_permite_imagenes(self):
        self.login()
        respuesta = self.client.get("/viajes/nuevo")
        self.assertIn(b'enctype="multipart/form-data"', respuesta.data)
        self.assertIn(b'name="imagenes"', respuesta.data)
        self.assertIn(b"multiple", respuesta.data)
        self.assertIn(b'id="imagenesPreview"', respuesta.data)


class CatalogoCrudTest(BaseAppTestCase):
    def test_crear_empresa_persiste(self):
        self.login()
        respuesta = self.client.post(
            "/empresas/nuevo",
            data={
                "nombre": "Empresa Nueva",
                "tipo": "cliente",
                "ciclo_pago": "mensual",
                "dias_credito": "0",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        empresa = Empresa.query.filter_by(nombre="Empresa Nueva").first()
        self.assertIsNotNone(empresa)
        self.assertTrue(empresa.activo)

    def test_crear_empresa_guarda_pct_chofer(self):
        self.login()
        respuesta = self.client.post(
            "/empresas/nuevo",
            data={
                "nombre": "Empresa con Porcentaje",
                "tipo": "cliente",
                "ciclo_pago": "mensual",
                "dias_credito": "0",
                "pct_chofer_default": "23.00",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        empresa = Empresa.query.filter_by(nombre="Empresa con Porcentaje").first()
        self.assertIsNotNone(empresa)
        self.assertEqual(Decimal("23.00"), empresa.pct_chofer_default)

    def test_crear_ruta_persiste_con_empresa(self):
        self.login()
        respuesta = self.client.post(
            "/rutas/nuevo",
            data={
                "empresa_id": self.empresa_id,
                "nombre": "Ruta Nueva",
                "tipo_ruta": "Externa",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        ruta = Ruta.query.filter_by(nombre="Ruta Nueva").first()
        self.assertIsNotNone(ruta)
        self.assertEqual(self.empresa_id, ruta.empresa_id)

    def test_crear_ruta_sin_empresa_no_persiste(self):
        self.login()
        respuesta = self.client.post(
            "/rutas/nuevo",
            data={
                "nombre": "Ruta Sin Empresa",
                "tipo_ruta": "Interna",
                "activo": "on",
            },
            follow_redirects=False,
        )
        # Redirige con error y no crea la ruta.
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(Ruta.query.filter_by(nombre="Ruta Sin Empresa").first())

    def test_crear_categoria_persiste_con_empresa(self):
        self.login()
        respuesta = self.client.post(
            "/categorias/nuevo",
            data={
                "empresa_id": self.empresa_id,
                "codigo": "C74",
                "descripcion": "C74",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        categoria = Categoria.query.filter_by(codigo="C74").first()
        self.assertIsNotNone(categoria)
        self.assertEqual(self.empresa_id, categoria.empresa_id)

    def test_crear_categoria_sin_empresa_no_persiste(self):
        self.login()
        respuesta = self.client.post(
            "/categorias/nuevo",
            data={"codigo": "C99", "descripcion": "C99", "activo": "on"},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(Categoria.query.filter_by(codigo="C99").first())

    def test_crear_tarifa_persiste(self):
        # Ruta distinta (misma empresa) para no chocar con la tarifa base.
        nueva_ruta = self.crear_ruta(self.empresa_id, "Ruta Tarifa")
        db.session.commit()
        nueva_ruta_id = nueva_ruta.id

        self.login()
        respuesta = self.client.post(
            "/tarifas/nuevo",
            data={
                "empresa_id": self.empresa_id,
                "ruta_id": nueva_ruta_id,
                "categoria_id": self.categoria_id,
                "valor": "850.50",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        tarifa = Tarifa.query.filter_by(
            empresa_id=self.empresa_id,
            ruta_id=nueva_ruta_id,
            categoria_id=self.categoria_id,
        ).first()
        self.assertIsNotNone(tarifa)
        self.assertEqual(Decimal("850.50"), tarifa.valor)

    def test_crear_tarifa_duplicada_no_lanza_500(self):
        self.login()
        respuesta = self.client.post(
            "/tarifas/nuevo",
            data={
                "empresa_id": self.empresa_id,
                "ruta_id": self.ruta_id,
                "categoria_id": self.categoria_id,
                "valor": "999.99",
            },
            follow_redirects=False,
        )
        # No debe explotar: redirige (302) y no persiste el duplicado.
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        total = Tarifa.query.filter_by(
            empresa_id=self.empresa_id,
            ruta_id=self.ruta_id,
            categoria_id=self.categoria_id,
        ).count()
        self.assertEqual(1, total)
        self.assertEqual(
            Decimal("1000.00"),
            Tarifa.query.filter_by(id=self.tarifa_id).first().valor,
        )

    def test_crear_tarifa_con_ruta_o_categoria_de_otra_empresa_no_persiste(self):
        otra = self.crear_empresa("Empresa Ajena")
        ruta_ajena = self.crear_ruta(otra.id, "Ruta Ajena")
        categoria_ajena = self.crear_categoria(otra.id, "X9")
        db.session.commit()
        ruta_ajena_id = ruta_ajena.id
        categoria_ajena_id = categoria_ajena.id

        self.login()
        casos = (
            (
                "ruta_ajena",
                {
                    "empresa_id": self.empresa_id,
                    "ruta_id": ruta_ajena_id,
                    "categoria_id": self.categoria_id,
                    "valor": "123.45",
                },
            ),
            (
                "categoria_ajena",
                {
                    "empresa_id": self.empresa_id,
                    "ruta_id": self.ruta_id,
                    "categoria_id": categoria_ajena_id,
                    "valor": "123.45",
                },
            ),
        )
        for nombre, datos in casos:
            with self.subTest(caso=nombre):
                respuesta = self.client.post(
                    "/tarifas/nuevo", data=datos, follow_redirects=False
                )
                self.assertEqual(302, respuesta.status_code)
                self.reload_db()
                # Solo debe existir la tarifa base creada en setUp.
                self.assertEqual(1, Tarifa.query.count())
                self.assertIsNone(
                    Tarifa.query.filter_by(
                        empresa_id=self.empresa_id,
                        ruta_id=datos["ruta_id"],
                        categoria_id=datos["categoria_id"],
                    ).first()
                )


class AislamientoEmpresaTest(BaseAppTestCase):
    """Categorías y rutas son únicas por empresa, no globalmente."""

    def setUp(self):
        super().setUp()
        empresa_b = self.crear_empresa("Empresa B")
        ruta_compartida_a = self.crear_ruta(self.empresa_id, "Ruta Compartida")
        db.session.commit()
        self.empresa_b_id = empresa_b.id
        self.ruta_compartida_a_id = ruta_compartida_a.id

        self.login()

        # Crear B18 en B por formulario: debe permitirse aunque ya exista en A.
        respuesta = self.client.post(
            "/categorias/nuevo",
            data={
                "empresa_id": self.empresa_b_id,
                "codigo": "B18",
                "descripcion": "B18",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)

        # Crear ruta con el mismo nombre en B por formulario: debe permitirse.
        respuesta = self.client.post(
            "/rutas/nuevo",
            data={
                "empresa_id": self.empresa_b_id,
                "nombre": "Ruta Compartida",
                "tipo_ruta": "Interna",
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)

        self.reload_db()
        categoria_b = Categoria.query.filter_by(
            empresa_id=self.empresa_b_id, codigo="B18"
        ).one()
        ruta_b = Ruta.query.filter_by(
            empresa_id=self.empresa_b_id, nombre="Ruta Compartida"
        ).one()
        self.categoria_b18_b_id = categoria_b.id
        self.ruta_compartida_b_id = ruta_b.id

    def test_categoria_b18_permitida_en_ambas_empresas(self):
        categorias_a = Categoria.query.filter_by(
            empresa_id=self.empresa_id, codigo="B18"
        ).all()
        categorias_b = Categoria.query.filter_by(
            empresa_id=self.empresa_b_id, codigo="B18"
        ).all()
        self.assertEqual(1, len(categorias_a))
        self.assertEqual(1, len(categorias_b))
        self.assertNotEqual(categorias_a[0].id, categorias_b[0].id)
        self.assertEqual(self.empresa_id, categorias_a[0].empresa_id)
        self.assertEqual(self.empresa_b_id, categorias_b[0].empresa_id)

    def test_ruta_mismo_nombre_permitida_en_ambas_empresas(self):
        rutas_a = Ruta.query.filter_by(
            empresa_id=self.empresa_id, nombre="Ruta Compartida"
        ).all()
        rutas_b = Ruta.query.filter_by(
            empresa_id=self.empresa_b_id, nombre="Ruta Compartida"
        ).all()
        self.assertEqual(1, len(rutas_a))
        self.assertEqual(1, len(rutas_b))
        self.assertNotEqual(rutas_a[0].id, rutas_b[0].id)
        self.assertEqual(self.empresa_id, rutas_a[0].empresa_id)
        self.assertEqual(self.empresa_b_id, rutas_b[0].empresa_id)

    def test_api_rutas_filtra_por_empresa(self):
        datos_a = self.client.get(
            f"/api/rutas?empresa_id={self.empresa_id}"
        ).get_json()
        ids_a = {item["id"] for item in datos_a}
        self.assertIn(self.ruta_id, ids_a)
        self.assertIn(self.ruta_compartida_a_id, ids_a)
        self.assertNotIn(self.ruta_compartida_b_id, ids_a)
        self.assertTrue(
            all(item["empresa_id"] == self.empresa_id for item in datos_a),
            datos_a,
        )

        datos_b = self.client.get(
            f"/api/rutas?empresa_id={self.empresa_b_id}"
        ).get_json()
        ids_b = {item["id"] for item in datos_b}
        self.assertIn(self.ruta_compartida_b_id, ids_b)
        self.assertNotIn(self.ruta_id, ids_b)
        self.assertNotIn(self.ruta_compartida_a_id, ids_b)
        self.assertTrue(
            all(item["empresa_id"] == self.empresa_b_id for item in datos_b),
            datos_b,
        )

    def test_api_categorias_filtra_por_empresa(self):
        datos_a = self.client.get(
            f"/api/categorias?empresa_id={self.empresa_id}"
        ).get_json()
        ids_a = {item["id"] for item in datos_a}
        self.assertIn(self.categoria_id, ids_a)
        self.assertNotIn(self.categoria_b18_b_id, ids_a)

        datos_b = self.client.get(
            f"/api/categorias?empresa_id={self.empresa_b_id}"
        ).get_json()
        ids_b = {item["id"] for item in datos_b}
        self.assertIn(self.categoria_b18_b_id, ids_b)
        self.assertNotIn(self.categoria_id, ids_b)

    def test_api_rutas_incluye_ruta_sin_tarifa_con_valor_null(self):
        ruta_sin_tarifa = self.crear_ruta(self.empresa_id, "Ruta Sin Tarifa")
        db.session.commit()
        ruta_sin_tarifa_id = ruta_sin_tarifa.id

        datos = self.client.get(
            f"/api/rutas?empresa_id={self.empresa_id}"
        ).get_json()
        item = next(
            (fila for fila in datos if fila["id"] == ruta_sin_tarifa_id), None
        )
        self.assertIsNotNone(item)
        self.assertIn("valor", item)
        self.assertIsNone(item["valor"])


class ApiJsonTest(BaseAppTestCase):
    def setUp(self):
        super().setUp()
        self.login()

    def test_api_rutas(self):
        respuesta = self.client.get(
            f"/api/rutas?empresa_id={self.empresa_id}&q=Base"
        )
        self.assertEqual(200, respuesta.status_code)
        datos = respuesta.get_json()
        self.assertIsInstance(datos, list)
        self.assertEqual(1, len(datos))
        self.assertEqual(self.ruta_id, datos[0]["id"])
        self.assertEqual(1000.0, datos[0]["valor"])

    def test_api_tarifa(self):
        respuesta = self.client.get(
            "/api/tarifa"
            f"?empresa_id={self.empresa_id}"
            f"&ruta_id={self.ruta_id}"
            f"&categoria_id={self.categoria_id}"
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual({"valor": 1000.0}, respuesta.get_json())

    def test_api_tarifa_ruta_de_otra_empresa_devuelve_null(self):
        otra = self.crear_empresa("Empresa API Ajena")
        ruta_ajena = self.crear_ruta(otra.id, "Ruta API Ajena")
        db.session.commit()
        respuesta = self.client.get(
            "/api/tarifa"
            f"?empresa_id={self.empresa_id}"
            f"&ruta_id={ruta_ajena.id}"
            f"&categoria_id={self.categoria_id}"
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual({"valor": None}, respuesta.get_json())

    def test_api_empresas(self):
        respuesta = self.client.get("/api/empresas?q=Empresa")
        self.assertEqual(200, respuesta.status_code)
        datos = respuesta.get_json()
        self.assertIsInstance(datos, list)
        self.assertTrue(
            any(item["id"] == self.empresa_id for item in datos), datos
        )

    def test_api_categorias(self):
        respuesta = self.client.get(
            f"/api/categorias?empresa_id={self.empresa_id}&ruta_id={self.ruta_id}"
        )
        self.assertEqual(200, respuesta.status_code)
        datos = respuesta.get_json()
        self.assertEqual(1, len(datos))
        self.assertEqual("B18", datos[0]["codigo"])
        self.assertEqual(1000.0, datos[0]["valor"])


class ViajeTest(BaseAppTestCase):
    def test_viaje_crea_documento_cobro_y_calcula_chofer(self):
        self.login()
        viaje_id = self.post_viaje(tarifa="1000.00", num_guia="G-100")

        viaje = db.session.get(Viaje, viaje_id)
        self.assertIsNotNone(viaje)
        self.assertEqual(self.empresa_id, viaje.empresa_id)
        self.assertEqual(self.ruta_id, viaje.ruta_id)
        self.assertEqual(self.categoria_id, viaje.categoria_id)
        # pct_chofer se toma del chofer (21.00 %) al no venir en el formulario.
        self.assertEqual(Decimal("21.00"), viaje.pct_chofer)
        self.assertEqual(Decimal("210.00"), viaje.valor_chofer)
        self.assertEqual("pendiente", viaje.estado_cobro)

        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro"
        ).first()
        self.assertIsNotNone(documento)
        self.assertEqual(Decimal("1000.00"), documento.monto_total)
        self.assertIsNotNone(documento.fecha_vencimiento)
        self.assertEqual(documento.fecha_vencimiento, viaje.fecha_vencimiento)

    def test_viaje_usa_pct_empresa_sobre_chofer(self):
        empresa = db.session.get(Empresa, self.empresa_id)
        empresa.pct_chofer_default = Decimal("23.00")
        db.session.commit()

        self.login()
        viaje_id = self.post_viaje(tarifa="1000.00", num_guia="G-PCT-EMP")
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual(Decimal("23.00"), viaje.pct_chofer)
        self.assertEqual(Decimal("230.00"), viaje.valor_chofer)

    def test_viaje_manual_tiene_prioridad_sobre_empresa(self):
        empresa = db.session.get(Empresa, self.empresa_id)
        empresa.pct_chofer_default = Decimal("23.00")
        db.session.commit()

        self.login()
        viaje_id = self.post_viaje(
            tarifa="1000.00", num_guia="G-PCT-MAN", pct_chofer="20"
        )
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual(Decimal("20.00"), viaje.pct_chofer)
        self.assertEqual(Decimal("200.00"), viaje.valor_chofer)

    def test_viaje_con_ruta_de_otra_empresa_no_persiste(self):
        otra = self.crear_empresa("Empresa Viaje Ajena")
        ruta_ajena = self.crear_ruta(otra.id, "Ruta Viaje Ajena")
        categoria_ajena = self.crear_categoria(otra.id, "Z1")
        db.session.commit()

        self.login()
        respuesta = self.client.post(
            "/viajes/nuevo",
            data={
                "fecha": date.today().isoformat(),
                "empresa_id": self.empresa_id,
                "chofer_id": self.chofer_id,
                "camion_id": self.camion_id,
                "ruta_id": ruta_ajena.id,
                "categoria_id": categoria_ajena.id,
                "num_guia": "G-OTRA",
                "tarifa": "1000.00",
            },
            follow_redirects=False,
        )
        # Redirige con error y no persiste el viaje ni su documento.
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(Viaje.query.filter_by(num_guia="G-OTRA").first())
        self.assertEqual(0, Documento.query.filter_by(tipo="cobro").count())


class RetencionComisionTest(BaseAppTestCase):
    def setUp(self):
        super().setUp()
        self.login()

    def _crear_viaje(self, num_guia="RET-001", retencion="1.00", comision="2.00", override=None):
        empresa = db.session.get(Empresa, self.empresa_id)
        empresa.retencion_pct = Decimal(retencion)
        empresa.comision_pct = Decimal(comision)
        db.session.commit()

        datos = {
            "fecha": date.today().isoformat(),
            "empresa_id": self.empresa_id,
            "chofer_id": self.chofer_id,
            "camion_id": self.camion_id,
            "ruta_id": self.ruta_id,
            "categoria_id": self.categoria_id,
            "num_guia": num_guia,
            "tarifa": "1000.00",
            "estiva_chofer": "100.00",
        }
        if override is not None:
            datos.update(override)
        respuesta = self.client.post(
            "/viajes/nuevo", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = Viaje.query.filter_by(num_guia=num_guia).one()
        return viaje, Documento.query.filter_by(
            viaje_id=viaje.id, tipo="cobro", anulado=False
        ).one()

    def test_retencion_y_comision_netean_cxc(self):
        viaje, documento = self._crear_viaje()
        self.assertEqual(Decimal("10.00"), viaje.retencion_monto)
        self.assertEqual(Decimal("20.00"), viaje.comision_monto)
        self.assertEqual(Decimal("1070.00"), viaje.neto_cobrar)
        self.assertEqual(Decimal("1070.00"), documento.monto_total)
        self.assertEqual(Decimal("1100.00"), documento.monto_bruto)
        # Utilidad = tarifa - costos - comisión - retención (la retención se
        # considera recuperable a largo plazo, pero reduce la utilidad).
        self.assertEqual(
            viaje.tarifa
            - viaje.total_costos
            - viaje.comision_monto
            - viaje.retencion_monto,
            viaje.utilidad,
        )
        self.assertEqual(Decimal("760.00"), viaje.utilidad)

        detalle = self.client.get(f"/documentos/{documento.id}")
        self.assertEqual(200, detalle.status_code)
        self.assertIn("Retención", detalle.get_data(as_text=True))
        detalle.close()

    def test_empresa_sin_descuentos_no_aplica(self):
        viaje, documento = self._crear_viaje(
            num_guia="RET-002", retencion="0.00", comision="0.00"
        )
        self.assertEqual(Decimal("0.00"), viaje.retencion_monto)
        self.assertEqual(Decimal("0.00"), viaje.comision_monto)
        self.assertEqual(Decimal("1100.00"), viaje.neto_cobrar)
        self.assertEqual(Decimal("1100.00"), documento.monto_total)

    def test_override_por_viaje(self):
        viaje, documento = self._crear_viaje(
            num_guia="RET-003",
            retencion="5.00",
            comision="10.00",
            override={"retencion_pct": "0", "comision_pct": "0"},
        )
        self.assertEqual(Decimal("0.00"), viaje.retencion_monto)
        self.assertEqual(Decimal("0.00"), viaje.comision_monto)
        self.assertEqual(Decimal("1100.00"), documento.monto_total)

    def test_retencion_recuperada_parcial_y_total(self):
        viaje, _documento = self._crear_viaje(num_guia="RET-004")
        respuesta = self.client.post(
            f"/viajes/{viaje.id}/retencion-recuperada",
            data={"monto": "4.00", "fecha": date.today().isoformat()},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = db.session.get(Viaje, viaje.id)
        self.assertEqual("parcial", viaje.retencion_estado)
        self.assertEqual(Decimal("6.00"), viaje.retencion_pendiente)

        respuesta = self.client.post(
            f"/viajes/{viaje.id}/retencion-recuperada",
            data={"monto": "6.00", "fecha": date.today().isoformat()},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = db.session.get(Viaje, viaje.id)
        self.assertEqual("recuperada", viaje.retencion_estado)
        self.assertEqual(Decimal("0.00"), viaje.retencion_pendiente)

    def test_ajuste_cobro_cierra_cxc_con_abono_bruto(self):
        viaje = self.post_viaje(num_guia="RET-005")
        self.reload_db()
        documento = Documento.query.filter_by(
            viaje_id=viaje, tipo="cobro", anulado=False
        ).one()
        abono = Abono(
            documento=documento,
            fecha=date.today(),
            monto=documento.monto_total,
            metodo="transferencia",
        )
        ajuste = AjusteCobro(
            documento=documento,
            tipo="retencion",
            monto=Decimal("-10.00"),
            fecha=date.today(),
        )
        db.session.add_all([abono, ajuste])
        db.session.commit()
        self.reload_db()
        documento = db.session.get(Documento, documento.id)
        self.assertEqual(
            documento.monto_total - Decimal("10.00"),
            documento.monto_pagado,
        )
        self.assertEqual(Decimal("10.00"), documento.saldo)


class AbonoTest(BaseAppTestCase):
    def test_abono_parcial_y_total_actualiza_estados(self):
        self.login()
        viaje_id = self.post_viaje(tarifa="1000.00", num_guia="G-200")

        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro"
        ).first()
        self.assertIsNotNone(documento)
        documento_id = documento.id

        # Abono de la mitad.
        respuesta = self.client.post(
            f"/documentos/{documento_id}/abonar",
            data={
                "monto": "500.00",
                "fecha": date.today().isoformat(),
                "metodo": "efectivo",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()

        documento = db.session.get(Documento, documento_id)
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual("parcial", documento.estado)
        self.assertEqual(Decimal("500.00"), documento.saldo)
        self.assertEqual("parcial", viaje.estado_cobro)

        # Abono del resto.
        respuesta = self.client.post(
            f"/documentos/{documento_id}/abonar",
            data={
                "monto": "500.00",
                "fecha": date.today().isoformat(),
                "metodo": "transferencia",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()

        documento = db.session.get(Documento, documento_id)
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual("pagado", documento.estado)
        self.assertEqual(Decimal("0.00"), documento.saldo)
        self.assertEqual("cobrado", viaje.estado_cobro)
        self.assertEqual(date.today(), viaje.fecha_cobro)


class GastoTest(BaseAppTestCase):
    def test_gasto_pendiente_crea_documento_pago(self):
        self.login()
        respuesta = self.client.post(
            "/gastos/nuevo",
            data={
                "fecha": date.today().isoformat(),
                "tipo": "combustible",
                "monto": "200.00",
                "estado_pago": "pendiente",
                "descripcion": "Combustible pendiente",
                "vehiculo_id": self.camion_id,
                "fecha_vencimiento": date.today().isoformat(),
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()

        gasto = Gasto.query.filter_by(descripcion="Combustible pendiente").first()
        self.assertIsNotNone(gasto)
        documento = Documento.query.filter_by(
            gasto_id=gasto.id, tipo="pago"
        ).first()
        self.assertIsNotNone(documento)
        self.assertEqual(Decimal("200.00"), documento.monto_total)

    def test_gasto_pagado_no_crea_documento_pendiente(self):
        self.login()
        respuesta = self.client.post(
            "/gastos/nuevo",
            data={
                "fecha": date.today().isoformat(),
                "tipo": "otros",
                "monto": "50.00",
                "estado_pago": "pagado",
                "descripcion": "Gasto ya pagado",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()

        gasto = Gasto.query.filter_by(descripcion="Gasto ya pagado").first()
        self.assertIsNotNone(gasto)
        self.assertIsNone(Documento.query.filter_by(gasto_id=gasto.id).first())

    def test_gasto_pagado_no_confunde_documento_huerfano(self):
        """Regresion: un Gasto nuevo sin flush no debe tocar documentos gasto_id NULL."""
        huerfano = Documento(
            tipo="pago",
            acreedor_nombre="Huerfano",
            concepto="Documento huerfano",
            monto_total=Decimal("10.00"),
            fecha_emision=date.today(),
            estado="pendiente",
        )
        db.session.add(huerfano)
        db.session.commit()
        huerfano_id = huerfano.id

        gasto = Gasto(
            fecha=date.today(),
            tipo="otros",
            monto=Decimal("50.00"),
            estado_pago="pagado",
            descripcion="Gasto pagado regresion",
        )
        db.session.add(gasto)
        services.sync_documento_gasto(gasto)
        db.session.commit()

        self.assertIsNotNone(db.session.get(Documento, huerfano_id))
        self.assertIsNone(
            Documento.query.filter_by(gasto_id=gasto.id, tipo="pago").first()
        )

    def test_documento_de_liquidacion_no_se_borra_desde_gasto(self):
        gasto = Gasto(
            fecha=date.today(),
            tipo="sueldo",
            monto=Decimal("100.00"),
            estado_pago="pagado",
            descripcion="Sueldo vinculado",
        )
        db.session.add(gasto)
        db.session.flush()

        documento = Documento(
            tipo="pago",
            gasto_id=gasto.id,
            concepto="Sueldo vinculado",
            monto_total=Decimal("100.00"),
            fecha_emision=date.today(),
            estado="pendiente",
        )
        db.session.add(documento)
        db.session.flush()

        liquidacion = LiquidacionSueldo(
            chofer_id=self.chofer_id,
            anio=2026,
            mes=1,
            quincena=1,
            fecha_inicio=date(2026, 1, 1),
            fecha_fin=date(2026, 1, 15),
            fecha_pago=date(2026, 1, 15),
            gasto_id=gasto.id,
            documento_id=documento.id,
        )
        db.session.add(liquidacion)
        db.session.commit()

        services.sync_documento_gasto(gasto)
        db.session.commit()

        self.assertIsNotNone(db.session.get(Documento, documento.id))


class ConfiguracionTest(BaseAppTestCase):
    def _crear_usuario(
        self, username="operador", rol="operador", activo=True, password="clave123"
    ):
        usuario = Usuario(
            username=username, nombre=username, rol=rol, activo=activo
        )
        usuario.set_password(password)
        db.session.add(usuario)
        db.session.commit()
        return usuario

    def test_admin_accede_configuracion(self):
        self.login()
        for url in (
            "/configuracion/logs",
            "/configuracion/usuarios",
            "/configuracion/permisos",
        ):
            self.assertEqual(200, self.client.get(url).status_code)

    def test_operador_no_accede_configuracion(self):
        self._crear_usuario("operador")
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={"username": "operador", "password": "clave123"},
                follow_redirects=True,
            )
            self.assertEqual(403, client.get("/configuracion/logs").status_code)

    def test_usuario_inactivo_no_inicia_sesion(self):
        self._crear_usuario("inactivo", activo=False)
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={"username": "inactivo", "password": "clave123"},
                follow_redirects=True,
            )
            with client.session_transaction() as session:
                self.assertNotIn("_user_id", session)

    def test_crud_usuario(self):
        self.login()
        respuesta = self.client.post(
            "/configuracion/usuarios/nuevo",
            data={
                "username": "nuevo",
                "nombre": "Usuario Nuevo",
                "rol": "operador",
                "activo": "on",
                "password": "clave123",
                "password_confirm": "clave123",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        usuario = Usuario.query.filter_by(username="nuevo").first()
        self.assertIsNotNone(usuario)
        self.assertTrue(usuario.check_password("clave123"))
        self.assertFalse(usuario.is_admin)
        usuario_id = usuario.id

        respuesta = self.client.post(
            f"/configuracion/usuarios/{usuario_id}/editar",
            data={
                "username": "nuevo",
                "nombre": "Usuario Editado",
                "rol": "operador",
                "activo": "on",
                "password": "",
                "password_confirm": "",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        usuario = db.session.get(Usuario, usuario_id)
        self.assertEqual("Usuario Editado", usuario.nombre)

        respuesta = self.client.post(
            f"/configuracion/usuarios/{usuario_id}/eliminar",
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(db.session.get(Usuario, usuario_id))

    def test_no_desactivar_ultimo_admin(self):
        self.login()
        respuesta = self.client.post(
            f"/configuracion/usuarios/{self.admin_id}/editar",
            data={
                "username": "admin",
                "nombre": "Administrador",
                "rol": "admin",
                "password": "",
                "password_confirm": "",
            },
            follow_redirects=False,
        )
        self.assertIn(respuesta.status_code, (200, 302))
        self.reload_db()
        admin = db.session.get(Usuario, self.admin_id)
        self.assertTrue(admin.activo)
        self.assertTrue(admin.is_admin)

    def test_logs_registra_filtra_y_limpia(self):
        self.login()
        registrar_log("ERROR", "Error de prueba configuracion", logger="test")
        self.reload_db()
        respuesta = self.client.get(
            "/configuracion/logs?nivel=ERROR&q=Error+de+prueba"
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertIn("Error de prueba configuracion", respuesta.get_data(as_text=True))

        viejo = LogSistema(
            nivel="INFO",
            logger="test",
            mensaje="Log viejo",
            fecha=datetime.utcnow() - timedelta(days=40),
        )
        db.session.add(viejo)
        db.session.commit()
        viejo_id = viejo.id

        respuesta = self.client.post(
            "/configuracion/logs/limpiar", data={"dias": "30"}
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(db.session.get(LogSistema, viejo_id))

    def test_version_y_dashboard(self):
        version = self.client.get("/version")
        self.assertEqual(200, version.status_code)
        data = version.get_json()
        self.assertIn("version", data)
        self.assertIn("build", data)

        self.login()
        dashboard = self.client.get("/").get_data(as_text=True)
        self.assertIn("build", dashboard)
        self.assertIn("/configuracion/logs", dashboard)


class BackupTest(BaseAppTestCase):
    def _crear_usuario(self, username="operador", rol="operador", activo=True):
        usuario = Usuario(
            username=username, nombre=username, rol=rol, activo=activo
        )
        usuario.set_password("clave123")
        db.session.add(usuario)
        db.session.commit()
        return usuario

    def _archivo(self, nombre="respaldo.sql.gz", contenido=None):
        ruta = Path(TEST_BACKUP_FOLDER) / nombre
        ruta.parent.mkdir(parents=True, exist_ok=True)
        if contenido is None:
            contenido = gzip.compress(
                b"-- MySQL dump\nCREATE TABLE prueba (id int);\n"
            )
        ruta.write_bytes(contenido)
        return ruta

    def test_pagina_backups_admin(self):
        self.login()
        respuesta = self.client.get("/configuracion/backups")
        self.assertEqual(200, respuesta.status_code)
        self.assertIn(b"Respaldos de la base de datos", respuesta.data)

    def test_pagina_backups_operador_403(self):
        operador = self._crear_usuario()
        with self.client.session_transaction() as session:
            session.clear()
            session["_user_id"] = str(operador.id)
            session["_fresh"] = True
        self.assertEqual(
            403, self.client.get("/configuracion/backups").status_code
        )

    def test_descargar_y_eliminar_respaldo(self):
        self.login()
        ruta = self._archivo("descarga.sql.gz")
        respuesta = self.client.get(
            "/configuracion/backups/descarga.sql.gz/descargar"
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual(ruta.read_bytes(), respuesta.data)
        respuesta.close()

        respuesta = self.client.post(
            "/configuracion/backups/descarga.sql.gz/eliminar"
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertFalse(ruta.exists())

    def test_restaurar_exige_confirmacion(self):
        self.login()
        self._archivo("restaurar.sql.gz")
        with patch(
            "app.blueprints.configuracion.restaurar_respaldo"
        ) as restaurar:
            respuesta = self.client.post(
                "/configuracion/backups/restaurar.sql.gz/restaurar",
                data={"confirmacion": "NO"},
            )
            self.assertEqual(302, respuesta.status_code)
            restaurar.assert_not_called()

            respuesta = self.client.post(
                "/configuracion/backups/restaurar.sql.gz/restaurar",
                data={"confirmacion": "RESTAURAR"},
            )
            self.assertEqual(302, respuesta.status_code)
            restaurar.assert_called_once()

    def test_restaurar_archivo_subido(self):
        self.login()
        with patch(
            "app.blueprints.configuracion.restaurar_respaldo"
        ) as restaurar:
            restaurar.return_value = Path("pre_restore_test.sql.gz")
            respuesta = self.client.post(
                "/configuracion/backups/restaurar-subir",
                data={
                    "confirmacion": "RESTAURAR",
                    "archivo": (
                        io.BytesIO(b"-- MySQL dump\nCREATE TABLE x (id int);\n"),
                        "subido.sql",
                    ),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(302, respuesta.status_code)
            restaurar.assert_called_once()
            self.assertTrue(
                any(
                    item.name.startswith("subido_")
                    for item in Path(TEST_BACKUP_FOLDER).glob("*.sql")
                )
            )

    def test_rechaza_extension_no_sql(self):
        self.login()
        with patch(
            "app.blueprints.configuracion.restaurar_respaldo"
        ) as restaurar:
            respuesta = self.client.post(
                "/configuracion/backups/restaurar-subir",
                data={
                    "confirmacion": "RESTAURAR",
                    "archivo": (io.BytesIO(b"texto"), "respaldo.zip"),
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(302, respuesta.status_code)
            restaurar.assert_not_called()

    def test_crear_respaldo_con_subprocess_simulado(self):
        class FakeProcess:
            def __init__(self):
                self.stdout = io.BytesIO(
                    b"-- MySQL dump\nCREATE TABLE prueba (id int);\n" * 20
                )
                self.stderr = io.BytesIO(b"")

            def wait(self, timeout=None):
                return 0

        with patch.object(
            backup_module, "_database",
            return_value={
                "host": "localhost",
                "port": "3306",
                "user": "test",
                "password": "",
                "database": "test",
            },
        ), patch.object(
            backup_module.shutil, "which", side_effect=lambda name: name
        ), patch.object(
            backup_module.subprocess, "Popen", return_value=FakeProcess()
        ):
            ruta = backup_module.crear_respaldo()
        self.assertTrue(ruta.exists())
        self.assertGreater(ruta.stat().st_size, 100)
        items = backup_module.listar_respaldos()
        self.assertEqual(ruta.name, items[0]["name"])

    def test_crear_respaldo_sin_binario(self):
        with patch.object(backup_module.shutil, "which", return_value=None):
            with self.assertRaises(backup_module.BackupError):
                backup_module.crear_respaldo()

    def test_rechaza_dump_invalido(self):
        ruta = self._archivo("invalido.sql", b"esto no es un respaldo")
        with self.assertRaises(backup_module.BackupError):
            backup_module.restaurar_respaldo(ruta)


class ViaticoDiaTest(BaseAppTestCase):
    def _post_viaje(self, num_guia, viatico="5.00", fecha=None, follow_redirects=False):
        fecha = fecha or date.today()
        return self.client.post(
            "/viajes/nuevo",
            data={
                "fecha": fecha.isoformat(),
                "empresa_id": self.empresa_id,
                "chofer_id": self.chofer_id,
                "camion_id": self.camion_id,
                "ruta_id": self.ruta_id,
                "categoria_id": self.categoria_id,
                "num_guia": num_guia,
                "tarifa": "1000.00",
                "viatico": viatico,
            },
            follow_redirects=follow_redirects,
        )

    def test_api_viatico_dia_y_exclusion(self):
        self.login()
        self._post_viaje("V-1", "5.00")
        self._post_viaje("V-2", "3.00")
        self.reload_db()

        primero = Viaje.query.filter_by(num_guia="V-1").first()
        fecha = primero.fecha.isoformat()
        respuesta = self.client.get(
            f"/api/viatico-dia?chofer_id={self.chofer_id}&fecha={fecha}"
        )
        self.assertEqual(200, respuesta.status_code)
        data = respuesta.get_json()
        self.assertEqual(8.0, data["total"])
        self.assertEqual(2, data["cantidad"])

        respuesta = self.client.get(
            f"/api/viatico-dia?chofer_id={self.chofer_id}&fecha={fecha}&viaje_id={primero.id}"
        )
        data = respuesta.get_json()
        self.assertEqual(3.0, data["total"])
        self.assertEqual(1, data["cantidad"])

    def test_segundo_viaje_avisa_pero_guarda(self):
        self.login()
        self._post_viaje("V-A", "5.00")
        respuesta = self._post_viaje("V-B", "5.00", follow_redirects=True)
        self.assertEqual(200, respuesta.status_code)
        self.assertIn("Aviso: ya existe", respuesta.get_data(as_text=True))
        self.reload_db()
        self.assertIsNotNone(Viaje.query.filter_by(num_guia="V-B").first())

    def test_otro_dia_no_avisa(self):
        self.login()
        self._post_viaje("V-DIA1", "5.00", fecha=date(2026, 12, 10))
        respuesta = self._post_viaje(
            "V-DIA2", "5.00", fecha=date(2026, 12, 11), follow_redirects=True
        )
        self.assertNotIn("Aviso: ya existe", respuesta.get_data(as_text=True))

    def test_formulario_tiene_aviso_modal_y_svg(self):
        self.login()
        formulario = self.client.get("/viajes/nuevo").get_data(as_text=True)
        self.assertIn('id="viaticoDiaAlerta"', formulario)
        self.assertIn('id="viaticoConfirmModal"', formulario)
        self.assertIn('id="viaticoConfirmNo"', formulario)
        self.assertIn('id="viaticoConfirmSi"', formulario)
        self.assertIn("data-viatico-dia-url", formulario)

        dashboard = self.client.get("/").get_data(as_text=True)
        self.assertIn("<svg", dashboard)


class BalanceTest(BaseAppTestCase):
    def test_resumen_periodo_y_paginas_de_balances(self):
        hoy = date.today()
        desde = date(hoy.year, hoy.month, 1)
        hasta = _last_day(hoy.year, hoy.month)

        # Datos controlados: viaje 1000, gasto pendiente 200 y abono 400.
        viaje = Viaje(
            fecha=hoy,
            empresa_id=self.empresa_id,
            chofer_id=self.chofer_id,
            camion_id=self.camion_id,
            ruta_id=self.ruta_id,
            categoria_id=self.categoria_id,
            tarifa=Decimal("1000.00"),
        )
        db.session.add(viaje)
        db.session.flush()
        services.sync_documento_viaje(viaje)

        gasto = Gasto(
            fecha=hoy,
            tipo="combustible",
            monto=Decimal("200.00"),
            estado_pago="pendiente",
        )
        db.session.add(gasto)
        db.session.flush()
        services.sync_documento_gasto(gasto)

        documento = Documento.query.filter_by(
            viaje_id=viaje.id, tipo="cobro"
        ).first()
        services.abonar_documento(documento, Decimal("400.00"), hoy)
        db.session.commit()
        self.reload_db()

        resumen = services.resumen_periodo(desde, hasta)
        claves_esperadas = {
            "desde",
            "hasta",
            "ingresos",
            "gastos",
            "utilidad",
            "gastos_por_tipo",
            "cxc",
            "cxp",
            "vencido_cxc",
            "vencido_cxp",
            "cobrado",
            "pagado",
            "saldo_caja",
            "por_empresa",
            "viajes",
        }
        self.assertTrue(claves_esperadas.issubset(resumen.keys()))

        self.assertEqual(Decimal("1000.00"), resumen["ingresos"])
        self.assertEqual(Decimal("200.00"), resumen["gastos"])
        self.assertEqual(Decimal("800.00"), resumen["utilidad"])
        self.assertEqual(Decimal("400.00"), resumen["cobrado"])
        self.assertEqual(Decimal("0"), resumen["pagado"])
        self.assertEqual(Decimal("400.00"), resumen["saldo_caja"])
        self.assertEqual(Decimal("600.00"), resumen["cxc"])
        self.assertEqual(Decimal("200.00"), resumen["cxp"])
        self.assertEqual(1, resumen["viajes"])
        self.assertTrue(
            any(
                item["tipo"] == "combustible"
                and item["total"] == Decimal("200.00")
                for item in resumen["gastos_por_tipo"]
            ),
            resumen["gastos_por_tipo"],
        )
        self.assertIsInstance(resumen["por_empresa"], list)
        self.assertEqual(1, len(resumen["por_empresa"]))
        self.assertEqual("Empresa Base", resumen["por_empresa"][0]["empresa"])

        # Todas las variantes de período deben renderizar.
        self.login()
        for periodo in ("momento", "semanal", "quincenal", "mensual", "personalizado"):
            with self.subTest(periodo=periodo):
                params = f"?periodo={periodo}"
                if periodo == "personalizado":
                    params += f"&desde={desde.isoformat()}&hasta={hasta.isoformat()}"
                respuesta = self.client.get(f"/balances{params}")
                self.assertEqual(200, respuesta.status_code, msg=periodo)


class ReturnToTest(BaseAppTestCase):
    """Persistencia de filtros: ``return_to`` local, links y anti open-redirect."""

    def _enlace(self, html, patron):
        match = re.search(patron, html)
        self.assertIsNotNone(match, "No se encontró el enlace esperado en el HTML")
        return html_lib.unescape(match.group(1))

    def test_viajes_link_editar_y_post_conserva_return_to(self):
        self.login()
        viaje_id = self.post_viaje(num_guia="G-RT", tarifa="1000.00")
        return_to = f"/viajes?empresa_id={self.empresa_id}"

        respuesta = self.client.get(return_to)
        self.assertEqual(200, respuesta.status_code)
        enlace = self._enlace(
            respuesta.get_data(as_text=True),
            r'href="([^"]*/viajes/\d+/editar[^"]*)"',
        )
        self.assertIn(f"/viajes/{viaje_id}/editar", enlace)
        self.assertIn("return_to=", enlace)
        self.assertEqual(200, self.client.get(enlace).status_code)

        datos = self.datos_viaje(
            "G-RT", tarifa="1200.00", return_to=return_to
        )
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual(return_to, respuesta.headers["Location"])
        self.reload_db()
        self.assertEqual(Decimal("1200.00"), db.session.get(Viaje, viaje_id).tarifa)

    def test_viajes_return_to_externo_ignorado(self):
        self.login()
        viaje_id = self.post_viaje(num_guia="G-EXT", tarifa="1000.00")
        datos = self.datos_viaje(
            "G-EXT", tarifa="1050.00", return_to="https://evil.example/"
        )
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual("/viajes", respuesta.headers["Location"])
        self.assertNotIn("evil.example", respuesta.headers["Location"])

    def test_viajes_nuevo_sin_campo_combustible_y_con_return_to(self):
        self.login()
        respuesta = self.client.get("/viajes/nuevo")
        self.assertEqual(200, respuesta.status_code)
        html = respuesta.get_data(as_text=True)
        self.assertNotIn('name="combustible"', html)
        self.assertIn('name="return_to"', html)

    def test_gastos_return_to_crear_editar_y_externo(self):
        self.login()
        return_to = "/gastos?tipo=combustible"
        datos = {
            "fecha": "2026-01-05",
            "tipo": "combustible",
            "monto": "50.00",
            "estado_pago": "pagado",
            "descripcion": "Gasto RT",
            "vehiculo_id": self.camion_id,
            "galones": "5",
            "odometro": "1000",
            "return_to": return_to,
        }

        respuesta = self.client.post(
            "/gastos/nuevo", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual(return_to, respuesta.headers["Location"])

        self.reload_db()
        gasto = Gasto.query.filter_by(descripcion="Gasto RT").first()
        self.assertIsNotNone(gasto)
        gasto_id = gasto.id

        respuesta = self.client.get(return_to)
        self.assertEqual(200, respuesta.status_code)
        enlace = self._enlace(
            respuesta.get_data(as_text=True),
            r'href="([^"]*/gastos/\d+/editar[^"]*)"',
        )
        self.assertIn(f"/gastos/{gasto_id}/editar", enlace)
        self.assertIn("return_to=", enlace)
        self.assertEqual(200, self.client.get(enlace).status_code)

        datos["monto"] = "75.00"
        respuesta = self.client.post(
            f"/gastos/{gasto_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual(return_to, respuesta.headers["Location"])
        self.reload_db()
        self.assertEqual(Decimal("75.00"), db.session.get(Gasto, gasto_id).monto)

        datos["return_to"] = "https://evil.example/"
        respuesta = self.client.post(
            f"/gastos/{gasto_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual("/gastos", respuesta.headers["Location"])

    def test_rutas_return_to_link_crear_editar_y_externo(self):
        self.login()
        return_to = f"/rutas?empresa_id={self.empresa_id}"

        respuesta = self.client.get(return_to)
        self.assertEqual(200, respuesta.status_code)
        enlace = self._enlace(
            respuesta.get_data(as_text=True),
            r'href="([^"]*/rutas/\d+/editar[^"]*)"',
        )
        self.assertIn(f"/rutas/{self.ruta_id}/editar", enlace)
        self.assertIn("return_to=", enlace)
        self.assertEqual(200, self.client.get(enlace).status_code)

        # Crear con return_to.
        respuesta = self.client.post(
            "/rutas/nuevo",
            data={
                "empresa_id": self.empresa_id,
                "nombre": "Ruta RT",
                "tipo_ruta": "Interna",
                "activo": "on",
                "return_to": return_to,
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual(return_to, respuesta.headers["Location"])

        # Editar con return_to.
        datos = {
            "empresa_id": self.empresa_id,
            "nombre": "Ruta Base",
            "tipo_ruta": "Externa",
            "activo": "on",
            "return_to": return_to,
        }
        respuesta = self.client.post(
            f"/rutas/{self.ruta_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual(return_to, respuesta.headers["Location"])
        self.reload_db()
        self.assertEqual(
            "Externa", db.session.get(Ruta, self.ruta_id).tipo_ruta
        )

        # return_to externo se ignora.
        datos["return_to"] = "https://evil.example/"
        respuesta = self.client.post(
            f"/rutas/{self.ruta_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertEqual("/rutas", respuesta.headers["Location"])


class CombustibleTest(BaseAppTestCase):
    """Odómetro/rendimiento real y estimación de combustible por viaje/mes."""

    def test_consumo_y_rendimiento_con_odometro(self):
        self.crear_gasto_combustible(
            date(2026, 1, 5), galones="10", monto="32", odometro="1000"
        )
        carga2_id = self.crear_gasto_combustible(
            date(2026, 1, 20), galones="8", monto="25.6", odometro="1080"
        )

        rows = services.consumo_combustible(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        self.assertEqual(2, len(rows))
        fila2 = next(r for r in rows if r["gasto"].id == carga2_id)
        self.assertEqual(Decimal("80"), fila2["km"])
        self.assertEqual(Decimal("10"), fila2["rendimiento"])

        rendimiento = services.rendimiento_periodo(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        self.assertEqual(Decimal("80.00"), rendimiento["km"])
        self.assertEqual(Decimal("8.00"), rendimiento["galones"])
        self.assertEqual(Decimal("10"), rendimiento["rendimiento"])
        self.assertEqual(2, rendimiento["cargas"])
        self.assertEqual(1, rendimiento["cargas_con_dato"])
        self.assertEqual(1, rendimiento["sin_dato"])

    def test_carga_sin_odometro_no_aporta_km(self):
        self.crear_gasto_combustible(
            date(2026, 1, 5), galones="10", monto="32", odometro="1000"
        )
        self.crear_gasto_combustible(
            date(2026, 1, 10), galones="8", monto="25.6", odometro="1080"
        )
        sin_odometro_id = self.crear_gasto_combustible(
            date(2026, 1, 20), galones="5", monto="16", odometro=None
        )

        rows = services.consumo_combustible(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        sin_dato = next(r for r in rows if r["gasto"].id == sin_odometro_id)
        self.assertIsNone(sin_dato["km"])
        self.assertIsNone(sin_dato["rendimiento"])

        rendimiento = services.rendimiento_periodo(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        self.assertEqual(Decimal("80.00"), rendimiento["km"])
        self.assertEqual(Decimal("8.00"), rendimiento["galones"])
        self.assertEqual(2, rendimiento["sin_dato"])

    def test_odometro_decreciente_no_genera_km_negativo(self):
        self.crear_gasto_combustible(
            date(2026, 1, 5), galones="10", monto="32", odometro="1000"
        )
        decreciente_id = self.crear_gasto_combustible(
            date(2026, 1, 20), galones="8", monto="25.6", odometro="990"
        )

        rows = services.consumo_combustible(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        fila = next(r for r in rows if r["gasto"].id == decreciente_id)
        self.assertIsNone(fila["km"])
        self.assertIsNone(fila["rendimiento"])
        self.assertTrue(
            all(r["km"] is None or r["km"] > 0 for r in rows), rows
        )

        rendimiento = services.rendimiento_periodo(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        self.assertEqual(Decimal("0.00"), rendimiento["km"])
        self.assertIsNone(rendimiento["rendimiento"])

    def test_estimacion_mes_reparto_por_tarifa(self):
        viaje1 = self.crear_viaje_directo(
            date(2026, 1, 10), "100", num_guia="G-EST-1"
        )
        viaje2 = self.crear_viaje_directo(
            date(2026, 1, 20), "300", num_guia="G-EST-2"
        )
        self.crear_gasto_combustible(
            date(2026, 1, 5), galones="12", monto="60", odometro="1000"
        )
        self.crear_gasto_combustible(
            date(2026, 1, 15), galones="8", monto="40", odometro="1100"
        )

        estimacion = services.estimacion_combustible_mes(2026, 1)
        self.assertEqual(2, estimacion["viajes"])
        self.assertEqual(Decimal("100.00"), estimacion["total_costo"])
        self.assertEqual(Decimal("20.00"), estimacion["galones"])
        self.assertEqual(Decimal("100.00"), estimacion["km_real"])
        self.assertEqual(Decimal("100.00"), estimacion["total_km"])
        self.assertEqual("odometro", estimacion["fuente_km"])

        est1 = estimacion["estimados"][viaje1]
        est2 = estimacion["estimados"][viaje2]
        self.assertEqual(Decimal("0.25"), est1["peso"])
        self.assertEqual(Decimal("0.75"), est2["peso"])
        self.assertEqual(Decimal("25.00"), est1["costo_est"])
        self.assertEqual(Decimal("75.00"), est2["costo_est"])

        total_costo = sum(
            item["costo_est"] for item in estimacion["estimados"].values()
        )
        total_km = sum(
            item["km_est"] for item in estimacion["estimados"].values()
        )
        self.assertLessEqual(
            abs(total_costo - estimacion["total_costo"]), Decimal("0.02")
        )
        self.assertLessEqual(
            abs(total_km - estimacion["total_km"]), Decimal("0.02")
        )

        viajes = Viaje.query.filter(Viaje.id.in_([viaje1, viaje2])).all()
        por_viaje = services.estimacion_para_viajes(viajes)
        self.assertEqual({viaje1, viaje2}, set(por_viaje.keys()))

        resumen = services.resumen_combustible(
            date(2026, 1, 1), date(2026, 1, 31)
        )
        claves = {
            "desde",
            "hasta",
            "total_costo",
            "total_galones",
            "precio_galon",
            "total_km_real",
            "total_km_est",
            "costo_asignado",
            "no_asignado",
            "viajes",
            "rendimiento",
            "por_mes",
            "por_ruta",
            "cargas",
            "alertas",
        }
        self.assertTrue(claves.issubset(resumen.keys()))
        self.assertTrue(resumen["por_ruta"], resumen["por_ruta"])
        self.assertEqual(Decimal("100.00"), resumen["total_costo"])
        self.assertEqual(2, resumen["viajes"])
        self.assertEqual(
            self.ruta_id, resumen["por_ruta"][0]["ruta_id"]
        )

    def test_mes_sin_compras_estimados_en_cero(self):
        viaje_id = self.crear_viaje_directo(
            date(2026, 3, 10), "100", num_guia="G-SIN-COMPRA"
        )
        estimacion = services.estimacion_combustible_mes(2026, 3)
        self.assertEqual(Decimal("0.00"), estimacion["total_costo"])
        self.assertEqual(1, estimacion["viajes"])
        self.assertEqual("estimado", estimacion["fuente_km"])
        self.assertEqual(Decimal("0.00"), estimacion["total_km"])
        self.assertEqual(
            Decimal("0.00"), estimacion["estimados"][viaje_id]["costo_est"]
        )

    def test_mes_sin_viajes_no_asignado_igual_total(self):
        self.crear_gasto_combustible(
            date(2026, 2, 5), galones="12", monto="60", odometro="1000"
        )
        self.crear_gasto_combustible(
            date(2026, 2, 15), galones="8", monto="40", odometro="1100"
        )
        estimacion = services.estimacion_combustible_mes(2026, 2)
        self.assertEqual(Decimal("100.00"), estimacion["total_costo"])
        self.assertEqual(0, estimacion["viajes"])
        self.assertEqual(Decimal("0.00"), estimacion["costo_asignado"])
        self.assertEqual(
            estimacion["total_costo"], estimacion["no_asignado"]
        )
        self.assertEqual({}, estimacion["estimados"])

    def test_listado_usa_combustible_estimado_no_legado(self):
        self.login()
        viaje_id = self.crear_viaje_directo(
            date(2026, 1, 10),
            "1000",
            num_guia="G-LEGADO",
            combustible="999",
        )
        self.crear_gasto_combustible(
            date(2026, 1, 5), galones="5", monto="50", odometro="1000"
        )

        respuesta = self.client.get("/viajes")
        self.assertEqual(200, respuesta.status_code)

        self.reload_db()
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual(Decimal("999.00"), viaje.combustible)
        estimados = services.estimacion_para_viajes(Viaje.query.all())
        self.assertIn(viaje_id, estimados)
        self.assertEqual(Decimal("50.00"), estimados[viaje_id]["costo_est"])
        self.assertNotEqual(Decimal("999.00"), estimados[viaje_id]["costo_est"])


class ViajeImagenesTest(BaseAppTestCase):
    def setUp(self):
        super().setUp()
        self.login()

    def _png(self, size=(64, 64), color=(220, 30, 30)):
        buffer = io.BytesIO()
        Image.new("RGB", size, color).save(buffer, format="PNG")
        return buffer.getvalue()

    def _jpeg_grande(self):
        buffer = io.BytesIO()
        imagen = Image.frombytes(
            "RGB", (1600, 1600), os.urandom(1600 * 1600 * 3)
        )
        imagen.save(buffer, format="JPEG", quality=100)
        return buffer.getvalue()

    def _subir(self, viaje_id, contenido, nombre, num_guia="IMG-001"):
        datos = self.datos_viaje(num_guia)
        datos["imagenes"] = (io.BytesIO(contenido), nombre)
        return self.client.post(
            f"/viajes/{viaje_id}/editar",
            data=datos,
            content_type="multipart/form-data",
            follow_redirects=False,
        )

    def _ruta(self, imagen):
        return os.path.join(
            self.app.config["UPLOAD_FOLDER"],
            str(imagen.viaje_id),
            imagen.filename,
        )

    def test_subir_imagen_y_servirla(self):
        viaje_id = self.post_viaje(num_guia="IMG-001")
        png = self._png()
        respuesta = self._subir(viaje_id, png, "guia.png")
        self.assertEqual(302, respuesta.status_code)

        self.reload_db()
        imagen = ViajeImagen.query.filter_by(viaje_id=viaje_id).one()
        self.assertEqual("guia.png", imagen.original_name)
        self.assertEqual(len(png), imagen.size)
        self.assertEqual(len(png), imagen.original_size)
        self.assertFalse(imagen.comprimida)
        self.assertFalse(imagen.supera_limite)
        self.assertTrue(os.path.isfile(self._ruta(imagen)))

        respuesta = self.client.get(
            f"/viajes/{viaje_id}/imagenes/{imagen.id}"
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertEqual(png, respuesta.data)
        respuesta.close()

    def test_imagen_visible_en_lista_y_edicion(self):
        viaje_id = self.post_viaje(num_guia="IMG-002")
        self._subir(viaje_id, self._png(), "guia.png", num_guia="IMG-002")
        self.reload_db()
        imagen = ViajeImagen.query.filter_by(viaje_id=viaje_id).one()

        lista = self.client.get("/viajes")
        self.assertEqual(200, lista.status_code)
        self.assertIn(
            f"viajeImagenesModal{viaje_id}".encode(), lista.data
        )
        lista.close()

        edicion = self.client.get(f"/viajes/{viaje_id}/editar")
        self.assertEqual(200, edicion.status_code)
        self.assertIn(b"guia.png", edicion.data)
        self.assertIn(
            f"/viajes/{viaje_id}/imagenes/{imagen.id}".encode(),
            edicion.data,
        )
        edicion.close()

    def test_eliminar_imagen_borra_archivo_y_fila(self):
        viaje_id = self.post_viaje(num_guia="IMG-003")
        self._subir(viaje_id, self._png(), "guia.png", num_guia="IMG-003")
        self.reload_db()
        imagen = ViajeImagen.query.filter_by(viaje_id=viaje_id).one()
        imagen_id = imagen.id
        ruta = self._ruta(imagen)

        respuesta = self.client.post(
            f"/viajes/{viaje_id}/imagenes/{imagen_id}/eliminar",
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(
            ViajeImagen.query.filter_by(id=imagen_id).first()
        )
        self.assertFalse(os.path.exists(ruta))

    def test_eliminar_viaje_borra_imagenes(self):
        viaje_id = self.post_viaje(num_guia="IMG-004")
        self._subir(viaje_id, self._png(), "guia.png", num_guia="IMG-004")
        self.reload_db()
        imagen = ViajeImagen.query.filter_by(viaje_id=viaje_id).one()
        ruta = self._ruta(imagen)

        respuesta = self.client.post(
            f"/viajes/{viaje_id}/eliminar", follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(db.session.get(Viaje, viaje_id))
        self.assertEqual(0, ViajeImagen.query.count())
        self.assertFalse(os.path.exists(ruta))

    def test_archivo_invalido_no_impide_guardar_viaje(self):
        datos = self.datos_viaje("IMG-005")
        datos["imagenes"] = (
            io.BytesIO(b"esto no es una imagen"),
            "archivo.txt",
        )
        respuesta = self.client.post(
            "/viajes/nuevo",
            data=datos,
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = Viaje.query.filter_by(num_guia="IMG-005").one()
        self.assertEqual(0, ViajeImagen.query.filter_by(viaje_id=viaje.id).count())

    def test_archivo_mayor_a_10mb_es_rechazado(self):
        viaje_id = self.post_viaje(num_guia="IMG-006")
        respuesta = self._subir(
            viaje_id,
            b"0" * (10 * 1024 * 1024 + 1),
            "grande.png",
            num_guia="IMG-006",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertEqual(0, ViajeImagen.query.filter_by(viaje_id=viaje_id).count())

    def test_imagen_mayor_a_1mb_se_comprime(self):
        viaje_id = self.post_viaje(num_guia="IMG-007")
        jpeg = self._jpeg_grande()
        self.assertGreater(len(jpeg), 1024 * 1024)
        respuesta = self._subir(viaje_id, jpeg, "guia.jpg", num_guia="IMG-007")
        self.assertEqual(302, respuesta.status_code)

        self.reload_db()
        imagen = ViajeImagen.query.filter_by(viaje_id=viaje_id).one()
        self.assertTrue(imagen.comprimida)
        self.assertGreater(imagen.original_size, 1024 * 1024)
        self.assertLess(imagen.size, imagen.original_size)
        self.assertEqual(imagen.size, os.path.getsize(self._ruta(imagen)))

    def test_413_muestra_pagina_amigable(self):
        original = self.app.config["MAX_CONTENT_LENGTH"]
        self.app.config["MAX_CONTENT_LENGTH"] = 100
        try:
            respuesta = self.client.post(
                "/viajes/nuevo",
                data=b"x" * 200,
                content_type="application/octet-stream",
            )
        finally:
            self.app.config["MAX_CONTENT_LENGTH"] = original
        self.assertEqual(413, respuesta.status_code)
        self.assertIn(b"demasiado grande", respuesta.data)
        respuesta.close()


class ReportesRetencionTest(BaseAppTestCase):
    """Reportes: la retención reduce la utilidad y la comisión es gasto."""

    def setUp(self):
        super().setUp()
        self.hoy = date.today()
        self.desde = date(self.hoy.year, self.hoy.month, 1)
        self.hasta = _last_day(self.hoy.year, self.hoy.month)

        viaje = Viaje(
            fecha=self.hoy,
            empresa_id=self.empresa_id,
            chofer_id=self.chofer_id,
            camion_id=self.camion_id,
            ruta_id=self.ruta_id,
            categoria_id=self.categoria_id,
            tarifa=Decimal("1000.00"),
            retencion_monto=Decimal("10.00"),
            comision_monto=Decimal("20.00"),
        )
        gasto = Gasto(
            fecha=self.hoy,
            tipo="combustible",
            monto=Decimal("200.00"),
            estado_pago="pagado",
        )
        db.session.add_all([viaje, gasto])
        db.session.flush()
        self.viaje_id = viaje.id
        db.session.commit()
        self.reload_db()

    def test_utilidad_viaje_resta_retencion_y_comision(self):
        viaje = db.session.get(Viaje, self.viaje_id)
        # Sin costos operativos cargados: 1000 - 20 - 10 = 970.
        self.assertEqual(Decimal("970.00"), viaje.utilidad)

    def test_resumen_periodo_incluye_comision_y_retencion(self):
        resumen = services.resumen_periodo(self.desde, self.hasta)
        self.assertEqual(Decimal("1000.00"), resumen["ingresos"])
        self.assertEqual(Decimal("200.00"), resumen["gastos_operativos"])
        self.assertEqual(Decimal("20.00"), resumen["comisiones"])
        self.assertEqual(Decimal("10.00"), resumen["retenciones"])
        self.assertEqual(Decimal("220.00"), resumen["gastos"])
        self.assertEqual(Decimal("970.00"), resumen["ingreso_neto"])
        self.assertEqual(Decimal("770.00"), resumen["utilidad"])

        comisiones = [
            item
            for item in resumen["gastos_por_tipo"]
            if item["tipo"] == "comision"
        ]
        self.assertEqual(1, len(comisiones))
        self.assertEqual(Decimal("20.00"), comisiones[0]["total"])
        # La suma por tipo incluye la comisión una sola vez.
        self.assertEqual(
            resumen["gastos"],
            sum(
                (item["total"] for item in resumen["gastos_por_tipo"]),
                Decimal("0"),
            ),
        )

    def test_resumen_por_ruta_incluye_retencion_y_comision(self):
        filas = services.resumen_por_ruta(self.desde, self.hasta)
        fila = next(f for f in filas if f["ruta_id"] == self.ruta_id)
        self.assertEqual(Decimal("1000.00"), fila["ingresos"])
        self.assertEqual(Decimal("10.00"), fila["retencion"])
        self.assertEqual(Decimal("20.00"), fila["comision"])
        self.assertEqual(Decimal("0.00"), fila["gastos_operativos"])
        self.assertEqual(Decimal("20.00"), fila["gastos"])
        self.assertEqual(Decimal("970.00"), fila["utilidad"])

    def test_resumen_por_mes_incluye_retencion_y_comision(self):
        filas = services.resumen_por_mes(self.desde, self.hasta)
        fila = next(
            f
            for f in filas
            if f["anio"] == self.hoy.year and f["mes"] == self.hoy.month
        )
        self.assertEqual(Decimal("1000.00"), fila["ingresos"])
        self.assertEqual(Decimal("10.00"), fila["retencion"])
        self.assertEqual(Decimal("20.00"), fila["comision"])
        self.assertEqual(Decimal("200.00"), fila["gastos_operativos"])
        self.assertEqual(Decimal("220.00"), fila["gastos"])
        self.assertEqual(Decimal("770.00"), fila["utilidad"])

    def test_dashboard_series_incluye_retencion_y_comision(self):
        series = services.dashboard_series(6)
        etiqueta = f"{self.hoy.month:02d}/{self.hoy.year}"
        fila = next(f for f in series if f["label"] == etiqueta)
        self.assertEqual(Decimal("10.00"), fila["retencion"])
        self.assertEqual(Decimal("20.00"), fila["comision"])
        self.assertEqual(Decimal("220.00"), fila["gastos"])
        self.assertEqual(Decimal("770.00"), fila["utilidad"])

    def test_por_empresa_incluye_retencion_y_comision(self):
        filas = services.resumen_por_empresa(self.desde, self.hasta)
        fila = next(f for f in filas if f["empresa_id"] == self.empresa_id)
        self.assertEqual(Decimal("1000.00"), fila["facturado"])
        self.assertEqual(Decimal("10.00"), fila["retencion"])
        self.assertEqual(Decimal("20.00"), fila["comision"])
        self.assertEqual(Decimal("970.00"), fila["ingreso_neto"])


class ProyeccionMesTest(BaseAppTestCase):
    """Proyección de caja con movimientos reales del mes."""

    def setUp(self):
        super().setUp()
        primero = date(2026, 3, 1)
        doc_cobro = Documento(
            tipo="cobro",
            monto_total=Decimal("1000.00"),
            fecha_emision=primero,
            estado="pendiente",
        )
        doc_pago = Documento(
            tipo="pago",
            monto_total=Decimal("500.00"),
            fecha_emision=primero,
            estado="pendiente",
        )
        db.session.add_all([doc_cobro, doc_pago])
        db.session.flush()
        db.session.add_all(
            [
                Abono(
                    documento=doc_cobro,
                    fecha=date(2026, 3, 1),
                    monto=Decimal("100.00"),
                    metodo="efectivo",
                ),
                Abono(
                    documento=doc_cobro,
                    fecha=date(2026, 3, 5),
                    monto=Decimal("200.00"),
                    metodo="efectivo",
                ),
                Abono(
                    documento=doc_pago,
                    fecha=date(2026, 3, 2),
                    monto=Decimal("50.00"),
                    metodo="efectivo",
                ),
                AjusteCobro(
                    documento=doc_cobro,
                    tipo="retencion",
                    monto=Decimal("-10.00"),
                    fecha=date(2026, 3, 5),
                ),
            ]
        )
        db.session.commit()
        self.reload_db()

    def test_proyeccion_con_primera_semana(self):
        proy = services.proyeccion_mes(date(2026, 3, 10))
        self.assertEqual(31, proy["dias_mes"])
        self.assertEqual(10, proy["dia_corte"])
        self.assertEqual(date(2026, 3, 1), proy["desde"])
        self.assertEqual(date(2026, 3, 31), proy["hasta"])
        self.assertEqual(date(2026, 3, 10), proy["corte"])
        self.assertEqual(
            [f"{dia:02d}" for dia in range(1, 32)], proy["labels"]
        )
        self.assertFalse(proy["sin_datos"])

        # Acumulados reales: cobros 100 el día 1, +190 el día 5; pagos 50 el día 2.
        self.assertEqual(
            [
                Decimal("100.00"),
                Decimal("100.00"),
                Decimal("100.00"),
                Decimal("100.00"),
                Decimal("290.00"),
            ],
            proy["cobros_reales"][:5],
        )
        self.assertEqual(
            [
                Decimal("0.00"),
                Decimal("50.00"),
                Decimal("50.00"),
                Decimal("50.00"),
                Decimal("50.00"),
            ],
            proy["pagos_reales"][:5],
        )
        self.assertEqual(Decimal("290.00"), proy["cobros_reales"][9])
        self.assertEqual(Decimal("50.00"), proy["pagos_reales"][9])
        self.assertIsNone(proy["cobros_reales"][10])
        self.assertIsNone(proy["pagos_reales"][10])

        # Proyectado: None antes del corte, real en el corte y proyección después.
        self.assertIsNone(proy["cobros_proyectados"][8])
        self.assertEqual(Decimal("290.00"), proy["cobros_proyectados"][9])
        self.assertEqual(Decimal("319.00"), proy["cobros_proyectados"][10])
        self.assertIsNone(proy["pagos_proyectados"][8])
        self.assertEqual(Decimal("50.00"), proy["pagos_proyectados"][9])

        self.assertEqual(Decimal("29.00"), proy["promedio_cobros"])
        self.assertEqual(Decimal("5.00"), proy["promedio_pagos"])
        self.assertEqual(Decimal("899.00"), proy["proyeccion_cobros"])
        self.assertEqual(Decimal("155.00"), proy["proyeccion_pagos"])
        self.assertEqual(Decimal("744.00"), proy["proyeccion_neto"])

        self.assertEqual(31, len(proy["cobros_reales"]))
        self.assertEqual(31, len(proy["cobros_proyectados"]))
        self.assertEqual(31, len(proy["pagos_proyectados"]))

    def test_proyeccion_sin_datos(self):
        proy = services.proyeccion_mes(date(2026, 4, 10))
        self.assertTrue(proy["sin_datos"])
        self.assertEqual(30, proy["dias_mes"])
        self.assertEqual(10, proy["dia_corte"])
        self.assertEqual(30, len(proy["cobros_reales"]))
        self.assertEqual(30, len(proy["pagos_reales"]))
        self.assertEqual(30, len(proy["cobros_proyectados"]))
        self.assertEqual([Decimal("0.00")] * 10, proy["cobros_reales"][:10])
        self.assertIsNone(proy["cobros_reales"][10])
        self.assertIsNone(proy["cobros_proyectados"][8])
        self.assertEqual(Decimal("0.00"), proy["cobros_proyectados"][9])
        self.assertEqual(Decimal("0.00"), proy["proyeccion_cobros"])
        self.assertEqual(Decimal("0.00"), proy["proyeccion_pagos"])
        self.assertEqual(Decimal("0.00"), proy["proyeccion_neto"])


class NavegacionTest(BaseAppTestCase):
    """Navegación anterior/siguiente en listados ordenados por fecha/id."""

    def setUp(self):
        super().setUp()
        self.login()

        self.v_nuevo = self._crear_viaje(date(2026, 5, 3))
        self.v_medio = self._crear_viaje(date(2026, 5, 2))
        self.v_viejo = self._crear_viaje(date(2026, 5, 1))

        self.g_nuevo = self._crear_gasto(date(2026, 5, 3))
        self.g_medio = self._crear_gasto(date(2026, 5, 2))
        self.g_viejo = self._crear_gasto(date(2026, 5, 1))

        self.d_nuevo = self._crear_documento("cobro", date(2026, 5, 3))
        self.d_medio = self._crear_documento("cobro", date(2026, 5, 2))
        self.d_viejo = self._crear_documento("cobro", date(2026, 5, 1))
        self.d_pago = self._crear_documento("pago", date(2026, 5, 4))

        self.s_nuevo = self._crear_liquidacion(date(2026, 5, 3))
        self.s_medio = self._crear_liquidacion(date(2026, 5, 2))
        self.s_viejo = self._crear_liquidacion(date(2026, 5, 1))
        db.session.commit()
        self.reload_db()

    def _crear_viaje(self, fecha):
        viaje = Viaje(
            fecha=fecha,
            empresa_id=self.empresa_id,
            tarifa=Decimal("100.00"),
        )
        db.session.add(viaje)
        db.session.flush()
        return viaje.id

    def _crear_gasto(self, fecha):
        gasto = Gasto(
            fecha=fecha,
            tipo="otros",
            monto=Decimal("10.00"),
            estado_pago="pagado",
        )
        db.session.add(gasto)
        db.session.flush()
        return gasto.id

    def _crear_documento(self, tipo, fecha):
        documento = Documento(
            tipo=tipo,
            monto_total=Decimal("100.00"),
            fecha_emision=fecha,
            estado="pendiente",
        )
        db.session.add(documento)
        db.session.flush()
        return documento.id

    def _crear_liquidacion(self, fecha):
        liquidacion = LiquidacionSueldo(
            chofer_id=self.chofer_id,
            anio=2026,
            mes=5,
            quincena=1,
            fecha_inicio=fecha,
            fecha_fin=fecha,
            fecha_pago=fecha,
        )
        db.session.add(liquidacion)
        db.session.flush()
        return liquidacion.id

    def test_vecinos_viajes(self):
        prev, nxt = services.vecinos_navegacion(
            Viaje.query,
            db.session.get(Viaje, self.v_medio),
            Viaje.fecha,
            Viaje.id,
        )
        self.assertEqual(self.v_nuevo, prev)
        self.assertEqual(self.v_viejo, nxt)

        prev, nxt = services.vecinos_navegacion(
            Viaje.query,
            db.session.get(Viaje, self.v_nuevo),
            Viaje.fecha,
            Viaje.id,
        )
        self.assertIsNone(prev)
        self.assertEqual(self.v_medio, nxt)

        prev, nxt = services.vecinos_navegacion(
            Viaje.query,
            db.session.get(Viaje, self.v_viejo),
            Viaje.fecha,
            Viaje.id,
        )
        self.assertEqual(self.v_medio, prev)
        self.assertIsNone(nxt)

    def test_vecinos_gastos(self):
        prev, nxt = services.vecinos_navegacion(
            Gasto.query,
            db.session.get(Gasto, self.g_medio),
            Gasto.fecha,
            Gasto.id,
        )
        self.assertEqual(self.g_nuevo, prev)
        self.assertEqual(self.g_viejo, nxt)

        prev, nxt = services.vecinos_navegacion(
            Gasto.query,
            db.session.get(Gasto, self.g_nuevo),
            Gasto.fecha,
            Gasto.id,
        )
        self.assertIsNone(prev)
        prev, nxt = services.vecinos_navegacion(
            Gasto.query,
            db.session.get(Gasto, self.g_viejo),
            Gasto.fecha,
            Gasto.id,
        )
        self.assertIsNone(nxt)

    def test_vecinos_documentos_mismo_tipo(self):
        query = Documento.query.filter(Documento.tipo == "cobro")
        prev, nxt = services.vecinos_navegacion(
            query,
            db.session.get(Documento, self.d_medio),
            Documento.fecha_emision,
            Documento.id,
        )
        self.assertEqual(self.d_nuevo, prev)
        self.assertEqual(self.d_viejo, nxt)

        # El documento de pago no interfiere en la navegación de cobros.
        prev, nxt = services.vecinos_navegacion(
            query,
            db.session.get(Documento, self.d_nuevo),
            Documento.fecha_emision,
            Documento.id,
        )
        self.assertIsNone(prev)
        self.assertEqual(self.d_medio, nxt)

        query_pago = Documento.query.filter(Documento.tipo == "pago")
        prev, nxt = services.vecinos_navegacion(
            query_pago,
            db.session.get(Documento, self.d_pago),
            Documento.fecha_emision,
            Documento.id,
        )
        self.assertIsNone(prev)
        self.assertIsNone(nxt)

    def test_vecinos_sueldos(self):
        prev, nxt = services.vecinos_navegacion(
            LiquidacionSueldo.query,
            db.session.get(LiquidacionSueldo, self.s_medio),
            LiquidacionSueldo.fecha_pago,
            LiquidacionSueldo.id,
        )
        self.assertEqual(self.s_nuevo, prev)
        self.assertEqual(self.s_viejo, nxt)

        prev, nxt = services.vecinos_navegacion(
            LiquidacionSueldo.query,
            db.session.get(LiquidacionSueldo, self.s_nuevo),
            LiquidacionSueldo.fecha_pago,
            LiquidacionSueldo.id,
        )
        self.assertIsNone(prev)
        prev, nxt = services.vecinos_navegacion(
            LiquidacionSueldo.query,
            db.session.get(LiquidacionSueldo, self.s_viejo),
            LiquidacionSueldo.fecha_pago,
            LiquidacionSueldo.id,
        )
        self.assertIsNone(nxt)

    def test_endpoints_entregan_nav_prev_y_nav_next(self):
        casos = (
            (
                f"/viajes/{self.v_medio}/editar",
                self.v_nuevo,
                self.v_viejo,
            ),
            (
                f"/gastos/{self.g_medio}",
                self.g_nuevo,
                self.g_viejo,
            ),
            (
                f"/documentos/{self.d_medio}",
                self.d_nuevo,
                self.d_viejo,
            ),
            (
                f"/sueldos/{self.s_medio}",
                self.s_nuevo,
                self.s_viejo,
            ),
        )
        for url, prev_esperado, next_esperado in casos:
            with self.subTest(url=url):
                with capturar_templates(self.app) as contextos:
                    respuesta = self.client.get(url)
                self.assertEqual(200, respuesta.status_code)
                self.assertTrue(contextos)
                contexto = contextos[-1]
                self.assertEqual(prev_esperado, contexto.get("nav_prev_id"))
                self.assertEqual(next_esperado, contexto.get("nav_next_id"))


class RealDatabaseReadOnlyTest(unittest.TestCase):
    """Solo lectura sobre la BD real: valida la migración por empresa."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()  # Config real (transporte)
        cls.ctx = cls.app.app_context()
        cls.ctx.push()

    @classmethod
    def tearDownClass(cls):
        db.session.remove()
        cls.ctx.pop()

    def setUp(self):
        # Garantiza una foto limpia de solo lectura entre métodos.
        db.session.rollback()

    def test_01_empresas_esperadas(self):
        nombres = {empresa.nombre for empresa in Empresa.query.all()}
        self.assertGreaterEqual(len(nombres), 1)
        self.assertIn("Unitransport", nombres)
        self.assertTrue(any(nombre.startswith("Trans") for nombre in nombres))

    def test_02_conteos_globales_esperados(self):
        self.assertGreaterEqual(Categoria.query.count(), 1)
        self.assertGreaterEqual(Ruta.query.count(), 1)
        self.assertGreaterEqual(Tarifa.query.count(), 1)
        self.assertGreaterEqual(Viaje.query.count(), 1)
        self.assertGreaterEqual(Gasto.query.count(), 1)
        self.assertGreaterEqual(Documento.query.count(), 1)

    def test_03_conteos_por_empresa_esperados(self):
        unit = Empresa.query.filter_by(nombre="Unitransport").one()
        trans = Empresa.query.filter(Empresa.nombre.like("Trans%Mac%")).one()

        self.assertEqual(Decimal("23.00"), unit.pct_chofer_default)
        self.assertEqual(Decimal("24.00"), trans.pct_chofer_default)
        self.assertGreaterEqual(
            Ruta.query.filter_by(empresa_id=unit.id).count(), 1
        )
        self.assertGreaterEqual(
            Ruta.query.filter_by(empresa_id=trans.id).count(), 1
        )

    def test_04_rutas_por_empresa(self):
        unit = Empresa.query.filter_by(nombre="Unitransport").one()
        self.assertGreaterEqual(
            Ruta.query.filter_by(empresa_id=unit.id).count(), 1
        )

    def test_05_sin_cruces_de_empresa(self):
        tarifa_ruta_mismatch = (
            db.session.query(Tarifa.id)
            .join(Ruta, Tarifa.ruta_id == Ruta.id)
            .filter(Tarifa.empresa_id != Ruta.empresa_id)
            .count()
        )
        tarifa_categoria_mismatch = (
            db.session.query(Tarifa.id)
            .join(Categoria, Tarifa.categoria_id == Categoria.id)
            .filter(Tarifa.empresa_id != Categoria.empresa_id)
            .count()
        )
        viaje_ruta_mismatch = (
            db.session.query(Viaje.id)
            .join(Ruta, Viaje.ruta_id == Ruta.id)
            .filter(Viaje.empresa_id != Ruta.empresa_id)
            .count()
        )
        viaje_categoria_mismatch = (
            db.session.query(Viaje.id)
            .join(Categoria, Viaje.categoria_id == Categoria.id)
            .filter(Viaje.empresa_id != Categoria.empresa_id)
            .count()
        )

        self.assertEqual(0, tarifa_ruta_mismatch)
        self.assertEqual(0, tarifa_categoria_mismatch)
        self.assertEqual(0, viaje_ruta_mismatch)
        self.assertEqual(0, viaje_categoria_mismatch)

    def test_06_resumen_periodo_2026(self):
        resumen = services.resumen_periodo(date(2026, 1, 1), date(2026, 12, 31))
        self.assertGreater(resumen["ingresos"], Decimal("0"))
        self.assertGreaterEqual(resumen["gastos"], Decimal("0"))
        self.assertEqual(
            resumen["ingresos"]
            - resumen["gastos"]
            - resumen["retenciones"],
            resumen["utilidad"],
        )
        self.assertEqual(
            resumen["ingresos"]
            - resumen["retenciones"]
            - resumen["comisiones"],
            resumen["ingreso_neto"],
        )
        self.assertGreater(resumen["viajes"], 0)

        print(
            "\n[BD real] empresas={} categorias={} rutas={} tarifas={} viajes={} "
            "gastos={} documentos={} | resumen 2026: ingresos={} gastos={} "
            "utilidad={}".format(
                Empresa.query.count(),
                Categoria.query.count(),
                Ruta.query.count(),
                Tarifa.query.count(),
                Viaje.query.count(),
                Gasto.query.count(),
                Documento.query.count(),
                resumen["ingresos"],
                resumen["gastos"],
                resumen["utilidad"],
            )
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
