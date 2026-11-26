"""get_or_create_by_phone: lo mínimo que necesita el paso 2.5 (anticipos).

El CRUD completo de clientes (`GET /customers`, `PUT /customers/:id`) es el
paso 2.4, todavía no construido.
"""

from __future__ import annotations

from ..extensions import db
from ..models.customer import Customer


def get_or_create_by_phone(*, name: str, phone: str) -> Customer:
    customer = Customer.query.filter_by(phone=phone).first()
    if customer is not None:
        # Es el POS de Miguel: se actualiza el nombre si viene distinto (4.3).
        if name and customer.name != name:
            customer.name = name
        return customer

    customer = Customer(name=name, phone=phone)
    db.session.add(customer)
    db.session.flush()
    return customer
