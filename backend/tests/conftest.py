import sys
from pathlib import Path

# Deja que `tests/test_storage_local.py` (de José, sin cambios) haga `import storage`
# directo, sin convertirlo en parte del paquete app.integrations.
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "integrations"))

import pytest
from sqlalchemy import text

from app import create_app
from app.extensions import db as _db


@pytest.fixture()
def app():
    application = create_app("test")
    with application.app_context():
        yield application


@pytest.fixture()
def client(app):
    return app.test_client()


@pytest.fixture()
def db_session(app):
    """Sesión de BD real contra Postgres (D13: nunca SQLite para esto).

    Si TEST_DATABASE_URL no está disponible, la prueba se omite con un motivo
    claro en vez de fallar o usar SQLite.
    """
    try:
        _db.session.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres de pruebas no disponible en TEST_DATABASE_URL: {exc}")
    yield _db.session
    _db.session.rollback()
