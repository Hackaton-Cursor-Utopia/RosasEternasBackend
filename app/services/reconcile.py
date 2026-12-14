"""Conciliación (D9): aplica los pagos que no llegaron por webhook y vence los
cobros pendientes. Se llama desde APScheduler, `flask reconcile` y
`POST /api/internal/reconcile`.

Primero se aplican pagos y después se vencen cobros. Si el listado de pey
falla, no se vence nada; antes de vencer un cobro se le pregunta a pey por él.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import and_, exists, func, not_, or_, select

from ..extensions import db
from ..integrations import pey_client
from ..integrations.pey_client import PaymentNotice, PeyError, PeyPayloadError
from ..models import Pago, Pedido, QRImprimible, WebhookEvento
from ..timeutil import utcnow
from .ledger import append_note, lock_order, recompute_order
from .payments import APPLIED, DUPLICATE, REVIEW, UNMATCHED, apply_payment_received

logger = logging.getLogger("rosas.reconcile")

LOCK_KEY = 0x524F5341  # "ROSA": candado consultivo de Postgres
EXPIRE_GRACE = timedelta(minutes=2)


def _empty_summary() -> dict:
    return {
        "applied": 0,
        "review": 0,
        "unmatched": 0,
        "duplicate": 0,
        "expired": 0,
        "abandoned": 0,
        "errors": 0,
        "list_ok": True,
        "skipped_lock": False,
    }


def reconcile(now: datetime | None = None) -> dict:
    now = now or utcnow()
    with db.engine.connect() as connection:
        locked = connection.scalar(select(func.pg_try_advisory_lock(LOCK_KEY)))
        connection.commit()
        if not locked:
            return {**_empty_summary(), "skipped_lock": True}
        try:
            return _run(now)
        finally:
            db.session.rollback()
            connection.scalar(select(func.pg_advisory_unlock(LOCK_KEY)))
            connection.commit()


def _notices(transactions: list[dict], summary: dict, *, qr_id: str | None = None) -> list[PaymentNotice]:
    notices = []
    for transaction in transactions:
        try:
            notice = PaymentNotice.from_transaction(transaction, qr_id=qr_id)
        except PeyPayloadError as exc:
            summary["errors"] += 1
            logger.warning("Transacción de pey ignorada: %s", exc)
            continue
        if notice is not None:
            notices.append(notice)
    return notices


def _unreadable_paid(transactions: list, *, qr_id: str | None) -> int:
    """Elementos que podrían ser un pago recibido y no se pueden interpretar:
    mal formados, o marcados PAID con datos o tipo desconocidos."""
    count = 0
    for transaction in transactions:
        try:
            notice = PaymentNotice.from_transaction(transaction, qr_id=qr_id)
        except PeyPayloadError:
            count += 1
            continue
        if notice is None and str(transaction.get("status", "")).upper() == "PAID":
            count += 1
    return count


def _apply(notices: list[PaymentNotice], summary: dict) -> bool:
    """Cada pago en su propia transacción. False si alguno no se pudo aplicar."""
    if not notices:
        return True
    known = set(
        db.session.scalars(
            select(Pago.peytransactionid).where(
                Pago.peytransactionid.in_([n.transaction_id for n in notices])
            )
        ).all()
    )
    ok = True
    for notice in notices:
        if notice.transaction_id in known:
            continue
        try:
            result = apply_payment_received(notice)
            if result.outcome == UNMATCHED:
                _record_unmatched(notice)
            db.session.commit()
        except Exception as exc:  # noqa: BLE001 - un pago con error no detiene a los demás
            db.session.rollback()
            summary["errors"] += 1
            ok = False
            logger.error("No se pudo aplicar un pago en la conciliación: %s", type(exc).__name__)
            continue
        known.add(notice.transaction_id)
        key = {APPLIED: "applied", REVIEW: "review", UNMATCHED: "unmatched", DUPLICATE: "duplicate"}
        summary[key[result.outcome]] += 1
    return ok


def _record_unmatched(notice: PaymentNotice) -> None:
    webhook_id = f"conciliacion:{notice.transaction_id}"[:100]
    if db.session.scalar(select(WebhookEvento.ridevento).where(WebhookEvento.webhookid == webhook_id)):
        return
    db.session.add(
        WebhookEvento(
            webhookid=webhook_id,
            tipoevento="conciliacion.sin_pedido",
            payload={
                "transactionId": notice.transaction_id,
                "amount": str(notice.amount),
                "numRef": notice.num_ref,
                "codiQrId": notice.codi_qr_id,
            },
            resultado="SinPedido",
            procesadoen=utcnow(),
        )
    )


def _run(now: datetime) -> dict:
    summary = _empty_summary()
    db.session.rollback()
    try:
        transactions = pey_client.list_transactions()
    except PeyError as exc:
        summary["errors"] += 1
        summary["list_ok"] = False
        logger.warning("Conciliación sin listado de pey: %s", exc)
        return summary
    _apply(_notices(transactions, summary), summary)

    printable_ids = db.session.scalars(
        select(QRImprimible.codiqrid).where(QRImprimible.activo.is_(True))
    ).all()
    for qr_id in printable_ids:
        try:
            found = pey_client.qr_transactions(qr_id)
        except PeyError as exc:
            summary["errors"] += 1
            logger.warning("No se pudo consultar un QR imprimible: %s", exc)
            continue
        _apply(_notices(found, summary, qr_id=qr_id), summary)

    _expire(now, summary)
    _cancel_abandoned(now, summary)
    return summary


ABANDONED_NOTE = "Cancelado automáticamente: no se recibió ningún pago."


def _cancel_abandoned(now: datetime, summary: dict) -> None:
    """Cancela los pedidos (de cualquier canal) que nunca recibieron un pago.

    Solo toca pedidos pendientes, sin pago recibido ni por revisar, sin un cobro CoDi
    vigente y con más de DELIVERY_HOLD_MINUTES de creados. Libera el stock como
    `cancel_sale` (respeta RESTOCK_ON_CANCEL) y deja el horario de entrega libre.
    """
    from .sales import cancel_sale, unpaid_order

    limit = now - timedelta(minutes=int(current_app.config["DELIVERY_HOLD_MINUTES"]))
    live_charge = exists().where(
        Pago.ridpedido == Pedido.ridpedido,
        Pago.estado == "Pendiente",
        or_(Pago.venceen.is_(None), Pago.venceen >= now - EXPIRE_GRACE),
    )
    any_payment = exists().where(
        Pago.ridpedido == Pedido.ridpedido,
        or_(
            Pago.estado == "Pagado",
            and_(Pago.motivorevision.is_not(None), Pago.resolucionrevision.is_(None)),
        ),
    )
    ids = db.session.scalars(
        select(Pedido.ridpedido)
        .where(
            unpaid_order(),
            Pedido.estadopedido == "Pendiente",
            Pedido.fechapedido < limit,
            not_(live_charge),
            not_(any_payment),
        )
        .order_by(Pedido.ridpedido)
    ).all()
    db.session.rollback()
    for order_id in ids:
        try:
            order = lock_order(order_id)
            # Ya con el candado: un pago que llegó mientras tanto lo salva.
            if (
                order is None
                or order.estadopedido != "Pendiente"
                or order.montopagado > 0
                or order.estadopago != "pending"
            ):
                db.session.rollback()
                continue
            db.session.rollback()
            order = cancel_sale(order_id, reason=ABANDONED_NOTE)
            order.notainterna = append_note(order.notainterna, ABANDONED_NOTE)
            db.session.commit()
            summary["abandoned"] += 1
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            summary["errors"] += 1
            logger.error("No se pudo cancelar un pedido sin pago: %s", type(exc).__name__)


def _expire(now: datetime, summary: dict) -> None:
    candidates = db.session.execute(
        select(Pago.ridpago, Pago.ridpedido, Pago.canalcobro, Pago.codiqrid)
        .where(Pago.estado == "Pendiente", Pago.metodopago == "CoDi", Pago.venceen < now - EXPIRE_GRACE)
        .order_by(Pago.venceen)
    ).all()
    db.session.rollback()
    for payment_id, order_id, channel, codi_id in candidates:
        try:
            if not _confirm_unpaid(channel, codi_id, summary):
                continue
            order = lock_order(order_id)
            payment = db.session.get(Pago, payment_id, with_for_update=True, populate_existing=True)
            if payment.estado == "Pendiente":
                payment.estado = "Vencido"
                recompute_order(order)
                summary["expired"] += 1
            db.session.commit()
        except PeyError as exc:
            db.session.rollback()
            summary["errors"] += 1
            logger.warning("No se venció un cobro porque pey no respondió: %s", exc)
        except Exception as exc:  # noqa: BLE001
            db.session.rollback()
            summary["errors"] += 1
            logger.error("No se pudo vencer un cobro: %s", type(exc).__name__)


def _confirm_unpaid(channel: str, codi_id: str | None, summary: dict) -> bool:
    """Pregunta a pey por ese cobro y aplica lo que encuentre. False = no vencer."""
    if not codi_id:
        return True
    if channel == "Push":
        try:
            transaction = pey_client.get_transaction(codi_id)
        except PeyError as exc:
            if exc.status == 404:
                return True
            raise
        transactions = [transaction]
        notices = _notices(transactions, summary)
    else:
        try:
            transactions = pey_client.qr_transactions(codi_id)
        except PeyError as exc:
            if exc.status == 404:  # NO DOCUMENTADO: se entiende como "sin transacciones"
                return True
            raise
        notices = _notices(transactions, summary, qr_id=codi_id)
    unreadable = _unreadable_paid(transactions, qr_id=codi_id if channel != "Push" else None)
    applied = _apply(notices, summary)
    if unreadable:
        summary["errors"] += 1
        logger.warning("No se vence un cobro: pey lista un pago que no se pudo leer.")
    return applied and not unreadable
