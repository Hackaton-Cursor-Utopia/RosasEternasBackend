"""Venta de vitrina con `immediate_delivery`: pasa a "Listo" en el servidor al liquidarse."""

from __future__ import annotations

from conftest import deposit_body, next_slot, paid_transaction, qr_event


def _sale(admin, sale_id):
    return admin.get(f"/api/sales/{sale_id}").get_json()


def _create(admin, make_product, **extra):
    body = {"items": [{"product_id": make_product(stock=10), "qty": 1}], "charge": {"method": "qr"}}
    body.update(extra)
    response = admin.post("/api/sales", json=body)
    assert response.status_code == 201, response.get_json()
    return response.get_json()


def test_webhook_deja_la_venta_en_listo_sin_la_pantalla_abierta(admin, make_product, fake_pey, send_webhook):
    data = _create(admin, make_product, immediate_delivery=True)
    assert data["sale"]["immediate_delivery"] is True and data["sale"]["order_status"] == "Pendiente"
    sale_id = data["sale"]["id"]
    event = qr_event(amount="350.00", tx="01VIT", qr_id=data["payment"]["codi_qr_id"], sale_id=sale_id)
    assert send_webhook(event).status_code == 200
    assert _sale(admin, sale_id)["order_status"] == "Listo"


def test_la_conciliacion_tambien_la_deja_en_listo(app, admin, make_product, fake_pey):
    from app.services.reconcile import reconcile

    data = _create(admin, make_product, immediate_delivery=True)
    fake_pey.transactions = [paid_transaction(amount="350.00", tx="01REC", qr_id=data["payment"]["codi_qr_id"])]
    with app.app_context():
        assert reconcile()["applied"] == 1
    assert _sale(admin, data["sale"]["id"])["order_status"] == "Listo"


def test_el_pago_manual_la_deja_en_listo_al_crearla(admin, make_product, fake_pey):
    data = _create(admin, make_product, immediate_delivery=True, charge={"method": "manual", "manual_method": "cash"})
    assert data["sale"]["order_status"] == "Listo"


def test_sin_la_marca_sigue_en_pendiente(admin, make_product, fake_pey, send_webhook):
    data = _create(admin, make_product)
    assert data["sale"]["immediate_delivery"] is False
    event = qr_event(amount="350.00", tx="01NO", qr_id=data["payment"]["codi_qr_id"], sale_id=data["sale"]["id"])
    send_webhook(event)
    sale = _sale(admin, data["sale"]["id"])
    assert sale["payment_status"] == "paid" and sale["order_status"] == "Pendiente"


def test_con_anticipo_pasa_a_listo_solo_al_liquidar_el_saldo(admin, make_product, fake_pey, send_webhook):
    data = _create(admin, make_product, immediate_delivery=True, **deposit_body(50))
    sale_id = data["sale"]["id"]
    deposit = data["payment"]
    send_webhook(qr_event(amount=deposit["amount"], tx="01DEP", qr_id=deposit["codi_qr_id"], sale_id=sale_id))
    sale = _sale(admin, sale_id)
    assert sale["payment_status"] == "partial" and sale["order_status"] == "Pendiente"
    rest = admin.post(f"/api/sales/{sale_id}/payments", json={"method": "manual", "manual_method": "cash"})
    assert rest.status_code == 201
    assert _sale(admin, sale_id)["order_status"] == "Listo"


def test_una_venta_cancelada_no_pasa_a_listo(admin, make_product, fake_pey, send_webhook):
    data = _create(admin, make_product, immediate_delivery=True)
    sale_id = data["sale"]["id"]
    assert admin.post(f"/api/sales/{sale_id}/cancel", json={"reason": "Se arrepintió"}).status_code == 200
    send_webhook(qr_event(amount="350.00", tx="01LATE", qr_id=data["payment"]["codi_qr_id"], sale_id=sale_id))
    assert _sale(admin, sale_id)["order_status"] == "Cancelado"


def test_la_tienda_publica_ignora_la_marca(client, admin, make_product, fake_pey):
    body = {"items": [{"product_id": make_product(), "qty": 1}], "customer": {"name": "Ana", "phone": "5598765432"},
            "immediate_delivery": True, "acepta_privacidad": True,
            "delivery": {"type": "pickup", "scheduled_at": next_slot()}}
    order = client.post("/api/shop/orders", json=body).get_json()
    assert admin.get(f"/api/sales/{order['order_number']}").get_json()["immediate_delivery"] is False
