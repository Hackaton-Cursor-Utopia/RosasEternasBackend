"""Paso 1.4: POST /api/webhooks/pey (D8, 4.8). Solo guarda, todavía no aplica pagos."""

from __future__ import annotations

import json
from datetime import datetime, timezone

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
    secret = app.config["PEY_WEBHOOK_SECRET"]
    body = json.dumps(
        {
            "type": "codi.qr.payment_received",
            "data": {"transactionId": "txn_smoke_1", "amount": "0.01", "numRef": "1", "metadata": {"saleId": 1}},
        }
    )
    headers = firmar_webhook(secret, body)
    headers["Content-Type"] = "application/json"

    try:
        resp = client.post("/api/webhooks/pey", data=body, headers=headers)
        assert resp.status_code == 200
        assert resp.get_json()["result"] == "ignored"

        event = WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).one()
        assert event.event_type == "codi.qr.payment_received"
        assert event.payload["body"]["data"]["transactionId"] == "txn_smoke_1"
        assert event.payload["headers"]["webhook-id"] == headers["webhook-id"]
    finally:
        WebhookEvent.query.filter_by(webhook_id=headers["webhook-id"]).delete()
        db_session.commit()


def test_webhook_duplicado_no_duplica(app, client, db_session, firmar_webhook):
    secret = app.config["PEY_WEBHOOK_SECRET"]
    body = json.dumps({"type": "codi.qr.payment_received", "data": {"transactionId": "txn_smoke_2"}})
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
