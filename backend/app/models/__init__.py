"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto.

Estos modelos son la lectura de David de la sección 5.1 del diseño
(docs/DISENO_BACKEND_DAVID.md) más los campos ya acordados con Ernesto antes
del 21 nov. NO se aplican a staging ni a producción (ver DECISIONES.md): la
migración inicial de Alembic queda generada pero sin ejecutar ahí hasta el
visto bueno.

Se importan aquí todos los modelos para que Alembic los detecte con
`--autogenerate`.
"""

from .alert import Alert
from .customer import Customer
from .payment import Payment
from .printable_qr import PrintableQr
from .product import Product
from .sale import Sale, SaleItem
from .user import User
from .webhook_event import WebhookEvent

__all__ = [
    "Alert",
    "Customer",
    "Payment",
    "PrintableQr",
    "Product",
    "Sale",
    "SaleItem",
    "User",
    "WebhookEvent",
]
