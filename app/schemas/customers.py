"""Entrada y salida de /api/customers. El teléfono no se edita en v0."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from ..timeutil import iso_z


class CustomerUpdateIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=150)
    notes: str | None = Field(default=None, max_length=2000)


def serialize_customer(customer) -> dict:
    return {
        "id": customer.ridsujeto,
        "name": customer.nombrecompleto,
        "phone": customer.telefono,
        "email": customer.email,
        "notes": customer.notas,
        "accepts_whatsapp": customer.aceptawhatsapp,
        "created_at": iso_z(customer.fecharegistro),
    }
