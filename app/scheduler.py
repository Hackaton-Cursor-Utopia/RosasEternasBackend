"""APScheduler dentro del proceso web (D9): conciliación cada pocos minutos.

Solo lo arranca `wsgi.py` (gunicorn o `python wsgi.py`) y solo con
SCHEDULER_ENABLED=1, para que las pruebas y los comandos `flask ...` nunca lo
levanten. La doble ejecución queda cubierta por el candado consultivo de
`reconcile`.
"""

from __future__ import annotations

import logging

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask

logger = logging.getLogger("rosas.scheduler")


def run_reconcile_job(app: Flask) -> None:
    from .services.reconcile import reconcile

    with app.app_context():
        try:
            summary = reconcile()
        except Exception as exc:  # noqa: BLE001 - la siguiente corrida lo vuelve a intentar
            logger.error("La conciliación falló: %s", type(exc).__name__)
            return
        logger.info("conciliación: %s", summary)


def init_scheduler(app: Flask) -> BackgroundScheduler:
    scheduler = BackgroundScheduler(timezone="UTC")
    scheduler.add_job(
        run_reconcile_job,
        "interval",
        args=[app],
        minutes=max(1, app.config["RECONCILE_EVERY_MIN"]),
        id="reconcile",
        max_instances=1,
        coalesce=True,
        misfire_grace_time=60,
    )
    scheduler.start()
    app.extensions["scheduler"] = scheduler
    return scheduler
