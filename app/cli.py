"""Comandos de Flask: create-user, set-password, pey-check, pey-smoke,
reconcile y recompute-sales."""

from __future__ import annotations

import sys
from decimal import Decimal

import click
from flask import Flask
from sqlalchemy import select


def register(app: Flask) -> None:
    @app.cli.command("pey-check")
    def pey_check() -> None:
        """Comprueba PEY_API_KEY con un solo GET /transaction/api-key (no cobra)."""
        from .integrations import pey_client

        click.echo(f"Servidor: {app.config['PEY_API_BASE_URL']}")
        result = pey_client.check_api_key()
        click.echo(f"Código de estado: {result.status if result.status is not None else 'sin respuesta'}")
        click.echo(result.message)
        if not app.config.get("PEY_WEBHOOK_SECRET"):
            click.echo("Aviso: PEY_WEBHOOK_SECRET está vacío (este comando no lo comprueba).")
        sys.exit(0 if result.ok else 1)

    @app.cli.command("pey-smoke")
    @click.option("--confirmar", is_flag=True, help="Confirma que quieres crear un QR REAL de $0.01.")
    def pey_smoke(confirmar: bool) -> None:
        """Crea un QR REAL de $0.01 en producción de pey (no hay sandbox)."""
        from .integrations import pey_client

        if not confirmar:
            click.echo("No se hizo nada. Esto crea un cobro real de $0.01: repite con --confirmar.")
            sys.exit(1)
        try:
            result = pey_client.create_qr(
                Decimal("0.01"),
                "Dulce Eternidad prueba",
                num_ref=0,  # 0 no corresponde a ninguna venta ni QR imprimible
                expiration_seconds=app.config["QR_DEFAULT_EXPIRATION_MIN"] * 60,
                metadata={"smoke": "1"},
            )
        except pey_client.PeyError as exc:
            click.echo(f"Error: {exc}")
            sys.exit(1)
        click.echo(f"codi_qr_id={result.codi_qr_id}")
        click.echo(f"qrString={result.qr_string}")
        click.echo(
            "QR de prueba con numRef 0: no está ligado a ninguna venta. Si alguien lo paga, "
            "el dinero llega a la cuenta de la API key y aquí aparece como 'pago sin pedido'."
        )

    @app.cli.command("create-user")
    @click.argument("username")
    @click.option("--name", default=None, help="Nombre de la persona.")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def create_user(username: str, name: str | None, password: str) -> None:
        """Crea un usuario del panel (D2)."""
        from .services import users

        try:
            user = users.create_user(username, password, name=name)
        except users.UserError as exc:
            click.echo(str(exc))
            sys.exit(1)
        click.echo(f"Usuario '{user.username}' creado (id={user.ridusuario}).")

    @app.cli.command("set-password")
    @click.argument("username")
    @click.option("--password", prompt=True, hide_input=True, confirmation_prompt=True)
    def set_password(username: str, password: str) -> None:
        """Cambia la contraseña de un usuario y lo desbloquea."""
        from .services import users

        try:
            users.set_password(username, password)
        except users.UserError as exc:
            click.echo(str(exc))
            sys.exit(1)
        click.echo(f"Contraseña actualizada para '{username}'.")

    @app.cli.command("reconcile")
    def reconcile_command() -> None:
        """Concilia con pey ahora: aplica pagos y vence cobros (solo consultas GET)."""
        from .services.reconcile import reconcile

        summary = reconcile()
        for key, value in summary.items():
            click.echo(f"{key}: {value}")
        sys.exit(0 if summary["list_ok"] else 1)

    @app.cli.command("recompute-sales")
    def recompute_sales() -> None:
        """Recalcula montopagado, saldo y estadopago desde los pagos (D4)."""
        from .extensions import db
        from .models import Pedido
        from .services.ledger import lock_order, recompute_order

        count = 0
        for order_id in db.session.scalars(select(Pedido.ridpedido).order_by(Pedido.ridpedido)).all():
            recompute_order(lock_order(order_id))
            db.session.commit()
            count += 1
        click.echo(f"Ventas recalculadas: {count}")
