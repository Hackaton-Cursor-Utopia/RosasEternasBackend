"""BORRADOR ER v1 - pendiente de visto bueno de Ernesto. webhook_events (D8, D6)."""

from __future__ import annotations

from datetime import datetime

from ..extensions import db

WEBHOOK_OUTCOMES = ("applied", "review", "duplicate", "unmatched", "ignored")


class WebhookEvent(db.Model):
    __tablename__ = "webhook_events"
    __table_args__ = (
        db.CheckConstraint(
            f"outcome IS NULL OR outcome IN {WEBHOOK_OUTCOMES}", name="ck_webhook_events_outcome"
        ),
    )

    id = db.Column(db.Integer, primary_key=True)
    webhook_id = db.Column(db.String(100), nullable=False, unique=True)
    event_type = db.Column(db.String(100), nullable=True)
    payload = db.Column(db.JSON, nullable=False)
    received_at = db.Column(db.DateTime(timezone=True), nullable=False, default=datetime.utcnow)
    processed_at = db.Column(db.DateTime(timezone=True), nullable=True)
    outcome = db.Column(db.String(20), nullable=True)
