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
from cryptography.fernet import Fernet
from lxml import etree
from sqlalchemy.exc import IntegrityError
from sri_einvoice.clave import verify_clave_acceso
from sri_einvoice.soap import (
    Autorizacion,
    Mensaje,
    RespuestaAutorizacion,
    RespuestaRecepcion,
    SriSoapError,
)
from sri_einvoice.testcert import make_test_p12
from sri_einvoice.xades import verify_xml

from app import backup as backup_module
from app import sri_ride
from app import sri_service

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
    SriConfiguracion,
    SriFactura,
    SriFacturaDetalle,
    SriSecuencia,
    Tarifa,
    Usuario,
    Viaje,
    ViajeImagen,
)
from app.sri_security import descifrar_password
from flask import g, template_rendered


TEST_DATABASE_URI = os.getenv(
    "TEST_DATABASE_URL",
    "mysql+pymysql://appuser:root@127.0.0.1:3306/transporte_test?charset=utf8mb4",
)
TEST_UPLOAD_FOLDER = tempfile.mkdtemp(prefix="transporte_test_uploads_")
TEST_BACKUP_FOLDER = tempfile.mkdtemp(prefix="transporte_test_backups_")
TEST_SRI_FOLDER = tempfile.mkdtemp(prefix="transporte_test_sri_")
TEST_SRI_CERT_FOLDER = os.path.join(TEST_SRI_FOLDER, "certs")


class TestConfig(Config):
    SQLALCHEMY_DATABASE_URI = TEST_DATABASE_URI
    TESTING = True
    SECRET_KEY = "test"
    UPLOAD_FOLDER = TEST_UPLOAD_FOLDER
    BACKUP_FOLDER = TEST_BACKUP_FOLDER
    MAX_CONTENT_LENGTH = 25 * 1024 * 1024
    SRI_FOLDER = TEST_SRI_FOLDER
    SRI_CERT_FOLDER = TEST_SRI_CERT_FOLDER
    SRI_CERT_KEY = Fernet.generate_key().decode()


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


class FakeSriClient:
    """Cliente SRI simulado para pruebas sin red."""

    def __init__(
        self,
        enviar_result=None,
        autorizar_result=None,
        enviar_error=None,
        autorizar_error=None,
    ):
        self.enviar_result = enviar_result
        self.autorizar_result = autorizar_result
        self.enviar_error = enviar_error
        self.autorizar_error = autorizar_error
        self.enviar_calls = []
        self.autorizar_calls = []
        self.llamadas = []

    def enviar(self, signed_xml):
        self.enviar_calls.append(signed_xml)
        self.llamadas.append("enviar")
        if self.enviar_error is not None:
            raise self.enviar_error
        return self.enviar_result

    def autorizar(self, clave_acceso):
        self.autorizar_calls.append(clave_acceso)
        self.llamadas.append("autorizar")
        if self.autorizar_error is not None:
            raise self.autorizar_error
        resultado = self.autorizar_result
        if isinstance(resultado, list):
            if not resultado:
                return None
            if len(resultado) == 1:
                return resultado[0]
            return resultado.pop(0)
        return resultado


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
        shutil.rmtree(TEST_SRI_FOLDER, ignore_errors=True)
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

    def crear_empresa(self, nombre, tipo="cliente", **kwargs):
        datos = {
            "nombre": nombre,
            "tipo": tipo,
            "ciclo_pago": "mensual",
            "dias_credito": 0,
            "dias_de_pago": "",
            "activo": True,
        }
        datos.update(kwargs)
        empresa = Empresa(**datos)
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


