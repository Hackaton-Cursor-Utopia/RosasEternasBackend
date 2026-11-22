"""D(x) -> Decimal, quantize2, to_str; parseo estricto de dinero (D13). Nunca float."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")


class MoneyError(ValueError):
    """El valor recibido no es un monto de dinero válido."""


def D(value) -> Decimal:
    """Convierte string o número a Decimal. Rechaza >2 decimales y no acepta bool."""
    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, bool):
        raise MoneyError("Un booleano no es un monto válido.")
    elif isinstance(value, (int, float, str)):
        try:
            decimal_value = Decimal(str(value))
        except InvalidOperation as exc:
            raise MoneyError(f"'{value}' no es un monto válido.") from exc
    else:
        raise MoneyError(f"Tipo no soportado para dinero: {type(value).__name__}")

    exponent = decimal_value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2:
        raise MoneyError("El monto no puede tener más de 2 decimales.")
    return decimal_value


def quantize2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def to_str(value: Decimal) -> str:
    return str(quantize2(value))
