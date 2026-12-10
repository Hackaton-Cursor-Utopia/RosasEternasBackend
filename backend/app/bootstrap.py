"""Plan B de D2: si la tabla `users` está vacía y existen ADMIN_USERNAME y
ADMIN_PASSWORD, se crea un usuario al arrancar (Render free no tiene shell).

Se llama explícitamente desde `wsgi.py`, nunca desde `create_app`, para que
crear la app en las pruebas no dependa de tener Postgres arriba.
"""

from __future__ import annotations

from flask import Flask


def bootstrap_admin_user(app: Flask) -> None:
    username = app.config.get("ADMIN_USERNAME")
    password = app.config.get("ADMIN_PASSWORD")
    if not username or not password:
        return

    from werkzeug.security import generate_password_hash

    from .extensions import db
    from .models.user import User

    with app.app_context():
        if User.query.first() is not None:
            return
        user = User(username=username, password_hash=generate_password_hash(password), is_active=True)
        db.session.add(user)
        db.session.commit()
