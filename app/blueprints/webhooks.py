"""POST /api/webhooks/pey (D6, D8). Sin llamadas externas: responde rápido.

1. Firma Standard Webhooks sobre el cuerpo CRUDO; si no es válida, 401 y no se
   guarda nada.
2. `webhook-id` es único en `webhookeventos`: un reintento responde "duplicate".
3. Evento y efectos se confirman en una sola transacción. Solo un error
   transitorio responde 5xx para que pey reintente.

La CLABE del pagador se guarda enmascarada y nada del cuerpo se registra en logs.
"""

from __future__ import annotations

import json
import math

from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from standardwebhooks.webhooks import Webhook, WebhookVerificationError

from ..errors import AppError
from ..extensions import db
from ..integrations.pey_client import PAYMENT_EVENTS, PaymentNotice, PeyPayloadError
from ..models import WebhookEvento
from ..services.alerts import UNMATCHED_PAYMENT, create_alert
from ..services.payments import APPLIED, DUPLICATE, REVIEW, UNMATCHED, apply_payment_received
from ..timeutil import utcnow

bp = Blueprint("webhooks", __name__)

_SIGNATURE_HEADERS = ("webhook-id", "webhook-timestamp", "webhook-signature")
_RESULTS = {APPLIED: "Procesado", REVIEW: "Revisar", DUPLICATE: "Duplicado", UNMATCHED: "SinPedido"}
_SENSITIVE_KEYS = {"clabe", "phonenumber", "phone", "taxid"}


def _verify(raw_body: bytes) -> dict:
    secret = current_app.config.get("PEY_WEBHOOK_SECRET")
    try:
        verifier = Webhook(secret) if secret else None
    except Exception:  # noqa: BLE001 - secreto con formato inválido
        verifier = None
    if verifier is None:
        current_app.logger.error("PEY_WEBHOOK_SECRET falta o no es válido.")
        raise AppError("El webhook no está configurado.", code="NOT_CONFIGURED")

    headers = {name: request.headers.get(name, "") for name in _SIGNATURE_HEADERS}
    try:
        verifier.verify(raw_body, headers, json_parse=False)
    except (WebhookVerificationError, ValueError, TypeError) as exc:
        raise AppError("Firma de webhook inválida.", code="INVALID_SIGNATURE") from exc
    if len(headers["webhook-id"]) > 100 or "\x00" in headers["webhook-id"]:
        raise AppError("webhook-id no válido.")
    return headers


def _clean(text: str) -> str:
    """Quita lo que JSONB no puede guardar (byte NUL y sustitutos sueltos)."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _masked(value):
    """Copia del cuerpo sin datos sensibles completos del pagador."""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if key.lower() in _SENSITIVE_KEYS and isinstance(item, (str, int)):
                text = _clean(str(item))
                result[_clean(key)] = "*" * max(len(text) - 4, 0) + text[-4:]
            else:
                result[_clean(key)] = _masked(item)
        return result
    if isinstance(value, list):
        return [_masked(item) for item in value]
    if isinstance(value, str):
        return _clean(value)
    return value


def _finite(text: str):
    """JSONB no admite infinito: un número desmedido se conserva como texto."""
    number = float(text)
    return number if math.isfinite(number) else text


def _parse(raw_body: bytes) -> dict | None:
    try:
        body = json.loads(raw_body.decode("utf-8"), parse_constant=lambda _: None, parse_float=_finite)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    return body if isinstance(body, dict) else None


def _process(webhook_id: str, body: dict | None) -> str:
    event_type = _clean(str(body.get("type") or "desconocido"))[:60] if body else "ilegible"
    if db.session.scalar(select(WebhookEvento.ridevento).where(WebhookEvento.webhookid == webhook_id)):
        db.session.rollback()
        return "duplicate"
    try:
        payload = _masked(body) if body is not None else {"_no_parseable_como_json": True}
    except RecursionError:
        body, payload = None, {"_no_parseable_como_json": True}
    event = WebhookEvento(webhookid=webhook_id, tipoevento=event_type, payload=payload)
    db.session.add(event)
    db.session.flush()

    outcome = "ignored"
    if body is None:
        outcome, event.resultado = "error", "Error"
    elif body.get("type") in PAYMENT_EVENTS:
        try:
            notice = PaymentNotice.from_webhook(body)
        except PeyPayloadError as exc:
            current_app.logger.warning("Webhook de pago con datos inesperados: %s", exc)
            outcome, event.resultado = "error", "Error"
            create_alert(
                UNMATCHED_PAYMENT,
                title="Aviso de pago que no se pudo leer",
                message="pey avisó de un pago con datos inesperados. Revísalo en el portal de pey.",
            )
        else:
            result = apply_payment_received(notice)
            outcome = result.outcome
            event.resultado = _RESULTS[outcome]
            if result.payment is not None:
                event.ridpago = result.payment.ridpago

    event.procesadoen = utcnow()
    db.session.commit()
    return outcome


@bp.route("/api/webhooks/pey", methods=["POST"])
def pey_webhook():
    raw_body = request.get_data(cache=True)  # crudo, antes de cualquier parseo
    headers = _verify(raw_body)
    body = _parse(raw_body)
    try:
        try:
            outcome = _process(headers["webhook-id"], body)
        except IntegrityError:
            # Otro hilo registró el mismo webhook-id o la misma transacción: se
            # repite una vez y la segunda vuelta lo verá como duplicado.
            db.session.rollback()
            outcome = _process(headers["webhook-id"], body)
    except Exception:
        db.session.rollback()
        # 500: pey reintentará; no quedó nada guardado a medias.
        current_app.logger.exception("No se pudo procesar un webhook de pey")
        raise AppError("No se pudo procesar el aviso.", code="INTERNAL_ERROR") from None
    return jsonify(result=outcome), 200
