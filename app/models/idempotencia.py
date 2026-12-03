"""idempotenciaclaves: respuesta guardada de un POST con cabecera Idempotency-Key (v2.4)."""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import JSONB

from ..extensions import db
from ._base import pk, timestamp


class ClaveIdempotencia(db.Model):
    __tablename__ = "idempotenciaclaves"
    __table_args__ = (
        db.UniqueConstraint("clave", name="ux_idempotenciaclaves_clave"),
        db.Index("ix_idempotenciaclaves_creadaen", "creadaen"),
    )

    ridclave = pk()
    clave = db.Column(db.String(80), nullable=False)
    alcance = db.Column(db.String(120), nullable=False)
    huellapeticion = db.Column(db.CHAR(64), nullable=False)
    respuestastatus = db.Column(db.SmallInteger, nullable=False)
    respuestacuerpo = db.Column(JSONB, nullable=False)
    creadaen = timestamp(auto=True)
