"""Los precios del catálogo de Miguel (Excel) INCLUYEN IVA: lo que se cobra es exactamente
ese precio (decisión de José, 3 dic 2026; redondeo por renglón, definitivo)."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import pytest

SEED_DATA = Path(__file__).resolve().parents[2] / "DataBase" / "seed_data.sql"
ROW = re.compile(
    r"\('(DE-\d+)',\s*'((?:[^']|'')+)',\s*'(?:[^']|'')*',\s*'(?:[^']|'')*',\s*(\d+),\s*(\d+),\s*'[^']*',\s*([0-9.]+)\)"
)


def _seed_prices() -> list[tuple[str, Decimal]]:
    rows = ROW.findall(SEED_DATA.read_text(encoding="utf-8")) if SEED_DATA.exists() else []
    return [(name.replace("''", "'"), Decimal(price)) for _, name, _, _, price in rows]


def test_el_seed_tiene_los_precios_del_excel():
    prices = dict(_seed_prices())
    if not prices:
        pytest.skip("DataBase/seed_data.sql no está disponible")
    assert len(prices) == 9
    assert {Decimal("348.00"), Decimal("383.00"), Decimal("464.00"), Decimal("696.00")} <= set(prices.values())


@pytest.mark.parametrize("qty", [1, 3])
def test_cada_arreglo_del_seed_se_cobra_a_su_precio_con_iva(admin, make_product, fake_pey, qty):
    seeded = _seed_prices()
    if not seeded:
        pytest.skip("DataBase/seed_data.sql no está disponible")
    for name, price in seeded:
        net = (price / Decimal("1.16")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)  # como el seed
        product_id = make_product(name=name, price_net=str(net), stock=10)
        response = admin.post(
            "/api/sales",
            json={"items": [{"product_id": product_id, "qty": qty}], "charge": {"method": "qr"}},
        )
        assert response.status_code == 201, response.get_json()
        sale = response.get_json()["sale"]
        assert sale["total"] == f"{price * qty:.2f}", name
        assert sale["items"][0]["unit_price"] == f"{price:.2f}", name
        assert response.get_json()["payment"]["amount"] == f"{price * qty:.2f}", name
        assert fake_pey.qr_calls[-1]["amount"] == price * qty


@pytest.mark.parametrize("roses,total", [(12, "348.00")])
def test_ramo_personalizado_de_12_rosas_cuesta_348(admin, fake_pey, roses, total):
    response = admin.post(
        "/api/sales",
        json={"items": [{"custom": {"roses": roses}, "qty": 1}], "charge": {"method": "qr"}},
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    assert sale["total"] == total and sale["items"][0]["unit_price"] == total
    assert fake_pey.qr_calls[-1]["amount"] == Decimal(total)
    # Tres ramos iguales: 3 x $348, sin diferencias de centavos.
    three = admin.post("/api/sales", json={"items": [{"custom": {"roses": 12}, "qty": 3}]}).get_json()
    assert three["sale"]["total"] == "1044.00"


def test_ramo_personalizado_por_la_tienda_cuesta_lo_mismo(client, fake_pey):
    quote = client.post("/api/shop/quote", json={"items": [{"custom": {"roses": 12}, "qty": 1}]}).get_json()
    assert quote["total"] == "348.00" and quote["items"][0]["unit_price"] == "348.00"
