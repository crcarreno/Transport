from datetime import datetime
from decimal import Decimal

from flask_login import UserMixin
from werkzeug.security import check_password_hash, generate_password_hash

from app.extensions import db


def _num(value):
    return float(value) if value is not None else None


def _date(value):
    return value.isoformat() if value else None


class Usuario(UserMixin, db.Model):
    __tablename__ = "usuarios"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    rol = db.Column(
        db.Enum("admin", "operador", name="usuario_rol"),
        default="operador",
        nullable=False,
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)

    @property
    def is_active(self):
        return bool(self.activo)

    @property
    def is_admin(self):
        return self.rol == "admin"

    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "nombre": self.nombre,
            "rol": self.rol,
            "activo": self.activo,
        }


class LogSistema(db.Model):
    __tablename__ = "logs_sistema"

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(
        db.DateTime, default=datetime.utcnow, nullable=False, index=True
    )
    nivel = db.Column(db.String(20), nullable=False, index=True)
    logger = db.Column(db.String(100))
    mensaje = db.Column(db.Text, nullable=False)
    ruta = db.Column(db.String(255))
    metodo = db.Column(db.String(10))
    usuario = db.Column(db.String(80))
    ip = db.Column(db.String(45))
    traceback = db.Column(db.Text)

    def to_dict(self):
        return {
            "id": self.id,
            "fecha": _date(self.fecha),
            "nivel": self.nivel,
            "logger": self.logger,
            "mensaje": self.mensaje,
            "ruta": self.ruta,
            "metodo": self.metodo,
            "usuario": self.usuario,
            "ip": self.ip,
        }


class Empresa(db.Model):
    __tablename__ = "empresas"

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(160), unique=True, nullable=False)
    tipo = db.Column(
        db.Enum("cliente", "proveedor", "ambos", name="empresa_tipo"),
        default="cliente",
        nullable=False,
    )
    ruc = db.Column(db.String(20))
    contacto = db.Column(db.String(120))
    telefono = db.Column(db.String(30))
    email = db.Column(db.String(120))
    direccion = db.Column(db.String(200))
    notas = db.Column(db.Text)
    retencion_pct = db.Column(db.Numeric(5, 2), default=Decimal("0"))
    comision_pct = db.Column(db.Numeric(5, 2), default=Decimal("0"))
    pct_chofer_default = db.Column(db.Numeric(5, 2), default=Decimal("0"))
    ciclo_pago = db.Column(
        db.Enum("por_viaje", "semanal", "quincenal", "mensual", name="empresa_ciclo"),
        default="mensual",
        nullable=False,
    )
    dias_credito = db.Column(db.Integer, default=0, nullable=False)
    dias_de_pago = db.Column(db.String(40), default="", nullable=False)
    dia_corte = db.Column(db.Integer)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    # Datos para facturación electrónica SRI.
    tipo_identificacion = db.Column(
        db.String(2), default="04", nullable=False
    )
    razon_social = db.Column(db.String(160))
    iva_codigo_porcentaje = db.Column(
        db.String(2), default="0", nullable=False
    )
    precio_incluye_iva = db.Column(
        db.Boolean, default=False, nullable=False
    )
    forma_pago_default = db.Column(
        db.String(2), default="01", nullable=False
    )
    plazo_default = db.Column(db.Integer)
    unidad_tiempo_default = db.Column(db.String(20))

    tarifas = db.relationship("Tarifa", back_populates="empresa")
    viajes = db.relationship("Viaje", back_populates="empresa")
    documentos = db.relationship("Documento", back_populates="empresa")
    costos_fijos = db.relationship("CostoFijo", back_populates="empresa")
    categorias = db.relationship("Categoria", back_populates="empresa")
    rutas = db.relationship("Ruta", back_populates="empresa")

    def to_dict(self):
        return {
            "id": self.id,
            "nombre": self.nombre,
            "tipo": self.tipo,
            "ruc": self.ruc,
            "contacto": self.contacto,
            "telefono": self.telefono,
            "email": self.email,
            "ciclo_pago": self.ciclo_pago,
            "dias_credito": self.dias_credito,
            "dias_de_pago": self.dias_de_pago,
            "pct_chofer_default": _num(self.pct_chofer_default),
            "retencion_pct": _num(self.retencion_pct),
            "comision_pct": _num(self.comision_pct),
            "activo": self.activo,
            "tipo_identificacion": self.tipo_identificacion,
            "razon_social": self.razon_social,
            "iva_codigo_porcentaje": self.iva_codigo_porcentaje,
            "precio_incluye_iva": self.precio_incluye_iva,
            "forma_pago_default": self.forma_pago_default,
            "plazo_default": self.plazo_default,
            "unidad_tiempo_default": self.unidad_tiempo_default,
        }


class Chofer(db.Model):
    __tablename__ = "choferes"

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    cedula = db.Column(db.String(20), unique=True)
    licencia = db.Column(db.String(40))
    telefono = db.Column(db.String(30))
    email = db.Column(db.String(120))
    pct_conductor = db.Column(db.Numeric(5, 2), default=Decimal("21.00"))
    activo = db.Column(db.Boolean, default=True, nullable=False)
    notas = db.Column(db.Text)

    viajes = db.relationship("Viaje", back_populates="chofer")
    liquidaciones_sueldo = db.relationship(
        "LiquidacionSueldo", back_populates="chofer"
    )
    prestamos = db.relationship("PrestamoChofer", back_populates="chofer")
    adelantos = db.relationship("AdelantoSueldo", back_populates="chofer")

    def to_dict(self):
        return {
            "id": self.id,
            "nombre": self.nombre,
            "cedula": self.cedula,
            "licencia": self.licencia,
            "telefono": self.telefono,
            "pct_conductor": _num(self.pct_conductor),
            "activo": self.activo,
        }


class Camion(db.Model):
    __tablename__ = "camiones"

    id = db.Column(db.Integer, primary_key=True)
    placa = db.Column(db.String(20), unique=True, nullable=False)
    marca = db.Column(db.String(60))
    modelo = db.Column(db.String(80))
    anio = db.Column(db.Integer)
    capacidad = db.Column(db.String(60))
    cuota_mensual = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    rendimiento_km_gal = db.Column(db.Numeric(6, 2), default=Decimal("10"))
    activo = db.Column(db.Boolean, default=True, nullable=False)
    notas = db.Column(db.Text)

    viajes = db.relationship("Viaje", back_populates="camion")
    gastos = db.relationship("Gasto", back_populates="vehiculo")

    def to_dict(self):
        return {
            "id": self.id,
            "placa": self.placa,
            "marca": self.marca,
            "modelo": self.modelo,
            "anio": self.anio,
            "capacidad": self.capacidad,
            "cuota_mensual": _num(self.cuota_mensual),
            "rendimiento_km_gal": _num(self.rendimiento_km_gal),
            "activo": self.activo,
        }


class Categoria(db.Model):
    __tablename__ = "categorias"
    __table_args__ = (
        db.UniqueConstraint(
            "empresa_id", "codigo", name="uq_categoria_empresa_codigo"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"), nullable=False)
    codigo = db.Column(db.String(20), nullable=False)
    descripcion = db.Column(db.String(120))
    activo = db.Column(db.Boolean, default=True, nullable=False)

    empresa = db.relationship("Empresa", back_populates="categorias")
    tarifas = db.relationship("Tarifa", back_populates="categoria")
    viajes = db.relationship("Viaje", back_populates="categoria")

    def to_dict(self):
        return {
            "id": self.id,
            "empresa_id": self.empresa_id,
            "codigo": self.codigo,
            "descripcion": self.descripcion,
            "activo": self.activo,
        }


class Ruta(db.Model):
    __tablename__ = "rutas"
    __table_args__ = (
        db.UniqueConstraint("empresa_id", "nombre", name="uq_ruta_empresa_nombre"),
    )

    id = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"), nullable=False)
    nombre = db.Column(db.String(120), nullable=False)
    codigo = db.Column(db.String(20))
    uen = db.Column(db.String(40))
    tipo_ruta = db.Column(
        db.Enum("Interna", "Externa", name="ruta_tipo"), default="Interna"
    )
    descripcion = db.Column(db.Text)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    empresa = db.relationship("Empresa", back_populates="rutas")
    tarifas = db.relationship("Tarifa", back_populates="ruta")
    viajes = db.relationship("Viaje", back_populates="ruta")

    def to_dict(self, valor=None):
        data = {
            "id": self.id,
            "empresa_id": self.empresa_id,
            "nombre": self.nombre,
            "codigo": self.codigo,
            "tipo_ruta": self.tipo_ruta,
            "descripcion": self.descripcion,
        }
        if valor is not None:
            data["valor"] = _num(valor)
        return data


class Tarifa(db.Model):
    __tablename__ = "tarifas"
    __table_args__ = (
        db.UniqueConstraint(
            "empresa_id", "ruta_id", "categoria_id", name="uq_tarifa_empresa_ruta_categoria"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"), nullable=False)
    ruta_id = db.Column(db.Integer, db.ForeignKey("rutas.id"), nullable=False)
    categoria_id = db.Column(db.Integer, db.ForeignKey("categorias.id"), nullable=False)
    valor = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)

    empresa = db.relationship("Empresa", back_populates="tarifas")
    ruta = db.relationship("Ruta", back_populates="tarifas")
    categoria = db.relationship("Categoria", back_populates="tarifas")

    def to_dict(self):
        return {
            "id": self.id,
            "empresa_id": self.empresa_id,
            "ruta_id": self.ruta_id,
            "categoria_id": self.categoria_id,
            "valor": _num(self.valor),
        }


class Viaje(db.Model):
    __tablename__ = "viajes"

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"))
    chofer_id = db.Column(db.Integer, db.ForeignKey("choferes.id"))
    camion_id = db.Column(db.Integer, db.ForeignKey("camiones.id"))
    ruta_id = db.Column(db.Integer, db.ForeignKey("rutas.id"))
    categoria_id = db.Column(db.Integer, db.ForeignKey("categorias.id"))
    num_guia = db.Column(db.String(40))
    base_origen = db.Column(db.String(120))
    destino_texto = db.Column(db.String(120))
    tarifa = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    peaje = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    viatico = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    combustible = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    otros_gastos = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    estiva_chofer = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    estiba_ayudante = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    pct_chofer = db.Column(db.Numeric(5, 2))
    pct_cia = db.Column(db.Numeric(5, 2), default=Decimal("0"))
    valor_chofer = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    retencion_pct = db.Column(
        db.Numeric(5, 2), default=Decimal("0"), nullable=False
    )
    retencion_monto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    comision_pct = db.Column(
        db.Numeric(5, 2), default=Decimal("0"), nullable=False
    )
    comision_monto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    neto_cobrar = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    retencion_recuperada_monto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    retencion_recuperada_at = db.Column(db.DateTime)
    retencion_recuperada_por = db.Column(db.String(80))
    retencion_recuperada_notas = db.Column(db.Text)
    estado_cobro = db.Column(
        db.Enum("pendiente", "parcial", "cobrado", name="viaje_estado_cobro"),
        default="pendiente",
        nullable=False,
    )
    fecha_vencimiento = db.Column(db.Date)
    fecha_cobro = db.Column(db.Date)
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    empresa = db.relationship("Empresa", back_populates="viajes")
    chofer = db.relationship("Chofer", back_populates="viajes")
    camion = db.relationship("Camion", back_populates="viajes")
    ruta = db.relationship("Ruta", back_populates="viajes")
    categoria = db.relationship("Categoria", back_populates="viajes")
    documentos = db.relationship(
        "Documento",
        back_populates="viaje",
        cascade="all, delete-orphan",
        foreign_keys="Documento.viaje_id",
    )
    imagenes = db.relationship(
        "ViajeImagen",
        back_populates="viaje",
        cascade="all, delete-orphan",
        order_by="ViajeImagen.id",
    )

    @property
    def estiva_total(self):
        return (self.estiva_chofer or Decimal("0")) + (
            self.estiba_ayudante or Decimal("0")
        )

    @property
    def total_costos(self):
        total = Decimal("0")
        for value in (
            self.peaje,
            self.viatico,
            self.combustible,
            self.otros_gastos,
            self.valor_chofer,
        ):
            total += value or Decimal("0")
        return total

    @property
    def utilidad(self):
        return (
            (self.tarifa or Decimal("0"))
            - self.total_costos
            - (self.comision_monto or Decimal("0"))
            - (self.retencion_monto or Decimal("0"))
        )

    @property
    def total_descuentos(self):
        return (self.retencion_monto or Decimal("0")) + (
            self.comision_monto or Decimal("0")
        )

    @property
    def retencion_pendiente(self):
        pendiente = (self.retencion_monto or Decimal("0")) - (
            self.retencion_recuperada_monto or Decimal("0")
        )
        return pendiente if pendiente > 0 else Decimal("0")

    @property
    def retencion_estado(self):
        total = self.retencion_monto or Decimal("0")
        recuperada = self.retencion_recuperada_monto or Decimal("0")
        if total <= 0:
            return "sin_retencion"
        if recuperada <= 0:
            return "pendiente"
        if recuperada < total:
            return "parcial"
        return "recuperada"

    def to_dict(self):
        return {
            "id": self.id,
            "fecha": _date(self.fecha),
            "empresa_id": self.empresa_id,
            "empresa": self.empresa.nombre if self.empresa else None,
            "chofer_id": self.chofer_id,
            "camion_id": self.camion_id,
            "ruta_id": self.ruta_id,
            "ruta": self.ruta.nombre if self.ruta else None,
            "categoria_id": self.categoria_id,
            "num_guia": self.num_guia,
            "tarifa": _num(self.tarifa),
            "retencion_pct": _num(self.retencion_pct),
            "retencion_monto": _num(self.retencion_monto),
            "comision_pct": _num(self.comision_pct),
            "comision_monto": _num(self.comision_monto),
            "neto_cobrar": _num(self.neto_cobrar),
            "retencion_recuperada_monto": _num(
                self.retencion_recuperada_monto
            ),
            "retencion_pendiente": _num(self.retencion_pendiente),
            "total_costos": _num(self.total_costos),
            "utilidad": _num(self.utilidad),
            "estado_cobro": self.estado_cobro,
            "fecha_vencimiento": _date(self.fecha_vencimiento),
            "fecha_cobro": _date(self.fecha_cobro),
        }


class ViajeImagen(db.Model):
    __tablename__ = "viaje_imagenes"

    id = db.Column(db.Integer, primary_key=True)
    viaje_id = db.Column(
        db.Integer, db.ForeignKey("viajes.id"), nullable=False, index=True
    )
    filename = db.Column(db.String(255), nullable=False)
    original_name = db.Column(db.String(255), nullable=False)
    mimetype = db.Column(db.String(100), nullable=False)
    size = db.Column(db.Integer, nullable=False)
    original_size = db.Column(db.Integer, nullable=False)
    comprimida = db.Column(db.Boolean, default=False, nullable=False)
    supera_limite = db.Column(db.Boolean, default=False, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    viaje = db.relationship("Viaje", back_populates="imagenes")

    def to_dict(self):
        return {
            "id": self.id,
            "viaje_id": self.viaje_id,
            "filename": self.filename,
            "original_name": self.original_name,
            "mimetype": self.mimetype,
            "size": self.size,
            "original_size": self.original_size,
            "comprimida": self.comprimida,
            "supera_limite": self.supera_limite,
            "created_at": _date(self.created_at),
        }


class Gasto(db.Model):
    __tablename__ = "gastos"
    __table_args__ = (
        db.UniqueConstraint(
            "costo_fijo_id", "fecha", name="uq_gasto_costo_fijo_fecha"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False)
    tipo = db.Column(
        db.Enum(
            "combustible",
            "mantenimiento",
            "peaje",
            "viatico",
            "sueldo",
            "comida",
            "otros",
            "costo_fijo",
            name="gasto_tipo",
        ),
        default="otros",
        nullable=False,
    )
    vehiculo_id = db.Column(db.Integer, db.ForeignKey("camiones.id"))
    proveedor_id = db.Column(db.Integer, db.ForeignKey("empresas.id"))
    viaje_id = db.Column(db.Integer, db.ForeignKey("viajes.id"))
    costo_fijo_id = db.Column(db.Integer, db.ForeignKey("costos_fijos.id"))
    descripcion = db.Column(db.String(200))
    comprobante = db.Column(db.String(60))
    galones = db.Column(db.Numeric(10, 2))
    odometro = db.Column(db.Numeric(12, 2))
    rendimiento_km_gal = db.Column(db.Numeric(6, 2))
    monto = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    estado_pago = db.Column(
        db.Enum("pendiente", "pagado", name="gasto_estado_pago"),
        default="pendiente",
        nullable=False,
    )
    fecha_vencimiento = db.Column(db.Date)
    fecha_pago = db.Column(db.Date)
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    vehiculo = db.relationship("Camion", back_populates="gastos")
    proveedor = db.relationship("Empresa", foreign_keys=[proveedor_id])
    viaje = db.relationship("Viaje", foreign_keys=[viaje_id])
    costo_fijo = db.relationship("CostoFijo", back_populates="gastos")
    documento = db.relationship(
        "Documento",
        back_populates="gasto",
        uselist=False,
        foreign_keys="Documento.gasto_id",
    )

    def to_dict(self):
        return {
            "id": self.id,
            "fecha": _date(self.fecha),
            "tipo": self.tipo,
            "vehiculo_id": self.vehiculo_id,
            "proveedor_id": self.proveedor_id,
            "viaje_id": self.viaje_id,
            "costo_fijo_id": self.costo_fijo_id,
            "descripcion": self.descripcion,
            "comprobante": self.comprobante,
            "galones": _num(self.galones),
            "odometro": _num(self.odometro),
            "rendimiento_km_gal": _num(self.rendimiento_km_gal),
            "monto": _num(self.monto),
            "estado_pago": self.estado_pago,
            "fecha_vencimiento": _date(self.fecha_vencimiento),
            "fecha_pago": _date(self.fecha_pago),
        }


class Documento(db.Model):
    __tablename__ = "documentos"

    id = db.Column(db.Integer, primary_key=True)
    tipo = db.Column(
        db.Enum("cobro", "pago", name="documento_tipo"), nullable=False
    )
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"))
    acreedor_nombre = db.Column(db.String(160))
    concepto = db.Column(db.String(200))
    monto_bruto = db.Column(db.Numeric(12, 2))
    monto_total = db.Column(db.Numeric(12, 2), nullable=False)
    reajuste_lote_id = db.Column(db.String(40), index=True)
    reajuste_at = db.Column(db.DateTime)
    fecha_emision = db.Column(db.Date, nullable=False)
    fecha_vencimiento = db.Column(db.Date)
    estado = db.Column(
        db.Enum("pendiente", "parcial", "pagado", name="documento_estado"),
        default="pendiente",
        nullable=False,
    )
    viaje_id = db.Column(db.Integer, db.ForeignKey("viajes.id"))
    gasto_id = db.Column(db.Integer, db.ForeignKey("gastos.id"))
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    anulado = db.Column(db.Boolean, default=False, nullable=False)
    anulado_at = db.Column(db.DateTime)
    anulado_motivo = db.Column(db.Text)
    vencimiento_manual = db.Column(db.Boolean, default=False, nullable=False)
    tipo_cobro = db.Column(db.String(30))
    viaje_vinculado_id = db.Column(
        db.Integer, db.ForeignKey("viajes.id"), index=True
    )
    descripcion_factura = db.Column(db.String(300))
    detalle_adicional_factura = db.Column(db.String(300))

    empresa = db.relationship("Empresa", back_populates="documentos")
    viaje = db.relationship(
        "Viaje", back_populates="documentos", foreign_keys=[viaje_id]
    )
    viaje_vinculado = db.relationship(
        "Viaje", foreign_keys=[viaje_vinculado_id]
    )
    gasto = db.relationship(
        "Gasto", back_populates="documento", foreign_keys=[gasto_id]
    )
    abonos = db.relationship(
        "Abono",
        back_populates="documento",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="Abono.fecha",
    )
    ajustes = db.relationship(
        "AjusteCobro",
        back_populates="documento",
        cascade="all, delete-orphan",
        lazy="selectin",
        order_by="AjusteCobro.id",
    )

    @property
    def monto_abonado(self):
        total = Decimal("0")
        for abono in self.abonos:
            if abono.anulado:
                continue
            total += abono.monto or Decimal("0")
        return total

    @property
    def monto_ajustes(self):
        total = Decimal("0")
        for ajuste in self.ajustes:
            if ajuste.anulado:
                continue
            total += ajuste.monto or Decimal("0")
        return total

    @property
    def monto_pagado(self):
        return self.monto_abonado + self.monto_ajustes

    @property
    def saldo(self):
        return (self.monto_total or Decimal("0")) - self.monto_pagado

    def to_dict(self):
        return {
            "id": self.id,
            "tipo": self.tipo,
            "empresa_id": self.empresa_id,
            "empresa": self.empresa.nombre if self.empresa else None,
            "acreedor_nombre": self.acreedor_nombre,
            "concepto": self.concepto,
            "monto_bruto": _num(self.monto_bruto),
            "monto_total": _num(self.monto_total),
            "monto_abonado": _num(self.monto_abonado),
            "monto_ajustes": _num(self.monto_ajustes),
            "monto_pagado": _num(self.monto_pagado),
            "saldo": _num(self.saldo),
            "fecha_emision": _date(self.fecha_emision),
            "fecha_vencimiento": _date(self.fecha_vencimiento),
            "estado": self.estado,
            "anulado": self.anulado,
            "vencimiento_manual": self.vencimiento_manual,
            "viaje_id": self.viaje_id,
            "tipo_cobro": self.tipo_cobro,
            "viaje_vinculado_id": self.viaje_vinculado_id,
            "descripcion_factura": self.descripcion_factura,
            "detalle_adicional_factura": self.detalle_adicional_factura,
            "gasto_id": self.gasto_id,
        }


class Abono(db.Model):
    __tablename__ = "abonos"

    id = db.Column(db.Integer, primary_key=True)
    documento_id = db.Column(
        db.Integer, db.ForeignKey("documentos.id"), nullable=False
    )
    fecha = db.Column(db.Date, nullable=False)
    monto = db.Column(db.Numeric(12, 2), nullable=False)
    metodo = db.Column(
        db.Enum("efectivo", "transferencia", "cheque", "otro", name="abono_metodo"),
        default="efectivo",
        nullable=False,
    )
    referencia = db.Column(db.String(80))
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    anulado = db.Column(db.Boolean, default=False, nullable=False)
    anulado_at = db.Column(db.DateTime)
    anulado_motivo = db.Column(db.Text)

    documento = db.relationship("Documento", back_populates="abonos")

    def to_dict(self):
        return {
            "id": self.id,
            "documento_id": self.documento_id,
            "fecha": _date(self.fecha),
            "monto": _num(self.monto),
            "metodo": self.metodo,
            "referencia": self.referencia,
            "anulado": self.anulado,
        }


class AjusteCobro(db.Model):
    __tablename__ = "ajustes_cobro"

    id = db.Column(db.Integer, primary_key=True)
    documento_id = db.Column(
        db.Integer, db.ForeignKey("documentos.id"), nullable=False, index=True
    )
    abono_id = db.Column(db.Integer, db.ForeignKey("abonos.id"))
    tipo = db.Column(
        db.Enum(
            "retencion",
            "comision",
            "reclasificacion",
            name="ajuste_cobro_tipo",
        ),
        nullable=False,
    )
    monto = db.Column(db.Numeric(12, 2), nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    motivo = db.Column(db.String(255))
    lote_id = db.Column(db.String(40), index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    anulado = db.Column(db.Boolean, default=False, nullable=False)
    anulado_at = db.Column(db.DateTime)
    anulado_motivo = db.Column(db.Text)

    documento = db.relationship("Documento", back_populates="ajustes")
    abono = db.relationship("Abono")

    def to_dict(self):
        return {
            "id": self.id,
            "documento_id": self.documento_id,
            "abono_id": self.abono_id,
            "tipo": self.tipo,
            "monto": _num(self.monto),
            "fecha": _date(self.fecha),
            "lote_id": self.lote_id,
            "anulado": self.anulado,
        }


class ReajusteLote(db.Model):
    __tablename__ = "reajuste_lotes"

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(40), unique=True, nullable=False)
    usuario = db.Column(db.String(80))
    fecha = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    alcance = db.Column(db.Text)
    estado = db.Column(db.String(20), default="aplicado", nullable=False)
    total_viajes = db.Column(db.Integer, default=0, nullable=False)
    total_cxc = db.Column(db.Integer, default=0, nullable=False)
    total_retencion = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    total_comision = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    notas = db.Column(db.Text)

    detalles = db.relationship(
        "ReajusteDetalle",
        back_populates="lote",
        cascade="all, delete-orphan",
        order_by="ReajusteDetalle.id",
    )

    def to_dict(self):
        return {
            "id": self.id,
            "codigo": self.codigo,
            "usuario": self.usuario,
            "fecha": _date(self.fecha),
            "estado": self.estado,
            "total_viajes": self.total_viajes,
            "total_cxc": self.total_cxc,
            "total_retencion": _num(self.total_retencion),
            "total_comision": _num(self.total_comision),
        }


class ReajusteDetalle(db.Model):
    __tablename__ = "reajuste_detalles"

    id = db.Column(db.Integer, primary_key=True)
    lote_id = db.Column(
        db.Integer, db.ForeignKey("reajuste_lotes.id"), nullable=False, index=True
    )
    entidad = db.Column(db.String(30), nullable=False)
    entidad_id = db.Column(db.Integer, nullable=False)
    campo = db.Column(db.String(60), nullable=False)
    valor_anterior = db.Column(db.Text)
    valor_nuevo = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    lote = db.relationship("ReajusteLote", back_populates="detalles")


class CostoFijo(db.Model):
    __tablename__ = "costos_fijos"

    id = db.Column(db.Integer, primary_key=True)
    concepto = db.Column(db.String(160), nullable=False)
    empresa_id = db.Column(db.Integer, db.ForeignKey("empresas.id"))
    acreedor_nombre = db.Column(db.String(160))
    monto = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    periodicidad = db.Column(
        db.Enum("semanal", "quincenal", "mensual", name="costo_fijo_periodicidad"),
        default="mensual",
        nullable=False,
    )
    dia_vencimiento = db.Column(db.Integer)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    notas = db.Column(db.Text)

    empresa = db.relationship("Empresa", back_populates="costos_fijos")
    gastos = db.relationship("Gasto", back_populates="costo_fijo")

    def to_dict(self):
        return {
            "id": self.id,
            "concepto": self.concepto,
            "empresa_id": self.empresa_id,
            "acreedor_nombre": self.acreedor_nombre,
            "monto": _num(self.monto),
            "periodicidad": self.periodicidad,
            "dia_vencimiento": self.dia_vencimiento,
            "activo": self.activo,
        }


class Parametro(db.Model):
    __tablename__ = "parametros"

    id = db.Column(db.Integer, primary_key=True)
    clave = db.Column(db.String(60), unique=True, nullable=False)
    valor = db.Column(db.String(120))
    descripcion = db.Column(db.String(200))

    def to_dict(self):
        return {
            "id": self.id,
            "clave": self.clave,
            "valor": self.valor,
            "descripcion": self.descripcion,
        }


class PeriodoCierre(db.Model):
    __tablename__ = "periodos_cierre"

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), nullable=False)
    tipo = db.Column(
        db.Enum(
            "semanal",
            "quincenal",
            "mensual",
            "personalizado",
            name="periodo_cierre_tipo",
        ),
        default="mensual",
        nullable=False,
    )
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    total_ingresos = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    total_gastos = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    utilidad = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    total_cxc = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    total_cxp = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    saldo_caja = db.Column(db.Numeric(12, 2), default=Decimal("0"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    notas = db.Column(db.Text)

    def to_dict(self):
        return {
            "id": self.id,
            "nombre": self.nombre,
            "tipo": self.tipo,
            "fecha_inicio": _date(self.fecha_inicio),
            "fecha_fin": _date(self.fecha_fin),
            "total_ingresos": _num(self.total_ingresos),
            "total_gastos": _num(self.total_gastos),
            "utilidad": _num(self.utilidad),
            "total_cxc": _num(self.total_cxc),
            "total_cxp": _num(self.total_cxp),
            "saldo_caja": _num(self.saldo_caja),
        }


class LiquidacionSueldo(db.Model):
    __tablename__ = "liquidaciones_sueldo"

    id = db.Column(db.Integer, primary_key=True)
    chofer_id = db.Column(
        db.Integer, db.ForeignKey("choferes.id"), nullable=False, index=True
    )
    anio = db.Column(db.Integer, nullable=False)
    mes = db.Column(db.Integer, nullable=False)
    quincena = db.Column(db.Integer, nullable=False)
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    fecha_pago = db.Column(db.Date, nullable=False)
    base = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    viaticos = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    estivas = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    otros_ingresos = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    adelantos = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    prestamos = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    otros_descuentos = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    total_devengado = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    total_deducciones = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    neto = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    gasto_id = db.Column(db.Integer, db.ForeignKey("gastos.id"))
    documento_id = db.Column(db.Integer, db.ForeignKey("documentos.id"))
    documento_estiva_id = db.Column(db.Integer, db.ForeignKey("documentos.id"))
    estado = db.Column(
        db.Enum("generada", "pagada", name="liquidacion_sueldo_estado"),
        default="generada",
        nullable=False,
    )
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    anulada = db.Column(db.Boolean, default=False, nullable=False)
    anulada_at = db.Column(db.DateTime)
    anulada_motivo = db.Column(db.Text)

    chofer = db.relationship("Chofer", back_populates="liquidaciones_sueldo")
    gasto = db.relationship("Gasto", foreign_keys=[gasto_id])
    documento = db.relationship("Documento", foreign_keys=[documento_id])
    documento_estiva = db.relationship(
        "Documento", foreign_keys=[documento_estiva_id]
    )
    detalles = db.relationship(
        "LiquidacionDetalle",
        back_populates="liquidacion",
        cascade="all, delete-orphan",
        order_by="LiquidacionDetalle.id",
    )
    viajes = db.relationship(
        "LiquidacionViaje",
        back_populates="liquidacion",
        cascade="all, delete-orphan",
        order_by="LiquidacionViaje.fecha",
    )

    def to_dict(self):
        return {
            "id": self.id,
            "chofer_id": self.chofer_id,
            "chofer": self.chofer.nombre if self.chofer else None,
            "anio": self.anio,
            "mes": self.mes,
            "quincena": self.quincena,
            "fecha_inicio": _date(self.fecha_inicio),
            "fecha_fin": _date(self.fecha_fin),
            "fecha_pago": _date(self.fecha_pago),
            "base": _num(self.base),
            "viaticos": _num(self.viaticos),
            "estivas": _num(self.estivas),
            "otros_ingresos": _num(self.otros_ingresos),
            "adelantos": _num(self.adelantos),
            "prestamos": _num(self.prestamos),
            "otros_descuentos": _num(self.otros_descuentos),
            "total_devengado": _num(self.total_devengado),
            "total_deducciones": _num(self.total_deducciones),
            "neto": _num(self.neto),
            "gasto_id": self.gasto_id,
            "documento_id": self.documento_id,
            "documento_estiva_id": self.documento_estiva_id,
            "estado": self.estado,
            "anulada": self.anulada,
        }


class LiquidacionDetalle(db.Model):
    __tablename__ = "liquidacion_detalles"

    id = db.Column(db.Integer, primary_key=True)
    liquidacion_id = db.Column(
        db.Integer, db.ForeignKey("liquidaciones_sueldo.id"), nullable=False
    )
    tipo = db.Column(
        db.Enum("ingreso", "descuento", name="liquidacion_detalle_tipo"),
        nullable=False,
    )
    origen = db.Column(
        db.Enum(
            "base",
            "viatico",
            "estiva",
            "adelanto",
            "prestamo",
            "otro",
            name="liquidacion_detalle_origen",
        ),
        nullable=False,
    )
    concepto = db.Column(db.String(200), nullable=False)
    monto = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    referencia = db.Column(db.String(160))
    prestamo_id = db.Column(db.Integer, db.ForeignKey("prestamos_chofer.id"))
    adelanto_id = db.Column(db.Integer, db.ForeignKey("adelantos_sueldo.id"))
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    liquidacion = db.relationship(
        "LiquidacionSueldo", back_populates="detalles"
    )
    prestamo = db.relationship("PrestamoChofer", foreign_keys=[prestamo_id])
    adelanto = db.relationship("AdelantoSueldo", foreign_keys=[adelanto_id])

    def to_dict(self):
        return {
            "id": self.id,
            "liquidacion_id": self.liquidacion_id,
            "tipo": self.tipo,
            "origen": self.origen,
            "concepto": self.concepto,
            "monto": _num(self.monto),
            "referencia": self.referencia,
            "prestamo_id": self.prestamo_id,
            "adelanto_id": self.adelanto_id,
        }


class LiquidacionViaje(db.Model):
    __tablename__ = "liquidacion_viajes"

    id = db.Column(db.Integer, primary_key=True)
    liquidacion_id = db.Column(
        db.Integer, db.ForeignKey("liquidaciones_sueldo.id"), nullable=False
    )
    viaje_id = db.Column(db.Integer, db.ForeignKey("viajes.id"))
    fecha = db.Column(db.Date, nullable=False)
    empresa = db.Column(db.String(160))
    ruta = db.Column(db.String(160))
    tarifa = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    pct_chofer = db.Column(db.Numeric(5, 2), default=Decimal("0"))
    valor_chofer = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    viatico = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    estiva_chofer = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    liquidacion = db.relationship("LiquidacionSueldo", back_populates="viajes")
    viaje = db.relationship("Viaje", foreign_keys=[viaje_id])

    def to_dict(self):
        return {
            "id": self.id,
            "viaje_id": self.viaje_id,
            "fecha": _date(self.fecha),
            "empresa": self.empresa,
            "ruta": self.ruta,
            "tarifa": _num(self.tarifa),
            "pct_chofer": _num(self.pct_chofer),
            "valor_chofer": _num(self.valor_chofer),
            "viatico": _num(self.viatico),
            "estiva_chofer": _num(self.estiva_chofer),
        }


class PrestamoChofer(db.Model):
    __tablename__ = "prestamos_chofer"

    id = db.Column(db.Integer, primary_key=True)
    chofer_id = db.Column(
        db.Integer, db.ForeignKey("choferes.id"), nullable=False
    )
    concepto = db.Column(db.String(200), nullable=False)
    monto_total = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    cuota = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    numero_cuotas = db.Column(db.Integer, nullable=False)
    cuotas_pagadas = db.Column(db.Integer, default=0, nullable=False)
    fecha_inicio = db.Column(db.Date, nullable=False)
    aplica_en = db.Column(
        db.Enum("quincena", "fin_mes", "ambas", name="prestamo_aplica_en"),
        default="fin_mes",
        nullable=False,
    )
    activo = db.Column(db.Boolean, default=True, nullable=False)
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    chofer = db.relationship("Chofer", back_populates="prestamos")

    @property
    def restantes(self):
        return max(int(self.numero_cuotas or 0) - int(self.cuotas_pagadas or 0), 0)

    def to_dict(self):
        return {
            "id": self.id,
            "chofer_id": self.chofer_id,
            "chofer": self.chofer.nombre if self.chofer else None,
            "concepto": self.concepto,
            "monto_total": _num(self.monto_total),
            "cuota": _num(self.cuota),
            "numero_cuotas": self.numero_cuotas,
            "cuotas_pagadas": self.cuotas_pagadas,
            "fecha_inicio": _date(self.fecha_inicio),
            "aplica_en": self.aplica_en,
            "activo": self.activo,
        }


class AdelantoSueldo(db.Model):
    __tablename__ = "adelantos_sueldo"

    id = db.Column(db.Integer, primary_key=True)
    chofer_id = db.Column(
        db.Integer, db.ForeignKey("choferes.id"), nullable=False
    )
    fecha = db.Column(db.Date, nullable=False)
    concepto = db.Column(db.String(200), nullable=False)
    monto = db.Column(db.Numeric(12, 2), default=Decimal("0"), nullable=False)
    aplica_en = db.Column(
        db.Enum("quincena", "fin_mes", "ambas", name="adelanto_aplica_en"),
        default="quincena",
        nullable=False,
    )
    estado = db.Column(
        db.Enum("pendiente", "aplicado", name="adelanto_estado"),
        default="pendiente",
        nullable=False,
    )
    liquidacion_id = db.Column(
        db.Integer, db.ForeignKey("liquidaciones_sueldo.id")
    )
    notas = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    chofer = db.relationship("Chofer", back_populates="adelantos")
    liquidacion = db.relationship("LiquidacionSueldo")

    def to_dict(self):
        return {
            "id": self.id,
            "chofer_id": self.chofer_id,
            "chofer": self.chofer.nombre if self.chofer else None,
            "fecha": _date(self.fecha),
            "concepto": self.concepto,
            "monto": _num(self.monto),
            "aplica_en": self.aplica_en,
            "estado": self.estado,
            "liquidacion_id": self.liquidacion_id,
        }


class SriConfiguracion(db.Model):
    """Configuración única del emisor para facturación electrónica SRI."""

    __tablename__ = "sri_configuracion"

    id = db.Column(db.Integer, primary_key=True)
    ruc = db.Column(db.String(13))
    razon_social = db.Column(db.String(300))
    nombre_comercial = db.Column(db.String(300))
    dir_matriz = db.Column(db.String(300))
    dir_establecimiento = db.Column(db.String(300))
    obligado_contabilidad = db.Column(
        db.String(2), default="NO", nullable=False
    )
    contribuyente_especial = db.Column(db.String(20))
    contribuyente_rimpe = db.Column(db.String(60))
    agente_retencion = db.Column(db.String(20))
    estab = db.Column(db.String(3), default="001", nullable=False)
    pto_emi = db.Column(db.String(3), default="001", nullable=False)
    ambiente = db.Column(db.String(1), default="1", nullable=False)
    version = db.Column(db.String(10), default="2.1.0", nullable=False)
    iva_codigo_porcentaje = db.Column(
        db.String(2), default="0", nullable=False
    )
    cliente_facturacion_default_id = db.Column(
        db.Integer, db.ForeignKey("empresas.id"), nullable=True
    )
    certificado_path = db.Column(db.String(255))
    certificado_password_encrypted = db.Column(db.Text)
    certificado_subject = db.Column(db.String(255))
    certificado_expira = db.Column(db.DateTime)
    certificado_cargado_at = db.Column(db.DateTime)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(
        db.DateTime, default=datetime.utcnow, nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    def to_dict(self):
        return {
            "id": self.id,
            "ruc": self.ruc,
            "razon_social": self.razon_social,
            "nombre_comercial": self.nombre_comercial,
            "dir_matriz": self.dir_matriz,
            "dir_establecimiento": self.dir_establecimiento,
            "obligado_contabilidad": self.obligado_contabilidad,
            "contribuyente_especial": self.contribuyente_especial,
            "contribuyente_rimpe": self.contribuyente_rimpe,
            "agente_retencion": self.agente_retencion,
            "estab": self.estab,
            "pto_emi": self.pto_emi,
            "ambiente": self.ambiente,
            "version": self.version,
            "iva_codigo_porcentaje": self.iva_codigo_porcentaje,
            "cliente_facturacion_default_id": (
                self.cliente_facturacion_default_id
            ),
            "certificado_path": self.certificado_path,
            "certificado_subject": self.certificado_subject,
            "certificado_expira": _date(self.certificado_expira),
            "certificado_cargado_at": _date(self.certificado_cargado_at),
            "certificado_configurado": bool(
                self.certificado_path
                and self.certificado_password_encrypted
            ),
            "activo": self.activo,
            "created_at": _date(self.created_at),
            "updated_at": _date(self.updated_at),
        }


class SriSecuencia(db.Model):
    __tablename__ = "sri_secuencias"
    __table_args__ = (
        db.UniqueConstraint(
            "configuracion_id",
            "estab",
            "pto_emi",
            "ambiente",
            name="uq_sri_secuencia_config_estab_pto_ambiente",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    configuracion_id = db.Column(
        db.Integer,
        db.ForeignKey("sri_configuracion.id"),
        nullable=False,
        index=True,
    )
    estab = db.Column(db.String(3), nullable=False)
    pto_emi = db.Column(db.String(3), nullable=False)
    ambiente = db.Column(
        db.String(1), nullable=False, default="1", server_default="1"
    )
    ultimo_secuencial = db.Column(
        db.Integer, default=0, nullable=False
    )

    configuracion = db.relationship("SriConfiguracion")

    def to_dict(self):
        return {
            "id": self.id,
            "configuracion_id": self.configuracion_id,
            "estab": self.estab,
            "pto_emi": self.pto_emi,
            "ambiente": self.ambiente,
            "ultimo_secuencial": self.ultimo_secuencial,
        }


class SriFactura(db.Model):
    __tablename__ = "sri_facturas"
    __table_args__ = (
        db.UniqueConstraint(
            "clave_acceso", name="uq_sri_facturas_clave_acceso"
        ),
        db.UniqueConstraint(
            "configuracion_id",
            "estab",
            "pto_emi",
            "secuencial",
            "ambiente",
            name="uq_sri_factura_numero_ambiente",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    configuracion_id = db.Column(
        db.Integer,
        db.ForeignKey("sri_configuracion.id"),
        nullable=False,
        index=True,
    )
    empresa_id = db.Column(
        db.Integer,
        db.ForeignKey("empresas.id"),
        nullable=False,
        index=True,
    )
    empresa_facturacion_id = db.Column(
        db.Integer,
        db.ForeignKey("empresas.id"),
        nullable=False,
        index=True,
    )
    usuario = db.Column(db.String(80))
    fecha_emision = db.Column(db.Date, nullable=False)
    ambiente = db.Column(db.String(1), nullable=False)
    version = db.Column(db.String(10), default="2.1.0", nullable=False)
    estab = db.Column(db.String(3), nullable=False)
    pto_emi = db.Column(db.String(3), nullable=False)
    secuencial = db.Column(db.String(9), nullable=False)
    codigo_numerico = db.Column(db.String(8), nullable=False)
    clave_acceso = db.Column(db.String(49), nullable=False)
    estado = db.Column(db.String(20), default="firmada", nullable=False)
    subtotal = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    iva = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    total = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    moneda = db.Column(db.String(10), default="DOLAR", nullable=False)
    forma_pago = db.Column(db.String(2), default="01", nullable=False)
    plazo = db.Column(db.Integer)
    unidad_tiempo = db.Column(db.String(20))
    incluir_retencion_comision = db.Column(
        db.Boolean, default=False, nullable=False
    )
    xml_path = db.Column(db.String(255))
    xml_firmado_path = db.Column(db.String(255))
    ride_path = db.Column(db.String(255))
    error = db.Column(db.Text)
    sri_estado = db.Column(
        db.String(20), default="firmada", nullable=False
    )
    sri_mensaje = db.Column(db.Text)
    numero_autorizacion = db.Column(db.String(60))
    fecha_autorizacion = db.Column(db.String(40))
    autorizacion_path = db.Column(db.String(255))
    enviada_at = db.Column(db.DateTime)
    ultimo_intento_at = db.Column(db.DateTime)
    intentos_envio = db.Column(db.Integer, default=0, nullable=False)
    created_at = db.Column(
        db.DateTime, default=datetime.utcnow, nullable=False
    )
    updated_at = db.Column(
        db.DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow,
        nullable=False,
    )

    configuracion = db.relationship("SriConfiguracion")
    empresa = db.relationship("Empresa", foreign_keys=[empresa_id])
    empresa_facturacion = db.relationship(
        "Empresa", foreign_keys=[empresa_facturacion_id]
    )
    detalles = db.relationship(
        "SriFacturaDetalle",
        back_populates="factura",
        cascade="all, delete-orphan",
        order_by="SriFacturaDetalle.id",
    )

    def to_dict(self):
        return {
            "id": self.id,
            "configuracion_id": self.configuracion_id,
            "empresa_id": self.empresa_id,
            "empresa": self.empresa.nombre if self.empresa else None,
            "empresa_facturacion_id": self.empresa_facturacion_id,
            "empresa_facturacion": (
                self.empresa_facturacion.nombre
                if self.empresa_facturacion
                else None
            ),
            "usuario": self.usuario,
            "fecha_emision": _date(self.fecha_emision),
            "ambiente": self.ambiente,
            "version": self.version,
            "estab": self.estab,
            "pto_emi": self.pto_emi,
            "secuencial": self.secuencial,
            "codigo_numerico": self.codigo_numerico,
            "clave_acceso": self.clave_acceso,
            "estado": self.estado,
            "subtotal": _num(self.subtotal),
            "iva": _num(self.iva),
            "total": _num(self.total),
            "moneda": self.moneda,
            "forma_pago": self.forma_pago,
            "plazo": self.plazo,
            "unidad_tiempo": self.unidad_tiempo,
            "incluir_retencion_comision": self.incluir_retencion_comision,
            "xml_path": self.xml_path,
            "xml_firmado_path": self.xml_firmado_path,
            "ride_path": self.ride_path,
            "error": self.error,
            "sri_estado": self.sri_estado,
            "sri_mensaje": self.sri_mensaje,
            "numero_autorizacion": self.numero_autorizacion,
            "fecha_autorizacion": self.fecha_autorizacion,
            "autorizacion_path": self.autorizacion_path,
            "enviada_at": _date(self.enviada_at),
            "ultimo_intento_at": _date(self.ultimo_intento_at),
            "intentos_envio": self.intentos_envio,
            "created_at": _date(self.created_at),
            "updated_at": _date(self.updated_at),
        }


class SriFacturaDetalle(db.Model):
    __tablename__ = "sri_factura_detalles"
    __table_args__ = (
        db.UniqueConstraint(
            "documento_id",
            name="uq_sri_factura_detalles_documento_id",
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    factura_id = db.Column(
        db.Integer,
        db.ForeignKey("sri_facturas.id"),
        nullable=False,
        index=True,
    )
    documento_id = db.Column(
        db.Integer,
        db.ForeignKey("documentos.id"),
        nullable=False,
    )
    descripcion = db.Column(db.String(300), nullable=False)
    cantidad = db.Column(
        db.Numeric(12, 4), default=Decimal("1"), nullable=False
    )
    precio_unitario = db.Column(
        db.Numeric(16, 6), default=Decimal("0"), nullable=False
    )
    bruto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    retencion_monto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    comision_monto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    neto = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    iva_codigo_porcentaje = db.Column(
        db.String(2), default="0", nullable=False
    )
    base_imponible = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    iva = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    total = db.Column(
        db.Numeric(12, 2), default=Decimal("0"), nullable=False
    )
    created_at = db.Column(
        db.DateTime, default=datetime.utcnow, nullable=False
    )

    factura = db.relationship("SriFactura", back_populates="detalles")
    documento = db.relationship("Documento")

    def to_dict(self):
        return {
            "id": self.id,
            "factura_id": self.factura_id,
            "documento_id": self.documento_id,
            "descripcion": self.descripcion,
            "cantidad": _num(self.cantidad),
            "precio_unitario": _num(self.precio_unitario),
            "bruto": _num(self.bruto),
            "retencion_monto": _num(self.retencion_monto),
            "comision_monto": _num(self.comision_monto),
            "neto": _num(self.neto),
            "iva_codigo_porcentaje": self.iva_codigo_porcentaje,
            "base_imponible": _num(self.base_imponible),
            "iva": _num(self.iva),
            "total": _num(self.total),
            "created_at": _date(self.created_at),
        }
