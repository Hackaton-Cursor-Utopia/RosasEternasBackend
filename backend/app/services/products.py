"""create_product, update_product (4.1 #7-8, 5.2-6: borra la imagen vieja
de R2 DESPUÉS del commit, nunca antes)."""

from __future__ import annotations

from ..extensions import db
from ..integrations import storage
from ..models.product import Product


def create_product(payload) -> Product:
    product = Product(
        name=payload.name,
        description=payload.description,
        image_url=payload.image_url,
        price_net=payload.price_net,
        tax_rate=payload.tax_rate,
        stock=payload.stock,
        is_seasonal=payload.is_seasonal,
        season=payload.season,
    )
    db.session.add(product)
    db.session.commit()
    return product


def update_product(product: Product, payload) -> Product:
    data = payload.model_dump(exclude_unset=True)
    old_image_url = product.image_url

    for field, value in data.items():
        setattr(product, field, value)

    db.session.commit()

    if "image_url" in data and old_image_url and old_image_url != product.image_url:
        storage.delete_image(old_image_url)  # después del commit (5.2-6)

    return product