class ViajeBloqueoTarifasTest(BaseAppTestCase):
    """Bloqueo de tarifas de viaje cuando existe una CxC activa."""

    def setUp(self):
        super().setUp()
        self.login()

    def _crear_viaje(self, num_guia="LOCK-001", tarifa="1000.00"):
        viaje_id = self.post_viaje(num_guia=num_guia, tarifa=tarifa)
        self.reload_db()
        viaje = db.session.get(Viaje, viaje_id)
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        return viaje, documento

    def _datos(self, viaje, incluir_protegidos=True, **overrides):
        datos = {
            "fecha": viaje.fecha.isoformat(),
            "chofer_id": str(viaje.chofer_id or ""),
            "camion_id": str(viaje.camion_id or ""),
            "num_guia": viaje.num_guia or "",
            "base_origen": viaje.base_origen or "",
            "destino_texto": viaje.destino_texto or "",
            "peaje": str(viaje.peaje or "0"),
            "viatico": str(viaje.viatico or "0"),
            "combustible": str(viaje.combustible or "0"),
            "otros_gastos": str(viaje.otros_gastos or "0"),
            "pct_chofer": str(
                viaje.pct_chofer if viaje.pct_chofer is not None else ""
            ),
            "pct_cia": str(viaje.pct_cia or "0"),
            "notas": viaje.notas or "",
        }
        if incluir_protegidos:
            datos.update(
                {
                    "empresa_id": str(viaje.empresa_id or ""),
                    "ruta_id": str(viaje.ruta_id or ""),
                    "categoria_id": str(viaje.categoria_id or ""),
                    "tarifa": str(viaje.tarifa or "0"),
                    "estiva_chofer": str(viaje.estiva_chofer or "0"),
                    "estiba_ayudante": str(viaje.estiba_ayudante or "0"),
                    "retencion_pct": str(viaje.retencion_pct or "0"),
                    "comision_pct": str(viaje.comision_pct or "0"),
                }
            )
        datos.update(overrides)
        return datos

    def test_editar_expone_bloqueo_y_permite_notas_con_cxc_pendiente_parcial_pagada(
        self,
    ):
        casos = (
            ("pendiente", None),
            ("parcial", Decimal("400.00")),
            ("pagado", None),
        )
        for estado, abono in casos:
            with self.subTest(estado=estado):
                viaje, documento = self._crear_viaje(
                    num_guia=f"LOCK-{estado}"
                )
                if abono is not None:
                    services.abonar_documento(
                        documento, abono, date.today(), metodo="efectivo"
                    )
                    db.session.commit()
                elif estado == "pagado":
                    services.abonar_documento(
                        documento, documento.saldo, date.today(), metodo="efectivo"
                    )
                    db.session.commit()
                self.reload_db()
                viaje = db.session.get(Viaje, viaje.id)
                documento = db.session.get(Documento, documento.id)
                self.assertEqual(estado, documento.estado)
                viaje_id = viaje.id
                documento_id = documento.id
                monto_total = documento.monto_total
                monto_bruto = documento.monto_bruto

                with capturar_templates(self.app) as contextos:
                    respuesta = self.client.get(f"/viajes/{viaje_id}/editar")
                self.assertEqual(200, respuesta.status_code)
                contexto = contextos[-1]
                self.assertTrue(contexto["bloqueo_tarifas"])
                self.assertEqual(documento_id, contexto["cuenta_vigente"].id)

                datos = self._datos(
                    viaje,
                    incluir_protegidos=False,
                    notas=f"Notas con CxC {estado}",
                )
                respuesta = self.client.post(
                    f"/viajes/{viaje_id}/editar",
                    data=datos,
                    follow_redirects=False,
                )
                self.assertEqual(302, respuesta.status_code)
                self.reload_db()
                viaje_db = db.session.get(Viaje, viaje_id)
                documento_db = db.session.get(Documento, documento_id)
                self.assertEqual(f"Notas con CxC {estado}", viaje_db.notas)
                self.assertEqual(Decimal("1000.00"), viaje_db.tarifa)
                self.assertEqual(monto_total, documento_db.monto_total)
                self.assertEqual(monto_bruto, documento_db.monto_bruto)

    def test_post_con_campos_protegidos_distintos_se_rechaza_sin_cambios(self):
        viaje, documento = self._crear_viaje(num_guia="LOCK-PROT")
        otra_empresa = self.crear_empresa("Empresa rival lock")
        otra_ruta = self.crear_ruta(self.empresa_id, "Ruta alternativa lock")
        otra_categoria = self.crear_categoria(self.empresa_id, "B27")
        db.session.commit()
        self.reload_db()
        viaje = db.session.get(Viaje, viaje.id)
        documento = db.session.get(Documento, documento.id)
        viaje_id = viaje.id
        documento_id = documento.id
        original_viaje = {
            campo: getattr(viaje, campo)
            for campo in (
                "empresa_id",
                "ruta_id",
                "categoria_id",
                "tarifa",
                "estiva_chofer",
                "estiba_ayudante",
                "retencion_pct",
                "retencion_monto",
                "comision_pct",
                "comision_monto",
                "neto_cobrar",
            )
        }
        original_documento = {
            "empresa_id": documento.empresa_id,
            "monto_total": documento.monto_total,
            "monto_bruto": documento.monto_bruto,
        }
        cambios = {
            "empresa_id": str(otra_empresa.id),
            "ruta_id": str(otra_ruta.id),
            "categoria_id": str(otra_categoria.id),
            "tarifa": "2500.00",
            "estiva_chofer": "111.00",
            "estiba_ayudante": "222.00",
            "retencion_pct": "5.00",
            "comision_pct": "7.00",
        }
        for campo, valor in cambios.items():
            with self.subTest(campo=campo):
                self.reload_db()
                viaje = db.session.get(Viaje, viaje_id)
                datos = self._datos(viaje, **{campo: valor})
                respuesta = self.client.post(
                    f"/viajes/{viaje_id}/editar",
                    data=datos,
                    follow_redirects=True,
                )
                self.assertEqual(200, respuesta.status_code)
                html = respuesta.get_data(as_text=True)
                self.assertIn(
                    "No se pueden modificar las tarifas mientras el viaje "
                    "tenga una cuenta por cobrar activa.",
                    html,
                )
                self.reload_db()
                viaje_after = db.session.get(Viaje, viaje_id)
                documento_after = db.session.get(Documento, documento_id)
                for atributo, esperado in original_viaje.items():
                    self.assertEqual(
                        esperado,
                        getattr(viaje_after, atributo),
                        msg=f"{campo}: cambió {atributo}",
                    )
                for atributo, esperado in original_documento.items():
                    self.assertEqual(
                        esperado,
                        getattr(documento_after, atributo),
                        msg=f"{campo}: cambió documento.{atributo}",
                    )

    def test_bloqueo_permite_pct_chofer_costos_notas_y_fecha_sin_alterar_cxc(
        self,
    ):
        viaje, documento = self._crear_viaje(num_guia="LOCK-ALLOW")
        viaje_id = viaje.id
        documento_id = documento.id
        monto_total = documento.monto_total
        monto_bruto = documento.monto_bruto
        protected = {
            campo: getattr(viaje, campo)
            for campo in (
                "empresa_id",
                "ruta_id",
                "categoria_id",
                "tarifa",
                "estiva_chofer",
                "estiba_ayudante",
                "retencion_pct",
                "retencion_monto",
                "comision_pct",
                "comision_monto",
                "neto_cobrar",
            )
        }
        nueva_fecha = viaje.fecha - timedelta(days=5)
        datos = self._datos(
            viaje,
            incluir_protegidos=False,
            pct_chofer="25.00",
            peaje="10.50",
            viatico="15.00",
            otros_gastos="20.00",
            notas="Cambio permitido con CxC activa",
            fecha=nueva_fecha.isoformat(),
        )
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje_db = db.session.get(Viaje, viaje_id)
        documento_db = db.session.get(Documento, documento_id)
        self.assertEqual(nueva_fecha, viaje_db.fecha)
        self.assertEqual(Decimal("25.00"), viaje_db.pct_chofer)
        self.assertEqual(Decimal("250.00"), viaje_db.valor_chofer)
        self.assertEqual(Decimal("10.50"), viaje_db.peaje)
        self.assertEqual(Decimal("15.00"), viaje_db.viatico)
        self.assertEqual(Decimal("20.00"), viaje_db.otros_gastos)
        self.assertEqual("Cambio permitido con CxC activa", viaje_db.notas)
        for campo, esperado in protected.items():
            self.assertEqual(esperado, getattr(viaje_db, campo), msg=campo)
        self.assertEqual(monto_total, documento_db.monto_total)
        self.assertEqual(monto_bruto, documento_db.monto_bruto)
        self.assertEqual(nueva_fecha, documento_db.fecha_emision)

    def test_cxc_pagada_bloquea_y_al_anular_permite_editar_tarifa(self):
        viaje, documento = self._crear_viaje(num_guia="LOCK-PAID")
        viaje_id = viaje.id
        documento_id = documento.id
        services.abonar_documento(
            documento, documento.saldo, date.today(), metodo="efectivo"
        )
        db.session.commit()
        self.reload_db()
        documento = db.session.get(Documento, documento_id)
        self.assertEqual("pagado", documento.estado)

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(f"/viajes/{viaje_id}/editar")
        self.assertEqual(200, respuesta.status_code)
        self.assertTrue(contextos[-1]["bloqueo_tarifas"])

        viaje = db.session.get(Viaje, viaje_id)
        datos = self._datos(viaje, tarifa="1500.00")
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar",
            data=datos,
            follow_redirects=True,
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertIn(
            "No se pueden modificar las tarifas mientras el viaje tenga una "
            "cuenta por cobrar activa.",
            respuesta.get_data(as_text=True),
        )
        self.reload_db()
        self.assertEqual(
            Decimal("1000.00"), db.session.get(Viaje, viaje_id).tarifa
        )
        self.assertEqual(
            "pagado", db.session.get(Documento, documento_id).estado
        )

        respuesta = self.client.post(
            f"/documentos/{documento_id}/anular",
            data={"motivo": "Prueba desbloqueo de tarifa"},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertTrue(db.session.get(Documento, documento_id).anulado)

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(f"/viajes/{viaje_id}/editar")
        self.assertEqual(200, respuesta.status_code)
        self.assertFalse(contextos[-1]["bloqueo_tarifas"])

        viaje = db.session.get(Viaje, viaje_id)
        datos = self._datos(viaje, tarifa="1500.00")
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar", data=datos, follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje_db = db.session.get(Viaje, viaje_id)
        self.assertEqual(Decimal("1500.00"), viaje_db.tarifa)
        self.assertEqual(Decimal("1500.00"), viaje_db.neto_cobrar)

    def test_nuevo_expone_sin_bloqueo_y_guarda_normal(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/viajes/nuevo")
        self.assertEqual(200, respuesta.status_code)
        self.assertFalse(contextos[-1]["bloqueo_tarifas"])
        self.assertIsNone(contextos[-1]["cuenta_vigente"])

        viaje_id = self.post_viaje(num_guia="LOCK-NEW", tarifa="900.00")
        self.reload_db()
        viaje = db.session.get(Viaje, viaje_id)
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        self.assertEqual(Decimal("900.00"), viaje.tarifa)
        self.assertEqual(Decimal("900.00"), documento.monto_total)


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


class CuentasTipoCobroTest(BaseAppTestCase):
    """Tipo de cobro de CxC, vínculo opcional y campos de facturación."""

    def setUp(self):
        super().setUp()
        self.login()

    def _datos_cxc_manual(self, **overrides):
        datos = {
            "tipo": "cobro",
            "empresa_id": str(self.empresa_id),
            "concepto": "Cargo extra",
            "monto_total": "150.00",
            "fecha_emision": date.today().isoformat(),
            "tipo_cobro": "extracosto",
        }
        datos.update(overrides)
        return datos

    def _post_cxc_manual(self, **overrides):
        return self.client.post(
            "/documentos/nuevo",
            data=self._datos_cxc_manual(**overrides),
            follow_redirects=False,
        )

    def _marcar_documento_facturado(self, documento_id):
        config = SriConfiguracion(
            ruc="1790012345001",
            razon_social="Emisor Test",
            dir_matriz="Dir Matriz",
            dir_establecimiento="Dir Estab",
            estab="001",
            pto_emi="001",
            ambiente="1",
            version="2.1.0",
        )
        db.session.add(config)
        db.session.flush()
        factura = SriFactura(
            configuracion_id=config.id,
            empresa_id=self.empresa_id,
            empresa_facturacion_id=self.empresa_id,
            fecha_emision=date.today(),
            ambiente="1",
            version="2.1.0",
            estab="001",
            pto_emi="001",
            secuencial="000000001",
            codigo_numerico="12345678",
            clave_acceso="1" * 49,
            estado="firmada",
        )
        db.session.add(factura)
        db.session.flush()
        db.session.add(
            SriFacturaDetalle(
                factura_id=factura.id,
                documento_id=documento_id,
                descripcion="Facturado",
                cantidad=Decimal("1"),
                precio_unitario=Decimal("100.00"),
                bruto=Decimal("100.00"),
                retencion_monto=Decimal("0"),
                comision_monto=Decimal("0"),
                neto=Decimal("100.00"),
                iva_codigo_porcentaje="0",
                base_imponible=Decimal("100.00"),
                iva=Decimal("0"),
                total=Decimal("100.00"),
            )
        )
        db.session.commit()
        return factura.id

    def test_modelo_columnas_nuevas_y_to_dict(self):
        columnas = set(Documento.__table__.columns.keys())
        for columna in (
            "tipo_cobro",
            "viaje_vinculado_id",
            "descripcion_factura",
            "detalle_adicional_factura",
        ):
            self.assertIn(columna, columnas)

        viaje_id = self.crear_viaje_directo(
            date.today(), "120.00", num_guia="MOD-1"
        )
        self.reload_db()
        documento = Documento(
            tipo="cobro",
            empresa_id=self.empresa_id,
            monto_total=Decimal("50.00"),
            fecha_emision=date.today(),
            estado="pendiente",
            tipo_cobro="desvios",
            viaje_vinculado_id=viaje_id,
            descripcion_factura="Desc",
            detalle_adicional_factura="Det",
        )
        db.session.add(documento)
        db.session.commit()
        documento_id = documento.id
        self.reload_db()
        documento = db.session.get(Documento, documento_id)
        self.assertEqual(viaje_id, documento.viaje_vinculado.id)
        datos = documento.to_dict()
        self.assertEqual("desvios", datos["tipo_cobro"])
        self.assertEqual(viaje_id, datos["viaje_vinculado_id"])
        self.assertEqual("Desc", datos["descripcion_factura"])
        self.assertEqual("Det", datos["detalle_adicional_factura"])
        self.assertEqual("Sin tipo", services.etiqueta_tipo_cobro(None))
        self.assertEqual(
            "Desvíos", services.etiqueta_tipo_cobro("desvios")
        )

    def test_viaje_crea_cxc_tipo_viajes_y_tipo_bloqueado_en_editar(self):
        viaje_id = self.post_viaje(num_guia="TC-001")
        self.reload_db()
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        self.assertEqual("viajes", documento.tipo_cobro)
        self.assertIsNone(documento.viaje_vinculado_id)
        self.assertEqual(viaje_id, documento.viaje.id)
        viaje = db.session.get(Viaje, viaje_id)
        self.assertIn(documento, viaje.documentos)
        self.assertEqual(
            documento.id, services.cuenta_cobro_vigente(viaje_id).id
        )

        respuesta = self.client.post(
            f"/documentos/{documento.id}/editar",
            data={
                "fecha_vencimiento": date.today().isoformat(),
                "notas": "Nota principal",
                "tipo_cobro": "desvios",
                "viaje_vinculado_codigo": f"#{viaje_id}",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        documento = db.session.get(Documento, documento.id)
        self.assertEqual("viajes", documento.tipo_cobro)
        self.assertIsNone(documento.viaje_vinculado_id)
        self.assertEqual("Nota principal", documento.notas)

    def test_manual_tipos_catalogo_y_default_otros(self):
        casos = (
            ("extracosto", "Extracosto"),
            ("desvios", "Desvíos"),
            ("estivas_autorizadas", "Estivas autorizadas"),
            ("otros", "Otros"),
        )
        for indice, (tipo, etiqueta) in enumerate(casos):
            with self.subTest(tipo=tipo):
                concepto = f"Manual {tipo}"
                respuesta = self._post_cxc_manual(
                    tipo_cobro=tipo,
                    concepto=concepto,
                    monto_total=f"{100 + indice}.00",
                )
                self.assertEqual(302, respuesta.status_code)
                self.reload_db()
                documento = Documento.query.filter_by(
                    concepto=concepto
                ).one()
                self.assertEqual(tipo, documento.tipo_cobro)
                self.assertEqual(
                    etiqueta,
                    services.etiqueta_tipo_cobro(documento.tipo_cobro),
                )
                self.assertIsNone(documento.viaje_vinculado_id)

        respuesta = self._post_cxc_manual(
            tipo_cobro="", concepto="Manual default"
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertEqual(
            "otros",
            Documento.query.filter_by(
                concepto="Manual default"
            ).one().tipo_cobro,
        )

        antes = Documento.query.count()
        respuesta = self._post_cxc_manual(
            tipo_cobro="invalido", concepto="Manual invalido"
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertEqual(antes, Documento.query.count())
        self.assertIsNone(
            Documento.query.filter_by(concepto="Manual invalido").first()
        )

    def test_manual_viajes_sin_viaje_rechazado(self):
        respuesta = self.client.post(
            "/documentos/nuevo",
            data=self._datos_cxc_manual(
                tipo_cobro="viajes", concepto="Viajes manual"
            ),
            follow_redirects=True,
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertIn(
            "El tipo Viajes requiere seleccionar un viaje sin cuenta por "
            "cobrar vigente.",
            respuesta.get_data(as_text=True),
        )
        self.reload_db()
        self.assertIsNone(
            Documento.query.filter_by(concepto="Viajes manual").first()
        )

    def test_vinculo_opcional_por_id_y_sync_no_afecta_extras(self):
        viaje_id = self.post_viaje(num_guia="LINK-1")
        self.reload_db()
        principal = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()

        respuesta = self._post_cxc_manual(
            tipo_cobro="desvios",
            concepto="Extra link",
            viaje_vinculado_codigo=f"#{viaje_id}",
            monto_total="75.00",
        )
        self.assertEqual(302, respuesta.status_code)
        respuesta = self._post_cxc_manual(
            tipo_cobro="extracosto",
            concepto="Extra link numerico",
            viaje_vinculado_codigo=str(viaje_id),
            monto_total="25.00",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        extra = Documento.query.filter_by(concepto="Extra link").one()
        extra_num = Documento.query.filter_by(
            concepto="Extra link numerico"
        ).one()
        self.assertEqual(viaje_id, extra.viaje_vinculado_id)
        self.assertIsNone(extra.viaje_id)
        self.assertEqual(viaje_id, extra_num.viaje_vinculado_id)
        self.assertEqual(
            principal.id, services.cuenta_cobro_vigente(viaje_id).id
        )

        viaje = db.session.get(Viaje, viaje_id)
        services.sync_documento_viaje(viaje, crear_si_falta=True)
        db.session.commit()
        self.reload_db()
        self.assertEqual(
            viaje_id,
            db.session.get(Documento, extra.id).viaje_vinculado_id,
        )
        self.assertEqual(
            principal.id, services.cuenta_cobro_vigente(viaje_id).id
        )
        self.assertEqual(
            1,
            Documento.query.filter_by(
                viaje_id=viaje_id, tipo="cobro", anulado=False
            ).count(),
        )

        for codigo in ("#999999", "abc"):
            with self.subTest(codigo=codigo):
                antes = Documento.query.count()
                respuesta = self._post_cxc_manual(
                    tipo_cobro="otros",
                    concepto=f"Invalid {codigo}",
                    viaje_vinculado_codigo=codigo,
                )
                self.assertEqual(302, respuesta.status_code)
                self.reload_db()
                self.assertEqual(antes, Documento.query.count())

    def test_editar_campos_facturacion_vinculo_y_tipo(self):
        viaje_id = self.post_viaje(num_guia="EDIT-1")
        respuesta = self._post_cxc_manual(
            tipo_cobro="estivas_autorizadas",
            concepto="Editable",
            viaje_vinculado_codigo=f"#{viaje_id}",
            descripcion_factura="  Desc original  ",
            detalle_adicional_factura="  Detalle original  ",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        documento = Documento.query.filter_by(concepto="Editable").one()
        documento_id = documento.id
        self.assertEqual("Desc original", documento.descripcion_factura)
        self.assertEqual(
            "Detalle original", documento.detalle_adicional_factura
        )

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                f"/documentos/{documento_id}/editar"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIn("tipos_cobro", contexto)
        self.assertFalse(contexto["facturado"])
        self.assertEqual(
            "Estivas autorizadas", contexto["tipo_cobro_label"]
        )

        respuesta = self.client.post(
            f"/documentos/{documento_id}/editar",
            data={
                "fecha_vencimiento": "",
                "notas": "  Nota editada  ",
                "tipo_cobro": "viajes",
                "descripcion_factura": "  Desc nueva  ",
                "detalle_adicional_factura": "   ",
                "viaje_vinculado_codigo": "",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        documento = db.session.get(Documento, documento_id)
        self.assertEqual("Desc nueva", documento.descripcion_factura)
        self.assertIsNone(documento.detalle_adicional_factura)
        self.assertIsNone(documento.viaje_vinculado_id)
        self.assertEqual("estivas_autorizadas", documento.tipo_cobro)
        self.assertEqual("Nota editada", documento.notas)
        self.assertFalse(documento.vencimiento_manual)

        respuesta = self.client.post(
            f"/documentos/{documento_id}/editar",
            data={
                "fecha_vencimiento": date.today().isoformat(),
                "notas": "No debe guardar",
                "viaje_vinculado_codigo": "#999999",
                "descripcion_factura": "No debe guardar",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertIn("no existe", respuesta.get_data(as_text=True))
        self.reload_db()
        documento = db.session.get(Documento, documento_id)
        self.assertEqual("Desc nueva", documento.descripcion_factura)
        self.assertIsNone(documento.viaje_vinculado_id)
        self.assertEqual("Nota editada", documento.notas)

    def test_eliminar_viaje_desvincula_extra_sin_borrarla(self):
        viaje_id = self.post_viaje(num_guia="DEL-1")
        self.reload_db()
        principal = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        principal_id = principal.id
        respuesta = self._post_cxc_manual(
            tipo_cobro="desvios",
            concepto="Extra eliminar",
            viaje_vinculado_codigo=str(viaje_id),
            monto_total="80.00",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        extra = Documento.query.filter_by(concepto="Extra eliminar").one()
        extra_id = extra.id
        db.session.add(
            Abono(
                documento=extra,
                fecha=date.today(),
                monto=Decimal("10.00"),
                metodo="efectivo",
            )
        )
        db.session.commit()

        respuesta = self.client.post(
            f"/viajes/{viaje_id}/eliminar", follow_redirects=False
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        self.assertIsNone(db.session.get(Viaje, viaje_id))
        self.assertIsNone(db.session.get(Documento, principal_id))
        extra = db.session.get(Documento, extra_id)
        self.assertIsNotNone(extra)
        self.assertIsNone(extra.viaje_vinculado_id)
        self.assertEqual(1, len(extra.abonos))

    def test_por_cobrar_filtra_tipo_y_expone_contexto(self):
        self.post_viaje(num_guia="FIL-1")
        self._post_cxc_manual(
            tipo_cobro="desvios", concepto="Filtro desvios"
        )
        self._post_cxc_manual(tipo_cobro="otros", concepto="Filtro otros")
        self.reload_db()
        esperados = {
            documento.id
            for documento in Documento.query.filter_by(
                tipo="cobro", tipo_cobro="desvios", anulado=False
            ).all()
        }

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/por-cobrar?tipo_cobro=desvios")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual(
            list(services.TIPOS_COBRO), list(contexto["tipos_cobro"])
        )
        self.assertEqual("desvios", contexto["tipo_cobro"])
        self.assertEqual(
            esperados, {d.id for d in contexto["items"]}
        )
        self.assertIn("facturas_por_documento", contexto)

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/por-cobrar?tipo_cobro=no_existe")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIsNone(contexto["tipo_cobro"])
        self.assertEqual(3, len(contexto["items"]))

    def test_detalle_expone_tipo_cobro_label_y_viaje_vinculado(self):
        viaje_id = self.post_viaje(num_guia="DET-1")
        respuesta = self._post_cxc_manual(
            tipo_cobro="desvios",
            concepto="Detalle desvio",
            viaje_vinculado_codigo=f"#{viaje_id}",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        documento = Documento.query.filter_by(
            concepto="Detalle desvio"
        ).one()
        documento_id = documento.id
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(f"/documentos/{documento_id}")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual("Desvíos", contexto["tipo_cobro_label"])
        self.assertEqual(
            viaje_id, contexto["documento"].viaje_vinculado.id
        )
        self.assertIn("factura_sri", contexto)

        documento = db.session.get(Documento, documento_id)
        documento.tipo_cobro = None
        db.session.commit()
        self.reload_db()
        with capturar_templates(self.app) as contextos:
            self.client.get(f"/documentos/{documento_id}")
        self.assertEqual("Sin tipo", contextos[-1]["tipo_cobro_label"])

    def test_cxc_facturada_bloquea_campos_facturacion(self):
        respuesta = self._post_cxc_manual(
            tipo_cobro="extracosto",
            concepto="Facturada",
            descripcion_factura="Desc fiscal",
            detalle_adicional_factura="Detalle fiscal",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        documento = Documento.query.filter_by(concepto="Facturada").one()
        documento_id = documento.id
        self._marcar_documento_facturado(documento_id)
        self.reload_db()

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                f"/documentos/{documento_id}/editar"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertTrue(contexto["facturado"])
        self.assertEqual("Extracosto", contexto["tipo_cobro_label"])

        respuesta = self.client.post(
            f"/documentos/{documento_id}/editar",
            data={
                "fecha_vencimiento": date.today().isoformat(),
                "notas": "Nota actualizada",
                "tipo_cobro": "desvios",
                "descripcion_factura": "Cambio desc",
                "detalle_adicional_factura": "Cambio detalle",
                "viaje_vinculado_codigo": "#999999",
            },
            follow_redirects=True,
        )
        self.assertEqual(200, respuesta.status_code)
        self.assertIn(
            "ya está facturada", respuesta.get_data(as_text=True)
        )
        self.reload_db()
        documento = db.session.get(Documento, documento_id)
        self.assertEqual("Desc fiscal", documento.descripcion_factura)
        self.assertEqual(
            "Detalle fiscal", documento.detalle_adicional_factura
        )
        self.assertEqual("extracosto", documento.tipo_cobro)
        self.assertIsNone(documento.viaje_vinculado_id)
        self.assertEqual("Nota actualizada", documento.notas)
        self.assertEqual(date.today(), documento.fecha_vencimiento)


class CuentasFiltroFechaTest(BaseAppTestCase):
    """Filtro por fecha de emisión en Cuentas por Cobrar y por Pagar."""

    def setUp(self):
        super().setUp()
        self.login()
        self.otra_empresa = self.crear_empresa("Empresa Filtro Fecha")
        db.session.commit()
        self.otra_empresa_id = self.otra_empresa.id
        self.c1 = self._crear_documento(
            "cobro", "2026-01-05", "100.00", self.empresa_id, "pendiente", "viajes"
        )
        self.c2 = self._crear_documento(
            "cobro", "2026-01-10", "200.00", self.empresa_id, "parcial", "desvios"
        )
        self.c3 = self._crear_documento(
            "cobro", "2026-01-15", "300.00", self.empresa_id, "pagado", "viajes"
        )
        self.c4 = self._crear_documento(
            "cobro", "2026-02-01", "400.00", self.otra_empresa_id, "pendiente", "viajes"
        )
        self.c5 = self._crear_documento(
            "cobro", "2026-01-20", "50.00", self.empresa_id, "pendiente", "otros"
        )
        self.c6 = self._crear_documento(
            "cobro",
            "2026-01-12",
            "999.00",
            self.empresa_id,
            "pendiente",
            "viajes",
            anulado=True,
        )
        self.p1 = self._crear_documento(
            "pago", "2026-01-05", "110.00", self.empresa_id, "pendiente"
        )
        self.p2 = self._crear_documento(
            "pago", "2026-01-10", "220.00", self.empresa_id, "parcial"
        )
        self.p3 = self._crear_documento(
            "pago", "2026-01-15", "330.00", self.empresa_id, "pagado"
        )
        self.p4 = self._crear_documento(
            "pago", "2026-02-01", "440.00", self.otra_empresa_id, "pendiente"
        )
        self.p5 = self._crear_documento(
            "pago",
            "2026-01-12",
            "888.00",
            self.empresa_id,
            "pendiente",
            anulado=True,
        )
        db.session.commit()
        self.reload_db()

    def _crear_documento(
        self,
        tipo,
        fecha,
        monto,
        empresa_id,
        estado="pendiente",
        tipo_cobro=None,
        anulado=False,
    ):
        documento = Documento(
            tipo=tipo,
            empresa_id=empresa_id,
            monto_total=Decimal(monto),
            fecha_emision=date.fromisoformat(fecha),
            estado=estado,
            tipo_cobro=tipo_cobro,
            anulado=anulado,
        )
        db.session.add(documento)
        db.session.flush()
        return documento.id

    def test_por_cobrar_filtra_por_fecha_emision_inclusive_y_contexto(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-cobrar?desde=2026-01-10&hasta=2026-01-15"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual(
            {self.c2, self.c3}, {d.id for d in contexto["items"]}
        )
        self.assertEqual(date(2026, 1, 10), contexto["desde"])
        self.assertEqual(date(2026, 1, 15), contexto["hasta"])
        self.assertEqual(Decimal("500.00"), Decimal(contexto["total_saldo"]))
        self.assertEqual(
            Decimal("500.00"),
            sum((g["saldo"] for g in contexto["agrupados"]), Decimal("0")),
        )

    def test_por_cobrar_fechas_invalidas_ignoradas_y_rango_invertido(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-cobrar?desde=invalida&hasta=2026-01-05"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIsNone(contexto["desde"])
        self.assertEqual(date(2026, 1, 5), contexto["hasta"])
        self.assertEqual({self.c1}, {d.id for d in contexto["items"]})
        self.assertEqual(Decimal("100.00"), Decimal(contexto["total_saldo"]))

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-cobrar?desde=2026-01-15&hasta=2026-01-05"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual(date(2026, 1, 5), contexto["desde"])
        self.assertEqual(date(2026, 1, 15), contexto["hasta"])
        self.assertEqual(
            {self.c1, self.c2, self.c3}, {d.id for d in contexto["items"]}
        )
        self.assertEqual(Decimal("600.00"), Decimal(contexto["total_saldo"]))

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-cobrar?desde=no&hasta=tampoco"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIsNone(contexto["desde"])
        self.assertIsNone(contexto["hasta"])
        # Excluye anulados (c6) e incluye todos los demás.
        self.assertEqual(
            {self.c1, self.c2, self.c3, self.c4, self.c5},
            {d.id for d in contexto["items"]},
        )
        self.assertEqual(Decimal("1050.00"), Decimal(contexto["total_saldo"]))

    def test_por_cobrar_combina_fecha_con_empresa_estado_y_tipo_cobro(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-cobrar"
                "?desde=2026-01-01&hasta=2026-01-31"
                f"&empresa_id={self.empresa_id}"
                "&estado=pendiente&tipo_cobro=viajes"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual({self.c1}, {d.id for d in contexto["items"]})
        self.assertEqual(Decimal("100.00"), Decimal(contexto["total_saldo"]))
        self.assertEqual(self.empresa_id, contexto["empresa_id"])
        self.assertEqual("pendiente", contexto["estado"])
        self.assertEqual("viajes", contexto["tipo_cobro"])
        self.assertEqual(date(2026, 1, 1), contexto["desde"])
        self.assertEqual(date(2026, 1, 31), contexto["hasta"])

    def test_por_pagar_filtra_por_fecha_emision_y_normaliza_rango(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-pagar?desde=2026-01-15&hasta=2026-01-05"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual(date(2026, 1, 5), contexto["desde"])
        self.assertEqual(date(2026, 1, 15), contexto["hasta"])
        self.assertEqual(
            {self.p1, self.p2, self.p3}, {d.id for d in contexto["items"]}
        )
        self.assertEqual(Decimal("660.00"), Decimal(contexto["total_saldo"]))

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-pagar?desde=invalida&hasta=2026-01-10"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIsNone(contexto["desde"])
        self.assertEqual(date(2026, 1, 10), contexto["hasta"])
        self.assertEqual(
            {self.p1, self.p2}, {d.id for d in contexto["items"]}
        )
        self.assertEqual(Decimal("330.00"), Decimal(contexto["total_saldo"]))

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/por-pagar"
                "?desde=2026-01-01&hasta=2026-01-31"
                f"&empresa_id={self.empresa_id}&estado=parcial"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual({self.p2}, {d.id for d in contexto["items"]})
        self.assertEqual(Decimal("220.00"), Decimal(contexto["total_saldo"]))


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
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        services.anular_documento(documento, "Prueba return_to")
        db.session.commit()
        self.reload_db()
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
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        services.anular_documento(documento, "Prueba return_to externo")
        db.session.commit()
        self.reload_db()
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

    def test_editar_notas_y_subir_imagen_con_cxc_activa_no_se_bloquea(self):
        viaje_id = self.post_viaje(num_guia="IMG-LOCK")
        self.reload_db()
        documento = Documento.query.filter_by(
            viaje_id=viaje_id, tipo="cobro", anulado=False
        ).one()
        documento_id = documento.id
        monto_total = documento.monto_total
        datos = self.datos_viaje("IMG-LOCK")
        datos["notas"] = "Notas con CxC activa"
        datos["imagenes"] = (io.BytesIO(self._png()), "guia.png")
        respuesta = self.client.post(
            f"/viajes/{viaje_id}/editar",
            data=datos,
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        viaje = db.session.get(Viaje, viaje_id)
        documento = db.session.get(Documento, documento_id)
        self.assertEqual("Notas con CxC activa", viaje.notas)
        self.assertEqual(1, ViajeImagen.query.filter_by(viaje_id=viaje_id).count())
        self.assertEqual(Decimal("1000.00"), viaje.tarifa)
        self.assertEqual(monto_total, documento.monto_total)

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


class SriFacturacionTest(BaseAppTestCase):
    """Pruebas del backend de facturación electrónica SRI."""

    P12_PASSWORD = "clave-p12"

    def setUp(self):
        super().setUp()
        self.login()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _crear_usuario(self, username="operador", rol="operador"):
        usuario = Usuario(
            username=username, nombre=username, rol=rol, activo=True
        )
        usuario.set_password("clave123")
        db.session.add(usuario)
        db.session.commit()
        return usuario.id

    def _configurar_sri(self, ambiente="1", iva="0"):
        respuesta = self.client.post(
            "/configuracion/sri",
            data={
                "ruc": "1790012345001",
                "razon_social": "Emisor SRI Test",
                "nombre_comercial": "Emisor Test",
                "dir_matriz": "Av. Matriz 123",
                "dir_establecimiento": "Sucursal 456",
                "obligado_contabilidad": "NO",
                "estab": "001",
                "pto_emi": "001",
                "ambiente": ambiente,
                "version": "2.1.0",
                "iva_codigo_porcentaje": iva,
                "activo": "on",
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        p12 = make_test_p12(self.P12_PASSWORD.encode())
        respuesta = self.client.post(
            "/configuracion/sri/certificado",
            data={
                "archivo": (io.BytesIO(p12), "certificado.p12"),
                "password": self.P12_PASSWORD,
            },
            content_type="multipart/form-data",
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertIsNotNone(config)
        return config

    def _crear_cliente(
        self,
        nombre="Cliente SRI",
        ruc="1790012345002",
        **kwargs,
    ):
        datos = {
            "ruc": ruc,
            "razon_social": nombre,
            "tipo_identificacion": "04",
            "iva_codigo_porcentaje": "0",
            "precio_incluye_iva": False,
            "forma_pago_default": "01",
        }
        datos.update(kwargs)
        empresa = self.crear_empresa(nombre, **datos)
        db.session.commit()
        return empresa.id

    def _crear_documento(
        self,
        empresa_id,
        monto="100.00",
        monto_bruto=None,
        viaje_id=None,
        anulado=False,
        tipo="cobro",
        concepto="Servicio de transporte",
        fecha=date(2026, 12, 1),
    ):
        documento = Documento(
            tipo=tipo,
            empresa_id=empresa_id,
            concepto=concepto,
            monto_bruto=(
                Decimal(str(monto_bruto)) if monto_bruto is not None else None
            ),
            monto_total=Decimal(str(monto)),
            fecha_emision=fecha,
            estado="pendiente",
            anulado=anulado,
            viaje_id=viaje_id,
        )
        db.session.add(documento)
        db.session.commit()
        return documento.id

    def _crear_cxc_con_viaje(
        self,
        empresa_id,
        tarifa="1000",
        retencion="100",
        comision="50",
        estiva="0",
        fecha=date(2026, 12, 1),
    ):
        tarifa_dec = Decimal(str(tarifa))
        estiva_dec = Decimal(str(estiva))
        ret_dec = Decimal(str(retencion))
        com_dec = Decimal(str(comision))
        bruto = tarifa_dec + estiva_dec
        neto = bruto - ret_dec - com_dec
        viaje = Viaje(
            fecha=fecha,
            empresa_id=empresa_id,
            ruta_id=self.ruta_id,
            categoria_id=self.categoria_id,
            chofer_id=self.chofer_id,
            camion_id=self.camion_id,
            num_guia="G-SRI-001",
            tarifa=tarifa_dec,
            estiva_chofer=estiva_dec,
            retencion_monto=ret_dec,
            comision_monto=com_dec,
            neto_cobrar=neto,
            estado_cobro="pendiente",
        )
        db.session.add(viaje)
        db.session.flush()
        documento = Documento(
            tipo="cobro",
            empresa_id=empresa_id,
            viaje_id=viaje.id,
            concepto="Servicio de transporte",
            monto_bruto=bruto,
            monto_total=neto,
            fecha_emision=fecha,
            estado="pendiente",
        )
        db.session.add(documento)
        db.session.commit()
        return documento.id, viaje.id

    def _post_factura(self, empresa_id, documento_ids, **extra):
        data = {
            "empresa_facturacion_id": extra.pop(
                "empresa_facturacion_id", empresa_id
            ),
            "empresa_id": empresa_id,
            "documento_ids": list(documento_ids),
            "iva_codigo_porcentaje": extra.pop("iva", "0"),
            "forma_pago": extra.pop("forma_pago", "01"),
            "plazo": extra.pop("plazo", ""),
            "unidad_tiempo": extra.pop("unidad_tiempo", ""),
        }
        if extra.pop("incluir_retencion_comision", False):
            data["incluir_retencion_comision"] = "on"
        data.update(extra)
        return self.client.post(
            "/facturas/nueva", data=data, follow_redirects=False
        )

    @staticmethod
    def _factura_id(respuesta):
        match = re.search(r"/facturas/(\d+)$", respuesta.headers.get("Location", ""))
        return int(match.group(1)) if match else None

    def _ruta_factura(self, factura, nombre):
        stored = {
            "factura.xml": factura.xml_path,
            "factura.firmada.xml": factura.xml_firmado_path,
            "ride.pdf": factura.ride_path,
            "autorizacion.xml": factura.autorizacion_path,
        }[nombre]
        if not stored:
            return None
        return sri_service.resolver_ruta_factura(stored)

    def _mensaje_sri(self, mensaje, tipo="ERROR", identificador="35"):
        return Mensaje(
            identificador=identificador,
            mensaje=mensaje,
            informacion_adicional="Detalle de prueba",
            tipo=tipo,
        )

    def _recepcion_sri(self, estado, mensajes=None):
        return RespuestaRecepcion(
            estado=estado, mensajes=list(mensajes or [])
        )

    def _xml_firmado_texto(self, factura):
        return Path(
            self._ruta_factura(factura, "factura.firmada.xml")
        ).read_text(encoding="utf-8")

    def _respuesta_autorizacion(
        self,
        factura,
        estado="AUTORIZADO",
        mensajes=None,
        numero="1234567890",
        fecha="2026-12-15T10:00:00-05:00",
        incluir=True,
        comprobante=None,
    ):
        autorizaciones = []
        if incluir:
            es_final = estado in ("AUTORIZADO", "NO AUTORIZADO")
            if comprobante is None and es_final:
                comprobante = self._xml_firmado_texto(factura)
            autorizaciones.append(
                Autorizacion(
                    estado=estado,
                    numero_autorizacion=numero if es_final else None,
                    fecha_autorizacion=fecha if es_final else None,
                    ambiente="1",
                    comprobante=comprobante,
                    mensajes=list(mensajes or []),
                )
            )
        return RespuestaAutorizacion(
            clave_acceso=factura.clave_acceso,
            numero_comprobantes=len(autorizaciones),
            autorizaciones=autorizaciones,
        )

    def _factura_firmada_nueva(
        self, cliente_id=None, monto="100.00", configurar=True, ambiente="1"
    ):
        if configurar:
            self._configurar_sri(ambiente=ambiente)
        if cliente_id is None:
            cliente_id = self._crear_cliente()
        doc_id = self._crear_documento(cliente_id, monto)
        respuesta = self._post_factura(cliente_id, [doc_id])
        self.assertEqual(302, respuesta.status_code)
        factura_id = self._factura_id(respuesta)
        self.assertIsNotNone(factura_id)
        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        self.assertIsNotNone(factura)
        return factura, cliente_id, doc_id

    # ------------------------------------------------------------------
    # Configuración y certificado
    # ------------------------------------------------------------------
    def test_configuracion_admin_y_operador_403(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/configuracion/sri")
        self.assertEqual(200, respuesta.status_code)
        self.assertTrue(contextos)
        contexto = contextos[-1]
        for clave in (
            "config",
            "iva_opciones",
            "ambientes",
            "formas_pago",
            "certificado_info",
        ):
            self.assertIn(clave, contexto)

        self._crear_usuario("operador")
        g.pop("_login_user", None)
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={"username": "operador", "password": "clave123"},
            )
            self.assertEqual(
                403, client.get("/configuracion/sri").status_code
            )
            self.assertEqual(
                403,
                client.post(
                    "/configuracion/sri/certificado", data={}
                ).status_code,
            )
            self.assertEqual(200, client.get("/facturas").status_code)
            self.assertEqual(200, client.get("/facturas/nueva").status_code)

    def test_carga_certificado_cifrado_y_edicion(self):
        config = self._configurar_sri()
        self.assertTrue(config.certificado_path)
        self.assertNotEqual(
            config.certificado_password_encrypted, self.P12_PASSWORD
        )
        self.assertNotIn(self.P12_PASSWORD, str(config.to_dict()))
        self.assertNotIn(
            "certificado_password_encrypted", config.to_dict()
        )
        self.assertEqual(
            self.P12_PASSWORD,
            descifrar_password(config.certificado_password_encrypted),
        )
        self.assertTrue(config.certificado_subject)
        self.assertIsNotNone(config.certificado_expira)
        ruta_cert = sri_service.resolver_ruta_certificado(config)
        self.assertTrue(os.path.isfile(ruta_cert))

        # Extensión inválida y contraseña incorrecta no reemplazan el certificado.
        ruta_anterior = config.certificado_path
        p12 = make_test_p12(b"otra-clave")
        respuesta = self.client.post(
            "/configuracion/sri/certificado",
            data={
                "archivo": (io.BytesIO(b"no-es-p12"), "certificado.txt"),
                "password": "x",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(302, respuesta.status_code)
        respuesta = self.client.post(
            "/configuracion/sri/certificado",
            data={
                "archivo": (io.BytesIO(p12), "certificado.p12"),
                "password": "incorrecta",
            },
            content_type="multipart/form-data",
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertEqual(ruta_anterior, config.certificado_path)

        # Sin SRI_CERT_KEY debe dar error claro y no guardar el certificado.
        clave_original = self.app.config["SRI_CERT_KEY"]
        self.app.config["SRI_CERT_KEY"] = ""
        try:
            respuesta = self.client.post(
                "/configuracion/sri/certificado",
                data={
                    "archivo": (io.BytesIO(p12), "nuevo.pfx"),
                    "password": "otra-clave",
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(302, respuesta.status_code)
            with self.client.session_transaction() as session:
                mensajes = " ".join(
                    str(mensaje) for _, mensaje in session.get("_flashes", [])
                )
            self.assertIn("SRI_CERT_KEY", mensajes)
        finally:
            self.app.config["SRI_CERT_KEY"] = clave_original
        self.reload_db()
        self.assertEqual(
            ruta_anterior, SriConfiguracion.query.first().certificado_path
        )

    def test_contexto_nueva_y_documentos_elegibles(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        documento_id, _ = self._crear_cxc_con_viaje(cliente_id)
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                f"/facturas/nueva?empresa_id={cliente_id}"
                f"&documento_id={documento_id}"
            )
        self.assertEqual(200, respuesta.status_code)
        self.assertTrue(contextos)
        contexto = contextos[-1]
        for clave in (
            "empresas",
            "documentos",
            "selected_empresa_id",
            "selected_ids",
            "iva_opciones",
            "formas_pago",
            "configurada",
            "defaults",
        ):
            self.assertIn(clave, contexto)
        self.assertEqual(cliente_id, contexto["selected_empresa_id"])
        self.assertEqual([documento_id], contexto["selected_ids"])
        self.assertTrue(contexto["configurada"])
        self.assertIn("iva_codigo_porcentaje", contexto["defaults"])

        datos = self.client.get(
            f"/facturas/documentos?empresa_id={cliente_id}"
        ).get_json()
        self.assertEqual(1, len(datos))
        self.assertEqual(documento_id, datos[0]["id"])
        self.assertEqual("G-SRI-001", datos[0]["num_guia"])
        self.assertIn("monto_neto", datos[0])
        self.assertIn("monto_bruto", datos[0])

    # ------------------------------------------------------------------
    # Secuencia independiente por ambiente
    # ------------------------------------------------------------------
    def test_secuencia_independiente_por_ambiente_misma_secuencia(self):
        self._configurar_sri(ambiente="1")
        cliente_id = self._crear_cliente()
        doc1 = self._crear_documento(cliente_id, "100.00")
        respuesta1 = self._post_factura(cliente_id, [doc1])
        self.assertEqual(302, respuesta1.status_code)

        self._configurar_sri(ambiente="2")
        doc2 = self._crear_documento(cliente_id, "200.00")
        respuesta2 = self._post_factura(cliente_id, [doc2])
        self.assertEqual(302, respuesta2.status_code)

        self.reload_db()
        facturas = SriFactura.query.order_by(SriFactura.id).all()
        self.assertEqual(2, len(facturas))
        self.assertEqual({"1", "2"}, {f.ambiente for f in facturas})
        self.assertEqual(
            ["000000001", "000000001"],
            [f.secuencial for f in facturas],
        )

        secuencias = SriSecuencia.query.order_by(SriSecuencia.ambiente).all()
        self.assertEqual(2, len(secuencias))
        self.assertEqual(["1", "2"], [s.ambiente for s in secuencias])
        self.assertTrue(all(s.ultimo_secuencial == 1 for s in secuencias))
        self.assertEqual("1", secuencias[0].to_dict()["ambiente"])

    def test_generar_en_pruebas_no_avanza_secuencia_produccion(self):
        config = self._configurar_sri(ambiente="1")
        sri_service.configurar_ultima_secuencia(
            config, "2", "001", "001", 5, "admin"
        )
        self.reload_db()
        config = SriConfiguracion.query.first()

        cliente_id = self._crear_cliente()
        doc_id = self._crear_documento(cliente_id, "100.00")
        respuesta = self._post_factura(cliente_id, [doc_id])
        self.assertEqual(302, respuesta.status_code)

        self.reload_db()
        factura = SriFactura.query.one()
        self.assertEqual("1", factura.ambiente)
        self.assertEqual("000000001", factura.secuencial)
        pruebas = SriSecuencia.query.filter_by(
            configuracion_id=config.id, ambiente="1"
        ).one()
        produccion = SriSecuencia.query.filter_by(
            configuracion_id=config.id, ambiente="2"
        ).one()
        self.assertEqual(1, pruebas.ultimo_secuencial)
        self.assertEqual(5, produccion.ultimo_secuencial)

    def test_configurar_ultima_secuencia_establece_proxima_y_persiste(self):
        config = self._configurar_sri()
        estado = sri_service.configurar_ultima_secuencia(
            config, "1", "001", "001", 7, "admin"
        )
        self.assertEqual(7, estado["ultimo_guardado"])
        self.assertEqual(7, estado["ultima_efectiva"])
        self.assertEqual(8, estado["proximo"])
        self.assertEqual("000000008", estado["proximo_secuencial"])
        self.assertFalse(estado["desactualizado"])
        self.assertFalse(estado["sin_config"])

        self.reload_db()
        fila = SriSecuencia.query.filter_by(ambiente="1").one()
        self.assertEqual(7, fila.ultimo_secuencial)
        datos = fila.to_dict()
        self.assertEqual("1", datos["ambiente"])
        self.assertEqual(7, datos["ultimo_secuencial"])

    def test_configurar_ultima_secuencia_bloquea_menor_a_max_local(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc_id = self._crear_documento(cliente_id, "100.00")
        respuesta = self._post_factura(cliente_id, [doc_id])
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()

        with self.assertRaises(ValueError) as contexto:
            sri_service.configurar_ultima_secuencia(
                config, "1", "001", "001", 0, "admin"
            )
        self.assertIn("000000001", str(contexto.exception))
        self.reload_db()
        fila = SriSecuencia.query.filter_by(ambiente="1").one()
        self.assertEqual(1, fila.ultimo_secuencial)

    def test_configurar_ultima_secuencia_valida_rangos_ambiente_y_config(self):
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                None, "1", "001", "001", 1, "admin"
            )
        sin_id = SriConfiguracion(
            estab="001", pto_emi="001", ambiente="1", activo=True
        )
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                sin_id, "1", "001", "001", 1, "admin"
            )

        config = self._configurar_sri()
        for valor in (-1, 1000000000, "abc", 1.5):
            with self.subTest(valor=valor):
                with self.assertRaises(ValueError):
                    sri_service.configurar_ultima_secuencia(
                        config, "1", "001", "001", valor, "admin"
                    )
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                config, "3", "001", "001", 1, "admin"
            )
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                config, "1", "01", "001", 1, "admin"
            )
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                config, "1", "001", "0001", 1, "admin"
            )
        self.assertEqual(0, SriSecuencia.query.count())

    def test_secuencia_unica_por_ambiente_estab_pto_config(self):
        config = self._configurar_sri()
        db.session.add(
            SriSecuencia(
                configuracion_id=config.id,
                estab="001",
                pto_emi="001",
                ambiente="1",
                ultimo_secuencial=1,
            )
        )
        db.session.commit()
        db.session.add(
            SriSecuencia(
                configuracion_id=config.id,
                estab="001",
                pto_emi="001",
                ambiente="2",
                ultimo_secuencial=1,
            )
        )
        db.session.commit()
        self.assertEqual(2, SriSecuencia.query.count())

        db.session.add(
            SriSecuencia(
                configuracion_id=config.id,
                estab="001",
                pto_emi="001",
                ambiente="1",
                ultimo_secuencial=2,
            )
        )
        with self.assertRaises(IntegrityError):
            db.session.commit()
        db.session.rollback()
        self.assertEqual(2, SriSecuencia.query.count())

    def test_secuencia_devuelta_no_autorizada_ocupan_secuencia(self):
        config = self._configurar_sri()
        cliente_id = self._crear_cliente()
        for indice, estado in enumerate(("devuelta", "no_autorizada"), start=1):
            db.session.add(
                SriFactura(
                    configuracion_id=config.id,
                    empresa_id=cliente_id,
                    empresa_facturacion_id=cliente_id,
                    usuario="admin",
                    fecha_emision=date(2026, 12, 16),
                    ambiente="1",
                    version="2.1.0",
                    estab="001",
                    pto_emi="001",
                    secuencial=f"{indice:09d}",
                    codigo_numerico=f"{indice:08d}",
                    clave_acceso=str(indice) * 49,
                    estado="firmada",
                    sri_estado=estado,
                    subtotal=Decimal("100.00"),
                    iva=Decimal("0.00"),
                    total=Decimal("100.00"),
                    moneda="DOLAR",
                    forma_pago="01",
                    incluir_retencion_comision=False,
                )
            )
        db.session.commit()
        estado = sri_service.estado_secuencia(config, "1", "001", "001")
        self.assertEqual(2, estado["max_local"])
        self.assertEqual(3, estado["proximo"])
        self.assertEqual("000000003", estado["proximo_secuencial"])
        self.assertEqual("no_autorizada", estado["ultima_factura"]["sri_estado"])
        with self.assertRaises(ValueError):
            sri_service.configurar_ultima_secuencia(
                config, "1", "001", "001", 1, "admin"
            )

    def test_filtros_facturas_secuencial_ambiente_sri_estado(self):
        config = self._configurar_sri()
        cliente_id = self._crear_cliente()

        def crear_factura(secuencial, ambiente, sri_estado, numero):
            factura = SriFactura(
                configuracion_id=config.id,
                empresa_id=cliente_id,
                empresa_facturacion_id=cliente_id,
                usuario="admin",
                fecha_emision=date(2026, 12, 16),
                ambiente=ambiente,
                version="2.1.0",
                estab="001",
                pto_emi="001",
                secuencial=secuencial,
                codigo_numerico=f"{numero:08d}",
                clave_acceso=str(numero) * 49,
                estado="firmada",
                sri_estado=sri_estado,
                subtotal=Decimal("100.00"),
                iva=Decimal("0.00"),
                total=Decimal("100.00"),
                moneda="DOLAR",
                forma_pago="01",
                incluir_retencion_comision=False,
            )
            db.session.add(factura)
            return factura

        f1 = crear_factura("000000005", "1", "autorizada", 1)
        f2 = crear_factura("000000005", "2", "autorizada", 2)
        f3 = crear_factura("000000006", "1", "devuelta", 3)
        f4 = crear_factura("000000007", "1", "firmada", 4)
        db.session.commit()
        self.assertIsNotNone(f1.id)

        def consultar(query):
            with capturar_templates(self.app) as contextos:
                respuesta = self.client.get(f"/facturas{query}")
            self.assertEqual(200, respuesta.status_code)
            return contextos[-1]

        contexto = consultar("?secuencial=5")
        self.assertEqual(
            {f1.id, f2.id}, {f.id for f in contexto["items"]}
        )
        self.assertEqual("000000005", contexto["filtro_secuencial"])
        self.assertIn("estados_sri", contexto)
        self.assertIn("total_resultados", contexto)

        contexto = consultar("?ambiente=2")
        self.assertEqual([f2.id], [f.id for f in contexto["items"]])
        self.assertEqual("2", contexto["filtro_ambiente"])

        contexto = consultar("?sri_estado=autorizada")
        self.assertEqual(
            {f1.id, f2.id}, {f.id for f in contexto["items"]}
        )
        self.assertEqual("autorizada", contexto["filtro_estado"])

        contexto = consultar(
            "?secuencial=000000005&ambiente=1&sri_estado=autorizada"
        )
        self.assertEqual([f1.id], [f.id for f in contexto["items"]])
        self.assertEqual(1, contexto["total_resultados"])
        for clave in ("facturas", "items", "configurada"):
            self.assertIn(clave, contexto)

        contexto = consultar("?ambiente=9&sri_estado=invalido")
        self.assertIsNone(contexto["filtro_ambiente"])
        self.assertIsNone(contexto["filtro_estado"])
        self.assertEqual(
            {f1.id, f2.id, f3.id, f4.id},
            {f.id for f in contexto["items"]},
        )

    def test_endpoint_secuencia_admin_redirige_y_operador_403(self):
        self._configurar_sri()
        respuesta = self.client.post(
            "/configuracion/sri/secuencia",
            data={"ambiente": "1", "ultima_secuencia": "4"},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.assertIn("/configuracion/sri", respuesta.headers["Location"])
        self.assertIn(
            "ambiente_secuencia=1", respuesta.headers["Location"]
        )
        self.reload_db()
        fila = SriSecuencia.query.filter_by(ambiente="1").one()
        self.assertEqual(4, fila.ultimo_secuencial)

        respuesta = self.client.post(
            "/configuracion/sri/secuencia",
            data={"ambiente": "1", "ultima_secuencia": "-1"},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        fila = SriSecuencia.query.filter_by(ambiente="1").one()
        self.assertEqual(4, fila.ultimo_secuencial)

        self._crear_usuario("operador_secuencia")
        g.pop("_login_user", None)
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={
                    "username": "operador_secuencia",
                    "password": "clave123",
                },
            )
            respuesta = client.post(
                "/configuracion/sri/secuencia",
                data={"ambiente": "1", "ultima_secuencia": "9"},
            )
            self.assertEqual(403, respuesta.status_code)
        self.reload_db()
        fila = SriSecuencia.query.filter_by(ambiente="1").one()
        self.assertEqual(4, fila.ultimo_secuencial)

    def test_contexto_configuracion_incluye_secuencia_y_ambiente(self):
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/configuracion/sri?ambiente_secuencia=2"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        for clave in (
            "secuencia",
            "ambiente_secuencia",
            "secuencia_ambientes",
            "puede_editar_secuencia",
            "config",
        ):
            self.assertIn(clave, contexto)
        self.assertEqual("2", contexto["ambiente_secuencia"])
        self.assertFalse(contexto["puede_editar_secuencia"])
        self.assertEqual(
            (("1", "Pruebas"), ("2", "Producción")),
            tuple(contexto["secuencia_ambientes"]),
        )
        self.assertTrue(contexto["secuencia"]["sin_config"])
        self.assertEqual(
            "000000001", contexto["secuencia"]["proximo_secuencial"]
        )

        self._configurar_sri(ambiente="1")
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/configuracion/sri")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual("1", contexto["ambiente_secuencia"])
        self.assertTrue(contexto["puede_editar_secuencia"])
        self.assertEqual("1", contexto["secuencia"]["ambiente"])
        self.assertEqual("001", contexto["secuencia"]["estab"])

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                "/configuracion/sri?ambiente_secuencia=2"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual("2", contexto["ambiente_secuencia"])
        self.assertEqual("2", contexto["secuencia"]["ambiente"])

    def test_logs_auditoria_cambio_secuencia(self):
        config = self._configurar_sri()
        sri_service.configurar_ultima_secuencia(
            config, "2", "001", "001", 4, "admin_auditor"
        )
        sri_service.configurar_ultima_secuencia(
            config, "2", "001", "001", 9, "admin_auditor"
        )
        logs = (
            LogSistema.query.filter_by(logger="sri")
            .order_by(LogSistema.id.desc())
            .all()
        )
        self.assertGreaterEqual(len(logs), 2)
        log = logs[0]
        self.assertEqual("admin_auditor", log.usuario)
        self.assertIn("ambiente=2", log.mensaje)
        self.assertIn("estab=001", log.mensaje)
        self.assertIn("pto_emi=001", log.mensaje)
        self.assertIn("anterior=4", log.mensaje)
        self.assertIn("nuevo=9", log.mensaje)

    # ------------------------------------------------------------------
    # Facturación
    # ------------------------------------------------------------------
    def test_factura_una_y_varias_cxc_mismo_cliente(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc1 = self._crear_documento(cliente_id, "100.00")
        respuesta = self._post_factura(cliente_id, [doc1])
        self.assertEqual(302, respuesta.status_code)
        factura1_id = self._factura_id(respuesta)
        self.assertIsNotNone(factura1_id)
        self.reload_db()
        factura1 = db.session.get(SriFactura, factura1_id)
        self.assertEqual(Decimal("100.00"), factura1.total)
        self.assertEqual(1, len(factura1.detalles))
        self.assertEqual("000000001", factura1.secuencial)

        doc2 = self._crear_documento(cliente_id, "150.00")
        doc3 = self._crear_documento(cliente_id, "250.00")
        respuesta = self._post_factura(cliente_id, [doc2, doc3])
        self.assertEqual(302, respuesta.status_code)
        factura2_id = self._factura_id(respuesta)
        self.reload_db()
        factura2 = db.session.get(SriFactura, factura2_id)
        self.assertEqual(2, SriFactura.query.count())
        self.assertEqual(2, len(factura2.detalles))
        self.assertEqual(Decimal("400.00"), factura2.subtotal)
        self.assertEqual(Decimal("400.00"), factura2.total)
        self.assertEqual("000000002", factura2.secuencial)

    def test_idempotencia_mismas_cxc_no_duplica(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc1 = self._crear_documento(cliente_id, "100.00")
        doc2 = self._crear_documento(cliente_id, "200.00")
        respuesta1 = self._post_factura(cliente_id, [doc1, doc2])
        self.assertEqual(302, respuesta1.status_code)
        factura_id = self._factura_id(respuesta1)
        respuesta2 = self._post_factura(cliente_id, [doc1, doc2])
        self.assertEqual(302, respuesta2.status_code)
        self.assertEqual(factura_id, self._factura_id(respuesta2))

        self.reload_db()
        self.assertEqual(1, SriFactura.query.count())
        self.assertEqual(2, SriFacturaDetalle.query.count())
        secuencia = SriSecuencia.query.first()
        self.assertIsNotNone(secuencia)
        self.assertEqual(1, secuencia.ultimo_secuencial)
        factura = db.session.get(SriFactura, factura_id)
        self.assertEqual(2, len(factura.detalles))

    def test_mezcla_facturada_y_no_facturada_bloqueada(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc1 = self._crear_documento(cliente_id, "100.00")
        doc2 = self._crear_documento(cliente_id, "200.00")
        respuesta = self._post_factura(cliente_id, [doc1])
        self.assertEqual(302, respuesta.status_code)

        respuesta = self._post_factura(cliente_id, [doc1, doc2])
        self.assertEqual(302, respuesta.status_code)
        with self.client.session_transaction() as session:
            mensajes = " ".join(
                str(mensaje) for _, mensaje in session.get("_flashes", [])
            )
        self.assertIn("ya fueron facturadas", mensajes)
        self.reload_db()
        self.assertEqual(1, SriFactura.query.count())
        self.assertIsNone(
            SriFacturaDetalle.query.filter_by(documento_id=doc2).first()
        )

    def test_cxc_otro_cliente_o_anulada_bloqueada(self):
        self._configurar_sri()
        cliente_a = self._crear_cliente(
            "Cliente A", ruc="1790012345002"
        )
        cliente_b = self._crear_cliente(
            "Cliente B", ruc="1790012345003"
        )
        doc_a = self._crear_documento(cliente_a, "100.00")
        doc_b = self._crear_documento(cliente_b, "100.00")
        doc_anulada = self._crear_documento(
            cliente_a, "100.00", anulado=True
        )
        doc_pago = self._crear_documento(
            cliente_a, "100.00", tipo="pago"
        )

        for ids in (
            [doc_a, doc_b],
            [doc_a, doc_anulada],
            [doc_a, doc_pago],
        ):
            with self.subTest(ids=ids):
                respuesta = self._post_factura(cliente_a, ids)
                self.assertEqual(302, respuesta.status_code)
                self.reload_db()
                self.assertEqual(0, SriFactura.query.count())

    def test_iva_0_15_y_precio_incluye_iva(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc0 = self._crear_documento(cliente_id, "1000.00")
        respuesta = self._post_factura(cliente_id, [doc0], iva="0")
        factura0_id = self._factura_id(respuesta)
        self.reload_db()
        factura0 = db.session.get(SriFactura, factura0_id)
        self.assertEqual(Decimal("1000.00"), factura0.subtotal)
        self.assertEqual(Decimal("0.00"), factura0.iva)
        self.assertEqual(Decimal("1000.00"), factura0.total)
        self.assertEqual("0", factura0.detalles[0].iva_codigo_porcentaje)

        doc15 = self._crear_documento(cliente_id, "200.00")
        respuesta = self._post_factura(cliente_id, [doc15], iva="4")
        factura15_id = self._factura_id(respuesta)
        self.reload_db()
        factura15 = db.session.get(SriFactura, factura15_id)
        self.assertEqual(Decimal("200.00"), factura15.subtotal)
        self.assertEqual(Decimal("30.00"), factura15.iva)
        self.assertEqual(Decimal("230.00"), factura15.total)
        detalle = factura15.detalles[0]
        self.assertEqual("4", detalle.iva_codigo_porcentaje)
        self.assertEqual(Decimal("200.00"), detalle.base_imponible)
        self.assertEqual(Decimal("30.00"), detalle.iva)
        self.assertEqual(Decimal("230.00"), detalle.total)
        xml_path = self._ruta_factura(factura15, "factura.xml")
        xml = Path(xml_path).read_text(encoding="utf-8")
        self.assertIn("<codigoPorcentaje>4</codigoPorcentaje>", xml)
        self.assertIn("<tarifa>15.00</tarifa>", xml)
        self.assertIn("<valor>30.00</valor>", xml)

        empresa = db.session.get(Empresa, cliente_id)
        empresa.precio_incluye_iva = True
        db.session.commit()
        doc_incluye = self._crear_documento(cliente_id, "1150.00")
        respuesta = self._post_factura(cliente_id, [doc_incluye], iva="4")
        factura_inc_id = self._factura_id(respuesta)
        self.reload_db()
        factura_inc = db.session.get(SriFactura, factura_inc_id)
        self.assertEqual(Decimal("1000.00"), factura_inc.subtotal)
        self.assertEqual(Decimal("150.00"), factura_inc.iva)
        self.assertEqual(Decimal("1150.00"), factura_inc.total)
        self.assertEqual(
            Decimal("1000.00"), factura_inc.detalles[0].precio_unitario
        )
        self.assertEqual(Decimal("1000.00"), factura_inc.detalles[0].base_imponible)
        self.assertEqual("000000003", factura_inc.secuencial)

    def test_incluir_retencion_comision_false_y_true(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc_false, _ = self._crear_cxc_con_viaje(cliente_id)
        respuesta = self._post_factura(cliente_id, [doc_false])
        factura_false_id = self._factura_id(respuesta)
        self.reload_db()
        factura_false = db.session.get(SriFactura, factura_false_id)
        self.assertFalse(factura_false.incluir_retencion_comision)
        detalle_false = factura_false.detalles[0]
        self.assertEqual(Decimal("1000.00"), detalle_false.bruto)
        self.assertEqual(Decimal("100.00"), detalle_false.retencion_monto)
        self.assertEqual(Decimal("50.00"), detalle_false.comision_monto)
        self.assertEqual(Decimal("850.00"), detalle_false.neto)
        self.assertEqual(Decimal("850.00"), detalle_false.base_imponible)
        self.assertEqual(Decimal("850.00"), detalle_false.precio_unitario)
        xml_false = Path(
            self._ruta_factura(factura_false, "factura.xml")
        ).read_text(encoding="utf-8")
        self.assertIn("<descuento>0.00</descuento>", xml_false)

        doc_true, _ = self._crear_cxc_con_viaje(cliente_id)
        respuesta = self._post_factura(
            cliente_id,
            [doc_true],
            incluir_retencion_comision=True,
        )
        factura_true_id = self._factura_id(respuesta)
        self.reload_db()
        factura_true = db.session.get(SriFactura, factura_true_id)
        self.assertTrue(factura_true.incluir_retencion_comision)
        detalle_true = factura_true.detalles[0]
        self.assertEqual(Decimal("1000.00"), detalle_true.precio_unitario)
        self.assertEqual(Decimal("1000.00"), detalle_true.bruto)
        self.assertEqual(Decimal("100.00"), detalle_true.retencion_monto)
        self.assertEqual(Decimal("50.00"), detalle_true.comision_monto)
        self.assertEqual(Decimal("850.00"), detalle_true.neto)
        self.assertEqual(Decimal("850.00"), detalle_true.base_imponible)
        self.assertEqual(Decimal("850.00"), factura_true.subtotal)
        xml_true = Path(
            self._ruta_factura(factura_true, "factura.xml")
        ).read_text(encoding="utf-8")
        self.assertIn("<descuento>150.00</descuento>", xml_true)

    def test_secuencial_no_consume_si_falla_y_limpia_archivos(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc_id = self._crear_documento(cliente_id, "100.00")
        empresa = db.session.get(Empresa, cliente_id)
        documento = db.session.get(Documento, doc_id)

        with patch(
            "app.sri_service.sign_xml",
            side_effect=RuntimeError("falla firma"),
        ):
            with self.assertRaises(ValueError):
                sri_service.generar_factura(
                    empresa,
                    [documento],
                    "admin",
                    iva_codigo="0",
                )
        db.session.rollback()
        self.assertEqual(0, SriFactura.query.count())
        secuencia = SriSecuencia.query.first()
        self.assertTrue(
            secuencia is None or secuencia.ultimo_secuencial == 0
        )

        factura = sri_service.generar_factura(
            empresa, [documento], "admin", iva_codigo="0"
        )
        self.assertIsNotNone(factura.id)
        self.reload_db()
        factura = SriFactura.query.one()
        self.assertEqual("000000001", factura.secuencial)
        self.assertEqual(1, SriSecuencia.query.one().ultimo_secuencial)

        doc2_id = self._crear_documento(cliente_id, "200.00")
        empresa = db.session.get(Empresa, cliente_id)
        documento2 = db.session.get(Documento, doc2_id)
        facturas_dir = os.path.join(TEST_SRI_FOLDER, "facturas")
        carpetas_antes = (
            set(os.listdir(facturas_dir)) if os.path.isdir(facturas_dir) else set()
        )
        with patch(
            "app.sri_service.render_ride",
            side_effect=RuntimeError("falla ride"),
        ):
            with self.assertRaises(ValueError):
                sri_service.generar_factura(
                    empresa,
                    [documento2],
                    "admin",
                    iva_codigo="0",
                )
        db.session.rollback()
        self.assertEqual(1, SriFactura.query.count())
        self.assertEqual(1, SriSecuencia.query.one().ultimo_secuencial)
        carpetas_despues = (
            set(os.listdir(facturas_dir)) if os.path.isdir(facturas_dir) else set()
        )
        self.assertEqual(carpetas_antes, carpetas_despues)

    def test_xml_firmado_ride_descarga_y_cxc_intacta(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc_id, viaje_id = self._crear_cxc_con_viaje(cliente_id)
        documento = db.session.get(Documento, doc_id)
        antes = (
            documento.monto_total,
            documento.monto_bruto,
            documento.estado,
            documento.anulado,
            documento.fecha_vencimiento,
            documento.concepto,
            documento.viaje_id,
        )

        respuesta = self._post_factura(
            cliente_id,
            [doc_id],
            incluir_retencion_comision=True,
            forma_pago="20",
            plazo="30",
            unidad_tiempo="dias",
        )
        self.assertEqual(302, respuesta.status_code)
        factura_id = self._factura_id(respuesta)
        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        self.assertEqual("20", factura.forma_pago)
        self.assertEqual(30, factura.plazo)
        self.assertEqual("dias", factura.unidad_tiempo)

        xml_path = self._ruta_factura(factura, "factura.xml")
        firmado_path = self._ruta_factura(factura, "factura.firmada.xml")
        ride_path = self._ruta_factura(factura, "ride.pdf")
        self.assertTrue(os.path.isfile(xml_path))
        self.assertTrue(os.path.isfile(firmado_path))
        self.assertTrue(os.path.isfile(ride_path))
        xml_bytes = Path(xml_path).read_bytes()
        firmado_bytes = Path(firmado_path).read_bytes()
        ride_bytes = Path(ride_path).read_bytes()
        self.assertTrue(ride_bytes.startswith(b"%PDF"))
        self.assertTrue(verify_xml(firmado_bytes).valid)
        self.assertTrue(verify_clave_acceso(factura.clave_acceso))
        self.assertEqual(49, len(factura.clave_acceso))
        root = etree.fromstring(xml_bytes)
        self.assertEqual("factura", root.tag)
        self.assertEqual(
            factura.clave_acceso,
            root.findtext("infoTributaria/claveAcceso"),
        )
        self.assertIsNotNone(
            etree.fromstring(firmado_bytes).find(
                "{http://www.w3.org/2000/09/xmldsig#}Signature"
            )
        )

        self.reload_db()
        documento = db.session.get(Documento, doc_id)
        despues = (
            documento.monto_total,
            documento.monto_bruto,
            documento.estado,
            documento.anulado,
            documento.fecha_vencimiento,
            documento.concepto,
            documento.viaje_id,
        )
        self.assertEqual(antes, despues)
        self.assertEqual(0, Abono.query.filter_by(documento_id=doc_id).count())
        self.assertEqual(0, AjusteCobro.query.filter_by(documento_id=doc_id).count())
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual(Decimal("850.00"), viaje.neto_cobrar)

        # Descarga sin autenticación redirige al login.
        g.pop("_login_user", None)
        with self.app.test_client() as anonimo:
            respuesta = anonimo.get(f"/facturas/{factura_id}/xml")
            self.assertEqual(302, respuesta.status_code)
            respuesta.close()
            respuesta = anonimo.get(f"/facturas/{factura_id}/ride")
            self.assertEqual(302, respuesta.status_code)
            respuesta.close()

        # Admin y operador autenticados pueden descargar XML firmado y RIDE.
        self.login()
        g.pop("_login_user", None)
        respuesta_xml = self.client.get(f"/facturas/{factura_id}/xml")
        self.assertEqual(200, respuesta_xml.status_code)
        respuesta_ride = self.client.get(f"/facturas/{factura_id}/ride")
        self.assertEqual(b"%PDF", respuesta_ride.data[:4])
        respuesta_ride.close()
        self.assertIn(b"Signature", respuesta_xml.data)
        self.assertIn(
            "attachment", respuesta_xml.headers.get("Content-Disposition", "")
        )
        respuesta_xml.close()

        self._crear_usuario("operador_descarga")
        g.pop("_login_user", None)
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={"username": "operador_descarga", "password": "clave123"},
            )
            self.assertEqual(
                200, client.get(f"/facturas/{factura_id}").status_code
            )
            respuesta = client.get(f"/facturas/{factura_id}/xml")
            self.assertEqual(200, respuesta.status_code)
            respuesta.close()
            respuesta = client.get(f"/facturas/{factura_id}/ride")
            self.assertEqual(200, respuesta.status_code)
            respuesta.close()
            self.assertEqual(200, client.get("/facturas").status_code)

    # ------------------------------------------------------------------
    # Fase 2: envío, autorización y RIDE actualizado
    # ------------------------------------------------------------------
    def test_envio_recibida_autorizado_actualiza_estado_y_regenera_ride(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        doc_id, viaje_id = self._crear_cxc_con_viaje(cliente_id)
        documento = db.session.get(Documento, doc_id)
        cxc_antes = (
            documento.monto_total,
            documento.monto_bruto,
            documento.estado,
            documento.anulado,
            documento.concepto,
            documento.viaje_id,
        )
        viaje_neto_antes = db.session.get(Viaje, viaje_id).neto_cobrar

        respuesta = self._post_factura(cliente_id, [doc_id])
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        factura = db.session.get(
            SriFactura, self._factura_id(respuesta)
        )
        self.assertEqual("firmada", factura.sri_estado)
        self.assertEqual(0, factura.intentos_envio)
        self.assertIsNone(factura.numero_autorizacion)

        signed_path = self._ruta_factura(factura, "factura.firmada.xml")
        signed_antes = Path(signed_path).read_bytes()
        ride_antes = Path(self._ruta_factura(factura, "ride.pdf")).read_bytes()

        fake = FakeSriClient(
            enviar_result=self._recepcion_sri(
                "RECIBIDA",
                [self._mensaje_sri("Recibido OK", "INFO", "00")],
            ),
            autorizar_result=self._respuesta_autorizacion(
                factura,
                "AUTORIZADO",
                mensajes=[self._mensaje_sri("Autorizado OK", "INFO", "00")],
                numero="1234567890",
                fecha="2026-12-15T10:00:00-05:00",
            ),
        )
        with patch(
            "app.sri_service.SriClient", return_value=fake
        ) as cliente_cls:
            resultado = sri_service.enviar_factura(factura, "admin")
            cliente_cls.assert_called_once_with("pruebas")

        self.assertEqual("autorizada", resultado.sri_estado)
        self.assertEqual(1, resultado.intentos_envio)
        self.assertIsNotNone(resultado.enviada_at)
        self.assertIsNotNone(resultado.ultimo_intento_at)
        self.assertEqual("1234567890", resultado.numero_autorizacion)
        self.assertEqual(
            "2026-12-15T10:00:00-05:00", resultado.fecha_autorizacion
        )
        self.assertIn("Autorizado OK", resultado.sri_mensaje)
        self.assertEqual(1, len(fake.enviar_calls))
        self.assertEqual(signed_antes, fake.enviar_calls[0])
        self.assertEqual([factura.clave_acceso], fake.autorizar_calls)

        aut_path = self._ruta_factura(resultado, "autorizacion.xml")
        self.assertTrue(resultado.autorizacion_path)
        self.assertTrue(os.path.isfile(aut_path))
        aut_xml = Path(aut_path).read_text(encoding="utf-8")
        self.assertIn("AUTORIZADO", aut_xml)
        self.assertIn("1234567890", aut_xml)

        ride_path = self._ruta_factura(resultado, "ride.pdf")
        ride_despues = Path(ride_path).read_bytes()
        self.assertTrue(ride_despues.startswith(b"%PDF"))
        self.assertNotEqual(ride_antes, ride_despues)
        self.assertEqual(
            signed_antes,
            Path(
                self._ruta_factura(resultado, "factura.firmada.xml")
            ).read_bytes(),
        )

        datos = resultado.to_dict()
        for clave in (
            "sri_estado",
            "sri_mensaje",
            "numero_autorizacion",
            "fecha_autorizacion",
            "autorizacion_path",
            "enviada_at",
            "ultimo_intento_at",
            "intentos_envio",
        ):
            self.assertIn(clave, datos)
        self.assertEqual("autorizada", datos["sri_estado"])
        self.assertEqual(1, datos["intentos_envio"])

        # La CxC y el viaje originales permanecen intactos.
        self.reload_db()
        documento = db.session.get(Documento, doc_id)
        cxc_despues = (
            documento.monto_total,
            documento.monto_bruto,
            documento.estado,
            documento.anulado,
            documento.concepto,
            documento.viaje_id,
        )
        self.assertEqual(cxc_antes, cxc_despues)
        self.assertEqual(
            viaje_neto_antes, db.session.get(Viaje, viaje_id).neto_cobrar
        )
        self.assertEqual(0, Abono.query.filter_by(documento_id=doc_id).count())
        self.assertEqual(
            0, AjusteCobro.query.filter_by(documento_id=doc_id).count()
        )

    def test_recepcion_devuelta_registra_mensajes_sin_consultar(self):
        factura, _, _ = self._factura_firmada_nueva()
        fake = FakeSriClient(
            enviar_result=self._recepcion_sri(
                "DEVUELTA",
                [self._mensaje_sri("Firma electrónica inválida")],
            ),
            autorizar_result=self._respuesta_autorizacion(
                factura, "AUTORIZADO"
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake):
            factura = sri_service.enviar_factura(factura, "admin")

        self.assertEqual("devuelta", factura.sri_estado)
        self.assertIn("Firma electrónica inválida", factura.sri_mensaje)
        self.assertEqual(1, factura.intentos_envio)
        self.assertEqual(1, len(fake.enviar_calls))
        self.assertEqual(0, len(fake.autorizar_calls))
        self.assertIsNone(factura.autorizacion_path)
        self.assertFalse(
            os.path.exists(
                os.path.join(
                    TEST_SRI_FOLDER,
                    "facturas",
                    str(factura.id),
                    "autorizacion.xml",
                )
            )
        )

        # Una factura devuelta no se reenvía automáticamente.
        fake2 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA")
        )
        with patch("app.sri_service.SriClient", return_value=fake2):
            with self.assertRaises(ValueError):
                sri_service.enviar_factura(factura, "admin")
        self.assertEqual([], fake2.enviar_calls)
        self.assertEqual([], fake2.autorizar_calls)

    def test_no_autorizado_marca_no_autorizada(self):
        factura, _, _ = self._factura_firmada_nueva()
        fake = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura,
                "NO AUTORIZADO",
                mensajes=[self._mensaje_sri("Comprobante rechazado")],
                numero="9876543210",
                fecha="2026-12-15T11:00:00-05:00",
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake):
            factura = sri_service.enviar_factura(factura, "admin")

        self.assertEqual("no_autorizada", factura.sri_estado)
        self.assertIn("Comprobante rechazado", factura.sri_mensaje)
        self.assertEqual("9876543210", factura.numero_autorizacion)
        self.assertEqual(
            "2026-12-15T11:00:00-05:00", factura.fecha_autorizacion
        )
        aut_path = self._ruta_factura(factura, "autorizacion.xml")
        self.assertTrue(os.path.isfile(aut_path))
        self.assertIn(
            "NO AUTORIZADO",
            Path(aut_path).read_text(encoding="utf-8"),
        )

        fake2 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA")
        )
        with patch("app.sri_service.SriClient", return_value=fake2):
            with self.assertRaises(ValueError):
                sri_service.enviar_factura(factura, "admin")
        self.assertEqual([], fake2.enviar_calls)

    def test_en_proceso_y_sin_autorizaciones_no_marcan_error(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        factura1, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="100.00", configurar=False
        )
        fake1 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura1,
                "EN PROCESO",
                mensajes=[
                    self._mensaje_sri("En proceso", "INFORMATIVO", "00")
                ],
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake1):
            factura1 = sri_service.enviar_factura(factura1, "admin")
        self.assertEqual("en_proceso", factura1.sri_estado)
        self.assertEqual(1, factura1.intentos_envio)
        self.assertNotEqual("error", factura1.sri_estado)

        factura2, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="200.00", configurar=False
        )
        fake2 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura2, incluir=False
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake2):
            factura2 = sri_service.enviar_factura(factura2, "admin")
        self.assertEqual("en_proceso", factura2.sri_estado)
        self.assertEqual(1, factura2.intentos_envio)

        # Consultar sin autorizaciones mantiene en_proceso, no error.
        fake3 = FakeSriClient(
            autorizar_result=self._respuesta_autorizacion(
                factura2, incluir=False
            )
        )
        with patch("app.sri_service.SriClient", return_value=fake3):
            factura2 = sri_service.consultar_autorizacion(factura2)
        self.assertEqual("en_proceso", factura2.sri_estado)
        self.assertEqual(1, len(fake3.autorizar_calls))

    def test_error_red_persiste_intento_y_siguiente_envio_consulta_antes(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        factura, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="100.00", configurar=False
        )
        fake_error = FakeSriClient(
            enviar_error=SriSoapError("timeout simulado")
        )
        with patch("app.sri_service.SriClient", return_value=fake_error):
            with self.assertRaises(ValueError):
                sri_service.enviar_factura(factura, "admin")

        factura_id = factura.id
        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        self.assertEqual("error", factura.sri_estado)
        self.assertIn("timeout simulado", factura.sri_mensaje)
        self.assertEqual(1, factura.intentos_envio)
        self.assertIsNotNone(factura.ultimo_intento_at)
        self.assertIsNone(factura.enviada_at)

        # Siguiente envío: consulta primero; si el SRI ya autorizó, no reenvía.
        fake_ok = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura, "AUTORIZADO"
            ),
        )
        with patch(
            "app.sri_service.SriClient", return_value=fake_ok
        ) as cliente_cls:
            factura = sri_service.enviar_factura(factura, "admin")
            cliente_cls.assert_called_once_with("pruebas")
        self.assertEqual([], fake_ok.enviar_calls)
        self.assertEqual([factura.clave_acceso], fake_ok.autorizar_calls)
        self.assertEqual("autorizada", factura.sri_estado)
        self.assertEqual(1, factura.intentos_envio)

        # Si la consulta no encuentra autorización, se reenvía una sola vez.
        factura2, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="200.00", configurar=False
        )
        fake_error2 = FakeSriClient(
            enviar_error=SriSoapError("timeout simulado 2")
        )
        with patch("app.sri_service.SriClient", return_value=fake_error2):
            with self.assertRaises(ValueError):
                sri_service.enviar_factura(factura2, "admin")
        self.reload_db()
        factura2 = db.session.get(SriFactura, factura2.id)
        fake_resend = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=[
                self._respuesta_autorizacion(factura2, incluir=False),
                self._respuesta_autorizacion(
                    factura2,
                    "EN PROCESO",
                    mensajes=[
                        self._mensaje_sri(
                            "En proceso", "INFORMATIVO", "00"
                        )
                    ],
                ),
            ],
        )
        with patch("app.sri_service.SriClient", return_value=fake_resend):
            factura2 = sri_service.enviar_factura(factura2, "admin")
        self.assertEqual(
            ["autorizar", "enviar", "autorizar"], fake_resend.llamadas
        )
        self.assertEqual(1, len(fake_resend.enviar_calls))
        self.assertEqual(2, factura2.intentos_envio)
        self.assertEqual("en_proceso", factura2.sri_estado)

    def test_idempotencia_envio_no_duplica_factura_clave_ni_xml(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        factura, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="100.00", configurar=False
        )
        factura_id = factura.id
        clave = factura.clave_acceso
        xml_path = self._ruta_factura(factura, "factura.firmada.xml")
        xml_antes = Path(xml_path).read_bytes()
        conteos_antes = (
            SriFactura.query.count(),
            SriFacturaDetalle.query.count(),
            SriSecuencia.query.one().ultimo_secuencial,
        )

        fake = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura, "AUTORIZADO"
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake):
            factura = sri_service.enviar_factura(factura, "admin")
        self.assertEqual("autorizada", factura.sri_estado)
        self.assertEqual(1, factura.intentos_envio)
        self.assertEqual(
            conteos_antes,
            (
                SriFactura.query.count(),
                SriFacturaDetalle.query.count(),
                SriSecuencia.query.one().ultimo_secuencial,
            ),
        )
        self.assertEqual(clave, factura.clave_acceso)
        self.assertEqual(xml_antes, Path(xml_path).read_bytes())

        fake2 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura, "AUTORIZADO"
            ),
        )
        with patch(
            "app.sri_service.SriClient", return_value=fake2
        ) as cliente_cls:
            factura = sri_service.enviar_factura(factura, "admin")
            cliente_cls.assert_not_called()
        self.assertEqual([], fake2.enviar_calls)
        self.assertEqual([], fake2.autorizar_calls)
        self.assertEqual(clave, factura.clave_acceso)
        self.assertEqual(1, factura.intentos_envio)
        self.assertEqual(
            conteos_antes,
            (
                SriFactura.query.count(),
                SriFacturaDetalle.query.count(),
                SriSecuencia.query.one().ultimo_secuencial,
            ),
        )

        # Estado recibida/en_proceso tampoco se reenvía.
        factura2, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="200.00", configurar=False
        )
        factura2.sri_estado = "recibida"
        db.session.commit()
        fake3 = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA")
        )
        with patch("app.sri_service.SriClient", return_value=fake3):
            factura2 = sri_service.enviar_factura(factura2, "admin")
        self.assertEqual([], fake3.enviar_calls)
        self.assertEqual("recibida", factura2.sri_estado)

    def test_produccion_bloqueada_sin_flag_y_permitida_con_confirmacion(self):
        self._configurar_sri(ambiente="2")
        cliente_id = self._crear_cliente()
        factura, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id,
            monto="100.00",
            configurar=False,
            ambiente="2",
        )
        self.assertEqual("2", factura.ambiente)
        factura_id = factura.id
        flag_original = self.app.config.get(
            "SRI_PERMITIR_PRODUCCION", False
        )
        try:
            self.app.config["SRI_PERMITIR_PRODUCCION"] = False
            fake = FakeSriClient(
                enviar_result=self._recepcion_sri("RECIBIDA"),
                autorizar_result=self._respuesta_autorizacion(
                    factura, "AUTORIZADO"
                ),
            )
            with patch(
                "app.sri_service.SriClient", return_value=fake
            ) as cliente_cls:
                with self.assertRaises(ValueError) as contexto:
                    sri_service.enviar_factura(
                        factura, "admin", permitir_produccion=True
                    )
                cliente_cls.assert_not_called()
            self.assertIn(
                "producción bloqueado", str(contexto.exception).lower()
            )
            self.assertEqual("firmada", factura.sri_estado)
            self.assertEqual(0, factura.intentos_envio)

            # Ruta POST también bloqueada sin flag.
            respuesta = self.client.post(
                f"/facturas/{factura_id}/enviar",
                data={"permitir_produccion": "1"},
                follow_redirects=False,
            )
            self.assertEqual(302, respuesta.status_code)
            self.reload_db()
            factura = db.session.get(SriFactura, factura_id)
            self.assertEqual("firmada", factura.sri_estado)
            self.assertEqual(0, factura.intentos_envio)

            self.app.config["SRI_PERMITIR_PRODUCCION"] = True
            with patch(
                "app.sri_service.SriClient", return_value=fake
            ) as cliente_cls:
                with self.assertRaises(ValueError):
                    sri_service.enviar_factura(
                        factura, "admin", permitir_produccion=False
                    )
                cliente_cls.assert_not_called()

            fake_ok = FakeSriClient(
                enviar_result=self._recepcion_sri("RECIBIDA"),
                autorizar_result=self._respuesta_autorizacion(
                    factura, "AUTORIZADO"
                ),
            )
            with patch(
                "app.sri_service.SriClient", return_value=fake_ok
            ) as cliente_cls:
                respuesta = self.client.post(
                    f"/facturas/{factura_id}/enviar",
                    data={"permitir_produccion": "1"},
                    follow_redirects=False,
                )
                cliente_cls.assert_called_once_with("produccion")
            self.assertEqual(302, respuesta.status_code)
            self.assertIn(
                f"/facturas/{factura_id}", respuesta.headers["Location"]
            )
            self.reload_db()
            factura = db.session.get(SriFactura, factura_id)
            self.assertEqual("autorizada", factura.sri_estado)
        finally:
            self.app.config["SRI_PERMITIR_PRODUCCION"] = flag_original

    def test_descarga_autorizacion_autenticada(self):
        self._configurar_sri()
        cliente_id = self._crear_cliente()
        factura, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="100.00", configurar=False
        )
        fake = FakeSriClient(
            enviar_result=self._recepcion_sri("RECIBIDA"),
            autorizar_result=self._respuesta_autorizacion(
                factura, "AUTORIZADO"
            ),
        )
        with patch("app.sri_service.SriClient", return_value=fake):
            factura = sri_service.enviar_factura(factura, "admin")
        factura_id = factura.id
        clave = factura.clave_acceso

        g.pop("_login_user", None)
        with self.app.test_client() as anonimo:
            respuesta = anonimo.get(
                f"/facturas/{factura_id}/autorizacion"
            )
            self.assertEqual(302, respuesta.status_code)
            respuesta.close()

        self.login()
        g.pop("_login_user", None)
        respuesta = self.client.get(
            f"/facturas/{factura_id}/autorizacion"
        )
        self.assertEqual(200, respuesta.status_code)
        disposicion = respuesta.headers.get("Content-Disposition", "")
        self.assertIn("attachment", disposicion)
        self.assertIn(f"autorizacion_{clave}.xml", disposicion)
        self.assertTrue(respuesta.data.lstrip().startswith(b"<?xml"))
        self.assertIn(b"AUTORIZADO", respuesta.data)
        respuesta.close()

        self._crear_usuario("operador_autorizacion")
        g.pop("_login_user", None)
        with self.app.test_client() as client:
            client.post(
                "/login",
                data={
                    "username": "operador_autorizacion",
                    "password": "clave123",
                },
            )
            respuesta = client.get(
                f"/facturas/{factura_id}/autorizacion"
            )
            self.assertEqual(200, respuesta.status_code)
            respuesta.close()

        factura2, _, _ = self._factura_firmada_nueva(
            cliente_id=cliente_id, monto="200.00", configurar=False
        )
        self.login()
        g.pop("_login_user", None)
        respuesta = self.client.get(
            f"/facturas/{factura2.id}/autorizacion"
        )
        self.assertEqual(404, respuesta.status_code)
        respuesta.close()

    # ------------------------------------------------------------------
    # Comprador de factura separado de la empresa servida
    # ------------------------------------------------------------------
    def test_comprador_distinto_empresa_servida(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Giusytrans Test",
            ruc="1790012345999",
            direccion="Av. Comprador 999",
            email="compras@giusy.test",
            forma_pago_default="20",
            plazo_default=30,
            unidad_tiempo_default="dias",
            iva_codigo_porcentaje="4",
            precio_incluye_iva=False,
        )
        servida_id = self._crear_cliente(
            "Empresa Servida Test", ruc="1790012345888"
        )
        doc_id, viaje_id = self._crear_cxc_con_viaje(
            servida_id,
            tarifa="1000",
            retencion="100",
            comision="50",
            estiva="0",
        )

        respuesta = self._post_factura(
            servida_id,
            [doc_id],
            empresa_facturacion_id=comprador_id,
            iva="",
            forma_pago="",
            plazo="",
            unidad_tiempo="",
        )
        self.assertEqual(302, respuesta.status_code)
        factura_id = self._factura_id(respuesta)
        self.assertIsNotNone(factura_id)

        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        self.assertEqual(servida_id, factura.empresa_id)
        self.assertEqual(comprador_id, factura.empresa_facturacion_id)
        self.assertEqual("Empresa Servida Test", factura.empresa.nombre)
        self.assertEqual("Giusytrans Test", factura.empresa_facturacion.nombre)
        datos = factura.to_dict()
        self.assertEqual(comprador_id, datos["empresa_facturacion_id"])
        self.assertEqual("Giusytrans Test", datos["empresa_facturacion"])

        documento = db.session.get(Documento, doc_id)
        viaje = db.session.get(Viaje, viaje_id)
        self.assertEqual(servida_id, documento.empresa_id)
        self.assertEqual(servida_id, viaje.empresa_id)

        # Condiciones de pago y datos fiscales del comprador.
        self.assertEqual("20", factura.forma_pago)
        self.assertEqual(30, factura.plazo)
        self.assertEqual("dias", factura.unidad_tiempo)
        self.assertEqual("4", factura.detalles[0].iva_codigo_porcentaje)

        # Importes y descripción salen de la CxC/viaje de la servida.
        detalle = factura.detalles[0]
        self.assertEqual(Decimal("1000.00"), detalle.bruto)
        self.assertEqual(Decimal("100.00"), detalle.retencion_monto)
        self.assertEqual(Decimal("50.00"), detalle.comision_monto)
        self.assertEqual(Decimal("850.00"), detalle.neto)
        self.assertEqual(Decimal("850.00"), detalle.base_imponible)
        self.assertEqual(Decimal("127.50"), detalle.iva)
        self.assertEqual(Decimal("977.50"), detalle.total)
        self.assertIn("Cliente final", detalle.descripcion)
        self.assertIn("Empresa Servida Test", detalle.descripcion)
        self.assertLessEqual(len(detalle.descripcion), 300)

        xml = Path(
            self._ruta_factura(factura, "factura.xml")
        ).read_text(encoding="utf-8")
        self.assertIn(
            "<identificacionComprador>1790012345999</identificacionComprador>",
            xml,
        )
        self.assertIn(
            "<razonSocialComprador>Giusytrans Test</razonSocialComprador>",
            xml,
        )
        self.assertIn(
            "<direccionComprador>Av. Comprador 999</direccionComprador>",
            xml,
        )
        self.assertIn(
            "<campoAdicional nombre=\"Email\">compras@giusy.test"
            "</campoAdicional>",
            xml,
        )
        self.assertIn("<formaPago>20</formaPago>", xml)
        self.assertIn("<plazo>30.00</plazo>", xml)
        self.assertIn("<unidadTiempo>dias</unidadTiempo>", xml)
        self.assertIn("Empresa Servida Test", xml)

    def test_generar_factura_empresa_servida_none_mantiene_compatibilidad(self):
        self._configurar_sri()
        empresa_id = self._crear_cliente(
            "Cliente Compatible", ruc="1790012345777"
        )
        doc_id = self._crear_documento(empresa_id, "120.00")
        self.reload_db()
        empresa = db.session.get(Empresa, empresa_id)
        documento = db.session.get(Documento, doc_id)

        factura = sri_service.generar_factura(
            empresa, [documento], "admin", iva_codigo="0"
        )
        factura_id = factura.id
        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        self.assertEqual(empresa_id, factura.empresa_id)
        self.assertEqual(empresa_id, factura.empresa_facturacion_id)
        self.assertEqual(
            "Servicio de transporte", factura.detalles[0].descripcion
        )
        self.assertNotIn("Cliente final", factura.detalles[0].descripcion)

    def test_nueva_get_comprador_default_y_cxc_servida(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Default",
            ruc="1790012345666",
            direccion="Dir Default",
            forma_pago_default="20",
            plazo_default=15,
            unidad_tiempo_default="dias",
            iva_codigo_porcentaje="4",
            precio_incluye_iva=True,
        )
        otro_comprador_id = self._crear_cliente(
            "Otro Comprador", ruc="1790012345555"
        )
        servida_id = self._crear_cliente(
            "Empresa Servida Get", ruc="1790012345444"
        )
        doc_id = self._crear_documento(servida_id, "100.00")

        config = SriConfiguracion.query.first()
        config.cliente_facturacion_default_id = comprador_id
        db.session.commit()

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                f"/facturas/nueva?empresa_id={servida_id}"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        for clave in (
            "empresas_facturacion",
            "empresa_facturacion_id",
            "empresa_facturacion",
            "empresa_id",
            "empresa_servida",
            "documentos",
            "selected_ids",
            "selected_empresa_id",
            "defaults",
            "iva_opciones",
            "formas_pago",
            "configurada",
        ):
            self.assertIn(clave, contexto)
        self.assertEqual(comprador_id, contexto["empresa_facturacion_id"])
        self.assertEqual(comprador_id, contexto["empresa_facturacion"].id)
        self.assertEqual(servida_id, contexto["empresa_id"])
        self.assertEqual(servida_id, contexto["empresa_servida"].id)
        self.assertEqual(servida_id, contexto["selected_empresa_id"])
        self.assertEqual([doc_id], [d.id for d in contexto["documentos"]])
        self.assertIn(
            comprador_id,
            {e.id for e in contexto["empresas_facturacion"]},
        )
        self.assertEqual("4", contexto["defaults"]["iva_codigo_porcentaje"])
        self.assertTrue(contexto["defaults"]["precio_incluye_iva"])
        self.assertEqual("20", contexto["defaults"]["forma_pago"])
        self.assertEqual(15, contexto["defaults"]["plazo"])
        self.assertEqual("dias", contexto["defaults"]["unidad_tiempo"])

        # Cambiar solo el comprador no afecta las CxC de la servida.
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(
                f"/facturas/nueva?empresa_facturacion_id={otro_comprador_id}"
                f"&empresa_id={servida_id}"
            )
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertEqual(
            otro_comprador_id, contexto["empresa_facturacion_id"]
        )
        self.assertEqual(servida_id, contexto["empresa_id"])
        self.assertEqual(servida_id, contexto["empresa_servida"].id)
        self.assertEqual([doc_id], [d.id for d in contexto["documentos"]])

    def test_nueva_post_requiere_comprador_y_servida_preserva_params(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Errores", ruc="1790012345333"
        )
        servida_id = self._crear_cliente(
            "Servida Errores", ruc="1790012345222"
        )
        doc_id = self._crear_documento(servida_id, "100.00")
        datos_base = {
            "documento_ids": [doc_id],
            "iva_codigo_porcentaje": "0",
            "forma_pago": "01",
        }

        # Falta el comprador.
        respuesta = self.client.post(
            "/facturas/nueva",
            data={"empresa_id": servida_id, **datos_base},
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        location = respuesta.headers["Location"]
        self.assertIn(f"empresa_id={servida_id}", location)
        self.assertIn(f"documento_id={doc_id}", location)
        self.reload_db()
        self.assertEqual(0, SriFactura.query.count())

        # Falta la empresa servida.
        respuesta = self.client.post(
            "/facturas/nueva",
            data={
                "empresa_facturacion_id": comprador_id,
                **datos_base,
            },
            follow_redirects=False,
        )
        self.assertEqual(302, respuesta.status_code)
        location = respuesta.headers["Location"]
        self.assertIn(
            f"empresa_facturacion_id={comprador_id}", location
        )
        self.assertIn(f"documento_id={doc_id}", location)
        self.reload_db()
        self.assertEqual(0, SriFactura.query.count())

    def test_nueva_post_mezcla_empresas_servidas_bloqueada(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Mezcla", ruc="1790012345111"
        )
        servida_a = self._crear_cliente(
            "Servida A", ruc="1790012345002"
        )
        servida_b = self._crear_cliente(
            "Servida B", ruc="1790012345003"
        )
        doc_a = self._crear_documento(servida_a, "100.00")
        doc_b = self._crear_documento(servida_b, "100.00")

        respuesta = self._post_factura(
            servida_a,
            [doc_a, doc_b],
            empresa_facturacion_id=comprador_id,
        )
        self.assertEqual(302, respuesta.status_code)
        location = respuesta.headers["Location"]
        self.assertIn(
            f"empresa_facturacion_id={comprador_id}", location
        )
        self.assertIn(f"empresa_id={servida_a}", location)
        self.assertIn("documento_id=", location)
        self.reload_db()
        self.assertEqual(0, SriFactura.query.count())

    def test_configuracion_guarda_y_valida_cliente_default(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Config", ruc="1790012345998"
        )
        proveedor = self.crear_empresa(
            "Proveedor Config", tipo="proveedor"
        )
        proveedor_id = proveedor.id
        db.session.commit()

        def post_config(cliente_default):
            data = {
                "ruc": "1790012345001",
                "razon_social": "Emisor SRI Test",
                "nombre_comercial": "Emisor Test",
                "dir_matriz": "Av. Matriz 123",
                "dir_establecimiento": "Sucursal 456",
                "obligado_contabilidad": "NO",
                "estab": "001",
                "pto_emi": "001",
                "ambiente": "1",
                "version": "2.1.0",
                "iva_codigo_porcentaje": "0",
                "activo": "on",
                "cliente_facturacion_default_id": cliente_default,
            }
            return self.client.post(
                "/configuracion/sri",
                data=data,
                follow_redirects=False,
            )

        respuesta = post_config(str(comprador_id))
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertEqual(comprador_id, config.cliente_facturacion_default_id)
        self.assertEqual(
            comprador_id,
            config.to_dict()["cliente_facturacion_default_id"],
        )

        # Id inexistente no se guarda.
        respuesta = post_config("999999")
        self.assertEqual(200, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertEqual(comprador_id, config.cliente_facturacion_default_id)

        # Empresa no cliente no se guarda.
        respuesta = post_config(str(proveedor_id))
        self.assertEqual(200, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertEqual(comprador_id, config.cliente_facturacion_default_id)

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/configuracion/sri")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIn("clientes_facturacion", contexto)
        self.assertEqual(
            comprador_id, contexto["cliente_facturacion_default_id"]
        )
        self.assertIn(
            comprador_id,
            {e.id for e in contexto["clientes_facturacion"]},
        )

        # Valor vacío limpia el default.
        respuesta = post_config("")
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        config = SriConfiguracion.query.first()
        self.assertIsNone(config.cliente_facturacion_default_id)

    def test_cxc_listado_y_detalle_exponen_factura_sri(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Cuentas", ruc="1790012345997"
        )
        servida_id = self._crear_cliente(
            "Servida Cuentas", ruc="1790012345996"
        )
        doc_id = self._crear_documento(servida_id, "150.00")
        respuesta = self._post_factura(
            servida_id,
            [doc_id],
            empresa_facturacion_id=comprador_id,
        )
        self.assertEqual(302, respuesta.status_code)
        factura_id = self._factura_id(respuesta)
        self.assertIsNotNone(factura_id)
        self.reload_db()

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get("/por-cobrar")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIn("facturas_por_documento", contexto)
        facturas_por_documento = contexto["facturas_por_documento"]
        self.assertIn(doc_id, facturas_por_documento)
        self.assertEqual(
            factura_id, facturas_por_documento[doc_id].id
        )

        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(f"/documentos/{doc_id}")
        self.assertEqual(200, respuesta.status_code)
        contexto = contextos[-1]
        self.assertIn("factura_sri", contexto)
        factura_sri = contexto["factura_sri"]
        self.assertIsNotNone(factura_sri)
        self.assertEqual(factura_id, factura_sri.id)
        self.assertEqual(servida_id, factura_sri.empresa_id)
        self.assertEqual(comprador_id, factura_sri.empresa_facturacion_id)
        self.assertEqual(
            servida_id, factura_sri.empresa.id
        )
        self.assertEqual(
            comprador_id, factura_sri.empresa_facturacion.id
        )

        doc_pago = self._crear_documento(
            servida_id, "50.00", tipo="pago"
        )
        with capturar_templates(self.app) as contextos:
            respuesta = self.client.get(f"/documentos/{doc_pago}")
        self.assertEqual(200, respuesta.status_code)
        self.assertIsNone(contextos[-1]["factura_sri"])


    def test_xml_descripcion_override_detalle_adicional_e_info_adicional(self):
        self._configurar_sri()
        comprador_id = self._crear_cliente(
            "Comprador Campos",
            ruc="1790012345888",
            telefono="0993734008",
            email="gerencia@sologis-ec.com",
        )
        servida_id = self._crear_cliente(
            "Servida Campos",
            ruc="1790012345889",
            telefono="022222222",
        )
        doc_id = self._crear_documento(
            servida_id, "100.00", concepto="Concepto base"
        )
        documento = db.session.get(Documento, doc_id)
        documento.descripcion_factura = (
            "  Descripción personalizada de la línea  "
        )
        documento.detalle_adicional_factura = "  Detalle adicional 42  "
        documento.tipo_cobro = "extracosto"
        db.session.commit()

        respuesta = self._post_factura(
            servida_id,
            [doc_id],
            empresa_facturacion_id=comprador_id,
        )
        self.assertEqual(302, respuesta.status_code)
        factura_id = self._factura_id(respuesta)
        self.assertIsNotNone(factura_id)
        self.reload_db()
        factura = db.session.get(SriFactura, factura_id)
        detalle = factura.detalles[0]
        self.assertEqual(
            "Descripción personalizada de la línea", detalle.descripcion
        )
        self.assertNotIn("Cliente final", detalle.descripcion)

        xml_bytes = Path(
            self._ruta_factura(factura, "factura.xml")
        ).read_bytes()
        root = etree.fromstring(xml_bytes)
        self.assertEqual(
            "Descripción personalizada de la línea",
            root.findtext("detalles/detalle/descripcion"),
        )
        det_adicionales = root.findall(
            "detalles/detalle/detallesAdicionales/detAdicional"
        )
        self.assertEqual(1, len(det_adicionales))
        self.assertEqual("Detalle adicional", det_adicionales[0].get("nombre"))
        self.assertEqual("Detalle adicional 42", det_adicionales[0].get("valor"))

        campos = {
            campo.get("nombre"): campo.text
            for campo in root.findall("infoAdicional/campoAdicional")
        }
        self.assertEqual(
            {"Teléfono", "Email"}, set(campos.keys())
        )
        self.assertEqual("0993734008", campos["Teléfono"])
        self.assertEqual("gerencia@sologis-ec.com", campos["Email"])
        xml_text = xml_bytes.decode("utf-8")
        self.assertNotIn("CxC #", xml_text)
        self.assertNotIn("CxC 1", xml_text)

        # Sin detalle adicional no se emite el bloque detallesAdicionales.
        doc_sin_detalle = self._crear_documento(servida_id, "50.00")
        respuesta = self._post_factura(
            servida_id,
            [doc_sin_detalle],
            empresa_facturacion_id=comprador_id,
        )
        self.assertEqual(302, respuesta.status_code)
        self.reload_db()
        factura2 = db.session.get(SriFactura, self._factura_id(respuesta))
        root2 = etree.fromstring(
            Path(self._ruta_factura(factura2, "factura.xml")).read_bytes()
        )
        self.assertIsNone(
            root2.find("detalles/detalle/detallesAdicionales")
        )


class SriRideRendererTest(unittest.TestCase):
    """Pruebas unitarias del renderer RIDE propio (sin base de datos)."""

    CLAVE = "1" * 49

    @classmethod
    def _xml_factura(cls):
        return (
            "<?xml version='1.0' encoding='UTF-8'?>"
            "<factura id='comprobante' version='2.1.0'>"
            "<infoTributaria>"
            "<ambiente>1</ambiente>"
            "<tipoEmision>1</tipoEmision>"
            "<razonSocial>Emisor RIDE Test</razonSocial>"
            "<nombreComercial>Emisor</nombreComercial>"
            "<ruc>1790012345001</ruc>"
            f"<claveAcceso>{cls.CLAVE}</claveAcceso>"
            "<codDoc>01</codDoc>"
            "<estab>001</estab>"
            "<ptoEmi>001</ptoEmi>"
            "<secuencial>000000001</secuencial>"
            "<dirMatriz>Av. Matriz 123</dirMatriz>"
            "</infoTributaria>"
            "<infoFactura>"
            "<fechaEmision>15/12/2026</fechaEmision>"
            "<dirEstablecimiento>Sucursal 456</dirEstablecimiento>"
            "<obligadoContabilidad>NO</obligadoContabilidad>"
            "<tipoIdentificacionComprador>04</tipoIdentificacionComprador>"
            "<razonSocialComprador>Comprador Test</razonSocialComprador>"
            "<identificacionComprador>1790012345002</identificacionComprador>"
            "<direccionComprador>Dir Comprador</direccionComprador>"
            "<totalSinImpuestos>100.00</totalSinImpuestos>"
            "<totalDescuento>0.00</totalDescuento>"
            "<totalConImpuestos><totalImpuesto>"
            "<codigo>2</codigo>"
            "<codigoPorcentaje>0</codigoPorcentaje>"
            "<baseImponible>100.00</baseImponible>"
            "<valor>0.00</valor>"
            "</totalImpuesto></totalConImpuestos>"
            "<propina>0.00</propina>"
            "<importeTotal>100.00</importeTotal>"
            "<moneda>DOLAR</moneda>"
            "<pagos><pago>"
            "<formaPago>01</formaPago>"
            "<total>100.00</total>"
            "</pago></pagos>"
            "</infoFactura>"
            "<detalles><detalle>"
            "<codigoPrincipal>CXC-1</codigoPrincipal>"
            "<descripcion>Servicio de transporte</descripcion>"
            "<cantidad>1.00</cantidad>"
            "<precioUnitario>100.00</precioUnitario>"
            "<descuento>0.00</descuento>"
            "<precioTotalSinImpuesto>100.00</precioTotalSinImpuesto>"
            "<detallesAdicionales>"
            "<detAdicional nombre='A' valor='Uno'/>"
            "<detAdicional nombre='B' valor='Dos'/>"
            "</detallesAdicionales>"
            "<impuestos><impuesto>"
            "<codigo>2</codigo>"
            "<codigoPorcentaje>0</codigoPorcentaje>"
            "<tarifa>0.00</tarifa>"
            "<baseImponible>100.00</baseImponible>"
            "<valor>0.00</valor>"
            "</impuesto></impuestos>"
            "</detalle></detalles>"
            "<infoAdicional>"
            "<campoAdicional nombre='CxC 1'>CxC #1 - Viaje #2</campoAdicional>"
            "<campoAdicional nombre='Teléfono'>0993734008</campoAdicional>"
            "<campoAdicional nombre='E-mail'>gerencia@sologis-ec.com</campoAdicional>"
            "</infoAdicional>"
            "</factura>"
        ).encode("utf-8")

    def test_formatear_fecha_autorizacion(self):
        self.assertEqual(
            "15/12/2026 10:00:00",
            sri_ride.formatear_fecha_autorizacion(
                "2026-12-15T10:00:00-05:00"
            ),
        )
        self.assertEqual(
            "15/12/2026 10:00:00",
            sri_ride.formatear_fecha_autorizacion("2026-12-15T10:00:00"),
        )
        self.assertEqual(
            "PENDIENTE", sri_ride.formatear_fecha_autorizacion("")
        )
        self.assertEqual(
            "PENDIENTE", sri_ride.formatear_fecha_autorizacion(None)
        )
        self.assertEqual(
            "texto no valido",
            sri_ride.formatear_fecha_autorizacion("texto no valido"),
        )

    def test_extraer_detalle_adicional(self):
        root = etree.fromstring(self._xml_factura())
        detalle = root.find("detalles/detalle")
        self.assertEqual(
            "Uno; Dos", sri_ride.extraer_detalle_adicional(detalle)
        )
        vacio = etree.fromstring(b"<detalle><descripcion>x</descripcion></detalle>")
        self.assertEqual("", sri_ride.extraer_detalle_adicional(vacio))
        self.assertEqual("", sri_ride.extraer_detalle_adicional(None))

    def test_extraer_info_adicional_solo_telefono_y_email(self):
        root = etree.fromstring(self._xml_factura())
        info = sri_ride.extraer_info_adicional(root)
        self.assertEqual(
            {
                "Teléfono": "0993734008",
                "Email": "gerencia@sologis-ec.com",
            },
            info,
        )
        self.assertNotIn("CxC", " ".join(info))

        root_sin_acentos = etree.fromstring(
            "<factura><infoAdicional>"
            "<campoAdicional nombre='Telefono'>022222222</campoAdicional>"
            "<campoAdicional nombre='Email'>otro@test.com</campoAdicional>"
            "<campoAdicional nombre='CxC 5'>CxC #5</campoAdicional>"
            "</infoAdicional></factura>"
        )
        self.assertEqual(
            {"Teléfono": "022222222", "Email": "otro@test.com"},
            sri_ride.extraer_info_adicional(root_sin_acentos),
        )

    def test_render_ride_genera_pdf_valido(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "ride.pdf")
            resultado = sri_ride.render_ride(self._xml_factura(), out_path)
            self.assertEqual(out_path, resultado)
            self.assertTrue(os.path.isfile(out_path))
            with open(out_path, "rb") as handle:
                contenido = handle.read()
            self.assertTrue(contenido.startswith(b"%PDF"))
            self.assertGreater(len(contenido), 1000)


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
