"""Modelo Pago (v2.2): transacciones CoDi, montos reales recibidos y conciliación."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow

TIPOS_PAGO = ("Anticipo", "Saldo", "Total")
METODOS_PAGO = ("CoDi", "Efectivo", "Transferencia")
CANALES_COBRO = ("QR", "Push", "QRImprimible", "Manual")
ESTADOS_PAGO = ("Pendiente", "Pagado", "Vencido", "Cancelado")
MOTIVOS_REVISION = ("MontoDistinto", "QRPagadoDosVeces", "PagoDeMas")
RESOLUCIONES_REVISION = ("Aceptado", "Rechazado")


class Pago(db.Model):
    __tablename__ = "pagos"
    __table_args__ = (
        db.CheckConstraint("monto > 0", name="ck_pagos_monto_positive"),
        db.CheckConstraint("montorecibido IS NULL OR montorecibido >= 0", name="ck_pagos_montorecibido_non_negative"),
        db.CheckConstraint(f"tipopago IN {TIPOS_PAGO}", name="ck_pagos_tipopago"),
        db.CheckConstraint(f"metodopago IN {METODOS_PAGO}", name="ck_pagos_metodopago"),
        db.CheckConstraint(f"canalcobro IN {CANALES_COBRO}", name="ck_pagos_canalcobro"),
        db.CheckConstraint(f"estado IN {ESTADOS_PAGO}", name="ck_pagos_estado"),
        db.CheckConstraint(
            f"motivorevision IS NULL OR motivorevision IN {MOTIVOS_REVISION}",
            name="ck_pagos_motivorevision",
        ),
        db.CheckConstraint(
            f"resolucionrevision IS NULL OR resolucionrevision IN {RESOLUCIONES_REVISION}",
            name="ck_pagos_resolucionrevision",
        ),
        db.UniqueConstraint("codiqrid", name="ux_pagos_codiqrid"),
        db.UniqueConstraint("peytransactionid", name="ux_pagos_peytransactionid"),
    )

    ridpago = db.Column(db.Integer, primary_key=True)
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False)
    ridqrimprimible = db.Column(db.Integer, db.ForeignKey("qrimprimibles.ridqrimprimible"), nullable=True)

    monto = db.Column(db.Numeric(12, 2), nullable=False)  # monto esperado
    montorecibido = db.Column(db.Numeric(12, 2), nullable=True)  # lo que de verdad cobró pey (0.01 en pruebas)
    tipopago = db.Column(db.String(20), nullable=False, default="Total")
    metodopago = db.Column(db.String(30), nullable=False, default="CoDi")
    canalcobro = db.Column(db.String(20), nullable=False, default="QR")
    referenciapago = db.Column(db.String(150), nullable=True)
    concepto = db.Column(db.String(100), nullable=True)
    codiqrid = db.Column(db.String(100), nullable=True)
    venceen = db.Column(db.DateTime(timezone=True), nullable=True)
    telefonopush = db.Column(db.String(10), nullable=True)
    peytransactionid = db.Column(db.String(100), nullable=True)
    trackingkey = db.Column(db.String(100), nullable=True)
    estado = db.Column(db.String(20), nullable=False, default="Pendiente")
    pagadoen = db.Column(db.DateTime(timezone=True), nullable=True)
    motivorevision = db.Column(db.String(30), nullable=True)
    resolucionrevision = db.Column(db.String(20), nullable=True)
    nota = db.Column(db.Text, nullable=True)
    fechapago = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)

    # Compatibilidad con v1 Payment
    @property
    def id(self) -> int:
        return self.ridpago

    @property
    def sale_id(self) -> int:
        return self.ridpedido

    @property
    def kind(self) -> str:
        return "deposit" if self.tipopago == "Anticipo" else "full"

    @property
    def method(self) -> str:
        if self.canalcobro == "Push":
            return "codi_push"
        if self.canalcobro == "QR":
            return "codi_qr"
        return "manual"

    @property
    def status(self) -> str:
        return self.estado.lower()

    @property
    def amount_received(self):
        return self.montorecibido

    @property
    def codi_qr_id(self):
        return self.codiqrid

    @property
    def pey_transaction_id(self):
        return self.peytransactionid

    @property
    def tracking_key(self):
        return self.trackingkey

    @property
    def push_phone(self):
        return self.telefonopush

    @property
    def paid_at(self):
        return self.pagadoen

    @property
    def created_at(self):
        return self.fechapago


# Alias
Payment = Pago
