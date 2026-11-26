"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. sales y sale_items.

Cambios respecto a la lista original de Ernesto, todos del diseño (D4, D10,
D11, 3.1, 5.1): CHECK (id < 9000000) para reservar el rango de QR imprimible,
`channel`, `public_token_hash`, `needs_review` separado de `status` (se quita
`revisar` como valor de status), `payment_plan`/`deposit_amount`, totales y
saldos guardados (no vista), y las marcas de stock/cancelación.
"""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow

SALE_STATUSES = ("pending", "paid", "cancelled", "expired")
PAYMENT_STATUSES = ("pending", "partial", "paid")
SALE_CHANNELS = ("pos", "shop", "printed_qr")
PAYMENT_PLANS = ("full", "deposit")


class Sale(db.Model):
    __tablename__ = "sales"
    __table_args__ = (
        db.CheckConstraint("id < 9000000", name="ck_sales_id_below_printable_qr_range"),
        db.CheckConstraint(f"status IN {SALE_STATUSES}", name="ck_sales_status"),
        db.CheckConstraint(f"payment_status IN {PAYMENT_STATUSES}", name="ck_sales_payment_status"),
        db.CheckConstraint(f"channel IN {SALE_CHANNELS}", name="ck_sales_channel"),
        db.CheckConstraint(f"payment_plan IN {PAYMENT_PLANS}", name="ck_sales_payment_plan"),
        db.Index("ix_sales_status_created_at", "status", "created_at"),
        db.Index("ix_sales_channel_created_at", "channel", "created_at"),
    )

    id = db.Column(db.Integer, primary_key=True)
    channel = db.Column(db.String(20), nullable=False, default="pos", server_default="pos")
    status = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")
    payment_status = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")
    needs_review = db.Column(db.Boolean, nullable=False, default=False, server_default="false")

    payment_plan = db.Column(db.String(20), nullable=False, default="full", server_default="full")
    deposit_amount = db.Column(db.Numeric(12, 2), nullable=True)

    subtotal = db.Column(db.Numeric(12, 2), nullable=False)
    tax_total = db.Column(db.Numeric(12, 2), nullable=False)
    total = db.Column(db.Numeric(12, 2), nullable=False)

    amount_paid = db.Column(db.Numeric(12, 2), nullable=False, default="0", server_default="0")
    balance = db.Column(db.Numeric(12, 2), nullable=False)

    customer_id = db.Column(db.Integer, db.ForeignKey("customers.id"), nullable=True)
    public_token_hash = db.Column(db.String(64), nullable=True, unique=True)
    printable_qr_id = db.Column(db.Integer, db.ForeignKey("printable_qrs.id"), nullable=True)

    notes = db.Column(db.Text, nullable=True)

    stock_committed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    stock_released_at = db.Column(db.DateTime(timezone=True), nullable=True)

    cancelled_at = db.Column(db.DateTime(timezone=True), nullable=True)
    cancel_reason = db.Column(db.Text, nullable=True)
    settled_at = db.Column(db.DateTime(timezone=True), nullable=True)

    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    items = db.relationship("SaleItem", backref="sale", lazy="selectin")
    payments = db.relationship("Payment", backref="sale", lazy="selectin")
    customer = db.relationship("Customer")


class SaleItem(db.Model):
    __tablename__ = "sale_items"
    __table_args__ = (
        db.CheckConstraint("qty BETWEEN 1 AND 99", name="ck_sale_items_qty_range"),
    )

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id"), nullable=False)
    # NULL si es un renglón express sin producto de catálogo (D5, 4.2).
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=True)
    name = db.Column(db.String(200), nullable=False)
    from_stock = db.Column(db.Boolean, nullable=False, default=True, server_default="true")
    qty = db.Column(db.Integer, nullable=False)

    unit_price_net = db.Column(db.Numeric(12, 2), nullable=False)
    tax_rate = db.Column(db.Numeric(4, 4), nullable=False)
    unit_price = db.Column(db.Numeric(12, 2), nullable=False)  # precio final, con IVA

    line_subtotal = db.Column(db.Numeric(12, 2), nullable=False)
    line_tax = db.Column(db.Numeric(12, 2), nullable=False)
    line_total = db.Column(db.Numeric(12, 2), nullable=False)
