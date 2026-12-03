"""Modelos SQLAlchemy del esquema v2.3 (DataBase/schema_v2.2.sql)."""

from .alert import Alerta
from .catalogo import CatalogoDescriptivo, CatalogoMaestro
from .configuracion import ConfiguracionNegocio
from .customer import Sujeto
from .idempotencia import ClaveIdempotencia
from .payment import Pago
from .printable_qr import QRImprimible
from .product import Producto, ProductoAtributo
from .sale import Dedicatoria, DetalleExtra, DetallePedido, DetallePersonalizacion, Envio, Pedido
from .sucursal import Empleado, Sucursal
from .user import Usuario
from .webhook_event import WebhookEvento

__all__ = [
    "Alerta",
    "CatalogoDescriptivo",
    "CatalogoMaestro",
    "ClaveIdempotencia",
    "ConfiguracionNegocio",
    "Dedicatoria",
    "DetalleExtra",
    "DetallePedido",
    "DetallePersonalizacion",
    "Empleado",
    "Envio",
    "Pago",
    "Pedido",
    "Producto",
    "ProductoAtributo",
    "QRImprimible",
    "Sucursal",
    "Sujeto",
    "Usuario",
    "WebhookEvento",
]
