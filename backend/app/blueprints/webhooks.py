"""POST /api/webhooks/pey (D8, 4.8).

Paso 1.4: SOLO valida la firma y guarda el payload crudo + headers en
webhook_events, idempotente por webhook-id. apply_payment_received (aplicar
el pago de verdad) llega en el paso 2.6, cuando ya se conozca el payload real
de pey (riesgo R1).
"""

from __future__ import annotations

import json

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy.exc import IntegrityError
from standardwebhooks.exceptions import WebhookVerificationError
from standardwebhooks.webhooks import Webhook

from ..errors import AppError
from ..extensions import db
from ..models.webhook_event import WebhookEvent

bp = Blueprint("webhooks", __name__)

_SIGNATURE_HEADERS = ("webhook-id", "webhook-timestamp", "webhook-signature")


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
        db.session.commit()
    except IntegrityError:
        # webhook_events.webhook_id UNIQUE: mismo webhook-id ya procesado (D8).
        db.session.rollback()
        return jsonify(result="duplicate"), 200

    # Por ahora solo se guarda (paso 1.4); no se aplica ningún pago todavía.
    return jsonify(result="ignored"), 200
