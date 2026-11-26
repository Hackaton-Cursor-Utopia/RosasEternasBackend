"""AppError, catálogo de códigos y manejadores → formato uniforme (D12)."""

from __future__ import annotations

from flask import Flask, g, jsonify
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from .integrations.pey_client import PeyError

# Catálogo de códigos (D12). HTTP -> code esperado para cada situación conocida.
ERROR_CODES: dict[str, int] = {
    "VALIDATION_ERROR": 400,
    "INVALID_IMAGE": 400,
    "UNAUTHENTICATED": 401,
    "INVALID_CREDENTIALS": 401,
    "INVALID_SIGNATURE": 401,
    "FORBIDDEN_ORIGIN": 403,
    "NOT_FOUND": 404,
    "OUT_OF_STOCK": 409,
    "PRICE_CHANGED": 409,
    "SALE_NOT_PAYABLE": 409,
    "AMOUNT_EXCEEDS_BALANCE": 409,
    "INVALID_TRANSITION": 409,
    "CONFLICT": 409,
    "PAYLOAD_TOO_LARGE": 413,
    "RATE_LIMITED": 429,
    "PEY_REJECTED": 502,
    "PEY_UNAVAILABLE": 503,
    "INTERNAL_ERROR": 500,
}

_HTTP_CODE_BY_STATUS: dict[int, str] = {
    404: "NOT_FOUND",
    413: "PAYLOAD_TOO_LARGE",
    429: "RATE_LIMITED",
}


class AppError(Exception):
    """Error de aplicación con status/code/details propios (D12)."""

    def __init__(
        self,
        message: str,
        *,
        status: int = 400,
        code: str = "VALIDATION_ERROR",
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.details = details or {}


def _error_response(message: str, code: str, status: int, details: dict | None = None):
    body = {
        "error": message,
        "code": code,
        "details": details or {},
        "request_id": getattr(g, "request_id", ""),
    }
    return jsonify(body), status


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(AppError)
    def handle_app_error(err: AppError):
        return _error_response(err.message, err.code, err.status, err.details)

    @app.errorhandler(HTTPException)
    def handle_http_exception(err: HTTPException):
        status = err.code or 500
        code = _HTTP_CODE_BY_STATUS.get(status, "INTERNAL_ERROR" if status >= 500 else "VALIDATION_ERROR")
        message = err.description or "Error en la petición."
        return _error_response(message, code, status)

    @app.errorhandler(PydanticValidationError)
    def handle_validation_error(err: PydanticValidationError):
        fields = {}
        for item in err.errors():
            loc = ".".join(str(part) for part in item["loc"])
            fields[loc or "_"] = item["msg"]
        return _error_response("Hay errores de validación.", "VALIDATION_ERROR", 400, {"fields": fields})

    @app.errorhandler(PeyError)
    def handle_pey_error(err: PeyError):
        if err.retriable:
            return _error_response("pey no está disponible en este momento. Intenta de nuevo.", "PEY_UNAVAILABLE", 503)
        return _error_response(str(err), "PEY_REJECTED", 502)

    @app.errorhandler(IntegrityError)
    def handle_integrity_error(err: IntegrityError):
        from .extensions import db

        db.session.rollback()
        return _error_response("Conflicto de datos.", "CONFLICT", 409)

    @app.errorhandler(Exception)
    def handle_unexpected_error(err: Exception):
        app.logger.exception("Error interno no controlado")
        return _error_response("Ocurrió un error interno. Intenta de nuevo.", "INTERNAL_ERROR", 500)
