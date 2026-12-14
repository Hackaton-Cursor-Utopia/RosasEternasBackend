"""Clientes: reutilización por teléfono, lista, edición, saldos y detalle."""

from __future__ import annotations

from sqlalchemy import select

from app.extensions import db
from app.models import Sujeto
from app.services.customers import get_or_create_by_phone, normalize_phone

from conftest import deposit_body


def test_reusa_cliente_por_telefono(app):
    with app.app_context():
        first = get_or_create_by_phone(name="Laura Pérez", phone="5512345601")
        db.session.commit()
        second = get_or_create_by_phone(name="Laura P.", phone="5512345601")
        db.session.commit()
        assert first.ridsujeto == second.ridsujeto and second.nombrecompleto == "Laura P."


def test_sin_sobrescribir(app):
    with app.app_context():
        get_or_create_by_phone(name="Original", phone="5512345602")
        same = get_or_create_by_phone(name="Intruso", phone="5512345602", email="x@y.z", overwrite=False)
        assert same.nombrecompleto == "Original" and same.email is None


def test_normaliza_telefono():
    assert normalize_phone("+52 55 1234 5678") == "5512345678"
    assert normalize_phone("525512345678") == normalize_phone("5215512345678") == "5512345678"
    assert normalize_phone("55-1234-567") is None and normalize_phone(None) is None


def test_lista_sin_mostrador_ni_usuarios(admin, new_sale):
    new_sale()  # cliente de mostrador
    new_sale(qty=1, **deposit_body())
    body = admin.get("/api/customers").get_json()
    assert body["total"] == 1 and body["items"][0]["phone"] == "5512345678"
    assert admin.get("/api/customers?q=laura").get_json()["total"] == 1
    assert admin.get("/api/customers?phone=5500000000").get_json()["total"] == 0


def test_editar_cliente_no_cambia_telefono(admin, new_sale):
    customer_id = new_sale(qty=1, **deposit_body())["sale"]["customer"]["id"]
    response = admin.put(
        f"/api/customers/{customer_id}", json={"name": "Actualizado", "notes": "nota", "phone": "5500000000"}
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert (body["name"], body["notes"], body["phone"]) == ("Actualizado", "nota", "5512345678")
    assert admin.put("/api/customers/999999", json={"name": "x"}).status_code == 404


def test_saldos_pendientes_y_liquidados(admin, new_sale):
    owes = new_sale(qty=2, method="manual", **deposit_body(phone="5511111111"))["sale"]
    settled = new_sale(qty=1, method="manual", **deposit_body(phone="5522222222"))["sale"]
    admin.post(f"/api/sales/{settled['id']}/payments", json={"method": "manual"})
    new_sale(qty=1, **deposit_body(phone="5533333333"))  # sin pagar: todavía no es deuda
    new_sale(qty=1, method="manual")  # mostrador liquidado: no aparece

    pending = admin.get("/api/customers/balances?status=pending").get_json()
    assert pending["summary"] == {"customers": 1, "balance": "490.00"}
    row = pending["items"][0]
    assert row["customer"]["phone"] == "5511111111" and row["open_sales"] == 1
    assert (row["total"], row["amount_paid"], row["balance"]) == ("700.00", "210.00", "490.00")
    assert row["last_payment_at"] and row["settled_at"] is None
    assert row["products"] == ["Ramo Café Toffee"] and row["status_label"] == "Anticipo pagado"

    done = admin.get("/api/customers/balances?status=settled").get_json()
    assert [r["customer"]["phone"] for r in done["items"]] == ["5522222222"]
    assert done["items"][0]["status_label"] == "Liquidado" and done["items"][0]["settled_at"]
    assert admin.get("/api/customers/balances?status=pending&q=5522").get_json()["items"] == []
    assert admin.get("/api/customers/balances?status=otro").status_code == 400
    assert owes["customer"]["id"] == row["customer"]["id"]


def test_libro_por_liquidar_coincide_con_cobrar_saldos(admin, new_sale):
    """El filtro "Por Liquidar" del libro (saldo > 0 con algo ya pagado) debe dar los
    mismos pedidos que los saldos por cobrar; un pedido sin pagar nada no es deuda."""
    owes = new_sale(qty=2, method="manual", **deposit_body(phone="5511111111"))["sale"]
    new_sale(qty=1, **deposit_body(phone="5533333333"))  # anticipo sin pagar: no existe para el taller
    paid = new_sale(qty=1, method="manual")["sale"]

    book = admin.get("/api/pedidos").get_json()
    por_liquidar = {o["folio"] for o in book if o["saldoRestante"] > 0 and o["montoPagado"] > 0}
    sin_pagar = [o for o in book if o["saldoRestante"] > 0 and o["montoPagado"] == 0]
    assert por_liquidar == {owes["folio"]} and len(sin_pagar) == 0 and paid["folio"] not in por_liquidar

    pending = admin.get("/api/customers/balances?status=pending").get_json()
    assert sum(r["open_sales"] for r in pending["items"]) == len(por_liquidar)


def test_canceladas_no_cuentan_en_saldo(admin, new_sale):
    sale = new_sale(qty=1, method="manual", **deposit_body())["sale"]
    admin.post(f"/api/sales/{sale['id']}/cancel", json={"reason": "x"})
    assert admin.get("/api/customers/balances?status=pending").get_json()["items"] == []
    detail = admin.get(f"/api/customers/{sale['customer']['id']}").get_json()
    assert detail["totals"] == {"total": "0.00", "amount_paid": "0.00", "balance": "0.00"}
    assert len(detail["sales"]) == 1 and detail["sales"][0]["status"] == "cancelled"


def test_detalle_de_cliente(app, admin, new_sale):
    sale = new_sale(qty=2, method="manual", **deposit_body())["sale"]
    body = admin.get(f"/api/customers/{sale['customer']['id']}").get_json()
    assert body["customer"]["name"] == "Laura Pérez"
    assert body["sales"][0]["id"] == sale["id"] and body["sales"][0]["last_payment_at"]
    assert body["payments"][0]["kind"] == "deposit" and body["payments"][0]["folio"] == sale["folio"]
    assert body["totals"]["balance"] == "490.00"
    with app.app_context():
        assert db.session.scalar(select(Sujeto).where(Sujeto.telefono == "5512345678"))
    assert admin.get("/api/customers/999999").status_code == 404
