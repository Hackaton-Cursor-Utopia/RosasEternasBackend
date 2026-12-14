"""Foto opcional del ramo en una venta express (detallepedido.imagenurl)."""

from __future__ import annotations

PHOTO = "https://cdn.example.com/ramo.webp"


def _sale(admin, express: dict, **extra):
    body = {"items": [{"express": {"name": "Ramo del día", "unit_price_net": "300.00", **express}}],
            "charge": {"method": "manual", "manual_method": "cash"}, **extra}
    return admin.post("/api/sales", json=body)


def test_express_sin_foto_sigue_igual(admin, fake_pey):
    response = _sale(admin, {})
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    assert sale["items"][0]["image_url"] is None
    assert admin.get(f"/api/sales/{sale['id']}").get_json()["items"][0]["image_url"] is None


def test_express_con_foto_se_guarda_y_se_expone(admin, fake_pey):
    response = _sale(admin, {"image_url": PHOTO})
    assert response.status_code == 201, response.get_json()
    sale_id = response.get_json()["sale"]["id"]
    assert admin.get(f"/api/sales/{sale_id}").get_json()["items"][0]["image_url"] == PHOTO
    # Pantalla de Pedidos: lineas[].imagenUrl
    pedidos = admin.get("/api/pedidos").get_json()
    pedido = next(p for p in pedidos if p["id"] == str(sale_id))
    assert pedido["lineas"][0]["imagenUrl"] == PHOTO


def test_foto_vacia_cuenta_como_sin_foto(admin, fake_pey):
    sale_id = _sale(admin, {"image_url": ""}).get_json()["sale"]["id"]
    assert admin.get(f"/api/sales/{sale_id}").get_json()["items"][0]["image_url"] is None


def test_foto_con_url_invalida_se_rechaza(admin, fake_pey):
    for bad in ("javascript:alert(1)", "ftp://x/y.png", "data:image/png;base64,AAAA", "x" * 501):
        assert _sale(admin, {"image_url": bad}).status_code == 400, bad


def test_guardar_en_inventario_copia_la_foto(admin, fake_pey):
    response = _sale(admin, {"image_url": PHOTO, "save_to_inventory": True})
    assert response.status_code == 201, response.get_json()
    item = response.get_json()["sale"]["items"][0]
    assert item["image_url"] == PHOTO
    assert admin.get(f"/api/products/{item['product_id']}").get_json()["image_url"] == PHOTO


def test_renglon_de_catalogo_cae_a_la_imagen_del_producto(admin, make_product, fake_pey):
    product_id = make_product(imageurl="/img/catalogo.webp")
    body = {"items": [{"product_id": product_id}], "charge": {"method": "manual", "manual_method": "cash"}}
    sale_id = admin.post("/api/sales", json=body).get_json()["sale"]["id"]
    assert admin.get(f"/api/sales/{sale_id}").get_json()["items"][0]["image_url"] == "/img/catalogo.webp"
