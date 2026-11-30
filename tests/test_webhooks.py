"""POST /api/webhooks/pey (D6, D8): firma sobre el cuerpo crudo e idempotencia."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.models import Alerta, Pago, WebhookEvento

from conftest import deposit_body, push_event, qr_event, signed_headers

URL = "/api/webhooks/pey"


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def _event(data, amount="700.00", tx="01TX", **extra):
    return qr_event(
        amount=amount, tx=tx, qr_id=data["payment"]["codi_qr_id"], sale_id=data["sale"]["id"],
        payment_id=data["payment"]["id"], **extra,
    )


@pytest.mark.parametrize(
    "headers",
    [
        {"webhook-id": "m1", "webhook-timestamp": "1", "webhook-signature": "v1,mala=="},
        {},
        signed_headers("{}", secret="whsec_b3RyYS1sbGF2ZS1kaXN0aW50YS1wYXJhLXBydWViYXM="),
        signed_headers("{}", timestamp=datetime.now(timezone.utc) - timedelta(minutes=10)),
        signed_headers('{"otro": 1}'),
    ],
    ids=["firma-mala", "sin-headers", "otro-secreto", "vieja", "cuerpo-alterado"],
)
def test_firma_invalida_401_y_no_guarda(app, client, headers):
    response = client.post(URL, data="{}", headers=headers)
    assert response.status_code == 401 and response.get_json()["code"] == "INVALID_SIGNATURE"
    assert _count(app, WebhookEvento) == 0


@pytest.mark.parametrize("secret", ["", "whsec_@@@"])
def test_sin_secreto_responde_503_para_que_pey_reintente(app, client, secret):
    app.config["PEY_WEBHOOK_SECRET"] = secret
    response = client.post(URL, data="{}", headers=signed_headers("{}"))
    assert response.status_code == 503 and _count(app, WebhookEvento) == 0


def test_la_firma_se_valida_sobre_el_cuerpo_crudo(client):
    body = '{ "type" :  "codi.ping",\n "nombre": "Ramón 🌹" }'
    response = client.post(URL, data=body.encode(), headers=signed_headers(body))
    assert response.status_code == 200 and response.get_json()["result"] == "ignored"


def test_webhook_no_revisa_origin(client):
    body = '{"type": "codi.ping"}'
    headers = {**signed_headers(body), "Origin": "https://otro.example"}
    response = client.post(URL, data=body, headers=headers)
    assert response.status_code == 200 and response.get_json()["result"] == "ignored"


def test_pago_marca_la_venta_como_pagada(app, admin, new_sale, send_webhook):
    data = new_sale()
    response = send_webhook(_event(data), msg_id="msg_ok")
    assert response.status_code == 200 and response.get_json() == {"result": "applied"}
    sale = admin.get(f"/api/sales/{data['sale']['id']}").get_json()
    assert sale["payment_status"] == "paid" and sale["balance"] == "0.00"
    payment = sale["payments"][0]
    assert payment["pey_transaction_id"] == "01TX" and payment["tracking_key"] == "0192191042"
    assert payment["paid_at"]
    with app.app_context():
        event = db.session.scalar(select(WebhookEvento))
        assert (event.resultado, event.ridpago) == ("Procesado", payment["id"])
        assert event.tipoevento == "codi.qr.payment_received" and event.procesadoen
        # La CLABE del pagador no se guarda completa.
        assert event.payload["metadata"]["clabe"] == "**************5713"
        assert "012180015826225713" not in json.dumps(event.payload)


def test_monto_distinto_marca_revisar(app, admin, new_sale, send_webhook):
    data = new_sale()
    assert send_webhook(_event(data, amount="699.99")).get_json()["result"] == "review"
    sale = admin.get(f"/api/sales/{data['sale']['id']}").get_json()
    assert sale["payment_status"] == "revisar" and sale["amount_paid"] == "0.00"
    with app.app_context():
        assert db.session.scalar(select(WebhookEvento.resultado)) == "Revisar"
        assert db.session.scalar(select(Alerta.tipoalerta)) == "PagoEnRevision"


def test_mismo_webhook_id_es_duplicado(app, new_sale, send_webhook):
    data = new_sale()
    first = send_webhook(_event(data), msg_id="msg_1")
    second = send_webhook(_event(data), msg_id="msg_1")
    assert first.get_json()["result"] == "applied"
    assert second.status_code == 200 and second.get_json()["result"] == "duplicate"
    assert _count(app, WebhookEvento) == 1 and _count(app, Alerta) == 1


def test_misma_transaccion_con_otro_webhook_id(app, admin, new_sale, send_webhook):
    data = new_sale(qty=2, **deposit_body())
    event = _event(data, amount="210.00")
    assert send_webhook(event, msg_id="a").get_json()["result"] == "applied"
    assert send_webhook(event, msg_id="b").get_json()["result"] == "duplicate"
    assert admin.get(f"/api/sales/{data['sale']['id']}").get_json()["amount_paid"] == "210.00"
    assert _count(app, Pago) == 1


def test_push_se_identifica_por_transaction_id(admin, new_sale, send_webhook, fake_pey):
    data = new_sale(qty=2, method="push", **deposit_body())
    event = push_event(amount="210.00", tx=fake_pey.push_calls[0]["id"], sale_id=data["sale"]["id"])
    event["metadata"]["externalMetadata"] = {}
    assert send_webhook(event).get_json()["result"] == "applied"
    sale = admin.get(f"/api/sales/{data['sale']['id']}").get_json()
    assert sale["payment_status"] == "partial"


def test_sin_coincidencia_responde_200_y_alerta(app, send_webhook):
    event = qr_event(amount="0.01", tx="solo", qr_id="desconocido", sale_id=None)
    assert send_webhook(event, msg_id="x1").get_json()["result"] == "unmatched"
    assert send_webhook(event, msg_id="x2").get_json()["result"] == "duplicate"
    assert _count(app, Alerta) == 1
    with app.app_context():
        assert db.session.scalars(
            select(WebhookEvento.resultado).order_by(WebhookEvento.ridevento)
        ).all() == ["SinPedido", "Duplicado"]


@pytest.mark.parametrize("event_type", ["codi.ping", "bank.account.updated", "payment_link.status_updated"])
def test_otros_eventos_se_guardan_y_se_ignoran(app, send_webhook, event_type):
    response = send_webhook({"type": event_type, "clabe": "012180015826225713"})
    assert response.get_json()["result"] == "ignored"
    with app.app_context():
        event = db.session.scalar(select(WebhookEvento))
        assert event.resultado is None and event.payload["clabe"].endswith("5713")
        assert event.payload["clabe"].startswith("*")


def test_evento_de_pago_ilegible_no_se_pierde(app, send_webhook):
    response = send_webhook({"type": "codi.qr.payment_received", "amount": "n/a"})
    assert response.status_code == 200 and response.get_json()["result"] == "error"
    assert _count(app, Alerta) == 1
    with app.app_context():
        assert db.session.scalar(select(WebhookEvento.resultado)) == "Error"


def test_cuerpo_que_no_es_json(app, client):
    body = "no soy json"
    response = client.post(URL, data=body, headers=signed_headers(body))
    assert response.status_code == 200 and response.get_json()["result"] == "error"


def test_error_transitorio_responde_500_y_permite_reintento(app, new_sale, send_webhook, monkeypatch):
    from app.blueprints import webhooks

    data = new_sale()
    real = webhooks.apply_payment_received

    def broken(notice):
        raise RuntimeError("base caída")

    monkeypatch.setattr(webhooks, "apply_payment_received", broken)
    assert send_webhook(_event(data), msg_id="retry").status_code == 500
    assert _count(app, WebhookEvento) == 0  # nada a medias
    monkeypatch.setattr(webhooks, "apply_payment_received", real)
    assert send_webhook(_event(data), msg_id="retry").get_json()["result"] == "applied"


def test_dos_entregas_simultaneas_no_duplican(app, new_sale, send_webhook):
    """Dos hilos con la misma transacción: solo se aplica una vez."""
    from concurrent.futures import ThreadPoolExecutor

    data = new_sale()
    event = _event(data)
    body = json.dumps(event)

    def deliver(msg_id):
        return app.test_client().post(URL, data=body, headers=signed_headers(body, msg_id=msg_id))

    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(deliver, ["h1", "h2", "h3", "h1", "h2", "h3"]))
    assert [r.status_code for r in responses] == [200] * 6
    assert sorted(r.get_json()["result"] for r in responses) == ["applied"] + ["duplicate"] * 5
    assert _count(app, Pago) == 1 and _count(app, Alerta) == 1
