"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. payments (D6, D13, 3.2, 5.1).

`method` usa codi_qr/codi_push/manual (no "codi") y guarda amount (pedido) y
amount_received (lo que de verdad llegó) por separado. El índice único vive en
pey_transaction_id, no en codi_qr_id (un QR puede pagarse dos veces y generar
dos filas con el mismo codi_qr_id, caso qr_paid_twice, 3.3).
"""

from __future__ import annotations

from datetime import datetime

from ..extensions import db

PAYMENT_KINDS = ("full", "deposit", "balance")
PAYMENT_METHODS = ("codi_qr", "codi_push", "manual")
PAYMENT_STATUSES = ("pending", "paid", "expired")
REVIEW_REASONS = (
    "amount_mismatch",
    "exceeds_balance",
    "qr_paid_twice",
    "paid_after_cancel",
    "insufficient_stock",
    "printed_qr_inactive",
)
REVIEW_RESOLUTIONS = ("accepted", "rejected")


class Payment(db.Model):
    __tablename__ = "payments"
    __table_args__ = (
        db.CheckConstraint(f"kind IN {PAYMENT_KINDS}", name="ck_payments_kind"),
        db.CheckConstraint(f"method IN {PAYMENT_METHODS}", name="ck_payments_method"),
        db.CheckConstraint(f"status IN {PAYMENT_STATUSES}", name="ck_payments_status"),
        db.CheckConstraint(
            f"review_reason IS NULL OR review_reason IN {REVIEW_REASONS}",
            name="ck_payments_review_reason",
        ),
        db.CheckConstraint(
            f"review_resolution IS NULL OR review_resolution IN {REVIEW_RESOLUTIONS}",
            name="ck_payments_review_resolution",
        ),
        db.Index("ix_payments_codi_qr_id", "codi_qr_id"),  # normal, NO único (D6)
        db.Index("ix_payments_status_expires_at", "status", "expires_at"),
        db.UniqueConstraint("pey_transaction_id", name="uq_payments_pey_transaction_id"),
    )

    id = db.Column(db.Integer, primary_key=True)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id"), nullable=False)

    kind = db.Column(db.String(20), nullable=False)
    method = db.Column(db.String(20), nullable=False)
    status = db.Column(db.String(20), nullable=False, default="pending", server_default="pending")

    amount = db.Column(db.Numeric(12, 2), nullable=False)  # pedido
    amount_received = db.Column(db.Numeric(12, 2), nullable=True)  # lo que de verdad llegó

    codi_qr_id = db.Column(db.String(100), nullable=True)
    qr_string = db.Column(db.Text, nullable=True)
    expires_at = db.Column(db.DateTime(timezone=True), nullable=True)
    push_phone = db.Column(db.String(10), nullable=True)

    pey_transaction_id = db.Column(db.String(100), nullable=True)
    tracking_key = db.Column(db.String(100), nullable=True)
    note = db.Column(db.Text, nullable=True)

    review_reason = db.Column(db.String(30), nullable=True)
    review_resolution = db.Column(db.String(20), nullable=True)
    reviewed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    review_note = db.Column(db.Text, nullable=True)

    paid_at = db.Column(db.DateTime(timezone=True), nullable=True)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
