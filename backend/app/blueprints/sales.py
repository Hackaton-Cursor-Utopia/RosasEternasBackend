"""Endpoints de Pedidos y Ventas (v2.2): Checkout, LibroPedidos y VendedorExpress."""

from __future__ import annotations

import uuid
from decimal import Decimal
from flask import Blueprint, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..models.customer import Sujeto
from ..models.sale import Dedicatoria, DetallePedido, Envio, Pedido, Sale
from ..money import D
from ..timeutil import utcnow

bp = Blueprint("sales", __name__)


def _serialize_pedido_front(p: Pedido) -> dict:
    det = p.detalles[0] if p.detalles else None
    env = p.envio
    ded = det.dedicatoria if det else None

    # Mapeo de estados del modelo a los usados por el frontend
    estado_map = {
        "Pendiente": "taller",
        "Taller": "taller",
        "Listo": "listo",
        "EnRuta": "envio",
        "Entregado": "entregado",
        "Cancelado": "entregado",
    }
    estado_front = estado_map.get(p.estadopedido, "taller")

    direccion = ""
    if p.tipoentrega == "Envio" and env:
        direccion = f"{env.callenumero}, Col. {env.colonia}, C.P. {env.codigopostal}, {env.ciudad}"
        if env.referencias:
            direccion += f" (Ref: {env.referencias})"
    else:
        direccion = "Atelier Coyoacán / Recolección en mostrador"

    return {
        "id": str(p.ridpedido),
        "folio": p.folio,
        "fecha": p.fechapedido.strftime("%d %b %Y"),
        "clienteNombre": p.cliente.nombrecompleto if p.cliente else "Cliente General",
        "clienteTelefono": p.cliente.telefono if p.cliente else "",
        "clienteCorreo": p.cliente.email if p.cliente else None,
        "productoNombre": det.nombreproducto if det else "Ramo de Rosas Eternas",
        "productoPiezas": 12,
        "entrega": "envio" if p.tipoentrega == "Envio" else "recoger",
        "direccion": direccion,
        "sucursalNombre": "Atelier Coyoacán",
        "modalidad": "anticipo" if p.modalidadpago == "Anticipo" else "completo",
        "total": float(p.total),
        "pagadoHoy": float(p.montopagado),
        "saldoRestante": float(p.saldo),
        "estado": estado_front,
        "referencia": f"HBE-{p.folio.replace('DE-', '')}",
        "estadoPago": p.estadopago,
        "fechaPago": p.liquidadoen.strftime("%H:%M") if p.liquidadoen else None,
        "tipoVenta": "existencia" if p.canal == "PuntoVenta" else "encargo",
        "notaInterna": p.notainterna or "",
        "dedicatoriaPara": ded.para if ded else None,
        "dedicatoriaDe": ded.departede if ded else None,
        "dedicatoriaMensaje": ded.mensaje if ded else None,
        "activo": p.estadopedido != "Cancelado",
    }


@bp.route("/api/pedidos", methods=["GET"])
@bp.route("/api/sales", methods=["GET"])
def list_pedidos():
    """Listado reactivo de pedidos para LibroPedidos."""
    query = Pedido.query.order_by(Pedido.fechapedido.desc())
    pedidos = query.all()
    return jsonify([_serialize_pedido_front(p) for p in pedidos])


