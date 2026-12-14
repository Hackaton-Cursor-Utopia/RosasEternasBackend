"""QR imprimible (expiration = 0) y la venta que se crea por cada pago (D10).

Según la documentación de pey, un QR sin vencimiento se puede pagar varias
veces: cada pago genera una venta nueva. Falta verificarlo con $0.01 real
antes de imprimir.
"""

from __future__ import annotations

import secrets
import uuid

from sqlalchemy import select

from ..errors import AppError
from ..extensions import db
from ..integrations import pey_client
from ..integrations.pey_client import PaymentNotice
from ..models import DetallePedido, Pago, Pedido, Producto, QRImprimible
from ..money import ZERO
from . import customers
from .ledger import append_note, recompute_order
from .pricing import LineIn, calc_totals
from .products import final_price


def concept_for(product_name: str) -> str:
    return f"Dulce Eternidad {product_name}"[: pey_client.CONCEPT_MAX]


def create_printable_qr(product_id: int, *, force_new: bool = False) -> tuple[QRImprimible, bool]:
    """Devuelve (qr, creado). Si ya hay uno vigente con el mismo precio se reutiliza."""
    try:
        product = db.session.get(Producto, product_id, with_for_update=True, populate_existing=True)
        if product is None:
            raise AppError("Producto no encontrado.", code="NOT_FOUND")
        if not product.activo:
            raise AppError("El producto está inactivo.", code="CONFLICT")
        amount = final_price(product)
        if not force_new:
            existing = db.session.scalars(
                select(QRImprimible)
                .where(
                    QRImprimible.ridproducto == product_id,
                    QRImprimible.activo.is_(True),
                    QRImprimible.monto == amount,
                )
                .order_by(QRImprimible.ridqrimprimible.desc())
            ).first()
            if existing is not None:
                db.session.commit()
                return existing, False
        pey_client.check_amount(amount)
        # La fila se inserta con marcadores para obtener numref; solo se confirma
        # si pey crea el QR (si falla, todo se deshace).
        placeholder = f"pendiente-{uuid.uuid4().hex}"
        qr = QRImprimible(
            ridproducto=product_id, monto=amount, codiqrid=placeholder, qrstring=placeholder, activo=True
        )
        db.session.add(qr)
        db.session.flush()
        result = pey_client.create_qr(
            amount,
            concept_for(product.nombreramo),
            num_ref=qr.numref,
            expiration_seconds=0,
            metadata={"printableQrId": qr.ridqrimprimible},
        )
        qr.codiqrid = result.codi_qr_id
        qr.qrstring = result.qr_string
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return qr, True


def deactivate(qr_id: int) -> QRImprimible:
    """Solo local: pey no permite anular un QR. Si alguien lo paga, se registra
    y queda en revisión."""
    qr = db.session.get(QRImprimible, qr_id)
    if qr is None:
        raise AppError("QR imprimible no encontrado.", code="NOT_FOUND")
    qr.activo = False
    db.session.commit()
    return qr


def register_payment(found: QRImprimible, notice: PaymentNotice):
    """Crea la venta, su pago y la alerta. El dinero ya llegó: siempre se registra."""
    from .payments import APPLIED, DUPLICATE, REVIEW, ApplyResult, notify, transaction_exists
    from .sales import default_branch, hash_token, new_folio

    qr = db.session.get(
        QRImprimible, found.ridqrimprimible, with_for_update=True, populate_existing=True
    )
    if transaction_exists(notice.transaction_id):
        return ApplyResult(DUPLICATE)
    product = db.session.get(Producto, qr.ridproducto, populate_existing=True)
    totals = calc_totals([LineIn(qty=1, tax_rate=product.tasaiva, unit_gross=qr.monto)])
    line = totals.lines[0]
    customer = customers.walk_in_customer()

    order = Pedido(
        folio=new_folio(),
        tokenseguimiento=hash_token(secrets.token_urlsafe(24)),
        ridsujeto=customer.ridsujeto,
        canal="PuntoVenta",
        origencontacto="Presencial",
        tipoentrega="Recoger",
        ridsucursalrecoger=default_branch().ridsucursal,
        subtotal=totals.subtotal,
        iva=totals.tax_total,
        total=totals.total,
        montopagado=ZERO,
        saldo=totals.total,
        notainterna=f"Venta por QR impreso #{qr.ridqrimprimible}.",
    )
    order.cliente = customer
    db.session.add(order)
    db.session.flush()
    db.session.add(
        DetallePedido(
            ridpedido=order.ridpedido,
            ridproducto=product.ridproducto,
            nombreproducto=product.nombreramo,
            cantidad=1,
            preciounitario=line.unit_net,
            tasaiva=product.tasaiva,
            iva=line.line_tax,
            subtotal=line.line_subtotal,
            total=line.line_total,
            desdeinventario=True,
        )
    )
    payment = Pago(
        ridpedido=order.ridpedido,
        ridqrimprimible=qr.ridqrimprimible,
        monto=qr.monto,
        montorecibido=notice.amount,
        tipopago="Total",
        metodopago="CoDi",
        canalcobro="QRImprimible",
        concepto=concept_for(product.nombreramo),
        estado="Pagado",
        peytransactionid=notice.transaction_id,
        trackingkey=notice.tracking_key[:100] if notice.tracking_key else None,
        pagadoen=notice.date_paid,
    )
    if notice.amount != qr.monto:
        payment.motivorevision = "MontoDistinto"
    elif not qr.activo or not product.activo:
        payment.motivorevision = "QRInactivo"
        payment.nota = append_note(None, "El QR o el arreglo estaban desactivados.")
    elif final_price(product) != qr.monto:
        payment.motivorevision = "QRInactivo"
        payment.nota = append_note(None, "El precio del arreglo cambió desde que se imprimió el QR.")
    db.session.add(payment)
    db.session.flush()

    shortages = recompute_order(order)
    notify(order, payment, notice.amount, shortages)
    return ApplyResult(REVIEW if payment.por_revisar or shortages else APPLIED, payment)
