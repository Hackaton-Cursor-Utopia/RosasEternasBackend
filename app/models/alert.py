"""alertas: avisos de pago que esperan a que Miguel los vea."""

from __future__ import annotations

from sqlalchemy import text

from ..extensions import db
from ._base import money, pk, timestamp

TIPOS_ALERTA = ("PagoRecibido", "PagoEnRevision", "PagoSinPedido")


class Alerta(db.Model):
    __tablename__ = "alertas"
    __table_args__ = (
        db.Index("ix_alertas_pendientes", "creadaen", postgresql_where=text("leidaen IS NULL")),
    )

    ridalerta = pk()
    tipoalerta = db.Column(db.String(20), nullable=False)
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"))
    ridpago = db.Column(db.Integer, db.ForeignKey("pagos.ridpago"))
    monto = money(nullable=True)
    titulo = db.Column(db.String(100), nullable=False)
    mensaje = db.Column(db.Text, nullable=False)
    leidaen = timestamp()
    creadaen = timestamp(auto=True)

    pedido = db.relationship("Pedido")
