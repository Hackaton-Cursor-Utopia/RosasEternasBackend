"""Paso 2.4: get_or_create_by_phone, GET /api/customers, PUT (4.1 #10, #13)."""

from __future__ import annotations

from app.models.customer import Customer
from app.services.customers import get_or_create_by_phone


def test_reusa_cliente_por_telefono(db_session):
    first = get_or_create_by_phone(name="Laura Pérez", phone="5512345601")
    db_session.commit()
    try:
        second = get_or_create_by_phone(name="Laura P.", phone="5512345601")
        db_session.commit()

        assert first.id == second.id
        assert second.name == "Laura P."  # es el POS de Miguel: se actualiza el nombre (4.3)
        assert Customer.query.filter_by(phone="5512345601").count() == 1
    finally:
        Customer.query.filter_by(phone="5512345601").delete()
        db_session.commit()


def test_telefono_10_digitos(logged_in_client, db_session, product):
    resp = logged_in_client.post(
        "/api/sales",
        json={
            "payment_plan": "deposit",
            "deposit": {"type": "percent", "value": 30},
            "items": [{"product_id": product.id, "qty": 1, "made_to_order": True}],
            "customer": {"name": "Laura", "phone": "12345"},
            "charge": {"method": "push"},
        },
    )
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "VALIDATION_ERROR"


def test_list_customers(logged_in_client, db_session):
    customer = Customer(name="Cliente de prueba", phone="5500000101")
    db_session.add(customer)
    db_session.flush()
    try:
        resp = logged_in_client.get("/api/customers", query_string={"phone": "5500000101"})
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["total"] == 1
        assert body["items"][0]["phone"] == "5500000101"
    finally:
        Customer.query.filter_by(id=customer.id).delete()
        db_session.commit()


def test_put_customer_no_edita_telefono(logged_in_client, db_session):
    customer = Customer(name="Original", phone="5500000102")
    db_session.add(customer)
    db_session.flush()
    try:
        resp = logged_in_client.put(
            f"/api/customers/{customer.id}", json={"name": "Actualizado", "notes": "nota de prueba"}
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["name"] == "Actualizado"
        assert body["notes"] == "nota de prueba"
        assert body["phone"] == "5500000102"  # el teléfono no se edita en v0
    finally:
        Customer.query.filter_by(id=customer.id).delete()
        db_session.commit()


def test_put_customer_404(logged_in_client):
    resp = logged_in_client.put("/api/customers/999999999", json={"name": "x"})
    assert resp.status_code == 404
    assert resp.get_json()["code"] == "NOT_FOUND"
