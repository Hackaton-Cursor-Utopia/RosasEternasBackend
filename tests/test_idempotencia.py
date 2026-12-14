"""Idempotency-Key: un doble envío (QR, pago manual, tienda) no crea nada dos veces."""

from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app.extensions import db, limiter
from app.integrations.pey_client import PeyError
from app.models import ClaveIdempotencia, Pago, Pedido, QRImprimible

from conftest import ADMIN_PASSWORD, deposit_body, next_slot

ORIGIN = {"Origin": "https://app.rosaseternas.test"}


def key() -> dict:
    return {"Idempotency-Key": str(uuid.uuid4())}


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def _body(product_id: int, **extra) -> dict:
    body = {"items": [{"product_id": product_id, "qty": 2}], "charge": {"method": "qr"}}
    body.update(extra)
    return body


def test_doble_envio_con_qr_crea_una_sola_venta(app, admin, make_product, fake_pey):
    body, headers = _body(make_product()), key()
    first = admin.post("/api/sales", json=body, headers=headers)
    again = admin.post("/api/sales", json=body, headers=headers)
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.get_json() == first.get_json()  # mismo folio, mismo QR y mismo order_token
    assert again.headers["Idempotent-Replayed"] == "true" and "Idempotent-Replayed" not in first.headers
    assert _count(app, Pedido) == 1 and _count(app, Pago) == 1 and len(fake_pey.qr_calls) == 1


def test_sin_cabecera_se_comporta_como_antes(app, admin, make_product, fake_pey):
    body = _body(make_product())
    assert admin.post("/api/sales", json=body).status_code == 201
    assert admin.post("/api/sales", json=body).status_code == 201
    assert _count(app, Pedido) == 2 and len(fake_pey.qr_calls) == 2


def test_misma_clave_con_cuerpo_distinto_da_422(app, admin, make_product, fake_pey):
    product_id, headers = make_product(), key()
    assert admin.post("/api/sales", json=_body(product_id), headers=headers).status_code == 201
    other = _body(product_id)
    other["items"][0]["qty"] = 1
    response = admin.post("/api/sales", json=other, headers=headers)
    assert response.status_code == 422 and response.get_json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert _count(app, Pedido) == 1 and len(fake_pey.qr_calls) == 1


