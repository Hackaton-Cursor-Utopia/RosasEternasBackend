"""commit_stock, release_stock: descuenta/regresa stock con FOR UPDATE ordenado por id (3.3)."""

from __future__ import annotations

from ..models.product import Product


def _locked_products(sale) -> dict[int, Product]:
    product_ids = sorted({item.product_id for item in sale.items if item.from_stock and item.product_id})
    if not product_ids:
        return {}
    rows = (
        Product.query.filter(Product.id.in_(product_ids))
        .order_by(Product.id)
        .with_for_update()
        .all()
    )
    return {product.id: product for product in rows}


def commit_stock(sale) -> None:
    """Descuenta stock de los renglones `from_stock=true`. Se llama una sola vez
    por venta (candado `sale.stock_committed_at`, ver recompute_sale)."""
    products = _locked_products(sale)
    for item in sale.items:
        if item.from_stock and item.product_id in products:
            product = products[item.product_id]
            product.stock = max(product.stock - item.qty, 0)


def release_stock(sale) -> None:
    """Regresa el stock descontado (cancelación con restock=true, paso 3.2)."""
    products = _locked_products(sale)
    for item in sale.items:
        if item.from_stock and item.product_id in products:
            products[item.product_id].stock += item.qty
