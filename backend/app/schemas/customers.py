"""Entrada/salida de /api/customers (4.1 #10, #13). El teléfono no se edita
en v0 (por eso no hay campo `phone` en `CustomerUpdateIn`)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel


class CustomerUpdateIn(BaseModel):
    name: str | None = None
    notes: str | None = None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def serialize_customer(customer) -> dict:
    return {
        "id": customer.id,
        "name": customer.name,
        "phone": customer.phone,
        "notes": customer.notes,
        "created_at": _iso(customer.created_at),
    }
