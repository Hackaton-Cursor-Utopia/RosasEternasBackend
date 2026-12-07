"""Paso 2.2: pricing.py (D5, 4.6). Puro: nada de BD ni Flask, siempre Decimal."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.services.pricing import (
    LineIn,
    PricingError,
    calc_totals,
    split_deposit,
    tax_portion,
)


def test_iva_por_renglon_350():
    # Ejemplo de D5: precio neto 301.72, cantidad 3 -> unit_gross 350.00.
    totals = calc_totals([LineIn(qty=3, tax_rate=Decimal("0.16"), unit_net=Decimal("301.72"))])
    line = totals.lines[0]

    assert line.unit_gross == Decimal("350.00")
    assert line.line_subtotal == Decimal("905.16")
    assert line.line_total == Decimal("1050.00")
    assert line.line_tax == Decimal("144.84")
    assert totals.subtotal == Decimal("905.16")
    assert totals.tax_total == Decimal("144.84")
    assert totals.total == Decimal("1050.00")


def test_express_precio_final():
    # 4.2: renglón express con precio final 450.00 -> unit_price_net 387.93.
    totals = calc_totals([LineIn(qty=1, tax_rate=Decimal("0.16"), unit_gross=Decimal("450.00"))])
    line = totals.lines[0]

    assert line.unit_net == Decimal("387.93")
    assert line.unit_gross == Decimal("450.00")
    assert line.line_total == Decimal("450.00")


def test_express_precio_sin_iva():
    totals = calc_totals([LineIn(qty=1, tax_rate=Decimal("0.16"), unit_net=Decimal("300.00"))])
    assert (totals.subtotal, totals.tax_total, totals.total) == (Decimal("300.00"), Decimal("48.00"), Decimal("348.00"))


@pytest.mark.parametrize(
    "lines",
    [
        [LineIn(qty=2, tax_rate=Decimal("0.16"), unit_net=Decimal("301.72"))],
        [LineIn(qty=1, tax_rate=Decimal("0.16"), unit_gross=Decimal("450.00"))],
        [
            LineIn(qty=2, tax_rate=Decimal("0.16"), unit_net=Decimal("301.72")),
            LineIn(qty=1, tax_rate=Decimal("0.16"), unit_gross=Decimal("450.00")),
        ],
        [LineIn(qty=99, tax_rate=Decimal("0.16"), unit_net=Decimal("10.00"))],
    ],
)
def test_subtotal_mas_iva_igual_total(lines):
    totals = calc_totals(lines)
    assert totals.subtotal + totals.tax_total == totals.total
    for line in totals.lines:
        assert line.line_subtotal + line.line_tax == line.line_total


def test_split_deposit_30_50_monto():
    assert split_deposit(Decimal("700.00"), percent=Decimal("30")) == Decimal("210.00")
    assert split_deposit(Decimal("700.00"), percent=Decimal("50")) == Decimal("350.00")
    assert split_deposit(Decimal("700.00"), amount=Decimal("250.00")) == Decimal("250.00")


@pytest.mark.parametrize(
    "kwargs",
    [
        {"percent": Decimal("0")},
        {"percent": Decimal("100")},
        {"percent": Decimal("150")},
        {"amount": Decimal("0")},
        {"amount": Decimal("700.00")},  # igual al total, no < total
        {"amount": Decimal("-10.00")},
    ],
)
def test_deposit_fuera_de_rango(kwargs):
    with pytest.raises(PricingError):
        split_deposit(Decimal("700.00"), **kwargs)


def test_tax_portion_suma_exacta():
    sale_total = Decimal("700.00")
    sale_tax_total = Decimal("96.56")
    payments = [Decimal("210.00"), Decimal("245.00"), Decimal("245.00")]

    assigned = Decimal("0")
    portions = []
    for index, amount in enumerate(payments):
        is_last = index == len(payments) - 1
        portion = tax_portion(amount, sale_tax_total, sale_total, already_assigned=assigned, is_last=is_last)
        portions.append(portion)
        assigned += portion

    assert sum(portions) == sale_tax_total


def test_nunca_float():
    with pytest.raises(PricingError):
        LineIn(qty=1, tax_rate=0.16, unit_net=Decimal("10.00"))  # tax_rate float

    with pytest.raises(PricingError):
        calc_totals([LineIn(qty=1, tax_rate=Decimal("0.16"), unit_net=100.0)])  # unit_net float

    with pytest.raises(PricingError):
        split_deposit(700.0, percent=Decimal("30"))  # total float

    with pytest.raises(PricingError):
        tax_portion(0.5, Decimal("1"), Decimal("1"), already_assigned=Decimal("0"), is_last=False)

    totals = calc_totals([LineIn(qty=1, tax_rate=Decimal("0.16"), unit_net=Decimal("10.00"))])
    assert isinstance(totals.total, Decimal)


def test_tarifa_por_rosa():
    from app.services.pricing import tariff_for

    tiers = [(12, Decimal("25.00")), (1, Decimal("30.00"))]
    assert tariff_for(1, tiers) == tariff_for(11, tiers) == Decimal("30.00")
    assert tariff_for(12, tiers) == tariff_for(50, tiers) == Decimal("25.00")
    with pytest.raises(PricingError):
        tariff_for(0, tiers)
    with pytest.raises(PricingError):
        tariff_for(5, [])


def test_redondeo_half_up():
    # 0.15625 * 1.16 no: se comprueba el medio centavo hacia arriba.
    totals = calc_totals([LineIn(qty=1, tax_rate=Decimal("0.5"), unit_net=Decimal("0.01"))])
    assert totals.total == Decimal("0.02")
