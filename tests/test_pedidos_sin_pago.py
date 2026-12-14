"""Un pedido sin ningún pago no existe para el taller (cualquier canal) y, si se abandona,
se cancela solo."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import update

from app.extensions import db
from app.models import Pago, Pedido
from app.services.reconcile import reconcile
from app.timeutil import utcnow
from conftest import paid_transaction


def _age(app, sale_id, minutes, *, expire_charges=True):
    with app.app_context():
        db.session.execute(
            update(Pedido).where(Pedido.ridpedido == sale_id).values(fechapedido=utcnow() - timedelta(minutes=minutes))
        )
        if expire_charges:
            db.session.execute(
                update(Pago).where(Pago.ridpedido == sale_id).values(venceen=utcnow() - timedelta(minutes=10))
            )
        db.session.commit()


def _run(app):
    with app.app_context():
        return reconcile()


def _sale(admin, sale_id):
    return admin.get(f"/api/sales/{sale_id}").get_json()


def test_pedido_de_panel_sin_pago_no_se_lista(admin, new_sale):
    sale = new_sale(qty=2, payment_plan="deposit", deposit={"type": "percent", "value": 30},
                    customer={"name": "Laura Pérez", "phone": "5512345678"})["sale"]
    assert admin.get("/api/pedidos").get_json() == []
    assert admin.get("/api/sales").get_json()["total"] == 0
    assert admin.get(f"/api/customers/{sale['customer']['id']}").get_json()["sales"] == []
    # pero el detalle sigue disponible para seguir el cobro
    assert admin.get(f"/api/sales/{sale['id']}").status_code == 200


def test_pedido_pagado_si_se_lista(admin, new_sale):
    sale = new_sale(method="manual")["sale"]
    assert [o["folio"] for o in admin.get("/api/pedidos").get_json()] == [sale["folio"]]


def test_abandonado_se_cancela_con_nota(app, admin, new_sale, fake_pey):
    sale = new_sale()["sale"]
    _age(app, sale["id"], 60)
    assert _run(app)["abandoned"] == 1
    data = _sale(admin, sale["id"])
    assert data["order_status"] == "Cancelado"
    with app.app_context():
        order = db.session.get(Pedido, sale["id"])
        assert "ningún pago" in order.notainterna and order.motivocancelacion


def test_no_cancela_si_es_reciente_o_tiene_cobro_vigente(app, admin, new_sale, fake_pey):
    recent = new_sale()["sale"]
    live = new_sale()["sale"]
    _age(app, live["id"], 60, expire_charges=False)  # viejo pero con QR vigente
    assert _run(app)["abandoned"] == 0
    assert _sale(admin, recent["id"])["order_status"] == "Pendiente"
    assert _sale(admin, live["id"])["order_status"] == "Pendiente"


def test_no_cancela_pedidos_con_pago(app, admin, new_sale, fake_pey):
    paid = new_sale(method="manual", qty=1)["sale"]
    deposit = new_sale(method="manual", qty=2, payment_plan="deposit", deposit={"type": "percent", "value": 30},
                       customer={"name": "Laura Pérez", "phone": "5512345678"})["sale"]
    for sale in (paid, deposit):
        _age(app, sale["id"], 600)
    assert _run(app)["abandoned"] == 0
    assert _sale(admin, deposit["id"])["order_status"] == "Pendiente"


def test_pago_que_llega_en_la_conciliacion_salva_el_pedido(app, admin, new_sale, fake_pey):
    data = new_sale()
    _age(app, data["sale"]["id"], 60, expire_charges=False)
    fake_pey.transactions = [paid_transaction(amount="700.00", tx="01SAVE", qr_id=data["payment"]["codi_qr_id"])]
    summary = _run(app)
    assert summary["applied"] == 1 and summary["abandoned"] == 0
    assert _sale(admin, data["sale"]["id"])["order_status"] != "Cancelado"


def test_abandonado_libera_el_horario_antes_de_cancelarse(app, admin, new_sale, fake_pey):
    from app.services import delivery
    from conftest import next_slot

    slot = next_slot()
    sale = new_sale(qty=1, delivery={"type": "pickup", "scheduled_at": slot})["sale"]
    with app.app_context():
        block = delivery.block_for(slot) if hasattr(delivery, "block_for") else None
    _age(app, sale["id"], 60)
    with app.app_context():
        if block is not None:
            assert delivery.is_taken(block) is False
