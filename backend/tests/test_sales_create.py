"""Paso 2.5: POST /api/sales (D7, 4.2, 4.3), con FakePey."""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.integrations import pey_client
from app.integrations.pey_client import PeyError
from app.models.payment import Payment
from app.models.product import Product
from app.models.sale import Sale, SaleItem


@pytest.fixture()
def product(db_session):
    item = Product(name="Ramo Café Toffee", price_net=Decimal("301.72"), tax_rate=Decimal("0.16"), stock=5)
    db_session.add(item)
    db_session.flush()
    yield item
    Product.query.filter_by(id=item.id).delete()
    db_session.commit()


def _cleanup_sale(db_session, sale_id, *, extra_product_id=None, customer_id=None):
    Payment.query.filter_by(sale_id=sale_id).delete()
    SaleItem.query.filter_by(sale_id=sale_id).delete()
    Sale.query.filter_by(id=sale_id).delete()
    if extra_product_id is not None:
        Product.query.filter_by(id=extra_product_id).delete()
    if customer_id is not None:
        from app.models.customer import Customer

        Customer.query.filter_by(id=customer_id).delete()
    db_session.commit()


def test_crear_venta_recalcula_precios(logged_in_client, db_session, fake_pey, product):
    resp = logged_in_client.post(
        "/api/sales",
        json={"items": [{"product_id": product.id, "qty": 2}], "charge": {"method": "qr"}},
    )
    assert resp.status_code == 201
    body = resp.get_json()
    try:
        assert body["sale"]["subtotal"] == "603.44"
        assert body["sale"]["tax_total"] == "96.56"
        assert body["sale"]["total"] == "700.00"
        assert body["payment"]["status"] == "pending"
        assert len(fake_pey.qr_calls) == 1
    finally:
        _cleanup_sale(db_session, body["sale"]["id"])


def test_price_changed_409(logged_in_client, db_session, fake_pey, product):
    before = Sale.query.count()
    resp = logged_in_client.post(
        "/api/sales",
        json={
            "items": [{"product_id": product.id, "qty": 2}],
            "expected_total": "999.99",
            "charge": {"method": "qr"},
        },
    )
    assert resp.status_code == 409
    body = resp.get_json()
    assert body["code"] == "PRICE_CHANGED"
    assert body["details"]["totals"]["total"] == "700.00"
    assert Sale.query.count() == before


def test_out_of_stock_409(logged_in_client, db_session, fake_pey):
    low_stock = Product(name="Ramo escaso", price_net=Decimal("100.00"), tax_rate=Decimal("0.16"), stock=1)
    db_session.add(low_stock)
    db_session.flush()
    try:
        before = Sale.query.count()
        resp = logged_in_client.post(
            "/api/sales",
            json={"items": [{"product_id": low_stock.id, "qty": 2}], "charge": {"method": "qr"}},
        )
        assert resp.status_code == 409
        assert resp.get_json()["code"] == "OUT_OF_STOCK"
        assert Sale.query.count() == before
    finally:
        Product.query.filter_by(id=low_stock.id).delete()
        db_session.commit()


def test_express_guarda_en_inventario(logged_in_client, db_session, fake_pey):
    resp = logged_in_client.post(
        "/api/sales",
        json={
            "items": [
                {
                    "express": {"name": "Ramo personalizado rojo", "unit_price": "450.00", "save_to_inventory": True},
                    "qty": 1,
                }
            ],
            "charge": {"method": "qr"},
        },
    )
    assert resp.status_code == 201
    body = resp.get_json()
    sale_id = body["sale"]["id"]
    new_product = Product.query.filter_by(name="Ramo personalizado rojo").first()
    try:
        assert new_product is not None
        assert new_product.stock == 0
        assert new_product.price_net == Decimal("387.93")
        item = body["sale"]["items"][0]
        assert item["product_id"] == new_product.id
        assert item["from_stock"] is False
        assert item["unit_price"] == "450.00"
    finally:
        _cleanup_sale(db_session, sale_id, extra_product_id=new_product.id if new_product else None)


def test_anticipo_exige_cliente(logged_in_client, db_session, fake_pey, product):
    before = Sale.query.count()
    resp = logged_in_client.post(
        "/api/sales",
        json={
            "payment_plan": "deposit",
            "deposit": {"type": "percent", "value": 30},
            "items": [{"product_id": product.id, "qty": 1, "made_to_order": True}],
            "charge": {"method": "push"},
        },
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "VALIDATION_ERROR"
    assert Sale.query.count() == before


def test_anticipo_con_cliente_crea_deposito(logged_in_client, db_session, fake_pey, product):
    resp = logged_in_client.post(
        "/api/sales",
        json={
            "payment_plan": "deposit",
            "deposit": {"type": "percent", "value": 30},
            "items": [{"product_id": product.id, "qty": 1, "made_to_order": True}],
            "customer": {"name": "Laura Pérez", "phone": "5512345678"},
            "charge": {"method": "push"},
        },
    )
    assert resp.status_code == 201
    body = resp.get_json()
    try:
        assert body["sale"]["payment_plan"] == "deposit"
        assert body["sale"]["deposit_amount"] == "105.00"  # 30% de 350.00
        assert body["sale"]["customer"]["phone"] == "5512345678"
        assert body["payment"]["kind"] == "deposit"
        assert len(fake_pey.push_calls) == 1
    finally:
        from app.models.customer import Customer

        customer = Customer.query.filter_by(phone="5512345678").first()
        _cleanup_sale(db_session, body["sale"]["id"], customer_id=customer.id if customer else None)


def test_pey_falla_no_deja_venta(logged_in_client, db_session, monkeypatch, product):
    def _falla(*args, **kwargs):
        raise PeyError("pey no disponible", status=503, retriable=True)

    monkeypatch.setattr(pey_client, "create_qr", _falla)

    before = Sale.query.count()
    resp = logged_in_client.post(
        "/api/sales",
        json={"items": [{"product_id": product.id, "qty": 1}], "charge": {"method": "qr"}},
    )
    assert resp.status_code == 503
    assert resp.get_json()["code"] == "PEY_UNAVAILABLE"
    assert Sale.query.count() == before


def test_num_ref_es_sale_id(logged_in_client, db_session, fake_pey, product):
    resp = logged_in_client.post(
        "/api/sales",
        json={"items": [{"product_id": product.id, "qty": 1}], "charge": {"method": "qr"}},
    )
    assert resp.status_code == 201
    sale_id = resp.get_json()["sale"]["id"]
    try:
        assert fake_pey.qr_calls[-1]["num_ref"] == sale_id
    finally:
        _cleanup_sale(db_session, sale_id)


def test_get_sale_404(logged_in_client):
    resp = logged_in_client.get("/api/sales/999999999")
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "NOT_FOUND"


def test_get_sale_devuelve_detalle(logged_in_client, db_session, fake_pey, product):
    create_resp = logged_in_client.post(
        "/api/sales",
        json={"items": [{"product_id": product.id, "qty": 1}], "charge": {"method": "manual"}},
    )
    sale_id = create_resp.get_json()["sale"]["id"]
    try:
        resp = logged_in_client.get(f"/api/sales/{sale_id}")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["id"] == sale_id
        assert len(body["items"]) == 1
        assert len(body["payments"]) == 1
        assert body["payments"][0]["status"] == "paid"
        assert body["status"] == "paid"
    finally:
        _cleanup_sale(db_session, sale_id)
