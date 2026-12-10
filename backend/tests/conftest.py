import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

# Deja que `tests/test_storage_local.py` (de José, sin cambios) haga `import storage`
# directo, sin convertirlo en parte del paquete app.integrations.
BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
sys.path.insert(0, str(BACKEND_DIR / "app" / "integrations"))

import pytest
from flask import Flask
from flask_migrate import Migrate
from flask_migrate import upgrade as flask_migrate_upgrade
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import text
from standardwebhooks.webhooks import Webhook

from app import create_app
from app.config import normalize_database_url
from app.extensions import db as _db
from app.integrations import pey_client
from app.integrations import storage as app_storage
from app.integrations.pey_client import PushResult, QrResult
from app.models.alert import Alert
from app.models.payment import Payment
from app.models.product import Product
from app.models.sale import Sale, SaleItem


@pytest.fixture()
def app():
    application = create_app("test")
    with application.app_context():
        yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def logged_in_client(client, db_session):
    """Cliente de prueba ya con sesión iniciada (D2). Crea y borra su propio usuario."""
    from werkzeug.security import generate_password_hash

    from app.models.user import User

    user = User(
        username=f"test-user-{uuid.uuid4().hex[:8]}",
        password_hash=generate_password_hash("clave-de-prueba"),
        is_active=True,
    )
    db_session.add(user)
    db_session.flush()

    login_resp = client.post("/api/auth/login", json={"username": user.username, "password": "clave-de-prueba"})
    assert login_resp.status_code == 200

    yield client

    User.query.filter_by(id=user.id).delete()
    db_session.commit()


@pytest.fixture(scope="session")
def _schema_ready():
    """Aplica la migración BORRADOR a TEST_DATABASE_URL una vez por sesión de
    pruebas (D13: Postgres real, nunca SQLite). Si no hay Postgres disponible,
    las pruebas que dependen de esto se omiten con un motivo claro.
    """
    test_url = normalize_database_url(
        os.environ.get(
            "TEST_DATABASE_URL",
            "postgresql+psycopg://rosas:rosas@localhost:5433/rosas_eternas_test",
        )
    )

    bootstrap_app = Flask("schema_bootstrap")
    bootstrap_app.config["SQLALCHEMY_DATABASE_URI"] = test_url
    bootstrap_db = SQLAlchemy()
    bootstrap_db.init_app(bootstrap_app)
    bootstrap_migrate = Migrate()
    bootstrap_migrate.init_app(bootstrap_app, bootstrap_db, directory=str(MIGRATIONS_DIR))

    try:
        with bootstrap_app.app_context():
            with bootstrap_db.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            flask_migrate_upgrade(directory=str(MIGRATIONS_DIR), revision="head")
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres de pruebas no disponible en TEST_DATABASE_URL: {exc}")


@pytest.fixture()
def db_session(app, _schema_ready):
    """Sesión de BD real contra Postgres, con el esquema BORRADOR ya aplicado."""
    yield _db.session
    _db.session.rollback()


@dataclass
class FakePey:
    """Reemplaza a pey_client en pruebas (D1), igual que FakeS3 para storage.py."""

    qr_calls: list = field(default_factory=list)
    push_calls: list = field(default_factory=list)
    transactions: list = field(default_factory=list)
    next_codi_qr_id: str = "fake-codi-qr-id"

    def create_qr(self, amount, concept, expiration_min, num_ref, metadata):
        self.qr_calls.append(
            dict(amount=amount, concept=concept, expiration_min=expiration_min, num_ref=num_ref, metadata=metadata)
        )
        return QrResult(
            codi_qr_id=self.next_codi_qr_id,
            qr_string=f"00020101fake-qr-{num_ref}",
            expires_at=None,
            raw={"qrId": self.next_codi_qr_id},
        )

    def create_push(self, amount, concept, phone, num_ref, metadata):
        self.push_calls.append(
            dict(amount=amount, concept=concept, phone=phone, num_ref=num_ref, metadata=metadata)
        )
        return PushResult(push_id="fake-push-id", expires_at=None, raw={})

    def list_transactions(self, since):
        return list(self.transactions)


@pytest.fixture()
def fake_pey(monkeypatch):
    fake = FakePey()
    monkeypatch.setattr(pey_client, "create_qr", fake.create_qr)
    monkeypatch.setattr(pey_client, "create_push", fake.create_push)
    monkeypatch.setattr(pey_client, "list_transactions", fake.list_transactions)
    return fake


