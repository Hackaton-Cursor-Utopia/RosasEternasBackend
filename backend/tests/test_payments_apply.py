"""Paso 2.6: apply_payment_received (D6, 3.3, 3.4). Llama al servicio directo,
sin pasar por HTTP, para no depender de las ventas (paso 2.5, no construido)."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.integrations.pey_client import PaymentNotice
from app.services.payments import apply_payment_received


def _notice(sale, payment, *, amount: Decimal, transaction_id: str) -> PaymentNotice:
    return PaymentNotice(
        transaction_id=transaction_id,
        tracking_key="track-1",
        amount=amount,
        num_ref=str(sale.id),
        metadata={"saleId": sale.id, "paymentId": payment.id},
        codi_qr_id=payment.codi_qr_id,
        date_paid=datetime.now(timezone.utc),
    )


def test_mismo_tx_webhook_y_conciliacion(db_session, sale_factory):
    """El mismo transactionId llega dos veces (webhook y luego conciliación,
    o dos entregas del webhook): la segunda vez no se vuelve a aplicar."""
    sale, payment, _ = sale_factory(total=Decimal("350.00"))
    notice = _notice(sale, payment, amount=Decimal("350.00"), transaction_id=f"txn_{sale.id}_a")

    first = apply_payment_received(notice, source="webhook")
    db_session.commit()
    assert first == "applied"

    second = apply_payment_received(notice, source="reconcile")
    assert second == "duplicate"


def test_monto_distinto_revisar(db_session, sale_factory):
    """Si el monto no coincide con el cobro, se marca para revisión y NO cuenta
    en amount_paid (3.3: amount_mismatch)."""
    sale, payment, _ = sale_factory(total=Decimal("350.00"))
    notice = _notice(sale, payment, amount=Decimal("300.00"), transaction_id=f"txn_{sale.id}_b")

    result = apply_payment_received(notice, source="webhook")
    db_session.commit()

    assert result == "review"
    db_session.refresh(payment)
    db_session.refresh(sale)
    assert payment.status == "paid"
    assert payment.review_reason == "amount_mismatch"
    assert sale.amount_paid == Decimal("0.00")  # no cuenta
    assert sale.needs_review is True
    assert sale.payment_status == "pending"


def test_qr_pagado_dos_veces(db_session, sale_factory):
    """El mismo QR se paga dos veces: la segunda crea un renglón nuevo con
    review_reason=qr_paid_twice, que no cuenta (3.3)."""
    sale, payment, _ = sale_factory(total=Decimal("350.00"))

    first_notice = _notice(sale, payment, amount=Decimal("350.00"), transaction_id=f"txn_{sale.id}_c1")
    first_result = apply_payment_received(first_notice, source="webhook")
    db_session.commit()
    assert first_result == "applied"

    second_notice = _notice(sale, payment, amount=Decimal("350.00"), transaction_id=f"txn_{sale.id}_c2")
    second_result = apply_payment_received(second_notice, source="webhook")
    db_session.commit()

    assert second_result == "review"
    db_session.refresh(sale)
    assert sale.amount_paid == Decimal("350.00")  # el segundo pago no se suma
    assert sale.needs_review is True

    from app.models.payment import Payment as PaymentModel

    payments = PaymentModel.query.filter_by(sale_id=sale.id).all()
    assert len(payments) == 2
    duplicated = [p for p in payments if p.review_reason == "qr_paid_twice"]
    assert len(duplicated) == 1
    assert duplicated[0].pey_transaction_id == f"txn_{sale.id}_c2"


def test_stock_se_descuenta_una_vez(db_session, sale_factory):
    """El stock se descuenta cuando amount_paid pasa de 0 a >0, y solo esa vez (3.3)."""
    sale, payment, product = sale_factory(total=Decimal("350.00"), with_stock_item=True, qty=2, stock=5)

    notice = _notice(sale, payment, amount=Decimal("350.00"), transaction_id=f"txn_{sale.id}_stock")
    result = apply_payment_received(notice, source="webhook")
    db_session.commit()
    assert result == "applied"

    db_session.refresh(product)
    db_session.refresh(sale)
    assert product.stock == 3  # 5 - 2
    assert sale.stock_committed_at is not None

    # Un segundo evento (p. ej. de conciliación) sobre la misma venta no debe
    # volver a descontar stock: no hay otro cobro pendiente que coincida, así
    # que se espera "unmatched" y el stock se mantiene igual.
    other_notice = _notice(sale, payment, amount=Decimal("1.00"), transaction_id=f"txn_{sale.id}_otro")
    other_notice = PaymentNotice(
        transaction_id=other_notice.transaction_id,
        tracking_key=other_notice.tracking_key,
        amount=other_notice.amount,
        num_ref=other_notice.num_ref,
        metadata={},
        codi_qr_id="qr-que-no-existe",
        date_paid=other_notice.date_paid,
    )
    second_result = apply_payment_received(other_notice, source="reconcile")
    db_session.commit()
    assert second_result == "unmatched"

    db_session.refresh(product)
    assert product.stock == 3
