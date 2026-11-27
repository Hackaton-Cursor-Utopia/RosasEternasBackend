"""Modelo WebhookEvento (v2.2): bitácora de webhooks de Pey/CoDi."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow

RESULTADOS_WEBHOOK = ("Procesado", "Duplicado", "Revisar", "SinPedido", "Error")


class WebhookEvento(db.Model):
    __tablename__ = "webhookeventos"
    __table_args__ = (
        db.CheckConstraint(
            f"resultado IS NULL OR resultado IN {RESULTADOS_WEBHOOK}",
            name="ck_webhookeventos_resultado",
        ),
    )

    ridevento = db.Column(db.Integer, primary_key=True)
    webhookid = db.Column(db.String(100), unique=True, nullable=False)
    tipoevento = db.Column(db.String(60), nullable=False)
    payload = db.Column(db.JSON, nullable=False)
    ridpago = db.Column(db.Integer, db.ForeignKey("pagos.ridpago"), nullable=True)
    resultado = db.Column(db.String(20), nullable=True)
    recibidoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    procesadoen = db.Column(db.DateTime(timezone=True), nullable=True)

    pago = db.relationship("Pago", backref="eventos_webhook")

    # Compatibilidad con v1 WebhookEvent
    @property
    def id(self) -> int:
        return self.ridevento

    @property
    def webhook_id(self) -> str:
        return self.webhookid

    @property
    def event_type(self) -> str:
        return self.tipoevento

    @property
    def outcome(self) -> str | None:
        return self.resultado

    @property
    def received_at(self):
        return self.recibidoen

    @property
    def processed_at(self):
        return self.procesadoen


# Alias
WebhookEvent = WebhookEvento
