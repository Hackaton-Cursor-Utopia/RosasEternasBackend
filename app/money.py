"""D(x) -> Decimal, quantize2, to_str; parseo estricto de dinero (D13). Nunca float."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")
# Tope de NUMERIC(12,2).
MAX_MONEY = Decimal("9999999999.99")


class MoneyError(ValueError):
    """El valor recibido no es un monto de dinero válido."""


def D(value) -> Decimal:
    """Convierte string o número a Decimal. Rechaza >2 decimales, NaN/Infinito y bool."""
    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, bool):
        raise MoneyError("Un booleano no es un monto válido.")
    elif isinstance(value, (int, float, str)):
        # Un float solo llega desde JSON de un cliente: str(x) conserva lo que escribió.
        try:
            decimal_value = Decimal(str(value).strip())
        except InvalidOperation as exc:
            raise MoneyError(f"'{value}' no es un monto válido.") from exc
    else:
        raise MoneyError(f"Tipo no soportado para dinero: {type(value).__name__}")

    if not decimal_value.is_finite():
        raise MoneyError("El monto debe ser un número finito.")
    # copy_abs no usa el contexto: abs() de "1e999999999" lanzaría Overflow.
    if decimal_value.copy_abs() > MAX_MONEY:
        raise MoneyError("El monto es demasiado grande.")
    exponent = decimal_value.as_tuple().exponent
    if isinstance(exponent, int) and exponent < -2 and decimal_value != decimal_value.quantize(TWO_PLACES):
        raise MoneyError("El monto no puede tener más de 2 decimales.")
    return decimal_value


def positive_money(value) -> Decimal:
    """Monto de entrada: Decimal con 2 decimales y mayor que cero (D13)."""
    amount = D(value)
    if amount <= 0:
        raise MoneyError("El monto debe ser mayor que cero.")
    return quantize2(amount)


def quantize2(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def to_str(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return str(quantize2(value))


def to_number(value: Decimal | None) -> float | int:
    """SOLO para el contrato heredado del front, que espera números en JSON.

    Es la última conversión antes de serializar: nunca se hacen cuentas con el
    resultado. Todos los cálculos y la base usan Decimal / NUMERIC(12,2).
    """
    quantized = quantize2(value or ZERO)
    if quantized == quantized.to_integral_value():
        return int(quantized)
    return float(quantized)
