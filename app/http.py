"""Lectura de la petición: cuerpo JSON y parámetros de consulta validados."""

from __future__ import annotations

from datetime import date

from flask import request
from pydantic import BaseModel
from werkzeug.exceptions import BadRequest

from .errors import AppError

MAX_LIMIT = 100
DEFAULT_LIMIT = 50
_TRUE = ("1", "true", "si", "sí", "yes")
_FALSE = ("0", "false", "no")


def json_object(*, optional: bool = False) -> dict:
    """Cuerpo como objeto JSON. Con `optional`, un cuerpo vacío vale {}."""
    if optional and not request.get_data(cache=True).strip():
        return {}
    try:
        data = request.get_json(force=True, silent=False)
    except (BadRequest, RecursionError) as exc:  # RecursionError: demasiado anidado
        raise AppError("El cuerpo debe ser JSON válido.") from exc
    if not isinstance(data, dict):
        raise AppError("El cuerpo debe ser un objeto JSON.")
    return data


def parse_body(model: type[BaseModel]):
    return model.model_validate(json_object())


def _invalid(name: str, hint: str) -> AppError:
    return AppError("Hay errores de validación.", details={"fields": {name: hint}})


def int_arg(name: str, default: int | None = None, *, minimum: int = 0, maximum: int = 2_147_483_647):
    raw = request.args.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise _invalid(name, "Debe ser un entero.") from exc
    if not minimum <= value <= maximum:
        raise _invalid(name, f"Debe estar entre {minimum} y {maximum}.")
    return value


def bool_arg(name: str) -> bool | None:
    raw = request.args.get(name)
    if raw is None or raw == "":
        return None
    lowered = raw.lower()
    if lowered in _TRUE:
        return True
    if lowered in _FALSE:
        return False
    raise _invalid(name, "Usa true o false.")


def date_arg(name: str) -> date | None:
    raw = request.args.get(name)
    if not raw:
        return None
    try:
        value = date.fromisoformat(raw)
    except ValueError as exc:
        raise _invalid(name, "Usa el formato AAAA-MM-DD.") from exc
    if not 2000 <= value.year <= 2100:
        raise _invalid(name, "Fecha fuera de rango.")
    return value


def choice_arg(name: str, choices) -> str | None:
    raw = request.args.get(name)
    if not raw:
        return None
    if raw not in choices:
        raise _invalid(name, "Valores permitidos: " + ", ".join(choices))
    return raw


def text_arg(name: str, max_length: int = 100) -> str | None:
    raw = (request.args.get(name) or "").strip().replace("\x00", "")
    return raw[:max_length] or None


def pagination() -> tuple[int, int]:
    limit = min(int_arg("limit", DEFAULT_LIMIT, minimum=1), MAX_LIMIT)
    return limit, int_arg("offset", 0)
