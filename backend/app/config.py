"""Config / StagingConfig / ProdConfig / TestConfig desde variables de entorno."""

from __future__ import annotations

import os
from datetime import timedelta
from pathlib import Path
from dotenv import load_dotenv

# Cargar .env de inmediato antes de evaluar la clase Config
_backend_env = Path(__file__).resolve().parent.parent / ".env"
_root_env = Path(__file__).resolve().parent.parent.parent / ".env"
if _backend_env.exists():
    load_dotenv(_backend_env)
if _root_env.exists():
    load_dotenv(_root_env)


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
    SECRET_KEY = os.environ.get("SECRET_KEY", "dev-secret-cambiar-en-produccion")

    SQLALCHEMY_DATABASE_URI = normalize_database_url(
        os.environ.get("DATABASE_URL")
        or "postgresql+psycopg://postgres:postgres@localhost:5432/RosasEternas"
    )
    SQLALCHEMY_ENGINE_OPTIONS = {"pool_pre_ping": True, "pool_size": 5, "max_overflow": 5}
    SQLALCHEMY_TRACK_MODIFICATIONS = False

    APP_ORIGIN = os.environ.get("APP_ORIGIN", "")
    MAX_CONTENT_LENGTH = 6 * 1024 * 1024  # 6 MB (D12 PAYLOAD_TOO_LARGE)

    # D2: cookie de sesión firmada de Flask, sin JWT.
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = True
    PERMANENT_SESSION_LIFETIME = timedelta(days=14)

    # Flask-Limiter con almacenamiento en memoria (D2: válido con 1 worker).
    RATELIMIT_STORAGE_URI = "memory://"

    PEY_API_BASE_URL = os.environ.get("PEY_API_BASE_URL", "")
    PEY_API_KEY = os.environ.get("PEY_API_KEY", "")
    PEY_WEBHOOK_SECRET = os.environ.get("PEY_WEBHOOK_SECRET", "")
    # D13: candado de montos en pruebas/staging. "" o "0" lo desactiva.
    PEY_MAX_AMOUNT = os.environ.get("PEY_MAX_AMOUNT", "0.01")

    QR_DEFAULT_EXPIRATION_MIN = int(os.environ.get("QR_DEFAULT_EXPIRATION_MIN", "15"))

    SCHEDULER_ENABLED = os.environ.get("SCHEDULER_ENABLED", "0") == "1"
    RECONCILE_EVERY_MIN = int(os.environ.get("RECONCILE_EVERY_MIN", "3"))
    INTERNAL_TOKEN = os.environ.get("INTERNAL_TOKEN", "")

    ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME")
    ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD")

    R2_ACCOUNT_ID = os.environ.get("R2_ACCOUNT_ID", "")
    R2_ACCESS_KEY_ID = os.environ.get("R2_ACCESS_KEY_ID", "")
    R2_SECRET_ACCESS_KEY = os.environ.get("R2_SECRET_ACCESS_KEY", "")
    R2_BUCKET = os.environ.get("R2_BUCKET", "rosas-eternas-media")
    R2_PUBLIC_URL = os.environ.get("R2_PUBLIC_URL", "")


class DevelopmentConfig(Config):
    DEBUG = True
    SESSION_COOKIE_SECURE = False


class StagingConfig(Config):
    pass


class ProductionConfig(Config):
    pass


class TestConfig(Config):
    TESTING = True
    SESSION_COOKIE_SECURE = False
    SQLALCHEMY_DATABASE_URI = normalize_database_url(
        os.environ.get(
            "TEST_DATABASE_URL",
            "postgresql+psycopg://rosas:rosas@localhost:5433/rosas_eternas_test",
        )
    )
    PEY_MAX_AMOUNT = os.environ.get("PEY_MAX_AMOUNT", "0.01")


CONFIG_BY_NAME = {
    "development": DevelopmentConfig,
    "staging": StagingConfig,
    "production": ProductionConfig,
    "test": TestConfig,
}


def get_config(name: str | None = None) -> type[Config]:
    name = name or os.environ.get("FLASK_ENV", "development")
    return CONFIG_BY_NAME.get(name, DevelopmentConfig)
