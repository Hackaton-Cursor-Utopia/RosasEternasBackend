"""Resumen del panel de Miguel (`GET /api/dashboard`): solo lectura, con el ORM.

Reglas (las mismas de DataBase/reports.sql):
- "Venta" = pedido no cancelado que ya recibió dinero (`montopagado > 0`); se ubica
  por la fecha del pedido en hora de la Ciudad de México.
- Hoy / semana (desde el lunes) / mes (desde el día 1) terminan en este momento.
- IVA trasladado del mes: pagos que cuentan (`vw_contabilidad_pagos.estatus = 'Pagado'`)
  según la fecha de cada pago, igual que el CSV de contabilidad.
Todos los montos son Decimal; el servidor calcula todo y el front solo los muestra.
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import func, select

from ..extensions import db
from ..models import DetallePedido, Pago, Pedido, Producto, Sujeto
from ..models.views import vw_contabilidad_pagos, vw_saldos_clientes
from ..money import ZERO, quantize2, to_str
from ..timeutil import iso_z, local_day_range, to_local, utcnow
from .payments import REVIEW_CODES

STOCK_BAJO = 3  # "stock bajo" = de 1 a 3 piezas (igual que reports.sql)
TOP_ARREGLOS = 5
PROXIMAS_ENTREGAS = 5
INVENTARIO_VISIBLE = 6
PEDIDOS_ACTIVOS = ("Pendiente", "Taller", "Listo", "EnRuta")
_CLAVES_ESTADO = {"Pendiente": "pending", "Taller": "workshop", "Listo": "ready", "EnRuta": "en_route"}


def _vendida(*extra):
    return (Pedido.estadopedido != "Cancelado", Pedido.montopagado > 0, *extra)


def _periodo(desde: date, hasta: date) -> dict:
    inicio, fin = local_day_range(desde, hasta)
    cuenta, total, cobrado = db.session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(Pedido.total), 0),
            func.coalesce(func.sum(Pedido.montopagado), 0),
        ).where(*_vendida(Pedido.fechapedido >= inicio, Pedido.fechapedido < fin))
    ).one()
    total = Decimal(total)
    promedio = quantize2(total / cuenta) if cuenta else ZERO
    return {
        "from": desde.isoformat(),
        "to": hasta.isoformat(),
        "count": cuenta,
        "total": to_str(total),
        "amount_paid": to_str(Decimal(cobrado)),
        "average_ticket": to_str(promedio),
    }


def _iva_del_mes(desde: date, hasta: date) -> dict:
    view = vw_contabilidad_pagos
    pagos, base, iva, cobrado = db.session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(view.c.subtotal), 0),
            func.coalesce(func.sum(view.c.iva), 0),
            func.coalesce(func.sum(view.c.total), 0),
        ).where(view.c.estatus == "Pagado", view.c.fecha >= desde, view.c.fecha <= hasta)
    ).one()
    return {
        "from": desde.isoformat(),
        "to": hasta.isoformat(),
        "payments": pagos,
        "base": to_str(Decimal(base)),
        "tax": to_str(Decimal(iva)),
        "collected": to_str(Decimal(cobrado)),
    }


def _por_cobrar() -> dict:
    clientes, saldo = db.session.execute(
        select(func.count(), func.coalesce(func.sum(vw_saldos_clientes.c.saldo), 0)).where(
            vw_saldos_clientes.c.estado == "Con saldo"
        )
    ).one()
    return {"customers": clientes, "balance": to_str(Decimal(saldo))}


def _en_revision() -> dict:
    condicion = (Pago.motivorevision.is_not(None), Pago.resolucionrevision.is_(None))
    cuenta = db.session.scalar(select(func.count()).select_from(Pago).where(*condicion))
    filas = db.session.execute(
        select(Pago, Pedido.folio, Sujeto.nombrecompleto)
        .join(Pedido, Pedido.ridpedido == Pago.ridpedido)
        .join(Sujeto, Sujeto.ridsujeto == Pedido.ridsujeto)
        .where(*condicion)
        .order_by(Pago.pagadoen, Pago.ridpago)
        .limit(5)
    ).all()
    return {
        "count": cuenta,
        "items": [
            {
                "payment_id": pago.ridpago,
                "sale_id": pago.ridpedido,
                "folio": folio,
                "customer": cliente,
                "expected": to_str(pago.monto),
                "received": to_str(pago.montorecibido if pago.montorecibido is not None else pago.monto),
                "reason": REVIEW_CODES.get(pago.motivorevision),
                "paid_at": iso_z(pago.pagadoen),
            }
            for pago, folio, cliente in filas
        ],
    }


def _pedidos(hoy: date) -> dict:
    """Pedidos en marcha (con dinero recibido, sin cancelar ni entregar) y entregas programadas."""
    activos = _vendida(Pedido.estadopedido.in_(PEDIDOS_ACTIVOS))
    por_estado = {clave: 0 for clave in _CLAVES_ESTADO.values()}
    for estado, cuenta in db.session.execute(
        select(Pedido.estadopedido, func.count()).where(*activos).group_by(Pedido.estadopedido)
    ):
        por_estado[_CLAVES_ESTADO[estado]] = cuenta

    inicio_hoy, _ = local_day_range(hoy, None)
    atrasadas = db.session.scalar(
        select(func.count()).select_from(Pedido).where(*activos, Pedido.fechaentregaprogramada < inicio_hoy)
    )
    proximas = db.session.execute(
        select(Pedido, Sujeto.nombrecompleto)
        .join(Sujeto, Sujeto.ridsujeto == Pedido.ridsujeto)
        .where(*activos, Pedido.fechaentregaprogramada >= inicio_hoy)
        .order_by(Pedido.fechaentregaprogramada, Pedido.ridpedido)
        .limit(PROXIMAS_ENTREGAS)
    ).all()
    return {
        "by_status": por_estado,
        "total": sum(por_estado.values()),
        "overdue_deliveries": atrasadas,
        "upcoming_deliveries": [
            {
                "sale_id": pedido.ridpedido,
                "folio": pedido.folio,
                "customer": cliente,
                "delivery_at": iso_z(pedido.fechaentregaprogramada),
                "delivery_type": "delivery" if pedido.tipoentrega == "Envio" else "pickup",
                "order_status": pedido.estadopedido,
                "balance": to_str(pedido.saldo),
            }
            for pedido, cliente in proximas
        ],
    }


def _inventario() -> dict:
    """Agotados (stock 0) y stock bajo (1 a 3) de los arreglos activos; la lista pone primero los agotados."""
    activos = Producto.activo.is_(True)
    filas = db.session.execute(
        select(Producto.ridproducto, Producto.sku, Producto.nombreramo, Producto.stock)
        .where(activos, Producto.stock <= STOCK_BAJO)
        .order_by(Producto.stock, Producto.nombreramo)
    ).all()
    agotados = [f for f in filas if f.stock <= 0]
    return {
        "low_threshold": STOCK_BAJO,
        "out_of_stock": len(agotados),
        "low_stock": len(filas) - len(agotados),
        "attention_items": [
            {"product_id": r.ridproducto, "sku": r.sku, "name": r.nombreramo, "stock": max(r.stock, 0)}
            for r in filas[:INVENTARIO_VISIBLE]
        ],
    }


def _mas_vendidos(desde: date, hasta: date) -> list[dict]:
    inicio, fin = local_day_range(desde, hasta)
    unidades = func.sum(DetallePedido.cantidad)
    ingreso = func.sum(DetallePedido.total)
    filas = db.session.execute(
        select(DetallePedido.nombreproducto, unidades, ingreso)
        .join(Pedido, Pedido.ridpedido == DetallePedido.ridpedido)
        .where(*_vendida(Pedido.fechapedido >= inicio, Pedido.fechapedido < fin))
        .group_by(DetallePedido.nombreproducto)
        .order_by(unidades.desc(), ingreso.desc(), DetallePedido.nombreproducto)
        .limit(TOP_ARREGLOS)
    ).all()
    return [{"name": nombre, "units": int(u), "revenue": to_str(Decimal(i))} for nombre, u, i in filas]


def build_dashboard() -> dict:
    ahora = utcnow()
    hoy = to_local(ahora).date()
    lunes = hoy - timedelta(days=hoy.weekday())
    mes = hoy.replace(day=1)
    return {
        "generated_at": iso_z(ahora),
        "today": hoy.isoformat(),
        "sales": {
            "today": _periodo(hoy, hoy),
            "week": _periodo(lunes, hoy),
            "month": _periodo(mes, hoy),
        },
        "receivable": _por_cobrar(),
        "tax_month": _iva_del_mes(mes, hoy),
        "reviews": _en_revision(),
        "orders": _pedidos(hoy),
        "inventory": _inventario(),
        "top_products_month": _mas_vendidos(mes, hoy),
    }
