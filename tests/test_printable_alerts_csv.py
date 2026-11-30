"""QR imprimible (D10), alertas (D3) y CSV de contabilidad."""

from __future__ import annotations

import csv
import io
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select

from app.extensions import db
from app.integrations.pey_client import PeyError
from app.models import Pago, Pedido, Producto, QRImprimible
from app.timeutil import to_local, utcnow

from conftest import deposit_body, paid_transaction, qr_event

QRS = "/api/printable-qrs"


def _create(admin, product_id, **body):
    return admin.post(QRS, json={"product_id": product_id, **body})


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def _pay(send_webhook, qr, tx, amount=None):
    event = qr_event(amount=amount or qr["amount"], tx=tx, qr_id=qr["codi_qr_id"])
    event["numRef"] = qr["num_ref"]
    return send_webhook(event, msg_id=tx)


def test_crear_qr_sin_vencimiento(admin, make_product, fake_pey):
    response = _create(admin, make_product(name="Ramo " + "muy largo " * 8))
    assert response.status_code == 201, response.get_json()
    qr = response.get_json()
    call = fake_pey.qr_calls[0]
    assert call["expiration_seconds"] == 0 and call["amount"] == Decimal("350.00")
    assert 9_000_000 <= call["num_ref"] <= 9_999_999 and qr["num_ref"] == str(call["num_ref"])
    assert len(call["concept"]) <= 40 and call["metadata"] == {"printableQrId": qr["id"]}
    assert qr["qr_string"] and qr["amount"] == "350.00" and qr["is_active"] is True


def test_reimprimir_reutiliza_el_qr_vigente(admin, make_product, fake_pey):
    product_id = make_product()
    first = _create(admin, product_id).get_json()
    again = _create(admin, product_id)
    assert again.status_code == 200 and again.get_json()["id"] == first["id"]
    forced = _create(admin, product_id, force_new=True)
    assert forced.status_code == 201 and forced.get_json()["id"] != first["id"]
    assert len(admin.get(QRS).get_json()["items"]) == 2 and len(fake_pey.qr_calls) == 2


def test_qr_de_producto_inactivo_o_inexistente(admin, make_product, fake_pey):
    assert _create(admin, make_product(activo=False)).status_code == 409
    assert _create(admin, 424242).status_code == 404


def test_si_pey_falla_no_queda_el_qr(app, admin, make_product, fake_pey):
    fake_pey.fail_create = PeyError("caído", retriable=True)
    assert _create(admin, make_product()).status_code == 503
    assert _count(app, QRImprimible) == 0


def test_cada_pago_crea_una_venta(app, admin, make_product, fake_pey, send_webhook):
    product_id = make_product(stock=5)
    qr = _create(admin, product_id).get_json()
    assert _pay(send_webhook, qr, "01P1").get_json()["result"] == "applied"
    assert _pay(send_webhook, qr, "01P2").get_json()["result"] == "applied"
    assert _pay(send_webhook, qr, "01P1").get_json()["result"] == "duplicate"
    sales = admin.get("/api/sales?channel=printed_qr").get_json()
    assert sales["total"] == 2 and sales["summary"]["amount_paid"] == "700.00"
    sale = admin.get(f"/api/sales/{sales['items'][0]['id']}").get_json()
    assert sale["status"] == "paid" and sale["payments"][0]["method"] == "printed_qr"
    assert sale["customer"]["walk_in"] is True and sale["items"][0]["stock_taken"] == 1
    with app.app_context():
        assert db.session.get(Producto, product_id).stock == 3
        assert db.session.scalars(select(Pago.codiqrid)).all() == [None, None]


def test_qr_imprimible_por_conciliacion(app, admin, make_product, fake_pey):
    from app.services.reconcile import reconcile

    qr = _create(admin, make_product()).get_json()
    fake_pey.by_qr[qr["codi_qr_id"]] = [paid_transaction(amount="350.00", tx="01CON")]
    with app.app_context():
        assert reconcile()["applied"] == 1
        assert reconcile()["applied"] == 0
    assert _count(app, Pedido) == 1


def test_qr_desactivado_se_registra_y_pide_revision(admin, make_product, fake_pey, send_webhook):
    qr = _create(admin, make_product()).get_json()
    assert admin.post(f"{QRS}/{qr['id']}/deactivate").get_json()["is_active"] is False
    assert _pay(send_webhook, qr, "01OFF").get_json()["result"] == "review"
    sale = admin.get("/api/sales?needs_review=true").get_json()["items"][0]
    assert sale["amount_paid"] == "350.00" and sale["payment_status"] == "revisar"


def test_qr_sin_stock_se_registra_y_pide_revision(app, admin, make_product, fake_pey, send_webhook):
    product_id = make_product(stock=0)
    qr = _create(admin, product_id).get_json()
    assert _pay(send_webhook, qr, "01NOSTOCK").get_json()["result"] == "review"
    with app.app_context():
        assert db.session.get(Producto, product_id).stock == 0


