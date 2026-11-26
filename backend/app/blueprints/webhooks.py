"""POST /api/webhooks/pey (D6, D8, 4.8).

Guarda el payload crudo de forma idempotente (webhook_events.webhook_id
UNIQUE) y, si es `codi.qr.payment_received`, aplica el pago con
`apply_payment_received` (paso 2.6). Si el payload no trae lo que se espera
(⚠ A CONFIRMAR CON DOCS DE PEY), se guarda igual y se marca `unmatched` en vez
de tronar: pey reintentaría un 500 de verdad, y esto no lo es.
"""

from __future__ import annotations

import json

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import IntegrityError
from standardwebhooks.exceptions import WebhookVerificationError
from standardwebhooks.webhooks import Webhook

from ..errors import AppError
from ..extensions import db
from ..integrations.pey_client import PaymentNotice
from ..models.webhook_event import WebhookEvent
from ..money import MoneyError
from ..services.payments import apply_payment_received
from ..timeutil import utcnow

bp = Blueprint("webhooks", __name__)

_SIGNATURE_HEADERS = ("webhook-id", "webhook-timestamp", "webhook-signature")
_PAYMENT_EVENT_TYPE = "codi.qr.payment_received"


@bp.route("/api/webhooks/pey", methods=["POST"])
def pey_webhook():
    # Crudo, ANTES de cualquier get_json() (D8): la firma se calcula sobre
    # los bytes exactos que llegaron.
    raw_body = request.get_data(as_text=True)
    headers = {name: request.headers.get(name) for name in _SIGNATURE_HEADERS}

    secret = current_app.config["PEY_WEBHOOK_SECRET"]
    try:
        Webhook(secret).verify(raw_body, headers, json_parse=False)
    except WebhookVerificationError as exc:
        # No se guarda nada si la firma no es válida.
        raise AppError("Firma de webhook inválida.", status=401, code="INVALID_SIGNATURE") from exc

    try:
        body = json.loads(raw_body) if raw_body else {}
    except ValueError:
        body = {"_no_parseable_como_json": True}

    event = WebhookEvent(
        webhook_id=headers["webhook-id"],
        event_type=body.get("type") if isinstance(body, dict) else None,
        payload={"headers": headers, "body": body},
    )
    db.session.add(event)
    try:
        db.session.flush()
    except IntegrityError:
        # webhook_events.webhook_id UNIQUE: mismo webhook-id ya procesado (D8).
        db.session.rollback()
        return jsonify(result="duplicate"), 200

    outcome = "ignored"
    if isinstance(body, dict) and body.get("type") == _PAYMENT_EVENT_TYPE:
        try:
            notice = PaymentNotice.from_webhook(body)
            outcome = apply_payment_received(notice, source="webhook")
        except (KeyError, MoneyError) as exc:
            current_app.logger.warning("Webhook pey con payload inesperado: %s", exc)
            outcome = "unmatched"

    event.outcome = outcome
    event.processed_at = utcnow()
    db.session.commit()

    return jsonify(result=outcome), 200
