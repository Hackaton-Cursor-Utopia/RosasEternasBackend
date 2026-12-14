"""Pruebas contra Postgres real (D13), sin red externa.

- La base de TEST_DATABASE_URL se BORRA y se migra al inicio; su nombre debe
  terminar en `_test`.
- pey y R2 se reemplazan con dobles; cualquier conexión que no sea local falla.
- No se deja un contexto de aplicación abierto durante las peticiones (cada
  una usa su propia sesión, como en producción): para tocar la base en una
  prueba, usar `with app.app_context():`.
"""

import json
import socket
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
# Deja que `tests/test_storage_local.py` (de José, sin cambios) haga `import storage`.
sys.path.insert(0, str(BACKEND_DIR / "app" / "integrations"))

import pytest
from flask_migrate import upgrade as flask_migrate_upgrade
from sqlalchemy import text
from standardwebhooks.webhooks import Webhook
from werkzeug.security import generate_password_hash

from app import create_app
from app.config import TestConfig
from app.extensions import db, limiter
from app.integrations import pey_client
from app.integrations import storage as app_storage
from app.integrations.pey_client import PeyError, PushResult, QrResult
from app.models import (
    CatalogoDescriptivo,
    CatalogoMaestro,
    ConfiguracionNegocio,
    Producto,
    Sucursal,
    Sujeto,
    Usuario,
)

ADMIN_PASSWORD = "clave-de-prueba-123"
LOCAL_HOSTS = ("127.0.0.1", "::1", "localhost")

TABLES = (
    "alertas, webhookeventos, idempotenciaclaves, pagos, envios, dedicatorias, detalleextras, detallepersonalizacion, "
    "detallepedido, pedidos, qrimprimibles, productoatributos, productos, catalogodescriptivo, "
    "catalogomaestro, configuracionnegocio, empleados, sucursales, usuarios, sujetos"
)


@pytest.fixture(autouse=True)
def _no_external_network(monkeypatch):
    """Ninguna prueba puede salir a internet (ni a pey ni a R2)."""
    real_connect = socket.socket.connect
    real_getaddrinfo = socket.getaddrinfo

    def connect(sock, address):
        if sock.family in (socket.AF_INET, socket.AF_INET6) and address[0] not in LOCAL_HOSTS:
            raise AssertionError(f"Una prueba intentó conectarse a {address[0]}")
        return real_connect(sock, address)

    def getaddrinfo(host, *args, **kwargs):
        if host not in (None, *LOCAL_HOSTS):
            raise AssertionError(f"Una prueba intentó resolver {host}")
        return real_getaddrinfo(host, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.fixture(scope="session")
def _schema_ready():
    application = create_app("test")
    with application.app_context():
        url = db.engine.url
        if not (url.database or "").endswith("_test"):
            pytest.exit("TEST_DATABASE_URL debe apuntar a una base cuyo nombre termine en _test.")
        try:
            with db.engine.begin() as connection:
                connection.execute(text("DROP SCHEMA public CASCADE"))
                connection.execute(text("CREATE SCHEMA public"))
        except Exception as exc:  # noqa: BLE001
            pytest.skip(f"Postgres de pruebas no disponible: {exc}")
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR), revision="head")
        db.engine.dispose()


def seed_base() -> None:
    """Datos mínimos, equivalentes a DataBase/seed.sql."""
    walk_in = Sujeto(nombrecompleto="Cliente de mostrador")
    db.session.add(walk_in)
    db.session.flush()
    for key, value in (
        ("CostoEnvioCDMX", "120.00"),
        ("PorcentajeAnticipo", "50"),
        ("RidSujetoMostrador", str(walk_in.ridsujeto)),
    ):
        db.session.add(ConfiguracionNegocio(clave=key, valor=value))
    db.session.add(Sucursal(
        nombre="Local Dulce Eternidad (UPIICSA)",
        direccion="Av. Té 950, Col. Granjas México, Iztacalco, C.P. 08400",
    ))
    catalogs = {
        "Ocasiones": [("san-valentin", "San Valentín", {}), ("navidad", "Navidad", {})],
        "Colecciones": [("clasicos", "Clásicos Eternos", {})],
        "ColoresRosas": [("vino-tinto", "Vino Tinto Real", {"valorhex": "#6b1d2f"})],
        "Listones": [("morado", "Morado Real", {"valorhex": "#6d28d9"})],
        "Papeles": [("marfil", "Traslúcido Marfil", {"valorhex": "#f5efe6"})],
        "Extras": [("perlas", "Corona de Perlas Artesanal", {"precioextra": Decimal("150.00")})],
        "TarifasPorRosa": [
            ("desde-1", "Desde 1 rosa", {"valornumerico": 1, "precioextra": Decimal("30.00")}),
            ("desde-12", "Desde 12 rosas", {"valornumerico": 12, "precioextra": Decimal("25.00")}),
        ],
    }
    for name, items in catalogs.items():
        master = CatalogoMaestro(nombrecatalogo=name)
        db.session.add(master)
        db.session.flush()
        for order, (key, label, extra) in enumerate(items):
            db.session.add(
                CatalogoDescriptivo(
                    ridcatalogo=master.ridcatalogo, clave=key, nombreitem=label, orden=order, **extra
                )
            )
    db.session.commit()