@dataclass
class FakeS3:
    """Reemplaza a storage.get_client() en pruebas, igual que en test_storage_local.py."""

    objects: dict = field(default_factory=dict)
    deleted: list = field(default_factory=list)

    def put_object(self, **kwargs):
        self.objects[kwargs["Key"]] = kwargs

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs["Key"])


@pytest.fixture()
def fake_s3(monkeypatch):
    # OJO: esto parchea app.integrations.storage (lo que usa el blueprint de
    # productos), no el módulo `storage` suelto que usa test_storage_local.py
    # vía sys.path — son dos objetos de módulo distintos aunque sea el mismo
    # archivo.
    fake = FakeS3()
    monkeypatch.setattr(app_storage, "get_client", lambda: fake)
    return fake


@pytest.fixture()
def product(db_session):
    item = Product(name="Ramo Café Toffee", price_net=Decimal("301.72"), tax_rate=Decimal("0.16"), stock=5)
    db_session.add(item)
    db_session.flush()
    yield item
    Product.query.filter_by(id=item.id).delete()
    db_session.commit()


@pytest.fixture()
def firmar_webhook():
    """Firma un cuerpo como lo haría pey (formato standardwebhooks, D8)."""

    def _firmar(secret: str, body: str, *, msg_id: str | None = None, timestamp: datetime | None = None):
        msg_id = msg_id or f"msg_{uuid.uuid4().hex[:16]}"
        timestamp = timestamp or datetime.now(timezone.utc)
        signature = Webhook(secret).sign(msg_id=msg_id, timestamp=timestamp, data=body)
        return {
            "webhook-id": msg_id,
            "webhook-timestamp": str(int(timestamp.timestamp())),
            "webhook-signature": signature,
        }

    return _firmar


@pytest.fixture()
def sale_factory(db_session):
    """Crea una venta + un cobro pendiente (y opcionalmente un producto con
    stock) directo por ORM, sin pasar por los endpoints de ventas (paso 2.5,
    todavía no construido). Limpia lo que creó al terminar la prueba."""
    created_sale_ids: list[int] = []
    created_product_ids: list[int] = []

    def _make(*, total: Decimal = Decimal("350.00"), with_stock_item: bool = True, qty: int = 1, stock: int = 5):
        product = None
        if with_stock_item:
            product = Product(
                name="Ramo de prueba",
                price_net=Decimal("301.72"),
                tax_rate=Decimal("0.16"),
                stock=stock,
            )
            db_session.add(product)
            db_session.flush()
            created_product_ids.append(product.id)

        sale = Sale(
            channel="pos",
            status="pending",
            payment_status="pending",
            subtotal=Decimal("301.72"),
            tax_total=Decimal("48.28"),
            total=total,
            amount_paid=Decimal("0.00"),
            balance=total,
        )
        db_session.add(sale)
        db_session.flush()
        created_sale_ids.append(sale.id)

        if product is not None:
            db_session.add(
                SaleItem(
                    sale_id=sale.id,
                    product_id=product.id,
                    name=product.name,
                    from_stock=True,
                    qty=qty,
                    unit_price_net=Decimal("301.72"),
                    tax_rate=Decimal("0.16"),
                    unit_price=total,
                    line_subtotal=Decimal("301.72"),
                    line_tax=Decimal("48.28"),
                    line_total=total,
                )
            )

        payment = Payment(
            sale_id=sale.id,
            kind="full",
            method="codi_qr",
            status="pending",
            amount=total,
            codi_qr_id=f"qr-test-{uuid.uuid4().hex[:10]}",
        )
        db_session.add(payment)
        db_session.flush()
        return sale, payment, product

    yield _make

    for sale_id in created_sale_ids:
        Alert.query.filter_by(sale_id=sale_id).delete()
        Payment.query.filter_by(sale_id=sale_id).delete()
        SaleItem.query.filter_by(sale_id=sale_id).delete()
    db_session.flush()
    for sale_id in created_sale_ids:
        Sale.query.filter_by(id=sale_id).delete()
    for product_id in created_product_ids:
        Product.query.filter_by(id=product_id).delete()
    db_session.commit()