def test_misma_clave_en_otra_ruta_da_422(app, admin, new_sale, fake_pey):
    sale = new_sale(charge={"method": "none"})
    headers = key()
    sale_id = sale["sale"]["id"]
    first = admin.post(f"/api/sales/{sale_id}/payments", json={"method": "qr"}, headers=headers)
    assert first.status_code == 201
    other = admin.post("/api/sales", json={"items": [{"express": {"name": "Otro", "unit_price": "100"}}]}, headers=headers)
    assert other.status_code == 422 and other.get_json()["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_clave_con_formato_invalido_da_400(admin, make_product, fake_pey):
    response = admin.post("/api/sales", json=_body(make_product()), headers={"Idempotency-Key": "x y"})
    assert response.status_code == 400 and response.get_json()["code"] == "VALIDATION_ERROR"


def test_un_error_no_se_guarda_y_la_clave_se_puede_reintentar(app, admin, make_product, fake_pey):
    body, headers = _body(make_product()), key()
    fake_pey.fail_create = PeyError("pey no responde", status=503, retriable=True)
    assert admin.post("/api/sales", json=body, headers=headers).status_code == 503
    fake_pey.fail_create = None
    ok = admin.post("/api/sales", json=body, headers=headers)
    assert ok.status_code == 201 and _count(app, Pedido) == 1
    assert _count(app, ClaveIdempotencia) == 1


def test_dos_clics_en_pago_manual_registran_un_solo_pago(app, admin, new_sale, fake_pey):
    sale = new_sale(charge={"method": "none"}, **deposit_body())
    path = f"/api/sales/{sale['sale']['id']}/payments"
    body = {"method": "manual", "manual_method": "cash", "amount": "100.00"}
    headers = key()
    first = admin.post(path, json=body, headers=headers)
    again = admin.post(path, json=body, headers=headers)
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.get_json() == first.get_json()
    assert _count(app, Pago) == 1
    assert admin.get(f"/api/sales/{sale['sale']['id']}").get_json()["amount_paid"] == "100.00"
    # Sin clave, cada clic es un pago nuevo (compatibilidad).
    admin.post(path, json=body)
    assert _count(app, Pago) == 2


def test_liquidar_dos_veces_con_la_misma_clave(app, admin, new_sale, fake_pey):
    sale = new_sale(charge={"method": "none"})
    path = f"/api/pedidos/{sale['sale']['folio']}/liquidar"
    headers = key()
    first = admin.post(path, json={"metodo": "efectivo"}, headers=headers)
    again = admin.post(path, json={"metodo": "efectivo"}, headers=headers)
    assert first.status_code == again.status_code == 200
    assert first.get_json()["paymentId"] is not None and again.get_json() == first.get_json()
    assert _count(app, Pago) == 1


def test_solicitar_qr_heredado_con_clave(app, admin, new_sale, fake_pey):
    sale = new_sale(charge={"method": "none"})
    headers = key()
    body = {"folio": sale["sale"]["folio"]}
    one = admin.post("/api/pagos/solicitar-qr", json=body, headers=headers)
    two = admin.post("/api/pagos/solicitar-qr", json=body, headers=headers)
    assert one.status_code == two.status_code == 200 and two.get_json() == one.get_json()
    assert len(fake_pey.qr_calls) == 1


def test_qr_imprimible_con_clave(app, admin, make_product, fake_pey):
    product_id, headers = make_product(), key()
    one = admin.post("/api/printable-qrs", json={"product_id": product_id, "force_new": True}, headers=headers)
    two = admin.post("/api/printable-qrs", json={"product_id": product_id, "force_new": True}, headers=headers)
    assert one.status_code == two.status_code == 201 and two.get_json() == one.get_json()
    assert _count(app, QRImprimible) == 1 and len(fake_pey.qr_calls) == 1


def test_pedido_de_la_tienda_con_clave(app, client, make_product, fake_pey):
    body = {"items": [{"product_id": make_product(), "qty": 1}], "customer": {"name": "Ana", "phone": "5598765432"},
            "acepta_privacidad": True, "delivery": {"type": "pickup", "scheduled_at": next_slot()}}
    headers = key()
    first = client.post("/api/shop/orders", json=body, headers=headers)
    again = client.post("/api/shop/orders", json=body, headers=headers)
    assert (first.status_code, again.status_code) == (201, 201)
    assert again.get_json() == first.get_json()
    assert _count(app, Pedido) == 1 and len(fake_pey.qr_calls) == 1


def test_pedido_de_la_tienda_con_push_repetido_devuelve_lo_mismo(app, client, make_product, fake_pey):
    """Con clave, el reintento de la tienda no es un 429: recibe su pedido otra vez."""
    body = {"items": [{"product_id": make_product(), "qty": 1}],
            "customer": {"name": "Ana", "phone": "5598765432"}, "pay_method": "push",
            "acepta_privacidad": True, "delivery": {"type": "pickup", "scheduled_at": next_slot()}}
    headers = key()
    first = client.post("/api/shop/orders", json=body, headers=headers)
    again = client.post("/api/shop/orders", json=body, headers=headers)
    assert (first.status_code, again.status_code) == (201, 201) and again.get_json() == first.get_json()
    assert len(fake_pey.push_calls) == 1


def test_envios_simultaneos_con_la_misma_clave_crean_una_venta(app, admin, make_product, fake_pey):
    body, headers = _body(make_product()), key()
    limiter.enabled = False

    def send(_):
        http = app.test_client()
        http.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD})
        return http.post("/api/sales", json=body, headers=headers)

    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            responses = list(pool.map(send, range(6)))
    finally:
        limiter.enabled = True
    assert {r.status_code for r in responses} == {201}
    assert len({r.get_json()["sale"]["id"] for r in responses}) == 1
    assert _count(app, Pedido) == 1 and len(fake_pey.qr_calls) == 1


def test_las_claves_viejas_se_borran(app, admin, make_product, fake_pey):
    from datetime import timedelta

    from sqlalchemy import update

    from app.timeutil import utcnow

    product_id = make_product()
    admin.post("/api/sales", json=_body(product_id), headers=key())
    with app.app_context():
        db.session.execute(update(ClaveIdempotencia).values(creadaen=utcnow() - timedelta(hours=25)))
        db.session.commit()
    admin.post("/api/sales", json=_body(product_id), headers=key())
    assert _count(app, ClaveIdempotencia) == 1
