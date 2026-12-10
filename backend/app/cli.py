"""Comandos de Flask: create-user, pey-smoke. reconcile, recompute-sales y
seed llegan con conciliación y ventas completas (ver sección 7 del diseño).
"""

from __future__ import annotations

from decimal import Decimal

import click
from flask import Flask


def register(app: Flask) -> None:
    @app.cli.command("pey-smoke")
    def pey_smoke() -> None:
        """Crea un QR de $0.01 con pey y muestra el qrString (prueba real, hito 1)."""
        from .integrations.pey_client import create_qr

        result = create_qr(
            amount=Decimal("0.01"),
            concept="Rosas Eternas - prueba de humo",
            expiration_min=app.config["QR_DEFAULT_EXPIRATION_MIN"],
            num_ref=1,
            metadata={"smoke": True},
        )
        click.echo(f"codi_qr_id={result.codi_qr_id}")
        click.echo(f"qrString={result.qr_string}")
        click.echo(f"expires_at={result.expires_at}")

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_user(username: str, password: str) -> None:
        """Crea el usuario de Miguel (D2)."""
        from werkzeug.security import generate_password_hash

        from .extensions import db
        from .models.user import User

        if User.query.filter_by(username=username).first() is not None:
            click.echo(f"Ya existe un usuario '{username}'.")
            return

        user = User(username=username, password_hash=generate_password_hash(password), is_active=True)
        db.session.add(user)
        db.session.commit()
        click.echo(f"Usuario '{username}' creado (id={user.id}).")
