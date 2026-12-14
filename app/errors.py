"""AppError, catálogo de códigos y manejadores → formato uniforme (D12)."""

from __future__ import annotations

from flask import Flask, g, jsonify
from pydantic import ValidationError as PydanticValidationError
from sqlalchemy.exc import DataError, IntegrityError, OperationalError
from werkzeug.exceptions import HTTPException

from .integrations.pey_client import (
    PeyError,
    PeyMaxAmountExceeded,
    PeyNotConfigured,
    PeyValidationError,
)
from .integrations.storage import ImageValidationError
from .money import MoneyError

# Catálogo de códigos (D12). HTTP -> code esperado para cada situación conocida.
ERROR_CODES: dict[str, int] = {
    "VALIDATION_ERROR": 400,
    "INVALID_IMAGE": 400,
    "SLOT_INVALID": 400,
    "DELIVERY_CODE_REQUIRED": 400,
    "DELIVERY_CODE_INVALID": 400,
    "PEY_MAX_AMOUNT": 400,
    "UNAUTHENTICATED": 401,
    "INVALID_CREDENTIALS": 401,
    "INVALID_SIGNATURE": 401,
    "FORBIDDEN_ORIGIN": 403,
    "NOT_FOUND": 404,
    "METHOD_NOT_ALLOWED": 405,
    "OUT_OF_STOCK": 409,
    "PRICE_CHANGED": 409,
    "SALE_NOT_PAYABLE": 409,
    "AMOUNT_EXCEEDS_BALANCE": 409,
    "INVALID_TRANSITION": 409,
    "SLOT_TAKEN": 409,
    "CONFLICT": 409,
    "IDEMPOTENCY_KEY_REUSED": 422,
    "PAYLOAD_TOO_LARGE": 413,
    "RATE_LIMITED": 429,
    "PEY_REJECTED": 502,
    "PEY_UNAVAILABLE": 503,
    "STORAGE_UNAVAILABLE": 503,
    "NOT_CONFIGURED": 503,
    "DB_UNAVAILABLE": 503,
    "INTERNAL_ERROR": 500,
}

_HTTP_CODE_BY_STATUS: dict[int, str] = {
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    413: "PAYLOAD_TOO_LARGE",
    429: "RATE_LIMITED",
}

_HTTP_MESSAGES: dict[int, str] = {
    400: "La petición no es válida.",
    404: "No encontrado.",
    405: "Método no permitido.",
    413: "La petición es demasiado grande (máximo 6 MB).",
    415: "Tipo de contenido no soportado.",
    429: "Demasiados intentos. Espera un momento e intenta de nuevo.",
}


class AppError(Exception):
    """Error de aplicación con status/code/details propios (D12)."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str = "VALIDATION_ERROR",
        details: dict | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status or ERROR_CODES.get(code, 400)
        self.details = details or {}


def not_found(message: str = "No encontrado.") -> AppError:
    return AppError(message, code="NOT_FOUND")


def _error_response(message: str, code: str, status: int, details: dict | None = None):
    body = {
        "error": message,
        "code": code,
        "details": details or {},
        "request_id": getattr(g, "request_id", ""),
    }
    return jsonify(body), status


def _rollback() -> None:
    from .extensions import db

    db.session.rollback()


def register_error_handlers(app: Flask) -> None:
    @app.errorhandler(AppError)
    def handle_app_error(err: AppError):
        _rollback()
        return _error_response(err.message, err.code, err.status, err.details)

    @app.errorhandler(HTTPException)
    def handle_http_exception(err: HTTPException):
        status = err.code or 500
        code = _HTTP_CODE_BY_STATUS.get(status, "INTERNAL_ERROR" if status >= 500 else "VALIDATION_ERROR")
        message = _HTTP_MESSAGES.get(status) or err.description or "Error en la petición."
        return _error_response(message, code, status)

    @app.errorhandler(PydanticValidationError)
    def handle_validation_error(err: PydanticValidationError):
        fields = {}
        for item in err.errors():
            loc = ".".join(str(part) for part in item["loc"])
            fields[loc or "_"] = item["msg"].removeprefix("Value error, ")
        return _error_response("Hay errores de validación.", "VALIDATION_ERROR", 400, {"fields": fields})

    @app.errorhandler(MoneyError)
    def handle_money_error(err: MoneyError):
        _rollback()
        return _error_response(str(err), "VALIDATION_ERROR", 400)

    @app.errorhandler(ImageValidationError)
    def handle_image_error(err: ImageValidationError):
        return _error_response(str(err), "INVALID_IMAGE", 400)

    @app.errorhandler(PeyError)
    def handle_pey_error(err: PeyError):
        _rollback()
        if isinstance(err, PeyMaxAmountExceeded):
            return _error_response(str(err), "PEY_MAX_AMOUNT", 400)
        if isinstance(err, PeyValidationError):
            return _error_response(str(err), "VALIDATION_ERROR", 400)
        if isinstance(err, PeyNotConfigured):
            return _error_response(str(err), "PEY_UNAVAILABLE", 503)
        if err.retriable:
            return _error_response(
                "pey no está disponible en este momento. Intenta de nuevo.", "PEY_UNAVAILABLE", 503
            )
        return _error_response(
            "pey rechazó la solicitud de cobro.", "PEY_REJECTED", 502, {"pey_status": err.status}
        )

    @app.errorhandler(IntegrityError)
    def handle_integrity_error(err: IntegrityError):
        _rollback()
        app.logger.warning("Conflicto de integridad: %s", type(err.orig).__name__)
        return _error_response("Conflicto de datos.", "CONFLICT", 409)

    @app.errorhandler(DataError)
    def handle_data_error(err: DataError):
        _rollback()
        return _error_response("Algún dato está fuera de rango.", "VALIDATION_ERROR", 400)

    @app.errorhandler(UnicodeError)
    def handle_unicode_error(err: UnicodeError):
        _rollback()
        return _error_response("El texto tiene caracteres no válidos.", "VALIDATION_ERROR", 400)

    @app.errorhandler(OperationalError)
    def handle_db_error(err: OperationalError):
        _rollback()
        app.logger.error("Base de datos no disponible: %s", type(err.orig).__name__)
        return _error_response("La base de datos no está disponible. Intenta de nuevo.", "DB_UNAVAILABLE", 503)

    @app.errorhandler(Exception)
    def handle_unexpected_error(err: Exception):
        app.logger.exception("Error interno no controlado")
        return _error_response("Ocurrió un error interno. Intenta de nuevo.", "INTERNAL_ERROR", 500)
