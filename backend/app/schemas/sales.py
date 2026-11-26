"""Entrada de POST /api/sales (4.2, 4.3) y serializadores de salida.

Pydantic v2 valida la forma del cuerpo; los montos se vuelven a pasar por
`money.D` en el servicio para la regla estricta de D13 (nunca más de 2
decimales). El servidor **nunca** acepta un precio para un renglón de
catálogo: el precio siempre sale de `Product.price_net`.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from ..money import to_str


class ExpressItemIn(BaseModel):
    name: str
    unit_price: Decimal
    save_to_inventory: bool = False


class SaleItemIn(BaseModel):
    product_id: int | None = None
    express: ExpressItemIn | None = None
    qty: int = Field(ge=1, le=99)
    made_to_order: bool = False

    @model_validator(mode="after")
    def _exactamente_uno(self) -> "SaleItemIn":
        if (self.product_id is None) == (self.express is None):
            raise ValueError("Cada renglón necesita exactamente uno: product_id o express.")
        return self


class ChargeIn(BaseModel):
    method: Literal["qr", "push", "manual", "none"] = "qr"
    expiration_minutes: int | None = None
    phone: str | None = None


class DepositIn(BaseModel):
    type: Literal["percent", "amount"]
    value: Decimal


class CustomerIn(BaseModel):
    name: str
    phone: str = Field(pattern=r"^\d{10}$")


class SaleCreateIn(BaseModel):
    payment_plan: Literal["full", "deposit"] = "full"
    deposit: DepositIn | None = None
    items: list[SaleItemIn] = Field(min_length=1, max_length=50)
    customer: CustomerIn | None = None
    charge: ChargeIn = Field(default_factory=ChargeIn)
    expected_total: Decimal | None = None
    notes: str = ""

    @model_validator(mode="after")
    def _anticipo_necesita_cliente_y_monto(self) -> "SaleCreateIn":
        if self.payment_plan == "deposit":
            if self.deposit is None:
                raise ValueError("payment_plan=deposit necesita 'deposit' (percent o amount).")
            if self.customer is None:
                raise ValueError("Un anticipo necesita 'customer' (nombre y teléfono).")
        return self


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def serialize_sale_item(item) -> dict:
    return {
        "id": item.id,
        "product_id": item.product_id,
        "name": item.name,
        "qty": item.qty,
        "from_stock": item.from_stock,
        "unit_price_net": to_str(item.unit_price_net),
        "tax_rate": str(item.tax_rate.normalize()),
        "unit_price": to_str(item.unit_price),
        "line_subtotal": to_str(item.line_subtotal),
        "line_tax": to_str(item.line_tax),
        "line_total": to_str(item.line_total),
    }


def serialize_payment(payment) -> dict | None:
    if payment is None:
        return None
    return {
        "id": payment.id,
        "sale_id": payment.sale_id,
        "kind": payment.kind,
        "method": payment.method,
        "status": payment.status,
        "amount": to_str(payment.amount),
        "amount_received": to_str(payment.amount_received) if payment.amount_received is not None else None,
        "codi_qr_id": payment.codi_qr_id,
        "qr_string": payment.qr_string,
        "push_phone_masked": _mask_phone(payment.push_phone) if payment.push_phone else None,
        "expires_at": _iso(payment.expires_at),
        "review_reason": payment.review_reason,
    }


def _mask_phone(phone: str) -> str:
    return f"{phone[:2]}****{phone[-4:]}" if len(phone) == 10 else phone


def serialize_sale(sale, *, include_items: bool = True, include_payments: bool = False) -> dict:
    data = {
        "id": sale.id,
        "channel": sale.channel,
        "status": sale.status,
        "payment_status": sale.payment_status,
        "needs_review": sale.needs_review,
        "payment_plan": sale.payment_plan,
        "deposit_amount": to_str(sale.deposit_amount) if sale.deposit_amount is not None else None,
        "subtotal": to_str(sale.subtotal),
        "tax_total": to_str(sale.tax_total),
        "total": to_str(sale.total),
        "amount_paid": to_str(sale.amount_paid),
        "balance": to_str(sale.balance),
        "customer": (
            {"id": sale.customer.id, "name": sale.customer.name, "phone": sale.customer.phone}
            if sale.customer
            else None
        ),
        "notes": sale.notes,
        "created_at": _iso(sale.created_at),
        "settled_at": _iso(sale.settled_at),
        "cancelled_at": _iso(sale.cancelled_at),
    }
    if include_items:
        data["items"] = [serialize_sale_item(item) for item in sale.items]
    if include_payments:
        data["payments"] = [serialize_payment(payment) for payment in sale.payments]
    return data
