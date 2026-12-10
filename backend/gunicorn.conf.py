"""1 worker, varios hilos (D2/D9: un solo proceso, concurrencia con threads)."""

bind = "0.0.0.0:8000"
workers = 1
threads = 8
worker_class = "gthread"
timeout = 30
