"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. customers."""

from __future__ import annotations

from datetime import datetime

from ..extensions import db


class Customer(db.Model):
    __tablename__ = "customers"
    __table_args__ = (
        db.CheckConstraint("phone ~ '^[0-9]{10}$'", name="ck_customers_phone_10_digits"),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(200), nullable=False)
    phone = db.Column(db.String(10), nullable=False, unique=True)
    notes = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
