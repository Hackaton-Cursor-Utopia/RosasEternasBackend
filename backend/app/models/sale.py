"""Modelos de Pedidos, Detalles, Personalización, Extras, Dedicatorias y Envíos (v2.2)."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow

ESTADOS_PEDIDO = ("Pendiente", "Taller", "Listo", "EnRuta", "Entregado", "Cancelado")
ESTADOS_PAGO = ("pending", "partial", "paid", "revisar")
CANALES = ("TiendaWeb", "PuntoVenta", "Express")
MODALIDADES = ("Completo", "Anticipo")
TIPOS_ENTREGA = ("Envio", "Recoger")


class Pedido(db.Model):
    __tablename__ = "pedidos"
    __table_args__ = (
        db.CheckConstraint("ridpedido BETWEEN 1 AND 8999999", name="ck_pedidos_ridpedido_range"),
        db.CheckConstraint(f"estadopedido IN {ESTADOS_PEDIDO}", name="ck_pedidos_estadopedido"),
        db.CheckConstraint(f"estadopago IN {ESTADOS_PAGO}", name="ck_pedidos_estadopago"),
        db.CheckConstraint(f"canal IN {CANALES}", name="ck_pedidos_canal"),
        db.CheckConstraint(f"modalidadpago IN {MODALIDADES}", name="ck_pedidos_modalidadpago"),
        db.CheckConstraint(f"tipoentrega IN {TIPOS_ENTREGA}", name="ck_pedidos_tipoentrega"),
        db.Index("ix_pedidos_estado_fecha", "estadopedido", "fechapedido"),
        db.Index("ix_pedidos_estadopago", "estadopago"),
    )

    ridpedido = db.Column(db.Integer, primary_key=True)
    folio = db.Column(db.String(20), unique=True, nullable=False)
    tokenseguimiento = db.Column(db.String(64), unique=True, nullable=False)
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False)
    ridempleadovendedor = db.Column(db.Integer, db.ForeignKey("empleados.ridempleado"), nullable=True)
    canal = db.Column(db.String(20), nullable=False, default="TiendaWeb")
    origencontacto = db.Column(db.String(20), nullable=True)
    tipoentrega = db.Column(db.String(20), nullable=False, default="Envio")
    ridsucursalrecoger = db.Column(db.Integer, db.ForeignKey("sucursales.ridsucursal"), nullable=True)
    fechaentregaprogramada = db.Column(db.DateTime(timezone=True), nullable=True)
    estadopedido = db.Column(db.String(20), nullable=False, default="Pendiente")
    modalidadpago = db.Column(db.String(20), nullable=False, default="Completo")

    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    iva = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    costoenvio = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    costoextras = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    total = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    montopagado = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    saldo = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    estadopago = db.Column(db.String(20), nullable=False, default="pending")

    liquidadoen = db.Column(db.DateTime(timezone=True), nullable=True)
    stockapartadoen = db.Column(db.DateTime(timezone=True), nullable=True)
    notainterna = db.Column(db.Text, nullable=True)
    motivocancelacion = db.Column(db.Text, nullable=True)
    fechapedido = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    actualizadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    # Relaciones
    cliente = db.relationship("Sujeto", backref="pedidos")
    empleado = db.relationship("Empleado", backref="pedidos_atendidos")
    sucursal_recoger = db.relationship("Sucursal")
    detalles = db.relationship("DetallePedido", backref="pedido", lazy="selectin", cascade="all, delete-orphan")
    envio = db.relationship("Envio", backref="pedido", uselist=False, cascade="all, delete-orphan")
    pagos = db.relationship("Pago", backref="pedido", lazy="selectin")

    # Compatibilidad con v1 Sale
    @property
    def id(self) -> int:
        return self.ridpedido

    @property
    def status(self) -> str:
        return self.estadopedido.lower()

    @property
    def payment_status(self) -> str:
        return self.estadopago

    @property
    def payment_plan(self) -> str:
        return "deposit" if self.modalidadpago == "Anticipo" else "full"

    @property
    def amount_paid(self):
        return self.montopagado

    @property
    def balance(self):
        return self.saldo

    @property
    def tax_total(self):
        return self.iva

    @property
    def created_at(self):
        return self.fechapedido

    @property
    def items(self):
        return self.detalles

    @property
    def customer_id(self):
        return self.ridsujeto

    @property
    def customer(self):
        return self.cliente

    @property
    def notes(self):
        return self.notainterna

    @property
    def stock_committed_at(self):
        return self.stockapartadoen


class DetallePedido(db.Model):
    __tablename__ = "detallepedido"

    riddetalle = db.Column(db.Integer, primary_key=True)
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False)
    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"), nullable=True)
    nombreproducto = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text, nullable=True)
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    preciounitario = db.Column(db.Numeric(12, 2), nullable=False)
    tasaiva = db.Column(db.Numeric(5, 4), nullable=False, default="0.1600")
    iva = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    subtotal = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    total = db.Column(db.Numeric(12, 2), nullable=False, default=0)

    producto = db.relationship("Producto")
    personalizacion = db.relationship("DetallePersonalizacion", backref="detalle", uselist=False, cascade="all, delete-orphan")
    extras = db.relationship("DetalleExtra", backref="detalle", lazy="selectin", cascade="all, delete-orphan")
    dedicatoria = db.relationship("Dedicatoria", backref="detalle", uselist=False, cascade="all, delete-orphan")

    # Compatibilidad con v1 SaleItem
    @property
    def id(self) -> int:
        return self.riddetalle

    @property
    def name(self) -> str:
        return self.nombreproducto

    @property
    def qty(self) -> int:
        return self.cantidad

    @property
    def unit_price(self):
        return self.preciounitario

    @property
    def line_subtotal(self):
        return self.subtotal

    @property
    def line_tax(self):
        return self.iva

    @property
    def line_total(self):
        return self.total


class DetallePersonalizacion(db.Model):
    __tablename__ = "detallepersonalizacion"

    riddetallepersonalizacion = db.Column(db.Integer, primary_key=True)
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False, unique=True)
    cantidadrosas = db.Column(db.Integer, nullable=False)
    precioporrosa = db.Column(db.Numeric(12, 2), nullable=False)
    ridatributorosa = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=True)
    ridatributoliston = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=True)
    ridatributopapel = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=True)


class DetalleExtra(db.Model):
    __tablename__ = "detalleextras"

    riddetalleextra = db.Column(db.Integer, primary_key=True)
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False)
    riddescriptivoextra = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=False)
    cantidad = db.Column(db.Integer, nullable=False, default=1)
    preciounitario = db.Column(db.Numeric(12, 2), nullable=False)


class Dedicatoria(db.Model):
    __tablename__ = "dedicatorias"

    riddedicatoria = db.Column(db.Integer, primary_key=True)
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False, unique=True)
    para = db.Column(db.String(100), nullable=True)
    departede = db.Column(db.String(100), nullable=True)
    mensaje = db.Column(db.Text, nullable=True)


class Envio(db.Model):
    __tablename__ = "envios"

    ridenvio = db.Column(db.Integer, primary_key=True)
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False, unique=True)
    nombrereceptor = db.Column(db.String(150), nullable=True)
    telefonoreceptor = db.Column(db.String(10), nullable=True)
    callenumero = db.Column(db.String(150), nullable=False)
    interior = db.Column(db.String(30), nullable=True)
    colonia = db.Column(db.String(100), nullable=False)
    alcaldia = db.Column(db.String(100), nullable=True)
    codigopostal = db.Column(db.String(5), nullable=False)
    ciudad = db.Column(db.String(60), nullable=False, default="CDMX")
    referencias = db.Column(db.Text, nullable=True)
    paqueteria = db.Column(db.String(60), nullable=True)
    estadoenvio = db.Column(db.String(20), nullable=False, default="Pendiente")
    notasenvio = db.Column(db.Text, nullable=True)


# Aliases
Sale = Pedido
SaleItem = DetallePedido
