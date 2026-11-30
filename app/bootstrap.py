"""Plan B de D2: si no hay ningún usuario y existen ADMIN_USERNAME y
ADMIN_PASSWORD, se crea al arrancar (Render free no tiene shell).

Se llama desde `wsgi.py`, nunca desde `create_app`, para que crear la app (en
pruebas o comandos) no dependa de la base. La alternativa sin tocar la app es
`DataBase/crear_usuario.py`.
"""

from __future__ import annotations

from flask import Flask
from sqlalchemy import select


def bootstrap_admin_user(app: Flask) -> None:
    username = app.config.get("ADMIN_USERNAME")
    password = app.config.get("ADMIN_PASSWORD")
    if not username or not password:
        return

    from .extensions import db
    from .models import Usuario
    from .services.users import UserError, create_user

    try:
        with app.app_context():
            if db.session.scalar(select(Usuario.ridusuario).limit(1)) is not None:
                return
            create_user(username, password, name="Miguel Ángel")
            app.logger.warning("Se creó el usuario inicial '%s'. Ya puedes quitar ADMIN_PASSWORD.", username)
    except UserError as exc:
        app.logger.warning("No se creó el usuario inicial: %s", exc)
    except Exception as exc:  # noqa: BLE001 - la app arranca aunque la base no esté lista
        app.logger.warning("Usuario inicial pendiente (base sin tablas o no disponible): %s", type(exc).__name__)