@bp.route("/api/pedidos", methods=["POST"])
@bp.route("/api/sales", methods=["POST"])
def post_pedido():
    """Crea un pedido desde el Checkout público o desde VendedorExpress."""
    data = request.get_json(force=True, silent=True) or {}

    folio = str(data.get("folio") or f"DE-{uuid.uuid4().hex[:8].upper()}")
    nombre_cliente = str(data.get("clienteNombre") or "Cliente Mostrador").strip()
    tel_raw = str(data.get("clienteTelefono") or "5500000000").strip()
    tel_clean = "".join(filter(str.isdigit, tel_raw))[-10:]
    email = data.get("clienteCorreo")

    # 1. Buscar o crear Sujeto (Cliente)
    sujeto = Sujeto.query.filter_by(telefono=tel_clean).first() if tel_clean else None
    if not sujeto:
        sujeto = Sujeto(
            nombrecompleto=nombre_cliente,
            telefono=tel_clean or None,
            email=email or None,
            aceptawhatsapp=bool(data.get("aceptaWhatsApp", True)),
        )
        db.session.add(sujeto)
        db.session.flush()

    # 2. Calcular montos
    total = D(data.get("total") or 0)
    pagado_hoy = D(data.get("pagadoHoy") or 0)
    saldo = total - pagado_hoy if total >= pagado_hoy else Decimal("0.00")
    
    tasa_iva = Decimal("0.1600")
    subtotal = round(total / (Decimal("1.00") + tasa_iva), 2)
    iva = total - subtotal

    modalidad_str = "Anticipo" if str(data.get("modalidad")).lower() == "anticipo" else "Completo"
    entrega_str = "Envio" if str(data.get("entrega")).lower() == "envio" else "Recoger"
    canal_str = "Express" if data.get("tipoVenta") in ("existencia", "encargo") else "TiendaWeb"

    estado_pago = "paid" if saldo <= 0 else ("partial" if pagado_hoy > 0 else "pending")

    # 3. Crear Pedido
    pedido = Pedido(
        folio=folio,
        tokenseguimiento=uuid.uuid4().hex,
        ridsujeto=sujeto.ridsujeto,
        canal=canal_str,
        tipoentrega=entrega_str,
        modalidadpago=modalidad_str,
        subtotal=subtotal,
        iva=iva,
        costoenvio=Decimal("99.00") if entrega_str == "Envio" else Decimal("0.00"),
        total=total,
        montopagado=pagado_hoy,
        saldo=saldo,
        estadopedido="Taller",
        estadopago=estado_pago,
        liquidadoen=utcnow() if estado_pago == "paid" else None,
        notainterna=data.get("notaInterna"),
    )
    db.session.add(pedido)
    db.session.flush()

    # 4. Detalle del pedido
    nombre_producto = str(data.get("productoNombre") or "Ramo de Rosas Eternas")
    detalle = DetallePedido(
        ridpedido=pedido.ridpedido,
        nombreproducto=nombre_producto,
        cantidad=1,
        preciounitario=total,
        tasaiva=tasa_iva,
        iva=iva,
        subtotal=subtotal,
        total=total,
    )
    db.session.add(detalle)
    db.session.flush()

    # 5. Dedicatoria (si existe)
    if data.get("dedicatoriaPara") or data.get("dedicatoriaMensaje"):
        ded = Dedicatoria(
            riddetallepedido=detalle.riddetalle,
            para=data.get("dedicatoriaPara"),
            departede=data.get("dedicatoriaDe"),
            mensaje=data.get("dedicatoriaMensaje"),
        )
        db.session.add(ded)

    # 6. Datos de Envío (si aplica)
    if entrega_str == "Envio":
        env = Envio(
            ridpedido=pedido.ridpedido,
            nombrereceptor=nombre_cliente,
            telefonoreceptor=tel_clean,
            callenumero=str(data.get("direccion") or "Dirección CDMX")[:150],
            colonia="CDMX",
            codigopostal="06700",
            ciudad="CDMX",
            referencias=data.get("referencias"),
        )
        db.session.add(env)

    db.session.commit()
    return jsonify(_serialize_pedido_front(pedido)), 201


@bp.route("/api/pedidos/<folio>/estado", methods=["PATCH"])
def patch_estado_pedido(folio: str):
    """Actualiza el estado operativo del pedido (Taller, Listo, EnRuta, Entregado)."""
    pedido = Pedido.query.filter_by(folio=folio.upper()).first()
    if not pedido:
        raise AppError("Pedido no encontrado.", status=404, code="NOT_FOUND")

    data = request.get_json(force=True, silent=True) or {}
    nuevo_estado = str(data.get("estado", "")).lower()

    mapa = {
        "taller": "Taller",
        "listo": "Listo",
        "envio": "EnRuta",
        "entregado": "Entregado",
    }
    if nuevo_estado in mapa:
        pedido.estadopedido = mapa[nuevo_estado]
        db.session.commit()

    return jsonify({"ok": True, "pedido": _serialize_pedido_front(pedido)})


@bp.route("/api/pedidos/<folio>/liquidar", methods=["POST"])
def post_liquidar_pedido(folio: str):
    """Liquida el saldo pendiente de un pedido."""
    pedido = Pedido.query.filter_by(folio=folio.upper()).first()
    if not pedido:
        raise AppError("Pedido no encontrado.", status=404, code="NOT_FOUND")

    pedido.montopagado = pedido.total
    pedido.saldo = Decimal("0.00")
    pedido.estadopago = "paid"
    pedido.liquidadoen = utcnow()
    db.session.commit()

    return jsonify({"ok": True, "pedido": _serialize_pedido_front(pedido)})
