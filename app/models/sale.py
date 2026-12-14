"""pedidos, detallepedido, personalización, extras, dedicatorias y envíos."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, money, pk, timestamp

PEDIDO_MAX_ID = 8_999_999

ESTADOS_PEDIDO = ("Pendiente", "Taller", "Listo", "EnRuta", "Entregado", "Cancelado")
ESTADOS_PAGO_PEDIDO = ("pending", "partial", "paid", "revisar")
CANALES = ("TiendaWeb", "PuntoVenta", "Express")
ORIGENES = ("WhatsApp", "Facebook", "Presencial", "Web")
MODALIDADES = ("Completo", "Anticipo")
TIPOS_ENTREGA = ("Envio", "Recoger")


class Pedido(db.Model):
    __tablename__ = "pedidos"
    __table_args__ = (
        db.UniqueConstraint("folio", name="ux_pedidos_folio"),
        db.UniqueConstraint("tokenseguimiento", name="ux_pedidos_token"),
        db.Index("ix_pedidos_estado_fecha", "estadopedido", "fechapedido"),
        db.Index("ix_pedidos_estadopago", "estadopago"),
        db.Index("ix_pedidos_sujeto", "ridsujeto"),
    )

    ridpedido = pk(maxvalue=PEDIDO_MAX_ID)  # numRef de pey
    folio = db.Column(db.String(20), nullable=False)
    tokenseguimiento = db.Column(db.String(64), nullable=False)  # sha256 del token público
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False)
    ridempleadovendedor = db.Column(db.Integer, db.ForeignKey("empleados.ridempleado"))
    canal = db.Column(db.String(20), nullable=False)
    origencontacto = db.Column(db.String(20))
    tipoentrega = db.Column(db.String(20), nullable=False)
    ridsucursalrecoger = db.Column(db.Integer, db.ForeignKey("sucursales.ridsucursal"))
    fechaentregaprogramada = timestamp()
    estadopedido = db.Column(db.String(20), nullable=False, default="Pendiente", server_default="Pendiente")
    modalidadpago = db.Column(db.String(20), nullable=False, default="Completo", server_default="Completo")
    subtotal = money(default=0)
    iva = money(default=0)
    costoenvio = money(default=0)
    costoextras = money(default=0)
    total = money(default=0)
    montopagado = money(default=0)
    saldo = money(default=0)
    estadopago = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")
    liquidadoen = timestamp()
    stockapartadoen = timestamp()
    notainterna = db.Column(db.Text)
    motivocancelacion = db.Column(db.Text)
    fechapedido = timestamp(auto=True)
    actualizadoen = timestamp(auto=True, on_update=True)
    canceladoen = timestamp()
    entregainmediata = flag(False)  # v2.4: pasa a Listo al liquidarse

    cliente = db.relationship("Sujeto")
    sucursal_recoger = db.relationship("Sucursal")
    detalles = db.relationship(
        "DetallePedido", back_populates="pedido", order_by="DetallePedido.riddetalle"
    )
    envio = db.relationship("Envio", uselist=False, back_populates="pedido")
    pagos = db.relationship("Pago", back_populates="pedido", order_by="Pago.ridpago")


class DetallePedido(db.Model):
    __tablename__ = "detallepedido"
    __table_args__ = (db.Index("ix_detallepedido_pedido", "ridpedido"),)

    riddetalle = pk()
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False)
    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"))
    nombreproducto = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text)
    cantidad = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    preciounitario = money()  # sin IVA
    tasaiva = db.Column(db.Numeric(5, 4), nullable=False, default="0.1600", server_default="0.1600")
    iva = money()
    subtotal = money()
    total = money()
    desdeinventario = flag(False)
    cantidadapartada = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    imagenurl = db.Column(db.String(500))  # foto opcional del ramo (venta express)

    pedido = db.relationship("Pedido", back_populates="detalles")
    producto = db.relationship("Producto")
    personalizacion = db.relationship("DetallePersonalizacion", uselist=False)
    extras = db.relationship("DetalleExtra", order_by="DetalleExtra.riddetalleextra")
    dedicatoria = db.relationship("Dedicatoria", uselist=False)


class DetallePersonalizacion(db.Model):
    __tablename__ = "detallepersonalizacion"
    __table_args__ = (db.UniqueConstraint("riddetallepedido", name="ux_detallepersonalizacion_detalle"),)

    riddetallepersonalizacion = pk()
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False)
    cantidadrosas = db.Column(db.Integer, nullable=False)
    precioporrosa = money()
    ridatributorosa = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"))
    ridatributoliston = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"))
    ridatributopapel = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"))


class DetalleExtra(db.Model):
    __tablename__ = "detalleextras"

    riddetalleextra = pk()
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False)
    riddescriptivoextra = db.Column(
        db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=False
    )
    cantidad = db.Column(db.Integer, nullable=False, default=1, server_default="1")
    preciounitario = money()  # sin IVA

    item = db.relationship("CatalogoDescriptivo")


class Dedicatoria(db.Model):
    __tablename__ = "dedicatorias"
    __table_args__ = (db.UniqueConstraint("riddetallepedido", name="ux_dedicatorias_detalle"),)

    riddedicatoria = pk()
    riddetallepedido = db.Column(db.Integer, db.ForeignKey("detallepedido.riddetalle"), nullable=False)
    para = db.Column(db.String(100))
    departede = db.Column(db.String(100))
    mensaje = db.Column(db.Text)


class Envio(db.Model):
    __tablename__ = "envios"
    __table_args__ = (db.UniqueConstraint("ridpedido", name="ux_envios_pedido"),)

    ridenvio = pk()
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False)
    nombrereceptor = db.Column(db.String(150))
    telefonoreceptor = db.Column(db.String(10))
    callenumero = db.Column(db.String(150), nullable=False)
    interior = db.Column(db.String(30))
    colonia = db.Column(db.String(100), nullable=False)
    alcaldia = db.Column(db.String(100))
    codigopostal = db.Column(db.String(5), nullable=False)
    ciudad = db.Column(db.String(60), nullable=False, default="CDMX", server_default="CDMX")
    referencias = db.Column(db.Text)
    paqueteria = db.Column(db.String(60))
    estadoenvio = db.Column(db.String(20), nullable=False, default="Pendiente", server_default="Pendiente")
    notasenvio = db.Column(db.Text)

    pedido = db.relationship("Pedido", back_populates="envio")
