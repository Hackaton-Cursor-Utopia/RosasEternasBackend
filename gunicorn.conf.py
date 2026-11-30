"""1 worker y varios hilos (D2/D9: un solo proceso; el límite de intentos vive
en memoria y la conciliación corre dentro del proceso)."""

import os

bind = f"0.0.0.0:{os.environ.get('PORT', '8000')}"
workers = 1
threads = 8
worker_class = "gthread"
timeout = 30
# El socket de control de gunicorn escribe en HOME y no se usa.
control_socket_disable = True
