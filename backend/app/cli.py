"""Comandos de Flask: create-user, reconcile, recompute-sales, pey-smoke, seed.

Por ahora solo existe pey-smoke (paso 1.4). El resto llega con auth, ventas y
conciliación (ver docs/DISENO_BACKEND_DAVID.md, sección 7).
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
