import os
import sys
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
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
from app.integrations.pey_client import PushResult, QrResult


@pytest.fixture()
def app():
    application = create_app("test")
    with application.app_context():
        yield application


@pytest.fixture()
def client(app):
    return app.test_client()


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
