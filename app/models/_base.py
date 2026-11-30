"""Piezas comunes de los modelos (espejo de DataBase/schema_v2.2.sql, v2.3).

La base de datos la define el SQL de la migración inicial: los CHECK, triggers
y vistas viven ahí. Los modelos solo describen columnas, llaves, únicos e
índices para que el ORM las use.
"""

from __future__ import annotations

from sqlalchemy import func

from ..extensions import db
from ..timeutil import utcnow


def pk(**identity):
    return db.Column(db.Integer, db.Identity(**identity), primary_key=True)


def money(*, nullable: bool = False, default=None):
    kwargs = {"nullable": nullable}
    if default is not None:
        kwargs["default"] = default
        kwargs["server_default"] = str(default)
    return db.Column(db.Numeric(12, 2), **kwargs)


def timestamp(*, nullable: bool = True, auto: bool = False, on_update: bool = False):
    kwargs = {"nullable": nullable}
    if auto:
        kwargs.update(nullable=False, default=utcnow, server_default=func.current_timestamp())
    if on_update:
        kwargs["onupdate"] = utcnow
    return db.Column(db.DateTime(timezone=True), **kwargs)


def flag(default: bool):
    return db.Column(
        db.Boolean, nullable=False, default=default, server_default="true" if default else "false"
    )
