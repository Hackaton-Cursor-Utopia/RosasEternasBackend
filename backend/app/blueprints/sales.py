"""Ventas, cobros, cancelación, export y QR imprimibles.

Pendiente: pasos 2.5, 3.1, 3.2, 3.5 y 3.6. No implementar todavía
(requiere pricing.py del paso 2.2 y apply_payment_received del paso 2.6).
"""

from __future__ import annotations

from flask import Blueprint

bp = Blueprint("sales", __name__)
