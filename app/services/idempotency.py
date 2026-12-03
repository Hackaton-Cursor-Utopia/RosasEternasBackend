"""Idempotencia de los POST que crean ventas o cobros (cabecera `Idempotency-Key`).

El front genera un UUID por intento del usuario y lo manda en cada envío de ese
intento. Con la misma clave y el mismo cuerpo se devuelve la respuesta ya
guardada (mismo status) sin crear nada; con la misma clave y otro cuerpo, otra
ruta u otro actor responde 422 `IDEMPOTENCY_KEY_REUSED`. Sin la cabecera todo se
comporta como antes.

Cómo se evita la doble creación: la petición toma un candado consultivo por
clave en una transacción propia, que dura lo que dura la vista. Un segundo envío
simultáneo espera a que termine el primero y entonces encuentra la respuesta
guardada. Solo se guardan respuestas 2xx: un error (pey caído, validación) no
se guarda y la misma clave se puede reintentar. Las claves se borran a las 24 h.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import timedelta
from functools import wraps

from flask import current_app, jsonify, request
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ..errors import AppError
from ..extensions import db
from ..models import ClaveIdempotencia
from ..security import current_user
from ..timeutil import utcnow

HEADER = "Idempotency-Key"
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{8,80}$")
RETENTION = timedelta(hours=24)
_LOCK_NAMESPACE = 0x4944  # espacio de nombres de pg_advisory_xact_lock


def _fingerprint() -> str:
    user = current_user()
    actor = f"u{user.ridusuario}" if user is not None else "publico"
    raw = request.get_data(cache=True)
    try:
        body = json.dumps(json.loads(raw), sort_keys=True, separators=(",", ":")) if raw.strip() else ""
    except ValueError:
        body = raw.decode("utf-8", "replace")
    content = f"{request.method}\n{request.path}\n{actor}\n{body}"
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _reused() -> AppError:
    return AppError(
        "Esa Idempotency-Key ya se usó con otra petición. Genera una clave nueva para cada intento.",
        code="IDEMPOTENCY_KEY_REUSED",
    )


def idempotent(view):
    """Decorador para la vista; va debajo de `login_required` y del límite de peticiones."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        key = (request.headers.get(HEADER) or "").strip()
        if not key:
            return view(*args, **kwargs)
        if not KEY_RE.match(key):
            raise AppError(
                "Idempotency-Key debe tener de 8 a 80 caracteres (letras, números, guion o guion bajo).",
                details={"fields": {HEADER: "Usa un UUID"}},
            )
        fingerprint = _fingerprint()
        with Session(db.engine) as session, session.begin():
            session.execute(select(func.pg_advisory_xact_lock(_LOCK_NAMESPACE, func.hashtext(key))))
            saved = session.execute(
                select(
                    ClaveIdempotencia.huellapeticion,
                    ClaveIdempotencia.respuestastatus,
                    ClaveIdempotencia.respuestacuerpo,
                ).where(ClaveIdempotencia.clave == key)
            ).first()
            if saved is not None:
                if saved.huellapeticion != fingerprint:
                    raise _reused()
                response = jsonify(saved.respuestacuerpo)
                response.status_code = saved.respuestastatus
                response.headers["Idempotent-Replayed"] = "true"
                return response

            response = current_app.make_response(view(*args, **kwargs))
            if 200 <= response.status_code < 300 and response.is_json:
                session.execute(
                    delete(ClaveIdempotencia).where(ClaveIdempotencia.creadaen < utcnow() - RETENTION)
                )
                session.add(
                    ClaveIdempotencia(
                        clave=key,
                        alcance=f"{request.method} {request.url_rule.rule if request.url_rule else request.path}"[:120],
                        huellapeticion=fingerprint,
                        respuestastatus=response.status_code,
                        respuestacuerpo=response.get_json(),
                    )
                )
            return response

    return wrapped
