"""webhookeventos: bitácora e idempotencia de los avisos de pey."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import JSONB

from ..extensions import db
from ._base import pk, timestamp

RESULTADOS_WEBHOOK = ("Procesado", "Duplicado", "Revisar", "SinPedido", "Error")


class WebhookEvento(db.Model):
    __tablename__ = "webhookeventos"
    __table_args__ = (db.UniqueConstraint("webhookid", name="ux_webhookeventos_webhookid"),)

    ridevento = pk()
    webhookid = db.Column(db.String(100), nullable=False)
    tipoevento = db.Column(db.String(60), nullable=False)
    payload = db.Column(JSONB, nullable=False)
    ridpago = db.Column(db.Integer, db.ForeignKey("pagos.ridpago"))
    resultado = db.Column(db.String(20))
    recibidoen = timestamp(auto=True)
    procesadoen = timestamp()