@pytest.fixture()
def app(_schema_ready):
    application = create_app("test")
    with application.app_context():
        limiter.reset()
        with db.engine.begin() as connection:
            connection.execute(text(f"TRUNCATE {TABLES} RESTART IDENTITY CASCADE"))
        seed_base()
    yield application
    with application.app_context():
        db.engine.dispose()


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def make_user(app):
    def _make(username: str = "miguel", password: str = ADMIN_PASSWORD, **fields) -> int:
        with app.app_context():
            person = Sujeto(nombrecompleto=f"Persona {username}")
            db.session.add(person)
            db.session.flush()
            user = Usuario(
                ridsujeto=person.ridsujeto,
                username=username,
                passwordhash=generate_password_hash(password),
                rol="Admin",
                **fields,
            )
            db.session.add(user)
            db.session.commit()
            return user.ridusuario

    return _make


@pytest.fixture()
def admin(app, make_user):
    """Cliente HTTP con la sesión de Miguel iniciada."""
    make_user()
    http = app.test_client()
    response = http.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD})
    assert response.status_code == 200, response.get_json()
    return http


@pytest.fixture()
def make_product(app):
    def _make(name: str = "Ramo Café Toffee", price_net: str = "301.72", stock: int = 5, **fields) -> int:
        with app.app_context():
            product = Producto(
                sku=fields.pop("sku", f"T-{uuid.uuid4().hex[:10]}"),
                nombreramo=name,
                preciosiniva=Decimal(price_net),
                stock=stock,
                **fields,
            )
            db.session.add(product)
            db.session.commit()
            return product.ridproducto

    return _make


@dataclass
class FakePey:
    """Reemplaza a pey_client en pruebas (D1). Nunca habla con pey."""

    qr_calls: list = field(default_factory=list)
    push_calls: list = field(default_factory=list)
    transactions: list = field(default_factory=list)  # GET /transaction/api-key
    by_qr: dict = field(default_factory=dict)  # GET /transaction/codi/qr/:id
    by_id: dict = field(default_factory=dict)  # GET /transaction/:id
    fail_create: Exception | None = None
    fail_list: Exception | None = None
    fail_lookup: Exception | None = None
    counter: int = 0

    def _next(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}-{self.counter:06d}"

    def create_qr(self, amount, concept, *, num_ref, expiration_seconds, metadata=None):
        pey_client.check_amount(amount)
        if self.fail_create:
            raise self.fail_create
        qr_id = self._next("idc")
        self.qr_calls.append(
            dict(
                amount=amount,
                concept=concept,
                num_ref=num_ref,
                expiration_seconds=expiration_seconds,
                metadata=metadata,
                id=qr_id,
            )
        )
        return QrResult(codi_qr_id=qr_id, qr_string=f'{{"TYP":20,"id":"{qr_id}"}}')

    def create_push(self, amount, concept, phone, *, num_ref, expiration_seconds=360, metadata=None):
        pey_client.check_amount(amount)
        if self.fail_create:
            raise self.fail_create
        transaction_id = self._next("pn")
        self.push_calls.append(
            dict(
                amount=amount,
                concept=concept,
                phone=phone,
                num_ref=num_ref,
                expiration_seconds=expiration_seconds,
                metadata=metadata,
                id=transaction_id,
            )
        )
        return PushResult(transaction_id=transaction_id, codi_id="0" * 20)

    def list_transactions(self):
        if self.fail_list:
            raise self.fail_list
        return list(self.transactions)

    def qr_transactions(self, qr_id):
        if self.fail_lookup:
            raise self.fail_lookup
        return list(self.by_qr.get(qr_id, []))

    def get_transaction(self, transaction_id):
        if self.fail_lookup:
            raise self.fail_lookup
        if transaction_id not in self.by_id:
            raise PeyError("pey respondió 404.", status=404)
        return self.by_id[transaction_id]


@pytest.fixture()
def fake_pey(monkeypatch):
    fake = FakePey()
    for name in ("create_qr", "create_push", "list_transactions", "qr_transactions", "get_transaction"):
        monkeypatch.setattr(pey_client, name, getattr(fake, name))
    return fake


@dataclass
class FakeS3:
    """Reemplaza a storage.get_client()."""

    objects: dict = field(default_factory=dict)
    deleted: list = field(default_factory=list)

    def put_object(self, **kwargs):
        self.objects[kwargs["Key"]] = kwargs

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs["Key"])


@pytest.fixture()
def fake_s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(app_storage, "get_client", lambda: fake)
    return fake


def signed_headers(body: str, *, msg_id: str | None = None, timestamp: datetime | None = None, secret=None):
    """Firma un cuerpo como lo haría pey (Standard Webhooks)."""
    msg_id = msg_id or f"msg_{uuid.uuid4().hex[:16]}"
    timestamp = timestamp or datetime.now(timezone.utc)
    signature = Webhook(secret or TestConfig.PEY_WEBHOOK_SECRET).sign(
        msg_id=msg_id, timestamp=timestamp, data=body
    )
    return {
        "Content-Type": "application/json",
        "webhook-id": msg_id,
        "webhook-timestamp": str(int(timestamp.timestamp())),
        "webhook-signature": signature,
    }


