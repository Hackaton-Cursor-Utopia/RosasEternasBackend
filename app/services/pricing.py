"""calc_totals, split_deposit, tax_portion, tariff_for (D5, 4.6). PURO: sin BD ni Flask.

Regla de redondeo (D5, pendiente de que José la confirme): por renglón, sobre
el precio unitario final, con Decimal y ROUND_HALF_UP.
    unit_gross = quantize2(unit_net * (1 + tax_rate))
    line_subtotal = quantize2(unit_net * qty)
    line_total = quantize2(unit_gross * qty)
    line_tax = line_total - line_subtotal

ROUNDING es la única constante que cambiaría si José decide "por venta" en
vez de "por renglón".
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from ..money import quantize2

ROUNDING = "line"  # "line" (recomendado, D5) | "sale" (pendiente de José)

# Tasa por defecto de la venta express y de la personalización (pendiente de José).
DEFAULT_TAX_RATE = Decimal("0.16")


class PricingError(ValueError):
    """Entrada inválida para una regla de precios (no es un AppError: pricing.py es puro)."""


@dataclass(frozen=True)
class LineIn:
    qty: int
    tax_rate: Decimal
    unit_net: Decimal | None = None
    unit_gross: Decimal | None = None

    def __post_init__(self) -> None:
        if (self.unit_net is None) == (self.unit_gross is None):
            raise PricingError("LineIn necesita exactamente uno de unit_net o unit_gross.")
        if not isinstance(self.qty, int) or isinstance(self.qty, bool) or self.qty < 1:
            raise PricingError("qty debe ser un entero >= 1.")
        for value in (self.tax_rate, self.unit_net, self.unit_gross):
            if value is not None and not isinstance(value, Decimal):
                raise PricingError("tax_rate, unit_net y unit_gross deben ser Decimal (nunca float).")


@dataclass(frozen=True)
class LineOut:
    unit_net: Decimal
    unit_gross: Decimal
    line_subtotal: Decimal
    line_tax: Decimal
    line_total: Decimal


@dataclass(frozen=True)
class Totals:
    lines: tuple[LineOut, ...]
    subtotal: Decimal
    tax_total: Decimal
    total: Decimal


def gross_price(unit_net: Decimal, tax_rate: Decimal) -> Decimal:
    """Precio unitario con IVA, redondeado."""
    return quantize2(unit_net * (Decimal(1) + tax_rate))


def net_price(unit_gross: Decimal, tax_rate: Decimal) -> Decimal:
    """Precio unitario sin IVA a partir de un precio final."""
    return quantize2(unit_gross / (Decimal(1) + tax_rate))


def _calc_line(item: LineIn) -> LineOut:
    if ROUNDING != "line":
        raise NotImplementedError(
            "Redondeo 'por venta' pendiente de que José lo confirme (D5). "
            "Solo 'line' está implementado."
        )

    if item.unit_net is not None:
        unit_net = quantize2(item.unit_net)
        unit_gross = gross_price(unit_net, item.tax_rate)
    else:
        # Venta express: el precio que escribe Miguel ya incluye IVA (D5).
        unit_gross = quantize2(item.unit_gross)
        unit_net = net_price(unit_gross, item.tax_rate)

    qty = Decimal(item.qty)
    line_subtotal = quantize2(unit_net * qty)
    line_total = quantize2(unit_gross * qty)
    line_tax = line_total - line_subtotal

    return LineOut(
        unit_net=unit_net,
        unit_gross=unit_gross,
        line_subtotal=line_subtotal,
        line_tax=line_tax,
        line_total=line_total,
    )


def calc_totals(items: Sequence[LineIn]) -> Totals:
    """Totales de una lista de renglones. Siempre subtotal + tax_total == total."""
    if not items:
        raise PricingError("Una venta necesita al menos un renglón.")
    lines = tuple(_calc_line(item) for item in items)
    subtotal = sum((line.line_subtotal for line in lines), Decimal("0"))
    tax_total = sum((line.line_tax for line in lines), Decimal("0"))
    total = sum((line.line_total for line in lines), Decimal("0"))
    return Totals(lines=lines, subtotal=quantize2(subtotal), tax_total=quantize2(tax_total), total=quantize2(total))


def split_deposit(total: Decimal, *, percent: Decimal | None = None, amount: Decimal | None = None) -> Decimal:
    if (percent is None) == (amount is None):
        raise PricingError("split_deposit necesita exactamente uno de percent o amount.")
    if not isinstance(total, Decimal):
        raise PricingError("total debe ser Decimal (nunca float).")

    if percent is not None:
        if not isinstance(percent, Decimal):
            raise PricingError("percent debe ser Decimal (nunca float).")
        deposit = quantize2(total * percent / Decimal(100))
    else:
        if not isinstance(amount, Decimal):
            raise PricingError("amount debe ser Decimal (nunca float).")
        deposit = quantize2(amount)

    if not (Decimal("0") < deposit < total):
        raise PricingError(f"El anticipo (${deposit}) debe ser mayor a 0 y menor al total (${total}).")
    return deposit


def tariff_for(roses: int, tiers: Sequence[tuple[int, Decimal]]) -> Decimal:
    """Precio por rosa (sin IVA): la tarifa con la cantidad mínima más alta que
    no rebase `roses` (TarifasPorRosa del diccionario de datos)."""
    if roses < 1:
        raise PricingError("La cantidad de rosas debe ser 1 o mayor.")
    applicable = [(minimum, price) for minimum, price in tiers if minimum <= roses]
    if not applicable:
        raise PricingError("No hay una tarifa por rosa para esa cantidad.")
    price = max(applicable)[1]
    if price <= 0:
        raise PricingError("La tarifa por rosa debe ser mayor que cero.")
    return price


def tax_portion(
    amount: Decimal,
    sale_tax_total: Decimal,
    sale_total: Decimal,
    *,
    already_assigned: Decimal,
    is_last: bool,
) -> Decimal:
    """D5: IVA por pago, proporcional; al último pago le toca el resto exacto.

    El CSV contable usa la vista vw_contabilidad_pagos (redondeo sobre el
    acumulado), que cumple lo mismo: los pagos suman exactamente el IVA.
    """
    for value in (amount, sale_tax_total, sale_total, already_assigned):
        if not isinstance(value, Decimal):
            raise PricingError("Todos los montos de tax_portion deben ser Decimal (nunca float).")

    if is_last:
        return quantize2(sale_tax_total - already_assigned)
    return quantize2(amount * sale_tax_total / sale_total)
