"""Cobro automático del saldo (push CoDi) al entregar un pedido de la tienda."""

from __future__ import annotations

import os
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import update

from app.extensions import db
from app.integrations import pey_client
from app.models import Pedido
from conftest import deposit_body, next_slot, qr_event

ORDERS = "/api/shop/orders"
CUSTOMER = {"name": "Ana López", "phone": "5598765432"}


@pytest.fixture()
def deposit_config(app):
    app.config["SHOP_ALLOW_DEPOSIT"] = True


def _shop_deposit(client, send_webhook, fake_pey, make_product, *, plan="deposit"):
    """Pedido de la tienda ($350) con el anticipo (o el total) ya pagado por webhook."""
    response = client.post(
        ORDERS,
        json={
            "items": [{"product_id": make_product(), "qty": 1}],
            "customer": CUSTOMER,
            "payment_plan": plan,
            "acepta_privacidad": True,
            "delivery": {"type": "pickup", "scheduled_at": next_slot()},
        },
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    paid = Decimal(body["payment"]["amount"])
    send_webhook(qr_event(amount=paid, tx=f"01TX{plan}", qr_id=fake_pey.qr_calls[-1]["id"]))
    return body


def _code(client, body) -> str:
    """El código que ve el cliente en su página de estado una vez que pagó."""
    return client.get(f"{ORDERS}/{body['order_token']}").get_json()["delivery_code"]


def test_anticipo_permitido_por_omision():
    """Sin la variable (y sin leer ningún .env) la tienda admite anticipo."""
    code = (
        "import dotenv; dotenv.load_dotenv = lambda *a, **k: None\n"
        "from app.config import Config, TestConfig\n"
        "print(Config.SHOP_ALLOW_DEPOSIT, TestConfig.SHOP_ALLOW_DEPOSIT)"
    )
    env = {k: v for k, v in os.environ.items() if k != "SHOP_ALLOW_DEPOSIT"}
    out = subprocess.run(
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert out.stdout.split() == ["True", "False"]


def test_estado_publico_incluye_plan_de_pago(client, send_webhook, fake_pey, make_product, deposit_config):
    body = _shop_deposit(client, send_webhook, fake_pey, make_product)
    status = client.get(f"{ORDERS}/{body['order_token']}").get_json()
    assert status["payment_plan"] == "deposit" and status["balance"] == "175.00"


def test_entregar_pedido_con_anticipo_manda_push_del_saldo(
    client, admin, send_webhook, fake_pey, make_product, deposit_config
):
    body = _shop_deposit(client, send_webhook, fake_pey, make_product)
    response = admin.patch(f"/api/pedidos/{body['folio']}/estado", json={"estado": "entregado", "codigoEntrega": _code(client, body)})
    assert response.status_code == 200
    charge = response.get_json()["cobroSaldo"]
    assert charge["enviado"] is True and charge["monto"] == 175
    assert "$175.00" in charge["mensaje"] and "terminación 5432" in charge["mensaje"]
    assert len(fake_pey.push_calls) == 1
    push = fake_pey.push_calls[0]
    assert push["amount"] == Decimal("175.00") and push["phone"] == CUSTOMER["phone"]
    # Entregado es final: repetirlo no manda otro cobro.
    again = admin.patch(f"/api/pedidos/{body['folio']}/estado", json={"estado": "entregado", "codigoEntrega": _code(client, body)})
    assert again.status_code == 409 and len(fake_pey.push_calls) == 1


def test_api_sales_status_informa_balance_charge(
    app, client, admin, send_webhook, fake_pey, make_product, deposit_config
):
    body = _shop_deposit(client, send_webhook, fake_pey, make_product)
    response = admin.patch(f"/api/sales/{body['order_number']}/status", json={"status": "entregado", "delivery_code": _code(client, body)})
    assert response.status_code == 200
    data = response.get_json()
    assert data["order_status"] == "Entregado" and data["id"] == body["order_number"]
    assert data["balance_charge"]["sent"] is True and data["balance_charge"]["amount"] == "175.00"
    other = admin.patch(f"/api/sales/{body['order_number']}/status", json={"status": "listo"})
    assert other.status_code == 409 and other.get_json()["code"] == "INVALID_TRANSITION"


def test_sin_push_si_ya_esta_pagado(client, admin, send_webhook, fake_pey, make_product, deposit_config):
    body = _shop_deposit(client, send_webhook, fake_pey, make_product, plan="full")
    response = admin.patch(f"/api/pedidos/{body['folio']}/estado", json={"estado": "entregado", "codigoEntrega": _code(client, body)})
    assert response.get_json()["cobroSaldo"] is None and fake_pey.push_calls == []


@pytest.mark.parametrize("canal", ["PuntoVenta", "Express"])
def test_push_del_saldo_tambien_en_pedidos_de_panel(app, admin, new_sale, fake_pey, canal):
    sale = new_sale(qty=2, method="manual", **deposit_body())["sale"]
    with app.app_context():
        db.session.execute(update(Pedido).where(Pedido.ridpedido == sale["id"]).values(canal=canal))
        db.session.commit()
    response = admin.patch(f"/api/pedidos/{sale['folio']}/estado", json={"estado": "entregado"})
    assert response.status_code == 200 and response.get_json()["cobroSaldo"]["enviado"] is True
    assert len(fake_pey.push_calls) == 2 or len(fake_pey.push_calls) == 1


def test_sin_push_en_panel_si_no_hay_telefono_real(admin, make_product, fake_pey):
    body = {"items": [{"product_id": make_product(stock=5), "qty": 1}], "charge": {"method": "manual", "manual_method": "cash"},
            **deposit_body()}
    body.pop("customer", None)
    # Sin cliente no hay anticipo posible: queda cobrada completa y no hay saldo.
    body.pop("payment_plan", None); body.pop("deposit_amount", None); body.pop("deposit", None)
    sale = admin.post("/api/sales", json=body).get_json()["sale"]
    response = admin.patch(f"/api/pedidos/{sale['folio']}/estado", json={"estado": "entregado"})
    assert response.get_json()["cobroSaldo"] is None and fake_pey.push_calls == []


def test_si_el_cobro_falla_la_entrega_queda(
    client, admin, send_webhook, fake_pey, make_product, deposit_config
):
    body = _shop_deposit(client, send_webhook, fake_pey, make_product)
    fake_pey.fail_create = pey_client.PeyError("pey caído", status=503, retriable=True)
    response = admin.patch(f"/api/pedidos/{body['folio']}/estado", json={"estado": "entregado", "codigoEntrega": _code(client, body)})
    assert response.status_code == 200
    data = response.get_json()
    assert data["cobroSaldo"]["enviado"] is False and data["cobroSaldo"]["monto"] == 175
    assert "No se pudo enviar el cobro del saldo" in data["cobroSaldo"]["mensaje"]
    assert "Cobrar saldos" in data["cobroSaldo"]["mensaje"]
    sale = admin.get(f"/api/sales/{body['order_number']}").get_json()
    assert sale["order_status"] == "Entregado" and sale["balance"] == "175.00"
