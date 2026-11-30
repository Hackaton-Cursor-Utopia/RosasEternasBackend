"""qrimprimibles: QR de CoDi sin vencimiento (numRef 9000000 a 9999999)."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, money, pk, timestamp

NUMREF_MIN = 9_000_000
NUMREF_MAX = 9_999_999


class QRImprimible(db.Model):
    __tablename__ = "qrimprimibles"
    __table_args__ = (
        db.UniqueConstraint("codiqrid", name="ux_qrimprimibles_codiqrid"),
        db.UniqueConstraint("numref", name="ux_qrimprimibles_numref"),
    )

    ridqrimprimible = pk()
    numref = db.Column(
        db.Integer,
        db.Identity(start=NUMREF_MIN, minvalue=NUMREF_MIN, maxvalue=NUMREF_MAX),
        nullable=False,
    )
    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"), nullable=False)
    monto = money()
    codiqrid = db.Column(db.String(100), nullable=False)
    qrstring = db.Column(db.Text, nullable=False)
    activo = flag(True)
    creadoen = timestamp(auto=True)

    producto = db.relationship("Producto")
