"""Application factory de Rosas Eternas (paso 1.2 del plan de David)."""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, send_from_directory
from werkzeug.exceptions import NotFound
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import get_config
from .errors import register_error_handlers
from .extensions import db, limiter, migrate
from .security import register_security
from . import models  # noqa: F401 - registra las tablas BORRADOR en db.metadata para Alembic

BACKEND_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIST = Path(
    os.environ.get("FRONTEND_DIST_DIR") or (BACKEND_ROOT.parent / "frontend" / "dist")
)


def create_app(config_name: str | None = None) -> Flask:
    if os.environ.get("FLASK_ENV", "development") not in ("production", "staging"):
        load_dotenv(BACKEND_ROOT / ".env")

    app = Flask(__name__, static_folder=None)
    app.config.from_object(get_config(config_name))

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)  # D2: detrás del proxy de Render

    db.init_app(app)
    migrate.init_app(app, db, directory=str(BACKEND_ROOT / "migrations"))
    limiter.init_app(app)

    register_security(app)
    register_error_handlers(app)
    register_blueprints(app)
    register_cli(app)
    register_scheduler(app)
    register_spa(app)

    return app


def register_blueprints(app: Flask) -> None:
    from .blueprints.alerts import bp as alerts_bp
    from .blueprints.auth import bp as auth_bp
    from .blueprints.catalogos import bp as catalogos_bp
    from .blueprints.customers import bp as customers_bp
    from .blueprints.health import bp as health_bp
    from .blueprints.internal import bp as internal_bp
    from .blueprints.pagos import bp as pagos_bp
    from .blueprints.products import bp as products_bp
    from .blueprints.sales import bp as sales_bp
    from .blueprints.shop import bp as shop_bp
    from .blueprints.webhooks import bp as webhooks_bp

    # Sin url_prefix: cada blueprint define su ruta completa (algunos endpoints,
    # como /api/uploads/image o /api/printable-qrs, no comparten prefijo con su
    # blueprint — ver sección 2 y 4 del diseño).
    for blueprint in (
        health_bp,
        auth_bp,
        products_bp,
        customers_bp,
        sales_bp,
        pagos_bp,
        catalogos_bp,
        alerts_bp,
        webhooks_bp,
        shop_bp,
        internal_bp,
    ):
        app.register_blueprint(blueprint)


def register_cli(app: Flask) -> None:
    from . import cli

    cli.register(app)


def register_scheduler(app: Flask) -> None:
    if not app.config.get("SCHEDULER_ENABLED"):
        return
    from .scheduler import init_scheduler

    init_scheduler(app)


def register_spa(app: Flask) -> None:
    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def spa(path: str):
        if path.startswith("api/"):
            raise NotFound()
        if not FRONTEND_DIST.exists():
            raise NotFound("El frontend no está compilado todavía (frontend/dist no existe).")
        target = FRONTEND_DIST / path
        if path and target.is_file():
            return send_from_directory(FRONTEND_DIST, path)
        return send_from_directory(FRONTEND_DIST, "index.html")
