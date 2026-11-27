"""Modelo QRImprimible (v2.2): QRs estáticos sin vencimiento (rango 9000000 a 9999999)."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow


class QRImprimible(db.Model):
    __tablename__ = "qrimprimibles"
    __table_args__ = (
        db.CheckConstraint("numref BETWEEN 9000000 AND 9999999", name="ck_qrimprimibles_numref_range"),
    )

    ridqrimprimible = db.Column(db.Integer, primary_key=True)
    numref = db.Column(db.Integer, nullable=False, unique=True)
    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"), nullable=False)
    monto = db.Column(db.Numeric(12, 2), nullable=False)
    codiqrid = db.Column(db.String(100), nullable=False, unique=True)
    qrstring = db.Column(db.Text, nullable=False)
    activo = db.Column(db.Boolean, nullable=False, default=True)
    creadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    producto = db.relationship("Producto", backref="qrs_imprimibles")

    # Compatibilidad con v1
    @property
    def id(self) -> int:
        return self.ridqrimprimible

    @property
    def product_id(self) -> int:
        return self.ridproducto

    @property
    def codi_qr_id(self) -> str:
        return self.codiqrid

    @property
    def qr_string(self) -> str:
        return self.qrstring

    @property
    def num_ref(self) -> int:
        return self.numref

    @property
    def is_active(self) -> bool:
        return self.activo


# Alias
PrintableQr = QRImprimible
