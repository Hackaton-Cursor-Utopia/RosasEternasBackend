"""Conciliación (D9): aplica, vence y no vence a ciegas."""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.extensions import db
from app.integrations.pey_client import PeyError
from app.models import Alerta, Pago, WebhookEvento
from app.services.reconcile import LOCK_KEY, reconcile
from app.timeutil import utcnow

from conftest import deposit_body, paid_transaction


def _run(app) -> dict:
    with app.app_context():
        return reconcile()


def _expire_all(app) -> None:
    with app.app_context():
        db.session.execute(update(Pago).values(venceen=utcnow() - timedelta(minutes=5)))
        db.session.commit()


def _sale(admin, data) -> dict:
    return admin.get(f"/api/sales/{data['sale']['id']}").get_json()


def test_aplica_pagos_que_no_llegaron_por_webhook(app, admin, new_sale, fake_pey):
    data = new_sale()
    fake_pey.transactions = [
        paid_transaction(amount="700.00", tx="01REC", qr_id=data["payment"]["codi_qr_id"]),
        {**paid_transaction(amount="1.00", tx="pend", qr_id="x"), "status": "PENDING"},
    ]
    summary = _run(app)
    assert summary["applied"] == 1 and summary["errors"] == 0 and summary["list_ok"]
    assert _sale(admin, data)["payment_status"] == "paid"
    again = _run(app)
    assert again["applied"] == 0 and again["errors"] == 0


def test_webhook_y_conciliacion_no_duplican(app, admin, new_sale, fake_pey, send_webhook):
    from conftest import qr_event

    data = new_sale()
    qr_id = data["payment"]["codi_qr_id"]
    send_webhook(qr_event(amount="700.00", tx="01SAME", qr_id=qr_id, sale_id=data["sale"]["id"]))
    fake_pey.transactions = [paid_transaction(amount="700.00", tx="01SAME", qr_id=qr_id)]
    assert _run(app)["applied"] == 0
    assert len(_sale(admin, data)["payments"]) == 1


def test_vence_cobros_expirados(app, admin, new_sale, fake_pey):
    data = new_sale()
    _expire_all(app)
    assert _run(app)["expired"] == 1
    sale = _sale(admin, data)
    assert sale["status"] == "expired" and sale["payments"][0]["status"] == "expired"
    # Sin ningún pago, el pedido sigue sin existir para el taller (no sale en el libro).
    assert admin.get("/api/sales?status=expired").get_json()["total"] == 0
    # Se puede generar un cobro nuevo y la venta vuelve a pendiente.
    assert admin.post(f"/api/sales/{data['sale']['id']}/payments", json={}).status_code == 201
    assert _sale(admin, data)["status"] == "pending"


def test_no_vence_antes_del_margen(app, new_sale, fake_pey):
    new_sale()
    with app.app_context():
        db.session.execute(update(Pago).values(venceen=utcnow() - timedelta(seconds=60)))
        db.session.commit()
    assert _run(app)["expired"] == 0


def test_no_vence_si_el_listado_falla(app, admin, new_sale, fake_pey):
    data = new_sale()
    _expire_all(app)
    fake_pey.fail_list = PeyError("caído", status=503, retriable=True)
    summary = _run(app)
    assert summary["list_ok"] is False and summary["expired"] == 0
    assert _sale(admin, data)["payments"][0]["status"] == "pending"


def test_no_vence_si_no_puede_consultar_el_cobro(app, admin, new_sale, fake_pey):
    data = new_sale()
    _expire_all(app)
    fake_pey.fail_lookup = PeyError("caído", status=500, retriable=True)
    summary = _run(app)
    assert summary["expired"] == 0 and summary["errors"] == 1
    assert _sale(admin, data)["payments"][0]["status"] == "pending"


def test_antes_de_vencer_pregunta_por_el_qr(app, admin, new_sale, fake_pey):
    """Aunque el listado general no lo traiga, el pago del QR no se pierde."""
    data = new_sale()
    qr_id = data["payment"]["codi_qr_id"]
    fake_pey.by_qr[qr_id] = [paid_transaction(amount="700.00", tx="01QR", qr_id=None)]
    _expire_all(app)
    summary = _run(app)
    assert summary["applied"] == 1 and summary["expired"] == 0
    assert _sale(admin, data)["payment_status"] == "paid"


