"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. products (D5, R4)."""

from __future__ import annotations

from datetime import datetime

from ..extensions import db


class Product(db.Model):
    __tablename__ = "products"
    __table_args__ = (
        db.CheckConstraint("stock >= 0", name="ck_products_stock_non_negative"),
        db.Index("ix_products_active_name", "is_active", "name"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    image_url = db.Column(db.Text, nullable=True)
    # "Costo sin IVA" = precio de venta neto (R4, a confirmar con Miguel).
    price_net = db.Column(db.Numeric(12, 2), nullable=False)
    tax_rate = db.Column(db.Numeric(4, 4), nullable=False, default="0.16", server_default="0.16")
    stock = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    is_seasonal = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    season = db.Column(db.String(50), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="true")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    updated_at = db.Column(
        db.DateTime(timezone=True), nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )
