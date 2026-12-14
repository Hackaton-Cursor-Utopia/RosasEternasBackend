"""Config / StagingConfig / ProdConfig / TestConfig desde variables de entorno.

El único `.env` que se lee es `Backend/.env` (local, ignorado por git). En
Render las variables vienen del entorno del servicio. `load_dotenv` nunca pisa
una variable que ya exista en el entorno.
"""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path

from dotenv import load_dotenv

BACKEND_ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = BACKEND_ROOT / ".env"

# Se carga antes de evaluar las clases de configuración. También deja las
# variables R2_* en os.environ, que es de donde las lee storage.py.
if ENV_FILE.exists():
    load_dotenv(ENV_FILE)

DEFAULT_DEV_SECRET = "dev-secret-cambiar-en-produccion"
DEFAULT_PEY_API_BASE_URL = "https://api.pey.mx"
DEFAULT_DATABASE_URL = "postgresql+psycopg://rosas:rosas@127.0.0.1:5433/rosas_eternas"


def _env(name: str, default: str = "") -> str:
    """Variable de entorno; una variable vacía cuenta como no definida."""
    value = os.environ.get(name, "").strip()
    return value or default


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "si", "sí", "yes", "on")


def _env_int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    return int(value) if value else default


def normalize_database_url(url: str | None) -> str | None:
    """postgres:// -> postgresql+psycopg:// (Render/Neon entregan URLs distintas, D13)."""
    if not url:
        return url
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://") and "+psycopg" not in url:
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


class Config:
    SECRET_KEY = _env("SECRET_KEY", DEFAULT_DEV_SECRET)

    SQLALCHEMY_DATABASE_URI = normalize_database_url(_env("DATABASE_URL", DEFAULT_DATABASE_URL))
    # Pool >= 2 x hilos de gunicorn (D7): al enviar una notificación se usa una
    # segunda conexión para registrar el intento. pre_ping porque Neon suspende
    # conexiones. hide_parameters: los errores de SQL no muestran datos.
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
        "pool_size": 5,
        "max_overflow": 12,
        "hide_parameters": True,
    }
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    # Uno o varios orígenes separados por comas (revisión de Origin, D2).
    APP_ORIGIN = _env("APP_ORIGIN")
    MAX_CONTENT_LENGTH = 6 * 1024 * 1024  # 6 MB (D12 PAYLOAD_TOO_LARGE), para imágenes
    MAX_JSON_LENGTH = 256 * 1024  # el resto de las peticiones

    # D2: cookie de sesión firmada de Flask, sin JWT.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = True
    PERMANENT_SESSION_LIFETIME = timedelta(days=14)
    LOGIN_MAX_FAILURES = 10
    LOGIN_LOCK_MINUTES = 15

    # Flask-Limiter con almacenamiento en memoria (D2: válido con 1 worker).
    RATELIMIT_STORAGE_URI = "memory://"

    # --- pey ---
    PEY_API_BASE_URL = _env("PEY_API_BASE_URL", DEFAULT_PEY_API_BASE_URL)
    PEY_API_KEY = _env("PEY_API_KEY")
    PEY_WEBHOOK_SECRET = _env("PEY_WEBHOOK_SECRET")
    # D13: tope de montos mientras se prueba. Solo "0" lo desactiva (producción);
    # sin definir se queda en $0.01 para no cobrar de más por un olvido.
    PEY_MAX_AMOUNT = _env("PEY_MAX_AMOUNT", "0.01")
    PEY_TIMEOUT_SECONDS = _env_int("PEY_TIMEOUT_SECONDS", 10)

    QR_DEFAULT_EXPIRATION_MIN = _env_int("QR_DEFAULT_EXPIRATION_MIN", 15)

    # --- Reglas de negocio (un solo lugar; las decididas por José el 3 dic 2026 son definitivas) ---
    # Definitivo (José, 3 dic 2026). Diseño 5.3-2: al cancelar se regresa el stock apartado si no se entregó.
    RESTOCK_ON_CANCEL = _env_bool("RESTOCK_ON_CANCEL", True)
    # La tienda cobra el total o un anticipo; el saldo se cobra con push al entregar.
    SHOP_ALLOW_DEPOSIT = _env_bool("SHOP_ALLOW_DEPOSIT", True)
    # Notificación push CoDi desde la tienda pública (sin sesión). 0 = apagada (solo QR).
    SHOP_ALLOW_PUSH = _env_bool("SHOP_ALLOW_PUSH", True)
    # Topes diarios de la tienda pública (además de 1 push por teléfono cada 30 min).
    SHOP_PUSH_PER_PHONE_DAILY = _env_int("SHOP_PUSH_PER_PHONE_DAILY", 3)
    SHOP_PUSH_PER_IP_DAILY = _env_int("SHOP_PUSH_PER_IP_DAILY", 10)
    # Definitivo (José, 3 dic 2026): pagos en efectivo o transferencia.
    ALLOW_MANUAL_PAYMENTS = _env_bool("ALLOW_MANUAL_PAYMENTS", True)

    # --- Horarios de entrega (un pedido por bloque; hora local de CDMX) ---
    DELIVERY_SLOTS = _env("DELIVERY_SLOTS", "10:00-13:00,13:00-16:00,16:00-19:00")
    DELIVERY_WEEKDAYS = _env("DELIVERY_WEEKDAYS", "0,1,2,3,4,5")  # lunes=0; domingo cerrado
    DELIVERY_MIN_HOURS = _env_int("DELIVERY_MIN_HOURS", 3)  # existencia: el bloque empieza >= ahora + 3 h
    DELIVERY_MADE_TO_ORDER_DAYS = _env_int("DELIVERY_MADE_TO_ORDER_DAYS", 2)  # bajo pedido: hoy + 2 días
    DELIVERY_HOLD_MINUTES = _env_int("DELIVERY_HOLD_MINUTES", 30)  # un pedido sin pagar aparta su bloque

    # --- Conciliación ---
    SCHEDULER_ENABLED = _env_bool("SCHEDULER_ENABLED", False)
    RECONCILE_EVERY_MIN = _env_int("RECONCILE_EVERY_MIN", 3)
    INTERNAL_TOKEN = _env("INTERNAL_TOKEN")

    ADMIN_USERNAME = _env("ADMIN_USERNAME")
    ADMIN_PASSWORD = _env("ADMIN_PASSWORD")

    # --- Cloudflare R2 (storage.py lee estas variables de os.environ) ---
    R2_ACCOUNT_ID = _env("R2_ACCOUNT_ID")
    R2_ACCESS_KEY_ID = _env("R2_ACCESS_KEY_ID")
    R2_SECRET_ACCESS_KEY = _env("R2_SECRET_ACCESS_KEY")
    R2_BUCKET = _env("R2_BUCKET")
    R2_PUBLIC_URL = _env("R2_PUBLIC_URL")


class DevelopmentConfig(Config):
    DEBUG = True
    SESSION_COOKIE_SECURE = False


class StagingConfig(Config):
    pass


class ProductionConfig(Config):
    pass


class TestConfig(Config):
    """Valores fijos: las pruebas nunca usan la llave, el secreto ni la URL reales."""

    TESTING = True
    SESSION_COOKIE_SECURE = False
    SQLALCHEMY_DATABASE_URI = normalize_database_url(
        _env("TEST_DATABASE_URL", "postgresql+psycopg://rosas:rosas@127.0.0.1:5433/rosas_eternas_test")
    )
    SECRET_KEY = "test-secret-no-usar-en-produccion"
    APP_ORIGIN = "https://app.rosaseternas.test"
    PEY_API_BASE_URL = "https://pey.invalid"
    PEY_API_KEY = "test-pey-api-key"
    PEY_WEBHOOK_SECRET = "whsec_dGVzdC13ZWJob29rLXNlY3JldC1zb2xvLXBhcmEtcHJ1ZWJhcw=="
    PEY_MAX_AMOUNT = "0"
    INTERNAL_TOKEN = "test-internal-token"
    ADMIN_USERNAME = ""
    ADMIN_PASSWORD = ""
    QR_DEFAULT_EXPIRATION_MIN = 15
    RESTOCK_ON_CANCEL = True
    SHOP_ALLOW_DEPOSIT = False
    ALLOW_MANUAL_PAYMENTS = True
    SHOP_ALLOW_PUSH = True
    SHOP_PUSH_PER_PHONE_DAILY = 3
    SHOP_PUSH_PER_IP_DAILY = 10
    DELIVERY_SLOTS = "10:00-13:00,13:00-16:00,16:00-19:00"
    DELIVERY_WEEKDAYS = "0,1,2,3,4,5"
    DELIVERY_MIN_HOURS = 3
    DELIVERY_MADE_TO_ORDER_DAYS = 2
    DELIVERY_HOLD_MINUTES = 30
    SCHEDULER_ENABLED = False
    R2_ACCOUNT_ID = "test-r2-account"
    R2_ACCESS_KEY_ID = "test-r2-access-key"
    R2_SECRET_ACCESS_KEY = "test-r2-secret-key"
    R2_BUCKET = "rosas-eternas-media"
    R2_PUBLIC_URL = "https://pub-test.r2.dev"


CONFIG_BY_NAME = {
    "development": DevelopmentConfig,
    "staging": StagingConfig,
    "production": ProductionConfig,
    "test": TestConfig,
}


def get_config(name: str | None = None) -> type[Config]:
    # Falla seguro: sin FLASK_ENV se asume producción (cookies Secure, sin debug y
    # exigiendo secretos). En local lo define Backend/.env (ver .env.example).
    name = name or _env("FLASK_ENV", "production")
    if name not in CONFIG_BY_NAME:
        raise RuntimeError(f"FLASK_ENV desconocido: {name!r}. Usa development, staging o production.")
    return CONFIG_BY_NAME[name]


def check_deploy_config(config) -> None:
    """En staging y producción no se arranca con secretos de desarrollo."""
    if config.get("DEBUG") or config.get("TESTING"):
        return
    missing = []
    if config.get("SECRET_KEY") in ("", DEFAULT_DEV_SECRET) or len(config.get("SECRET_KEY") or "") < 32:
        missing.append("SECRET_KEY (aleatoria, de 32 caracteres o más)")
    if not config.get("APP_ORIGIN"):
        missing.append("APP_ORIGIN (por ejemplo https://tu-servicio.onrender.com)")
    if missing:
        raise RuntimeError(
            "Faltan variables de entorno para desplegar: " + ", ".join(missing)
            + ". Si es desarrollo local, pon FLASK_ENV=development en Backend/.env."
        )