@pytest.fixture()
def send_webhook(client):
    def _send(event: dict, *, msg_id: str | None = None):
        body = json.dumps(event)
        return client.post("/api/webhooks/pey", data=body, headers=signed_headers(body, msg_id=msg_id))

    return _send


def qr_event(*, amount, tx: str, qr_id: str, sale_id: int | None = None, payment_id: int | None = None, **extra):
    """`codi.qr.payment_received` con la forma documentada por pey."""
    external = {}
    if sale_id is not None:
        external["saleId"] = str(sale_id)  # pey devuelve la metadata como string
    if payment_id is not None:
        external["paymentId"] = str(payment_id)
    event = {
        "type": "codi.qr.payment_received",
        "amount": float(amount),
        "apiKeyId": "01M3QMMR6X9CBVDY1SF3G8QWNW",
        "codiQrId": qr_id,
        "concept": "Dulce Eternidad",
        "datePaid": int(datetime.now(timezone.utc).timestamp()),
        "numRef": str(sale_id or 0),
        "transactionId": tx,
        "metadata": {
            "trackingKey": "0192191042",
            "clabe": "999180000000000001",
            "externalMetadata": external,
        },
    }
    event.update(extra)
    return event


def push_event(*, amount, tx: str, sale_id: int, payment_id: int | None = None):
    event = qr_event(amount=amount, tx=tx, qr_id="", sale_id=sale_id, payment_id=payment_id)
    event["type"] = "codi.pn.payment_received"
    del event["codiQrId"]
    return event


def paid_transaction(*, amount, tx: str, qr_id: str | None = None, external: dict | None = None):
    """Elemento de un listado, con la forma del objeto de transacción de pey."""
    data = {
        "id": tx,
        "amount": float(amount),
        "currency": "MXN",
        "status": "PAID",
        "paymentMethod": "CODI",
        "payableType": "API_CODI_QR" if qr_id else "API_CODI_PN",
        "dateCreated": int(datetime.now(timezone.utc).timestamp()) - 60,
        "datePaid": int(datetime.now(timezone.utc).timestamp()),
        "metadata": {"trackingKey": "555", "externalMetadata": external or {}},
    }
    if qr_id:
        data["payableId"] = qr_id
    return data


@pytest.fixture()
def new_sale(admin, make_product, fake_pey):
    """Crea por la API una venta del POS (2 x $350 = $700 por omisión)."""

    def _make(*, qty: int = 2, stock: int = 5, method: str = "qr", **body):
        product_id = body.pop("product_id", None) or make_product(stock=stock)
        payload = {"items": [{"product_id": product_id, "qty": qty}], "charge": {"method": method}}
        payload.update(body)
        response = admin.post("/api/sales", json=payload)
        assert response.status_code == 201, response.get_json()
        data = response.get_json()
        data["product_id"] = product_id
        return data

    return _make


def deposit_body(percent: int = 30, phone: str = "5512345678") -> dict:
    return {
        "payment_plan": "deposit",
        "deposit": {"type": "percent", "value": percent},
        "customer": {"name": "Laura Pérez", "phone": phone},
    }


def free_slot(client, *, made_to_order: bool = False, index: int = 0) -> str:
    """Inicio (ISO) del primer bloque de entrega libre; `index` salta bloques libres."""
    days = client.get(f"/api/shop/slots?days=60&made_to_order={int(made_to_order)}").get_json()["days"]
    free = [s["start"] for d in days for s in d["slots"] if s["available"]]
    return free[index]


def with_slot(client, body: dict, *, index: int = 0) -> dict:
    """Copia de `body` de la tienda con un horario de entrega libre (sin pisar uno ya puesto)."""
    body = dict(body)
    delivery = dict(body.get("delivery") or {"type": "pickup"})
    if not delivery.get("scheduled_at"):
        custom = any("custom" in item for item in body.get("items", []))
        delivery["scheduled_at"] = free_slot(client, made_to_order=custom, index=index)
    body["delivery"] = delivery
    return body


_slot_counter = {"n": 0}


def next_slot() -> str:
    """Un bloque de entrega válido (lunes a sábado, 10-13 / 13-16 / 16-19 CDMX) a >= 3 días,
    distinto en cada llamada. Sin cliente HTTP: sirve para armar cuerpos de petición."""
    from datetime import date, datetime, timedelta

    from app.timeutil import LOCAL_TZ, utcnow

    index = _slot_counter["n"]
    _slot_counter["n"] += 1
    day = utcnow().astimezone(LOCAL_TZ).date() + timedelta(days=3)
    hours = (10, 13, 16)
    while True:
        if day.weekday() != 6:
            if index < len(hours):
                return datetime(day.year, day.month, day.day, hours[index], tzinfo=LOCAL_TZ).isoformat()
            index -= len(hours)
        day += timedelta(days=1)
