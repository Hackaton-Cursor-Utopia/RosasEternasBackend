"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. printable_qrs (D10)."""

from __future__ import annotations

from datetime import datetime

from ..extensions import db


class PrintableQr(db.Model):
    __tablename__ = "printable_qrs"

    id = db.Column(db.Integer, primary_key=True)
    product_id = db.Column(db.Integer, db.ForeignKey("products.id"), nullable=False)
    amount = db.Column(db.Numeric(12, 2), nullable=False)  # precio final congelado al imprimir
    codi_qr_id = db.Column(db.String(100), nullable=True)
    qr_string = db.Column(db.Text, nullable=True)
    num_ref = db.Column(db.Integer, nullable=False, unique=True)  # 9_000_000 + id (rango reservado)
    is_active = db.Column(db.Boolean, nullable=False, default=True, server_default="true")
    single_use = db.Column(db.Boolean, nullable=False, default=False, server_default="false")
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
