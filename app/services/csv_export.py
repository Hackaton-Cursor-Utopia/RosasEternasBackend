"""Exportación CSV para contabilidad.

Columnas PENDIENTES de que José las confirme: viven solo aquí. Por omisión sale
una fila por pago recibido (vista vw_contabilidad_pagos, que reparte el IVA).
"""

from __future__ import annotations

import csv
import io
from datetime import date

from sqlalchemy import select

from ..extensions import db
from ..models import Pedido
from ..models.views import vw_contabilidad_pagos
from ..money import to_str
from ..timeutil import to_local
from .sales import CHANNEL_CODES, SaleFilters, derived_status, list_sales

# (encabezado, columna de la vista)
PAYMENT_COLUMNS = (
    ("fecha", "fecha"),
    ("folio", "folio"),
    ("tipo_cobro", "tipo"),
    ("concepto", "concepto"),
    ("subtotal", "subtotal"),
    ("iva", "iva"),
    ("total", "total"),
    ("metodo", "metodo"),
    ("id_transaccion", "idtransaccion"),
    ("estatus", "estatus"),
    ("clave_rastreo", "claverastreo"),
    ("venta_id", "ridpedido"),
    ("canal_cobro", "canalcobro"),
    ("cliente", "cliente"),
    ("estatus_venta", "estadopedido"),
    ("monto_esperado", "montoesperado"),
)
SALE_COLUMNS = (
    "fecha",
    "folio",
    "venta_id",
    "canal",
    "cliente",
    "subtotal",
    "extras",
    "iva",
    "envio",
    "total",
    "pagado",
    "saldo",
    "estatus",
    "estatus_pago",
    "estatus_venta",
)
_MONEY_COLUMNS = {"subtotal", "iva", "total", "montoesperado"}
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe(value) -> str:
    """Evita que Excel ejecute como fórmula un texto escrito por un cliente."""
    if value is None:
        return ""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return str(value)


def _render(header, rows) -> str:
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(header)
    for row in rows:
        writer.writerow([_safe(value) for value in row])
    return "﻿" + buffer.getvalue()  # BOM para Excel


def by_payment(filters: SaleFilters) -> str:
    view = vw_contabilidad_pagos
    query = select(view)
    # Aquí from/to se aplican a la fecha del PAGO (hora de CDMX).
    if filters.date_from:
        query = query.where(view.c.fecha >= filters.date_from)
    if filters.date_to:
        query = query.where(view.c.fecha <= filters.date_to)
    sale_conditions = filters.conditions(with_dates=False)
    if sale_conditions:
        query = query.where(view.c.ridpedido.in_(select(Pedido.ridpedido).where(*sale_conditions)))
    rows = db.session.execute(query.order_by(view.c.fechahora, view.c.ridpago)).mappings()
    return _render(
        [header for header, _ in PAYMENT_COLUMNS],
        (
            [
                to_str(row[column]) if column in _MONEY_COLUMNS else row[column]
                for _, column in PAYMENT_COLUMNS
            ]
            for row in rows
        ),
    )


def by_sale(filters: SaleFilters) -> str:
    orders, _, _ = list_sales(filters, limit=None)
    rows = []
    for order in reversed(orders):
        local: date = to_local(order.fechapedido).date()
        rows.append(
            [
                local,
                order.folio,
                order.ridpedido,
                CHANNEL_CODES[order.canal],
                order.cliente.nombrecompleto,
                to_str(order.subtotal),
                to_str(order.costoextras),
                to_str(order.iva),
                to_str(order.costoenvio),
                to_str(order.total),
                to_str(order.montopagado),
                to_str(order.saldo),
                derived_status(order, order.pagos),
                order.estadopago,
                order.estadopedido,
            ]
        )
    return _render(SALE_COLUMNS, rows)
