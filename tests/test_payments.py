"""Anticipos, saldos, aplicación de pagos, revisión y cancelación (D4, D6, 3.3)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.extensions import db
from app.integrations.pey_client import PaymentNotice
from app.models import Alerta, Pago, Pedido, Producto
from app.services.payments import apply_payment_received

from conftest import deposit_body


@pytest.fixture()
def pay(app):
    """Aplica un pago como si llegara de pey para el cobro dado."""

    def _pay(payment: dict, amount=None, tx: str | None = None, **overrides) -> str:
        values = dict(
            transaction_id=tx or f"tx-{payment['id']}",
            amount=Decimal(amount or payment["amount"]),
            date_paid=datetime.now(timezone.utc),
            tracking_key="track-1",
            num_ref=str(payment["sale_id"]),
            metadata={"saleId": str(payment["sale_id"]), "paymentId": str(payment["id"])},
            codi_qr_id=payment["codi_qr_id"],
        )
        values.update(overrides)
        with app.app_context():
            result = apply_payment_received(PaymentNotice(**values))
            db.session.commit()
            return result.outcome

    return _pay


def _sale(admin, sale_id) -> dict:
    return admin.get(f"/api/sales/{sale_id}").get_json()


def _charge(admin, sale_id, **body) -> dict:
    response = admin.post(f"/api/sales/{sale_id}/payments", json=body)
    assert response.status_code == 201, response.get_json()
    return response.get_json()["payment"]


def test_pago_exacto_marca_pagada(admin, new_sale, pay):
    data = new_sale()
    assert pay(data["payment"]) == "applied"
    sale = _sale(admin, data["sale"]["id"])
    assert (sale["status"], sale["payment_status"]) == ("paid", "paid")
    assert (sale["amount_paid"], sale["balance"]) == ("700.00", "0.00") and sale["settled_at"]
    payment = sale["payments"][0]
    assert payment["status"] == "paid" and payment["amount_received"] == "700.00"
    assert payment["tracking_key"] == "track-1" and payment["paid_at"]
    assert payment["qr_string"] is None


def test_anticipo_mas_saldo_igual_total(admin, new_sale, pay):
    data = new_sale(qty=2, **deposit_body())
    sale_id = data["sale"]["id"]
    assert data["payment"]["amount"] == "210.00"
    assert pay(data["payment"]) == "applied"
    partial = _sale(admin, sale_id)
    assert (partial["payment_status"], partial["amount_paid"], partial["balance"]) == ("partial", "210.00", "490.00")
    assert partial["status"] == "pending" and partial["settled_at"] is None

    balance = _charge(admin, sale_id)
    assert balance["kind"] == "balance" and balance["amount"] == "490.00"
    assert pay(balance) == "applied"
    final = _sale(admin, sale_id)
    assert (final["payment_status"], final["amount_paid"], final["balance"]) == ("paid", "700.00", "0.00")
    assert sum(Decimal(p["amount_received"]) for p in final["payments"]) == Decimal(final["total"])


def test_dos_pagos_parciales(admin, new_sale, pay):
    data = new_sale(qty=2, **deposit_body())
    sale_id = data["sale"]["id"]
    pay(data["payment"])
    partial = _charge(admin, sale_id, amount="100.00")
    assert pay(partial) == "applied"
    sale = _sale(admin, sale_id)
    assert (sale["amount_paid"], sale["balance"], sale["payment_status"]) == ("310.00", "390.00", "partial")
    last = _charge(admin, sale_id, method="push")
    assert last["amount"] == "390.00"
    assert pay(last, codi_qr_id=None, tx="pn-tx") == "applied"
    assert _sale(admin, sale_id)["payment_status"] == "paid"


def test_monto_mayor_al_saldo_409(admin, new_sale, fake_pey):
    data = new_sale(method="none")
    response = admin.post(f"/api/sales/{data['sale']['id']}/payments", json={"amount": "700.01"})
    assert response.status_code == 409
    body = response.get_json()
    assert body["code"] == "AMOUNT_EXCEEDS_BALANCE" and body["details"] == {"balance": "700.00"}
    assert fake_pey.qr_calls == []


def test_venta_liquidada_no_admite_cobros(admin, new_sale):
    data = new_sale(method="manual")
    response = admin.post(f"/api/sales/{data['sale']['id']}/payments", json={})
    assert response.status_code == 409 and response.get_json()["code"] == "SALE_NOT_PAYABLE"


def test_anticipo_posterior_exige_cliente(admin, new_sale):
    data = new_sale(method="none")  # cliente de mostrador
    response = admin.post(f"/api/sales/{data['sale']['id']}/payments", json={"amount": "100.00"})
    assert response.status_code == 400


def test_nuevo_cobro_cancela_el_anterior(admin, new_sale):
    data = new_sale()
    new = _charge(admin, data["sale"]["id"], force_new=True)
    payments = {p["id"]: p for p in _sale(admin, data["sale"]["id"])["payments"]}
    assert payments[data["payment"]["id"]]["status"] == "cancelled"
    assert payments[new["id"]]["status"] == "pending"


def test_cobro_reemplazado_que_igual_se_paga(admin, new_sale, pay):
    data = new_sale()
    new = _charge(admin, data["sale"]["id"], force_new=True)
    assert pay(data["payment"]) == "applied"
    # El segundo ya no cabe en el saldo.
    assert pay(new) == "review"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["amount_paid"] == "700.00" and sale["payment_status"] == "revisar"
    assert [p["review_reason"] for p in sale["payments"]] == [None, "exceeds_balance"]


def test_pago_si_pey_falla_no_toca_la_venta(admin, new_sale, fake_pey):
    from app.integrations.pey_client import PeyError

    data = new_sale()
    fake_pey.fail_create = PeyError("caído", status=500, retriable=True)
    url = f"/api/sales/{data['sale']['id']}/payments"
    assert admin.post(url, json={"force_new": True}).status_code == 503
    payments = _sale(admin, data["sale"]["id"])["payments"]
    assert [p["status"] for p in payments] == ["pending"]  # el anterior sigue vigente


def test_mismo_transaction_id_no_se_aplica_dos_veces(admin, new_sale, pay):
    data = new_sale()
    assert pay(data["payment"], tx="tx-1") == "applied"
    assert pay(data["payment"], tx="tx-1") == "duplicate"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["amount_paid"] == "700.00" and len(sale["payments"]) == 1


def test_qr_pagado_dos_veces(app, admin, new_sale, pay):
    data = new_sale()
    assert pay(data["payment"], tx="tx-a") == "applied"
    assert pay(data["payment"], tx="tx-b") == "review"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["amount_paid"] == "700.00" and sale["balance"] == "0.00"  # no se suma de más
    assert sale["payment_status"] == "revisar" and sale["needs_review"] is True
    first, second = sale["payments"]
    assert second["review_reason"] == "qr_paid_twice" and second["counted"] is False
    with app.app_context():
        rows = db.session.scalars(select(Pago).order_by(Pago.ridpago)).all()
        # ux_pagos_codiqrid: la fila nueva va con codiqrid nulo y el id en referenciapago.
        assert rows[0].codiqrid == first["codi_qr_id"]
        assert rows[1].codiqrid is None and rows[1].referenciapago == first["codi_qr_id"]
        assert rows[1].peytransactionid == "tx-b"
    # Un tercer pago del mismo QR también queda registrado.
    assert pay(data["payment"], tx="tx-c") == "review"
    assert len(_sale(admin, data["sale"]["id"])["payments"]) == 3


def test_monto_distinto_va_a_revision(admin, new_sale, pay):
    data = new_sale()
    assert pay(data["payment"], amount="300.00") == "review"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["amount_paid"] == "0.00" and sale["payment_status"] == "revisar"
    assert sale["payments"][0]["review_reason"] == "amount_mismatch"
    assert sale["stock_committed_at"] is None


def test_pago_de_mas(admin, new_sale, pay):
    data = new_sale()
    assert pay(data["payment"], amount="800.00") == "review"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["amount_paid"] == "0.00" and sale["balance"] == "700.00"
    payment_id = sale["payments"][0]["id"]
    response = admin.post(f"/api/payments/{payment_id}/review", json={"decision": "accept"})
    assert response.status_code == 409 and response.get_json()["code"] == "AMOUNT_EXCEEDS_BALANCE"


def test_aceptar_revision_cuenta_como_abono(admin, new_sale, pay):
    data = new_sale()
    pay(data["payment"], amount="300.00")
    url = f"/api/payments/{data['payment']['id']}/review"
    response = admin.post(url, json={"decision": "accept", "note": "ok con el cliente"})
    assert response.status_code == 200, response.get_json()
    sale = response.get_json()["sale"]
    assert (sale["amount_paid"], sale["balance"], sale["payment_status"]) == ("300.00", "400.00", "partial")
    assert sale["needs_review"] is False and sale["stock_committed_at"]
    again = admin.post(url, json={"decision": "reject"})
    assert again.status_code == 409 and again.get_json()["code"] == "INVALID_TRANSITION"


def test_rechazar_revision(admin, new_sale, pay):
    data = new_sale()
    pay(data["payment"], amount="300.00")
    response = admin.post(f"/api/payments/{data['payment']['id']}/review", json={"decision": "reject"})
    sale = response.get_json()["sale"]
    assert sale["amount_paid"] == "0.00" and sale["payment_status"] == "pending"
    assert response.get_json()["payment"]["review_resolution"] == "rejected"


def test_stock_se_descuenta_con_el_primer_pago_una_sola_vez(app, admin, new_sale, pay):
    data = new_sale(qty=2, stock=5, **deposit_body())
    pay(data["payment"])
    pay(_charge(admin, data["sale"]["id"]))
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 3
    assert _sale(admin, data["sale"]["id"])["items"][0]["stock_taken"] == 2


def test_sin_stock_al_pagar_cuenta_y_pide_revision(app, admin, new_sale, pay):
    first = new_sale(qty=1, stock=1)
    second = new_sale(qty=1, product_id=first["product_id"])
    assert pay(first["payment"]) == "applied"
    assert pay(second["payment"]) == "review"
    sale = _sale(admin, second["sale"]["id"])
    assert sale["amount_paid"] == "350.00" and sale["payment_status"] == "revisar"
    assert sale["payments"][0]["review_reason"] == "insufficient_stock"
    assert sale["payments"][0]["counted"] is True and sale["items"][0]["stock_taken"] == 0
    with app.app_context():
        assert db.session.get(Producto, first["product_id"]).stock == 0
    accepted = admin.post(f"/api/payments/{second['payment']['id']}/review", json={"decision": "accept"})
    assert accepted.get_json()["sale"]["payment_status"] == "paid"


def test_cancelar_con_anticipo_regresa_stock(app, admin, new_sale, pay):
    data = new_sale(qty=2, stock=5, **deposit_body())
    pay(data["payment"])
    balance = _charge(admin, data["sale"]["id"])
    response = admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "Ya no lo quiere"})
    assert response.status_code == 200, response.get_json()
    sale = response.get_json()
    assert sale["status"] == "cancelled" and sale["order_status"] == "Cancelado"
    assert sale["cancel_reason"] == "Ya no lo quiere" and sale["cancelled_at"]
    assert sale["amount_paid"] == "210.00"  # el dinero recibido se conserva como registro
    assert {p["id"]: p["status"] for p in sale["payments"]}[balance["id"]] == "cancelled"
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 5
    again = admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "otra"})
    assert again.status_code == 409 and again.get_json()["code"] == "INVALID_TRANSITION"
    assert admin.post(f"/api/sales/{data['sale']['id']}/payments", json={}).status_code == 409


def test_cancelar_exige_motivo(admin, new_sale):
    data = new_sale()
    assert admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={}).status_code == 400


def test_cancelar_sin_regresar_stock(app, admin, new_sale, pay):
    data = new_sale(qty=2, stock=5)
    pay(data["payment"])
    admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "x", "restock": False})
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 3


def test_entregada_no_regresa_stock_por_omision(app, admin, new_sale, pay):
    data = new_sale(qty=2, stock=5)
    pay(data["payment"])
    admin.patch(f"/api/sales/{data['sale']['id']}/status", json={"status": "entregado"})
    admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "devolución"})
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 3


def test_cancelar_regresa_solo_lo_apartado(app, admin, new_sale, pay):
    data = new_sale(qty=2, stock=2)
    with app.app_context():
        db.session.get(Producto, data["product_id"]).stock = 1
        db.session.commit()
    pay(data["payment"])
    admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "x"})
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 1


def test_pago_despues_de_cancelar(app, admin, new_sale, pay):
    data = new_sale()
    admin.post(f"/api/sales/{data['sale']['id']}/cancel", json={"reason": "x"})
    assert pay(data["payment"]) == "review"
    sale = _sale(admin, data["sale"]["id"])
    assert sale["status"] == "cancelled" and sale["amount_paid"] == "0.00"
    assert sale["payments"][0]["review_reason"] == "paid_after_cancel" and sale["needs_review"]
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 5
    url = f"/api/payments/{data['payment']['id']}/review"
    assert admin.post(url, json={"decision": "accept"}).status_code == 409
    assert admin.post(url, json={"decision": "reject"}).status_code == 200


def test_coincidencia_por_metadata_y_por_numref(admin, new_sale, pay):
    by_metadata = new_sale()
    assert pay(by_metadata["payment"], codi_qr_id=None, num_ref=None) == "applied"
    by_numref = new_sale()
    assert pay(by_numref["payment"], codi_qr_id=None, metadata={}) == "applied"


def test_metadata_que_no_corresponde_no_se_aplica(admin, new_sale, pay):
    one, other = new_sale(), new_sale(qty=1)
    outcome = pay(
        one["payment"], codi_qr_id=None, num_ref=None,
        metadata={"saleId": str(other["sale"]["id"]), "paymentId": str(one["payment"]["id"])},
    )
    assert outcome == "unmatched"


def test_pago_sin_coincidencia_alerta_una_sola_vez(app, pay, new_sale):
    data = new_sale()
    ghost = {**data["payment"], "id": 999999, "sale_id": 888888, "codi_qr_id": "no-existe"}
    assert pay(ghost, tx="huerfano") == "unmatched"
    with app.app_context():
        alert = db.session.scalar(select(Alerta))
        assert alert.tipoalerta == "PagoSinPedido" and alert.monto == Decimal("700.00")
        assert alert.ridpedido is None


def test_recompute_sales_repara_montos(app, admin, new_sale, pay):
    data = new_sale()
    pay(data["payment"])
    with app.app_context():
        order = db.session.get(Pedido, data["sale"]["id"])
        order.montopagado, order.saldo, order.estadopago = Decimal("0"), order.total, "pending"
        db.session.commit()
    result = app.test_cli_runner().invoke(args=["recompute-sales"])
    assert result.exit_code == 0, result.output
    assert _sale(admin, data["sale"]["id"])["payment_status"] == "paid"


def test_aceptar_revision_sin_stock_suficiente_avisa(app, admin, new_sale, pay):
    data = new_sale(qty=1, stock=1)
    pay(data["payment"], amount="300.00")
    with app.app_context():
        db.session.get(Producto, data["product_id"]).stock = 0
        db.session.commit()
    admin.post(f"/api/payments/{data['payment']['id']}/review", json={"decision": "accept"})
    with app.app_context():
        titles = db.session.scalars(select(Alerta.titulo)).all()
    assert "Falta stock" in titles


@pytest.mark.parametrize("keys", ["metadata", "numref"])
def test_una_transaccion_vieja_no_paga_un_cobro_nuevo(admin, new_sale, pay, keys):
    """Tras recrear la base los ids se repiten: sin el id del QR, la fecha manda."""
    data = new_sale()
    old = datetime.now(timezone.utc) - timedelta(days=2)
    extra = {} if keys == "metadata" else {"metadata": {}}
    assert pay(data["payment"], codi_qr_id=None, date_paid=old, **extra) == "unmatched"
    assert _sale(admin, data["sale"]["id"])["amount_paid"] == "0.00"


def test_metadata_con_otro_folio_no_se_aplica(new_sale, pay):
    data = new_sale()
    metadata = {
        "saleId": str(data["sale"]["id"]),
        "paymentId": str(data["payment"]["id"]),
        "folio": "DE-OTRA-BASE",
    }
    outcome = pay(data["payment"], codi_qr_id=None, num_ref=None, metadata=metadata)
    assert outcome == "unmatched"
