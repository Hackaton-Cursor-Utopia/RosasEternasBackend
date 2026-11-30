"""Punto de entrada: `gunicorn -c gunicorn.conf.py wsgi:app` o `python wsgi.py`."""

from app import create_app
from app.bootstrap import bootstrap_admin_user

app = create_app()
bootstrap_admin_user(app)

if app.config.get("SCHEDULER_ENABLED"):
    from app.scheduler import init_scheduler

    init_scheduler(app)

if __name__ == "__main__":
    # Desarrollo: el proxy de Vite apunta a 127.0.0.1:8080 (el 5000 lo usa macOS).
    app.run(host="127.0.0.1", port=8080, debug=app.debug)
