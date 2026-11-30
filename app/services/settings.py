"""Valores del negocio guardados en `configuracionnegocio` (nunca secretos).

Este es el único lugar donde se leen el costo de envío y el porcentaje de
anticipo. El valor por defecto solo se usa si la base no tiene la clave
(DataBase/seed.sql las carga).
"""

from __future__ import annotations

import logging
from decimal import Decimal

from ..extensions import db
from ..models import ConfiguracionNegocio
from ..money import D, MoneyError, quantize2

logger = logging.getLogger("rosas.settings")

SHIPPING_KEY = "CostoEnvioCDMX"
DEPOSIT_PERCENT_KEY = "PorcentajeAnticipo"
WALK_IN_KEY = "RidSujetoMostrador"

DEFAULT_SHIPPING = Decimal("120.00")
DEFAULT_DEPOSIT_PERCENT = Decimal("50")


def get_value(key: str) -> str | None:
    row = db.session.get(ConfiguracionNegocio, key)
    return row.valor if row else None


def set_value(key: str, value: str) -> None:
    row = db.session.get(ConfiguracionNegocio, key)
    if row is None:
        db.session.add(ConfiguracionNegocio(clave=key, valor=value))
    else:
        row.valor = value


def _decimal_setting(key: str, default: Decimal, *, maximum: Decimal) -> Decimal:
    raw = get_value(key)
    if raw is None:
        return default
    try:
        value = D(raw)
    except MoneyError:
        logger.warning("configuracionnegocio %s no es un número; se usa %s", key, default)
        return default
    if value < 0 or value > maximum:
        logger.warning("configuracionnegocio %s fuera de rango; se usa %s", key, default)
        return default
    return value


def shipping_cost() -> Decimal:
    """Precio final del envío en CDMX. Se cobra tal cual, sin sumarle IVA aparte
    (pendiente de que José defina el tratamiento fiscal del envío)."""
    return quantize2(_decimal_setting(SHIPPING_KEY, DEFAULT_SHIPPING, maximum=Decimal("100000")))


def deposit_percent() -> Decimal:
    value = _decimal_setting(DEPOSIT_PERCENT_KEY, DEFAULT_DEPOSIT_PERCENT, maximum=Decimal("100"))
    return value if Decimal(0) < value < Decimal(100) else DEFAULT_DEPOSIT_PERCENT
