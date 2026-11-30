"""Usuarios del panel: alta y cambio de contraseña (hash scrypt de Werkzeug)."""

from __future__ import annotations

from sqlalchemy import select
from werkzeug.security import generate_password_hash

from ..extensions import db
from ..models import Sujeto, Usuario

MIN_PASSWORD_LENGTH = 10


class UserError(ValueError):
    """No se pudo crear o cambiar el usuario."""


def _check_password(password: str) -> None:
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise UserError(f"La contraseña debe tener al menos {MIN_PASSWORD_LENGTH} caracteres.")


def find_user(username: str) -> Usuario | None:
    return db.session.scalar(select(Usuario).where(Usuario.username == username))


def create_user(username: str, password: str, *, name: str | None = None) -> Usuario:
    username = (username or "").strip()
    if not username or len(username) > 60:
        raise UserError("El usuario debe tener de 1 a 60 caracteres.")
    _check_password(password)
    if find_user(username) is not None:
        raise UserError(f"Ya existe el usuario '{username}'.")
    person = Sujeto(nombrecompleto=(name or username)[:150])
    db.session.add(person)
    db.session.flush()
    user = Usuario(
        ridsujeto=person.ridsujeto,
        username=username,
        passwordhash=generate_password_hash(password),
        rol="Admin",
        activo=True,
    )
    db.session.add(user)
    db.session.commit()
    return user


def set_password(username: str, password: str) -> Usuario:
    user = find_user(username)
    if user is None:
        raise UserError(f"No existe el usuario '{username}'.")
    _check_password(password)
    user.passwordhash = generate_password_hash(password)
    user.intentosfallidos = 0
    user.bloqueadohasta = None
    db.session.commit()
    return user
