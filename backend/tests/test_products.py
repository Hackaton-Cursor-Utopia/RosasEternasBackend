"""Paso 2.3: CRUD de productos + POST /api/uploads/image (4.1 #5-9, 5.2-6)."""

from __future__ import annotations

import io

from app.models.product import Product


def test_crear_producto_calcula_precio_final(logged_in_client, db_session):
    resp = logged_in_client.post(
        "/api/products",
        json={"name": "Ramo de prueba", "price_net": "301.72", "stock": 5},
    )
    assert resp.status_code == 201
    body = resp.get_json()
    try:
        assert body["tax_rate"] == "0.16"
        assert body["tax_amount"] == "48.28"
        assert body["price_final"] == "350.00"
        assert body["is_active"] is True
    finally:
        Product.query.filter_by(id=body["id"]).delete()
        db_session.commit()


def test_put_parcial(logged_in_client, db_session, product):
    resp = logged_in_client.put(f"/api/products/{product.id}", json={"stock": 10})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["stock"] == 10
    assert body["name"] == product.name  # no se tocó


def test_desactivar(logged_in_client, db_session, product):
    resp = logged_in_client.put(f"/api/products/{product.id}", json={"is_active": False})
    assert resp.status_code == 200
    assert resp.get_json()["is_active"] is False

    # D13: no hay DELETE, solo desactivar.
    again = logged_in_client.get(f"/api/products/{product.id}")
    assert again.status_code == 200
    assert again.get_json()["is_active"] is False


def test_upload_invalido_400(logged_in_client, fake_s3):
    data = {"imagen": (io.BytesIO(b"esto no es una imagen"), "archivo.jpg")}
    resp = logged_in_client.post("/api/uploads/image", data=data, content_type="multipart/form-data")
    assert resp.status_code == 400
    assert resp.get_json()["code"] == "INVALID_IMAGE"
    assert not fake_s3.objects


def test_cambiar_imagen_borra_vieja(logged_in_client, db_session, product, fake_s3):
    product.image_url = "https://pub-test.r2.dev/products/vieja.webp"
    db_session.commit()

    resp = logged_in_client.put(
        f"/api/products/{product.id}",
        json={"image_url": "https://pub-test.r2.dev/products/nueva.webp"},
    )
    assert resp.status_code == 200
    assert resp.get_json()["image_url"] == "https://pub-test.r2.dev/products/nueva.webp"
    assert fake_s3.deleted == ["products/vieja.webp"]
