"""Modelo Alerta (v2.2): alertas operativas para el personal."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow

TIPOS_ALERTA = ("PagoRecibido", "PagoEnRevision", "PagoSinPedido")


class Alerta(db.Model):
    __tablename__ = "alertas"
    __table_args__ = (
        db.CheckConstraint(f"tipoalerta IN {TIPOS_ALERTA}", name="ck_alertas_tipoalerta"),
        db.Index("ix_alertas_leidaen", "leidaen"),
    )

    ridalerta = db.Column(db.Integer, primary_key=True)
    tipoalerta = db.Column(db.String(20), nullable=False)
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=True)
    ridpago = db.Column(db.Integer, db.ForeignKey("pagos.ridpago"), nullable=True)
    monto = db.Column(db.Numeric(12, 2), nullable=True)
    titulo = db.Column(db.String(100), nullable=False)
    mensaje = db.Column(db.Text, nullable=False)
    leidaen = db.Column(db.DateTime(timezone=True), nullable=True)
    creadaen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    pedido = db.relationship("Pedido")
    pago = db.relationship("Pago")

    # Compatibilidad con v1 Alert
    @property
    def id(self) -> int:
        return self.ridalerta

    @property
    def kind(self) -> str:
        return self.tipoalerta

    @property
    def sale_id(self):
        return self.ridpedido

    @property
    def payment_id(self):
        return self.ridpago

    @property
    def title(self):
        return self.titulo

    @property
    def message(self):
        return self.mensaje

    @property
    def acknowledged_at(self):
        return self.leidaen

    @property
    def created_at(self):
        return self.creadaen


# Alias
Alert = Alerta
