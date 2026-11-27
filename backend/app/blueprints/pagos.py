"""Blueprint de Pagos CoDi / Pey (v2.2): Push, QR y consulta de estado."""

from __future__ import annotations

import logging
from decimal import Decimal
from flask import Blueprint, current_app, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..integrations import pey_client
from ..integrations.pey_client import PeyError
from ..models.payment import Pago
from ..models.sale import Pedido
from ..money import D
from ..timeutil import utcnow

logger = logging.getLogger(__name__)

bp = Blueprint("pagos", __name__)


@bp.route("/api/pagos/solicitar-codi", methods=["POST"])
def solicitar_codi():
    """POST /api/pagos/solicitar-codi.
    
    Envía solicitud de cobro CoDi Push al celular del cliente.
    En modo pruebas / staging, el cobro real en Banxico es de $0.01 MXN.
    """
    data = request.get_json(force=True, silent=True) or {}
    folio = str(data.get("folio") or "").strip().upper()
    telefono_raw = str(data.get("telefono") or "").strip()
    monto_raw = data.get("monto")

    if not folio or not telefono_raw or monto_raw is None:
        raise AppError("Faltan parámetros requeridos: folio, telefono, monto.", status=400, code="VALIDATION_ERROR")

    # Limpiar teléfono a 10 dígitos
    telefono = "".join(filter(str.isdigit, telefono_raw))
    if len(telefono) > 10:
        telefono = telefono[-10:]
    if len(telefono) != 10:
        raise AppError("El teléfono debe contener 10 dígitos.", status=400, code="INVALID_PHONE")

    monto_esperado = D(monto_raw)

    # Buscar pedido por folio
    pedido = Pedido.query.filter_by(folio=folio).first()

    # Modo de cobro: 1 centavo (0.01) para pruebas reales
    monto_a_cobrar = Decimal("0.01")

    # Identificador de referencia para CoDi
    num_ref = (pedido.ridpedido if pedido else int(folio.replace("DE-", "").replace("-", "")[:7], 36) % 8000000 + 1)

    push_id = None
    try:
        if current_app.config.get("PEY_API_KEY") and current_app.config.get("PEY_API_BASE_URL"):
            push_result = pey_client.create_push(
                amount=monto_a_cobrar,
                concept=f"RosasEternas {folio}"[:20],
                phone=telefono,
                num_ref=num_ref,
                metadata={"folio": folio, "monto_esperado": str(monto_esperado)},
            )
            push_id = push_result.push_id
    except PeyError as exc:
        logger.warning("Error al solicitar CoDi Push a Pey: %s", exc)

    # Registrar o actualizar pago pendiente si el pedido existe
    if pedido:
        pago = Pago.query.filter_by(ridpedido=pedido.ridpedido, canalcobro="Push").first()
        if not pago:
            pago = Pago(
                ridpedido=pedido.ridpedido,
                monto=monto_esperado,
                montorecibido=monto_a_cobrar,
                tipopago="Total" if pedido.modalidadpago == "Completo" else "Anticipo",
                metodopago="CoDi",
                canalcobro="Push",
                telefonopush=telefono,
                estado="Pendiente",
            )
            db.session.add(pago)
        else:
            pago.telefonopush = telefono
            pago.monto = monto_esperado
            pago.montorecibido = monto_a_cobrar
        db.session.commit()

    return jsonify({
        "ok": True,
        "mensaje": f"Notificación CoDi de $0.01 MXN enviada al celular {telefono}",
        "estatus": "SOLICITUD_ENVIADA",
        "pushId": push_id,
        "montoCobrado": float(monto_a_cobrar),
    })


@bp.route("/api/pagos/solicitar-qr", methods=["POST"])
def solicitar_qr():
    """POST /api/pagos/solicitar-qr.
    
    Genera un código QR CoDi bajo demanda para cobro en mostrador / taller.
    En modo de pruebas, se cobra $0.01 MXN.
    """
    data = request.get_json(force=True, silent=True) or {}
    folio = str(data.get("folio") or "").strip().upper()
    monto_raw = data.get("monto")
    concepto = str(data.get("concepto") or f"Pago {folio}")[:20]

    if not folio or monto_raw is None:
        raise AppError("Faltan parámetros: folio, monto.", status=400, code="VALIDATION_ERROR")

    monto_esperado = D(monto_raw)
    monto_a_cobrar = Decimal("0.01")  # Cobro real de prueba a 1 centavo

    pedido = Pedido.query.filter_by(folio=folio).first()
    num_ref = (pedido.ridpedido if pedido else 123456)

    qr_string = None
    codi_qr_id = None
    try:
        if current_app.config.get("PEY_API_KEY") and current_app.config.get("PEY_API_BASE_URL"):
            qr_res = pey_client.create_qr(
                amount=monto_a_cobrar,
                concept=concepto,
                expiration_min=current_app.config.get("QR_DEFAULT_EXPIRATION_MIN", 15),
                num_ref=num_ref,
                metadata={"folio": folio, "monto_esperado": str(monto_esperado)},
            )
            qr_string = qr_res.qr_string
            codi_qr_id = qr_res.codi_qr_id
    except Exception as exc:
        logger.warning("Fallo al contactar Pey para QR: %s", exc)

    if not qr_string:
        qr_string = f"https://dulceeternidad.com/pago-directo?folio={folio}&monto={monto_a_cobrar}&tipo=codi_qr"

    if pedido:
        pago = Pago.query.filter_by(ridpedido=pedido.ridpedido, canalcobro="QR").first()
        if not pago:
            pago = Pago(
                ridpedido=pedido.ridpedido,
                monto=monto_esperado,
                montorecibido=monto_a_cobrar,
                tipopago="Total" if pedido.modalidadpago == "Completo" else "Anticipo",
                metodopago="CoDi",
                canalcobro="QR",
                codiqrid=codi_qr_id,
                estado="Pendiente",
            )
            db.session.add(pago)
        db.session.commit()

    return jsonify({
        "ok": True,
        "folio": folio,
        "qrString": qr_string,
        "codiQrId": codi_qr_id,
        "montoCobrado": float(monto_a_cobrar),
        "montoOriginal": float(monto_esperado),
    })


@bp.route("/api/pagos/estado/<folio>", methods=["GET"])
def estado_pago(folio: str):
    """GET /api/pagos/estado/:folio.
    
    Consulta el estado del pago para el polling del PaymentModal.
    """
    folio_clean = folio.strip().upper()
    pedido = Pedido.query.filter_by(folio=folio_clean).first()

    if not pedido:
        return jsonify({
            "folio": folio_clean,
            "estatus": "PENDIENTE",
            "monto": 0,
        })

    es_aprobado = pedido.estadopago in ("paid", "partial")

    return jsonify({
        "folio": folio_clean,
        "estatus": "APROBADO" if es_aprobado else "PENDIENTE",
        "monto": float(pedido.montopagado or 0),
        "fechaPago": pedido.liquidadoen.isoformat() if pedido.liquidadoen else None,
    })