def test_antes_de_vencer_pregunta_por_el_push(app, admin, new_sale, fake_pey):
    data = new_sale(method="push", **deposit_body())
    push_id = fake_pey.push_calls[0]["id"]
    fake_pey.by_id[push_id] = paid_transaction(amount=data["payment"]["amount"], tx=push_id)
    _expire_all(app)
    assert _run(app)["applied"] == 1
    assert _sale(admin, data)["payment_status"] == "partial"


def test_push_sin_pago_vence(app, admin, new_sale, fake_pey):
    data = new_sale(method="push", **deposit_body())
    _expire_all(app)  # get_transaction responde 404
    assert _run(app)["expired"] == 1
    assert _sale(admin, data)["status"] == "expired"


def test_pago_tardio_de_un_cobro_vencido(app, admin, new_sale, fake_pey):
    data = new_sale()
    _expire_all(app)
    _run(app)
    fake_pey.transactions = [
        paid_transaction(amount="700.00", tx="01LATE", qr_id=data["payment"]["codi_qr_id"])
    ]
    assert _run(app)["applied"] == 1
    assert _sale(admin, data)["status"] == "paid"


def test_sin_pedido_alerta_una_sola_vez(app, fake_pey):
    fake_pey.transactions = [paid_transaction(amount="0.01", tx="01GHOST", qr_id="nadie")]
    assert _run(app)["unmatched"] == 1
    _run(app)
    with app.app_context():
        assert db.session.scalar(select(func.count()).select_from(Alerta)) == 1
        assert db.session.scalar(select(WebhookEvento.webhookid)) == "conciliacion:01GHOST"


def test_transaccion_mal_formada_no_detiene_las_demas(app, new_sale, fake_pey):
    data = new_sale()
    fake_pey.transactions = [
        {"status": "PAID"},
        "basura",
        paid_transaction(amount="700.00", tx="01OK", qr_id=data["payment"]["codi_qr_id"]),
    ]
    summary = _run(app)
    assert summary["applied"] == 1 and summary["errors"] == 2


def test_candado_evita_doble_ejecucion(app, new_sale, fake_pey):
    with app.app_context():
        with db.engine.connect() as other:
            other.scalar(select(func.pg_advisory_lock(LOCK_KEY)))
            assert reconcile()["skipped_lock"] is True
            other.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))
        assert reconcile()["skipped_lock"] is False


@pytest.mark.parametrize("token", [None, "", "otro"])
def test_endpoint_interno_exige_token(client, token):
    headers = {} if token is None else {"X-Internal-Token": token}
    assert client.post("/api/internal/reconcile", headers=headers).status_code == 401


def test_endpoint_interno_sin_token_configurado(app, client):
    app.config["INTERNAL_TOKEN"] = ""
    response = client.post("/api/internal/reconcile", headers={"X-Internal-Token": ""})
    assert response.status_code == 401


def test_endpoint_interno_concilia(app, client, fake_pey):
    response = client.post(
        "/api/internal/reconcile", headers={"X-Internal-Token": app.config["INTERNAL_TOKEN"]}
    )
    assert response.status_code == 200 and response.get_json()["list_ok"] is True


def test_cli_reconcile(app, fake_pey):
    result = app.test_cli_runner().invoke(args=["reconcile"])
    assert result.exit_code == 0 and "applied: 0" in result.output


def test_scheduler_programa_la_conciliacion(app, fake_pey):
    from app.scheduler import init_scheduler, run_reconcile_job

    app.config["RECONCILE_EVERY_MIN"] = 2
    scheduler = init_scheduler(app)
    try:
        job = scheduler.get_job("reconcile")
        assert job.max_instances == 1 and job.trigger.interval == timedelta(minutes=2)
        run_reconcile_job(app)
    finally:
        scheduler.shutdown(wait=False)


def test_create_app_no_arranca_el_scheduler(app):
    assert "scheduler" not in app.extensions


def test_qr_que_pey_no_reconoce_se_vence(app, admin, new_sale, fake_pey):
    data = new_sale()
    _expire_all(app)
    fake_pey.fail_lookup = PeyError("pey respondió 404.", status=404)
    assert _run(app)["expired"] == 1
    assert _sale(admin, data)["status"] == "expired"
