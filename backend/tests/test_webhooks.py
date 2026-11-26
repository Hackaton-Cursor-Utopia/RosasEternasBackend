"""POST /api/webhooks/pey (D8, 4.8, paso 1.4) y su enganche con apply_payment_received (paso 2.6)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from decimal import Decimal

from app.models.payment import Payment
from app.models.webhook_event import WebhookEvent


def test_webhook_firma_invalida_401(client):
    body = json.dumps({"type": "codi.qr.payment_received", "data": {}})
    resp = client.post(
        "/api/webhooks/pey",
        data=body,
        headers={
            "Content-Type": "application/json",
            "webhook-id": "msg_firma_invalida",
            "webhook-timestamp": str(int(datetime.now(timezone.utc).timestamp())),
            "webhook-signature": "v1,firmaQueNoCorresponde==",
        },
    )
    assert resp.status_code == 401
    body_json = resp.get_json()
    assert body_json["code"] == "INVALID_SIGNATURE"


def test_webhook_valido_guarda_payload(app, client, db_session, firmar_webhook):
    """Paso 1.4: un evento que no es de pago se guarda, pero no se procesa."""
    secret = app.config["PEY_WEBHOOK_SECRET"]
    body = json.dumps({"type": "codi.ping", "data": {"transactionId": "txn_smoke_1"}})
    headers = firmar_webhook(secret, body)
    headers["Content-Type"] = "application/json"

    try:
        resp = client.post("/api/webhooks/pey", data=body, headers=headers)
        assert resp.status_code == 200
        assert resp.get_json()["result"] == "ignored"

        event = WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).one()
        assert event.event_type == "codi.ping"
        assert event.payload["body"]["data"]["transactionId"] == "txn_smoke_1"
        assert event.payload["headers"]["webhook-id"] == headers["webhook-id"]
        assert event.outcome == "ignored"
    finally:
        WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).delete()
        db_session.commit()


def test_webhook_duplicado_no_duplica(app, client, db_session, firmar_webhook):
    """Paso 1.4: mismo webhook-id dos veces -> la segunda es 'duplicate' (idempotencia de webhook_events)."""
    secret = app.config["PEY_WEBHOOK_SECRET"]
    body = json.dumps({"type": "codi.ping", "data": {"transactionId": "txn_smoke_2"}})
    headers = firmar_webhook(secret, body)
    headers["Content-Type"] = "application/json"

    try:
        first = client.post("/api/webhooks/pey", data=body, headers=headers)
        assert first.get_json()["result"] == "ignored"

        second = client.post("/api/webhooks/pey", data=body, headers=headers)
        assert second.status_code == 200
        assert second.get_json()["result"] == "duplicate"

        count = WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).count()
        assert count == 1
    finally:
        WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).delete()
        db_session.commit()


def _payment_webhook_body(sale, payment, *, amount: str, transaction_id: str) -> str:
    return json.dumps(
        {
            "type": "codi.qr.payment_received",
            "data": {
                "transactionId": transaction_id,
                "amount": amount,
                "numRef": str(sale.id),
                "metadata": {"saleId": sale.id, "paymentId": payment.id},
                "datePaid": datetime.now(timezone.utc).isoformat(),
                "qrId": payment.codi_qr_id,
            },
        }
    )


def test_webhook_marca_pagada(app, client, db_session, firmar_webhook, sale_factory):
    """Paso 2.6: un webhook válido con el monto exacto marca la venta como pagada."""
    sale, payment, _ = sale_factory(total=Decimal("350.00"))
    secret = app.config["PEY_WEBHOOK_SECRET"]
    body = _payment_webhook_body(sale, payment, amount="350.00", transaction_id=f"txn_{sale.id}_ok")
    headers = firmar_webhook(secret, body)
    headers["Content-Type"] = "application/json"

    resp = client.post("/api/webhooks/pey", data=body, headers=headers)
    assert resp.status_code == 200
    assert resp.get_json()["result"] == "applied"

    db_session.refresh(sale)
    db_session.refresh(payment)
    assert payment.status == "paid"
    assert payment.review_reason is None
    assert sale.payment_status == "paid"
    assert sale.status == "paid"
    assert sale.amount_paid == Decimal("350.00")
    assert sale.balance == Decimal("0.00")


def test_webhook_duplicado_idempotente(app, client, db_session, firmar_webhook, sale_factory):
    """Paso 2.6: la misma transacción de pey, en dos entregas de webhook distintas
    (webhook-id distinto cada vez, como si pey reintentara con otro mensaje),
    no se aplica dos veces."""
    sale, payment, _ = sale_factory(total=Decimal("350.00"))
    secret = app.config["PEY_WEBHOOK_SECRET"]
    transaction_id = f"txn_{sale.id}_dup"
    body = _payment_webhook_body(sale, payment, amount="350.00", transaction_id=transaction_id)

    first_headers = firmar_webhook(secret, body)
    first_headers["Content-Type"] = "application/json"
    first = client.post("/api/webhooks/pey", data=body, headers=first_headers)
    assert first.get_json()["result"] == "applied"

    second_headers = firmar_webhook(secret, body)  # webhook-id nuevo, mismo transactionId
    second_headers["Content-Type"] = "application/json"
    second = client.post("/api/webhooks/pey", data=body, headers=second_headers)
    assert second.status_code == 200
    assert second.get_json()["result"] == "duplicate"

    count = Payment.query.filter_by(pey_transaction_id=transaction_id).count()
    assert count == 1
    db_session.refresh(sale)
    assert sale.amount_paid == Decimal("350.00")  # no se duplicó el abono
