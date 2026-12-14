"""Application factory de Dulce Eternidad."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from flask import Flask, Response, request, send_from_directory
from werkzeug.exceptions import NotFound
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import BACKEND_ROOT, check_deploy_config, get_config
from .errors import register_error_handlers
from .extensions import db, limiter, migrate
from .security import register_security
from . import models  # noqa: F401 - registra las tablas en db.metadata


def frontend_dist_dir() -> Path:
    """Build de Vite: FRONTEND_DIST_DIR, o ../Frontend/dist en local."""
    configured = os.environ.get("FRONTEND_DIST_DIR", "").strip()
    return Path(configured) if configured else BACKEND_ROOT.parent / "Frontend" / "dist"


def create_app(config_name: str | None = None) -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config.from_object(get_config(config_name))
    check_deploy_config(app.config)
    _configure_logging(app)

    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)  # D2: detrás del proxy de Render

    db.init_app(app)
    migrate.init_app(app, db, directory=str(BACKEND_ROOT / "migrations"))
    limiter.init_app(app)

    register_security(app)
    register_error_handlers(app)
    register_blueprints(app)
    register_cli(app)
    register_spa(app)

    return app


def _configure_logging(app: Flask) -> None:
    if app.testing:
        return
    logger = logging.getLogger("rosas")
    app_logger = logging.getLogger(__name__)
    for target in (logger, app_logger):
        target.setLevel(logging.INFO)
        if not target.handlers:
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
            target.addHandler(handler)


def register_blueprints(app: Flask) -> None:
    from .blueprints.alerts import bp as alerts_bp
    from .blueprints.auth import bp as auth_bp
    from .blueprints.catalogos import bp as catalogos_bp
    from .blueprints.customers import bp as customers_bp
    from .blueprints.dashboard import bp as dashboard_bp
    from .blueprints.health import bp as health_bp
    from .blueprints.internal import bp as internal_bp
    from .blueprints.pagos import bp as pagos_bp
    from .blueprints.pedidos import bp as pedidos_bp
    from .blueprints.products import bp as products_bp
    from .blueprints.sales import bp as sales_bp
    from .blueprints.shop import bp as shop_bp
    from .blueprints.webhooks import bp as webhooks_bp

    # Sin url_prefix: cada blueprint define su ruta completa (algunos endpoints,
    # como /api/uploads/image o /api/printable-qrs, no comparten prefijo con su
    # blueprint).
    for blueprint in (
        health_bp,
        auth_bp,
        products_bp,
        customers_bp,
        dashboard_bp,
        sales_bp,
        pedidos_bp,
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


def register_spa(app: Flask) -> None:
    @app.route("/", defaults={"path": ""})
    @app.route("/<path:path>")
    def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise NotFound()
        dist = frontend_dist_dir()
        if not (dist / "index.html").is_file():
            raise NotFound("El frontend no está compilado todavía.")
        if path and (dist / path).is_file():
            response = send_from_directory(dist, path)
            if path.startswith("assets/"):
                # Vite pone un hash en el nombre: el contenido nunca cambia.
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return response
        # El panel del equipo es otra entrada de Vite (igual que en su dev server).
        if path.rstrip("/") == "equipo" and (dist / "equipo.html").is_file():
            return send_from_directory(dist, "equipo.html")
        return _index_with_meta(dist / "index.html", path)


_index_cache: dict[str, tuple[int, int, str]] = {}


def _read_index(file: Path) -> str:
    """index.html leído una vez; se vuelve a leer si cambia en disco (mtime/tamaño)."""
    stat = file.stat()
    cached = _index_cache.get(str(file))
    if cached and cached[0] == stat.st_mtime_ns and cached[1] == stat.st_size:
        return cached[2]
    text = file.read_text(encoding="utf-8")
    _index_cache[str(file)] = (stat.st_mtime_ns, stat.st_size, text)
    return text


def _index_with_meta(file: Path, path: str) -> Response:
    """index.html con los meta Open Graph de la página (los robots no ejecutan JS)."""
    from .services import share

    text = _read_index(file)
    try:
        meta = share.page_meta(path, request.args, share.origin_for(request))
        text = share.inject_meta(text, meta)
    except Exception:  # noqa: BLE001 - la vista previa nunca debe tumbar la tienda
        logging.getLogger(__name__).exception("No se pudieron armar los meta de la vista previa")
    response = Response(text, mimetype="text/html")
    response.headers["Cache-Control"] = "no-cache"
    return response
