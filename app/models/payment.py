"""pagos: cada cobro de un pedido (anticipo, saldo o total)."""

from __future__ import annotations

from ..extensions import db
from ._base import money, pk, timestamp

TIPOS_PAGO = ("Anticipo", "Saldo", "Total")
METODOS_PAGO = ("CoDi", "Efectivo", "Transferencia")
CANALES_COBRO = ("QR", "Push", "QRImprimible", "Manual")
ESTADOS_COBRO = ("Pendiente", "Pagado", "Vencido", "Cancelado")
RESOLUCIONES = ("Aceptado", "Rechazado")

# El dinero no es el esperado (o no se debía): no cuenta hasta que Miguel acepte.
MOTIVOS_NO_CUENTAN = ("MontoDistinto", "QRPagadoDosVeces", "PagoDeMas", "PagoTrasCancelar")
# El dinero es correcto y la revisión es operativa: cuenta salvo que se rechace.
MOTIVOS_CUENTAN = ("SinStock", "QRInactivo")
MOTIVOS_REVISION = MOTIVOS_NO_CUENTAN + MOTIVOS_CUENTAN


class Pago(db.Model):
    __tablename__ = "pagos"
    __table_args__ = (
        db.UniqueConstraint("codiqrid", name="ux_pagos_codiqrid"),
        db.UniqueConstraint("peytransactionid", name="ux_pagos_peytransactionid"),
        db.Index("ix_pagos_pedido", "ridpedido"),
        db.Index("ix_pagos_estado_venceen", "estado", "venceen"),
    )

    ridpago = pk()
    ridpedido = db.Column(db.Integer, db.ForeignKey("pedidos.ridpedido"), nullable=False)
    ridqrimprimible = db.Column(db.Integer, db.ForeignKey("qrimprimibles.ridqrimprimible"))
    monto = money()  # monto esperado
    montorecibido = money(nullable=True)  # lo que reporta pey
    tipopago = db.Column(db.String(20), nullable=False)
    metodopago = db.Column(db.String(30), nullable=False, default="CoDi", server_default="CoDi")
    canalcobro = db.Column(db.String(20), nullable=False, default="QR", server_default="QR")
    referenciapago = db.Column(db.String(150))
    concepto = db.Column(db.String(100))
    # IDC del QR, o transactionId de la notificación push.
    codiqrid = db.Column(db.String(100))
    venceen = timestamp()
    telefonopush = db.Column(db.String(10))
    peytransactionid = db.Column(db.String(100))
    trackingkey = db.Column(db.String(100))
    estado = db.Column(db.String(20), nullable=False, default="Pendiente", server_default="Pendiente")
    pagadoen = timestamp()
    motivorevision = db.Column(db.String(30))
    resolucionrevision = db.Column(db.String(20))
    nota = db.Column(db.Text)
    fechapago = timestamp(auto=True)  # cuándo se creó el cobro
    qrstring = db.Column(db.Text)

    pedido = db.relationship("Pedido", back_populates="pagos")

    @property
    def cuenta(self) -> bool:
        """¿Abona al pedido? Misma regla que la vista vw_contabilidad_pagos."""
        if self.estado != "Pagado" or self.resolucionrevision == "Rechazado":
            return False
        return (
            self.motivorevision is None
            or self.motivorevision in MOTIVOS_CUENTAN
            or self.resolucionrevision == "Aceptado"
        )

    @property
    def por_revisar(self) -> bool:
        return self.motivorevision is not None and self.resolucionrevision is None

    @property
    def es_codi(self) -> bool:
        return self.metodopago == "CoDi"
