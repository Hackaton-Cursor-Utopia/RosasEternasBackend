"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. alerts (D3).

El índice parcial `WHERE acknowledged_at IS NULL` que pide el diseño se agrega
en la migración (Alembic), no aquí: Postgres soporta índices parciales pero
Flask-SQLAlchemy/SQLAlchemy los expresan mejor con `postgresql_where` en el
propio Index, que es lo que se usa abajo.
"""

from __future__ import annotations

from datetime import datetime

from ..extensions import db

ALERT_KINDS = (
    "payment_received",
    "payment_review",
    "printed_qr_sale",
    "shop_order_paid",
    "unmatched_payment",
)


class Alert(db.Model):
    __tablename__ = "alerts"
    __table_args__ = (
        db.CheckConstraint(f"kind IN {ALERT_KINDS}", name="ck_alerts_kind"),
        db.Index(
            "ix_alerts_unacked",
            "acknowledged_at",
            postgresql_where=db.text("acknowledged_at IS NULL"),
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(30), nullable=False)
    sale_id = db.Column(db.Integer, db.ForeignKey("sales.id"), nullable=True)
    payment_id = db.Column(db.Integer, db.ForeignKey("payments.id"), nullable=True)
    amount = db.Column(db.Numeric(12, 2), nullable=True)
    title = db.Column(db.String(200), nullable=False)
    message = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    acknowledged_at = db.Column(db.DateTime(timezone=True), nullable=True)
