"""Entrada/salida de /api/products (4.1 #5-8, D13 productos sin DELETE)."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, Field

from ..money import quantize2, to_str


class ProductCreateIn(BaseModel):
    name: str = Field(min_length=1)
    description: str | None = None
    image_url: str | None = None
    price_net: Decimal
    tax_rate: Decimal = Decimal("0.16")
    stock: int = Field(ge=0)
    is_seasonal: bool = False
    season: str | None = None


class ProductUpdateIn(BaseModel):
    """Actualización parcial (PUT), igual que el README de José (D13)."""

    name: str | None = None
    description: str | None = None
    image_url: str | None = None
    price_net: Decimal | None = None
    tax_rate: Decimal | None = None
    stock: int | None = Field(default=None, ge=0)
    is_seasonal: bool | None = None
    season: str | None = None
    is_active: bool | None = None


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def serialize_product(product) -> dict:
    tax_amount = quantize2(product.price_net * product.tax_rate)
    price_final = quantize2(product.price_net + tax_amount)
    return {
        "id": product.id,
        "name": product.name,
        "description": product.description,
        "image_url": product.image_url,
        "price_net": to_str(product.price_net),
        "tax_rate": str(product.tax_rate.normalize()),
        "tax_amount": to_str(tax_amount),
        "price_final": to_str(price_final),
        "stock": product.stock,
        "is_seasonal": product.is_seasonal,
        "season": product.season,
        "is_active": product.is_active,
        "created_at": _iso(product.created_at),
        "updated_at": _iso(product.updated_at),
    }
