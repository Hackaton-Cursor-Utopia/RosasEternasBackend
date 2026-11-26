"""create_sale (4.2, 4.3, D7) y recompute_sale (D4). cancel_sale y el export
llegan en los pasos 3.2 y 3.6."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from flask import current_app

from ..errors import AppError
from ..extensions import db
from ..integrations import pey_client
from ..integrations.pey_client import PeyError
from ..models.product import Product
from ..models.payment import Payment
from ..models.sale import Sale, SaleItem
from ..money import D, quantize2
from ..timeutil import utcnow
from .customers import get_or_create_by_phone
from .pricing import LineIn, calc_totals, split_deposit
from .stock import commit_stock


def recompute_sale(sale) -> None:
    """D4: amount_paid/balance/payment_status/needs_review se recalculan SIEMPRE
    desde `payments`, nunca se incrementan a mano.

    Cuenta un pago si `status='paid'` y (`review_reason IS NULL` o
    `review_resolution='accepted'`) — 3.2. `amount_paid` nunca supera `total`.

    Nota de alcance (paso 2.6): solo cubre las transiciones pending/expired ->
    paid por saldo en cero. Cancelación y vencimiento por conciliación son los
    pasos 3.2 y 3.3; no se tocan aquí.
    """
    counted = [
        p
        for p in sale.payments
        if p.status == "paid" and (p.review_reason is None or p.review_resolution == "accepted")
    ]
    amount_paid = sum((p.amount_received or Decimal("0") for p in counted), Decimal("0"))
    amount_paid = min(quantize2(amount_paid), sale.total)

    sale.amount_paid = amount_paid
    sale.balance = quantize2(sale.total - amount_paid)

    if amount_paid <= 0:
        sale.payment_status = "pending"
    elif amount_paid < sale.total:
        sale.payment_status = "partial"
    else:
        sale.payment_status = "paid"

    sale.needs_review = any(p.review_reason and p.review_resolution is None for p in sale.payments)

    if sale.status in ("pending", "expired") and sale.balance <= 0:
        sale.status = "paid"
        if sale.settled_at is None:
            sale.settled_at = utcnow()

    if amount_paid > 0 and sale.stock_committed_at is None:
        commit_stock(sale)
        sale.stock_committed_at = utcnow()


@dataclass
class CreateSaleResult:
    sale: Sale
    payment: Payment | None


def create_sale(payload) -> CreateSaleResult:
    """D7: la venta y la llamada a pey quedan en la misma transacción —
    `flush()` para tener `sale.id` (numRef, D6) antes de llamar a pey; si pey
    falla, se deshace todo y no queda ninguna venta huérfana.

    El servidor nunca confía en un precio que mande el cliente: los renglones
    de catálogo siempre usan `Product.price_net`; `expected_total` solo sirve
    para detectar que el precio cambió (409 PRICE_CHANGED).
    """
    lines_in: list[LineIn] = []
    item_specs: list[dict] = []

    for line in payload.items:
        if line.express is not None:
            unit_gross = D(str(line.express.unit_price))
            tax_rate = Decimal("0.16")
            product = None
            if line.express.save_to_inventory:
                product = Product(
                    name=line.express.name,
                    price_net=quantize2(unit_gross / (Decimal("1") + tax_rate)),
                    tax_rate=tax_rate,
                    stock=0,
                    is_active=True,
                )
                db.session.add(product)
                db.session.flush()
            lines_in.append(LineIn(qty=line.qty, tax_rate=tax_rate, unit_gross=unit_gross))
            item_specs.append({"product": product, "name": line.express.name, "from_stock": False, "qty": line.qty})
        else:
            product = db.session.get(Product, line.product_id)
            if product is None or not product.is_active:
                raise AppError(
                    f"El producto {line.product_id} no existe o está inactivo.", status=404, code="NOT_FOUND"
                )
            from_stock = not line.made_to_order
            if from_stock and product.stock < line.qty:
                raise AppError(
                    f"No hay suficiente stock de {product.name} (quedan {product.stock}).",
                    status=409,
                    code="OUT_OF_STOCK",
                    details={"product_id": product.id, "available": product.stock, "requested": line.qty},
                )
            lines_in.append(LineIn(qty=line.qty, tax_rate=product.tax_rate, unit_net=product.price_net))
            item_specs.append({"product": product, "name": product.name, "from_stock": from_stock, "qty": line.qty})

    totals = calc_totals(lines_in)

    if payload.expected_total is not None:
        expected = quantize2(D(str(payload.expected_total)))
        if expected != totals.total:
            raise AppError(
                f"El precio cambió (antes ${expected}, ahora ${totals.total}).",
                status=409,
                code="PRICE_CHANGED",
                details={
                    "totals": {
                        "subtotal": str(totals.subtotal),
                        "tax_total": str(totals.tax_total),
                        "total": str(totals.total),
                    }
                },
            )

    customer = None
    if payload.customer is not None:
        customer = get_or_create_by_phone(name=payload.customer.name, phone=payload.customer.phone)

    deposit_amount = None
    if payload.payment_plan == "deposit":
        if payload.deposit.type == "percent":
            deposit_amount = split_deposit(totals.total, percent=D(str(payload.deposit.value)))
        else:
            deposit_amount = split_deposit(totals.total, amount=D(str(payload.deposit.value)))

    sale = Sale(
        channel="pos",
        status="pending",
        payment_status="pending",
        payment_plan=payload.payment_plan,
        deposit_amount=deposit_amount,
        subtotal=totals.subtotal,
        tax_total=totals.tax_total,
        total=totals.total,
        amount_paid=Decimal("0.00"),
        balance=totals.total,
        customer=customer,
        notes=payload.notes or None,
    )
    db.session.add(sale)
    db.session.flush()  # D7: hace falta sale.id (numRef) antes de llamar a pey

    for line_in, line_out, spec in zip(lines_in, totals.lines, item_specs):
        db.session.add(
            SaleItem(
                sale_id=sale.id,
                product_id=spec["product"].id if spec["product"] else None,
                name=spec["name"],
                from_stock=spec["from_stock"],
                qty=spec["qty"],
                unit_price_net=line_out.unit_net,
                tax_rate=line_in.tax_rate,
                unit_price=line_out.unit_gross,
                line_subtotal=line_out.line_subtotal,
                line_tax=line_out.line_tax,
                line_total=line_out.line_total,
            )
        )

    payment = _charge_sale(sale, payload, totals.total, deposit_amount, customer)

    db.session.commit()
    return CreateSaleResult(sale=sale, payment=payment)


def _charge_sale(sale: Sale, payload, total: Decimal, deposit_amount: Decimal | None, customer) -> Payment | None:
    method = payload.charge.method
    if method == "none":
        return None

    kind = "deposit" if payload.payment_plan == "deposit" else "full"
    amount = deposit_amount if kind == "deposit" else total
    concept = f"Rosas Eternas #{sale.id}"
    metadata = {"saleId": sale.id}
    expiration_min = payload.charge.expiration_minutes or current_app.config["QR_DEFAULT_EXPIRATION_MIN"]

    try:
        if method == "qr":
            result = pey_client.create_qr(amount, concept, expiration_min, sale.id, metadata)
            payment = Payment(
                sale=sale,
                kind=kind,
                method="codi_qr",
                status="pending",
                amount=amount,
                codi_qr_id=result.codi_qr_id,
                qr_string=result.qr_string,
                expires_at=result.expires_at,
            )
        elif method == "push":
            phone = payload.charge.phone or (customer.phone if customer else None)
            if not phone:
                raise AppError("Se necesita un teléfono para cobrar por push.", status=400)
            result = pey_client.create_push(amount, concept, phone, sale.id, metadata)
            payment = Payment(
                sale=sale,
                kind=kind,
                method="codi_push",
                status="pending",
                amount=amount,
                push_phone=phone,
                expires_at=result.expires_at,
            )
        else:  # manual: efectivo o transferencia, ya pagado
            payment = Payment(
                sale=sale,
                kind=kind,
                method="manual",
                status="paid",
                amount=amount,
                amount_received=amount,
                paid_at=utcnow(),
            )
    except PeyError:
        # D7: si pey falla, se deshace TODO (venta, renglones, producto nuevo).
        db.session.rollback()
        raise

    db.session.add(payment)
    db.session.flush()
    if payment.status == "paid":
        recompute_sale(sale)

    return payment