def test_qr_con_monto_distinto_no_cuenta(admin, make_product, fake_pey, send_webhook):
    qr = _create(admin, make_product()).get_json()
    assert _pay(send_webhook, qr, "01LESS", amount="1.00").get_json()["result"] == "review"
    sale = admin.get("/api/sales").get_json()["items"][0]
    assert sale["amount_paid"] == "0.00" and sale["total"] == "350.00"


def test_alertas_hasta_reconocerlas(admin, new_sale, send_webhook):
    data = new_sale()
    send_webhook(
        qr_event(amount="700.00", tx="01AL", qr_id=data["payment"]["codi_qr_id"], sale_id=data["sale"]["id"])
    )
    body = admin.get("/api/alerts?unacked=1").get_json()
    alert = body["items"][0]
    assert alert["kind"] == "payment_received" and alert["amount"] == "700.00"
    assert alert["sale_id"] == data["sale"]["id"] and alert["folio"] == data["sale"]["folio"]
    assert alert["title"] == "Recibiste $700.00" and body["server_time"].endswith("Z")
    assert admin.get("/api/alerts").get_json()["items"] == body["items"]  # sigue pendiente
    assert admin.post("/api/alerts/ack", json={"ids": [alert["id"]]}).status_code == 204
    assert admin.get("/api/alerts").get_json()["items"] == []
    assert len(admin.get("/api/alerts?unacked=0").get_json()["items"]) == 1
    assert admin.post("/api/alerts/ack", json={"ids": []}).status_code == 400


def _csv(response) -> list[dict]:
    assert response.status_code == 200, response.data
    assert response.headers["Content-Type"] == "text/csv; charset=utf-8"
    assert "attachment" in response.headers["Content-Disposition"]
    text = response.data.decode("utf-8")
    assert text.startswith("﻿")
    return list(csv.DictReader(io.StringIO(text[1:])))


def test_csv_por_pago(app, admin, new_sale, fake_pey):
    data = new_sale(qty=1, method="manual", payment_plan="deposit", deposit_amount="100.01",
                    customer={"name": "=HYPERLINK(\"x\")", "phone": "5512345678"})
    sale_id = data["sale"]["id"]
    admin.post(f"/api/sales/{sale_id}/payments", json={"method": "manual", "manual_method": "transfer",
                                                        "amount": "100.01"})
    admin.post(f"/api/sales/{sale_id}/payments", json={"method": "manual"})
    rows = _csv(admin.get("/api/sales/export.csv"))
    assert list(rows[0])[:10] == [
        "fecha", "folio", "tipo_cobro", "concepto", "subtotal", "iva", "total", "metodo",
        "id_transaccion", "estatus",
    ]
    assert [r["tipo_cobro"] for r in rows] == ["Anticipo", "Saldo", "Saldo"]
    assert [r["metodo"] for r in rows] == ["Efectivo", "Transferencia", "Efectivo"]
    assert sum(Decimal(r["total"]) for r in rows) == Decimal("350.00")
    assert sum(Decimal(r["iva"]) for r in rows) == Decimal("48.28")  # igual al IVA de la venta
    for row in rows:
        assert Decimal(row["subtotal"]) + Decimal(row["iva"]) == Decimal(row["total"])
        assert row["folio"] == data["sale"]["folio"] and row["estatus"] == "Pagado"
        assert row["cliente"].startswith("'=")  # sin fórmulas de Excel
    today = to_local(utcnow()).date()
    assert len(_csv(admin.get(f"/api/sales/export.csv?from={today}&to={today}"))) == 3
    assert admin.get("/api/sales/export.csv?from=2020-01-01&to=2020-01-31").data.count(b"\n") == 1
    assert _csv(admin.get("/api/sales/export.csv?channel=shop")) == []


def test_csv_marca_pagos_en_revision(admin, new_sale, send_webhook):
    data = new_sale()
    send_webhook(
        qr_event(amount="1.00", tx="01REV", qr_id=data["payment"]["codi_qr_id"], sale_id=data["sale"]["id"])
    )
    row = _csv(admin.get("/api/sales/export.csv"))[0]
    assert row["estatus"] == "EnRevision" and row["id_transaccion"] == "01REV"


def test_csv_fecha_local_del_pago(app, admin, new_sale):
    new_sale(method="manual")
    with app.app_context():
        db.session.scalar(select(Pago)).pagadoen = datetime(2026, 12, 2, 5, 30, tzinfo=timezone.utc)
        db.session.commit()
    rows = _csv(admin.get("/api/sales/export.csv?from=2026-12-01&to=2026-12-01"))
    assert [r["fecha"] for r in rows] == ["2026-12-01"]


def test_csv_por_venta(admin, new_sale):
    new_sale(method="manual", **deposit_body())
    row = _csv(admin.get("/api/sales/export.csv?by=sale"))[0]
    assert row["total"] == "700.00" and row["pagado"] == "210.00" and row["saldo"] == "490.00"
    assert row["estatus_pago"] == "partial" and row["canal"] == "pos"
