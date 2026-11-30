"""Vistas SQL de la base, de solo lectura (no forman parte de db.metadata)."""

from __future__ import annotations

from sqlalchemy import Date, DateTime, Integer, Numeric, String, column, table

vw_saldos_clientes = table(
    "vw_saldos_clientes",
    column("ridsujeto", Integer),
    column("nombrecompleto", String),
    column("telefono", String),
    column("pedidos", Integer),
    column("totalvendido", Numeric(12, 2)),
    column("totalabonado", Numeric(12, 2)),
    column("saldo", Numeric(12, 2)),
    column("estado", String),
    column("fechaultimopago", DateTime(timezone=True)),
    column("fechaliquidacion", DateTime(timezone=True)),
)

vw_contabilidad_pagos = table(
    "vw_contabilidad_pagos",
    column("fecha", Date),
    column("fechahora", DateTime(timezone=True)),
    column("folio", String),
    column("ridpedido", Integer),
    column("ridpago", Integer),
    column("tipo", String),
    column("concepto", String),
    column("subtotal", Numeric(12, 2)),
    column("iva", Numeric(12, 2)),
    column("total", Numeric(12, 2)),
    column("montoesperado", Numeric(12, 2)),
    column("metodo", String),
    column("canalcobro", String),
    column("idtransaccion", String),
    column("claverastreo", String),
    column("estatus", String),
    column("estadopedido", String),
    column("cliente", String),
)
