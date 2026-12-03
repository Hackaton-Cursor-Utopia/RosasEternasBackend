# Rosas Eternas - imagen de producción. Contexto de build = esta carpeta (el
# repositorio del backend):  docker build -t rosas-eternas .
#
# El frontend vive en otro repositorio. Si dentro de este contexto existe
# `frontend/` (submódulo o copia hecha antes del build) se compila y Flask lo
# sirve; si no existe, la imagen sale solo con la API. Pendiente con José:
# decidir cómo llega `frontend/` al build de Render.

# El frontend se instala solo con pnpm (sin npm): corepack activa la versión
# fijada en "packageManager" de frontend/package.json.

# --- Etapa 1: compila el frontend (React + Vite) si está presente ---
FROM node:22-alpine AS frontend-build
# Sin esto el front usa datos de prueba (su .env no se versiona).
ARG VITE_USE_MOCKS=false
ARG VITE_WHATSAPP
WORKDIR /build
COPY . /context
RUN mkdir -p /out \
    && if [ -f /context/frontend/package.json ]; then \
         cp -r /context/frontend/. /build/ \
         && rm -rf node_modules dist .env .env.* \
         && corepack enable pnpm \
         && corepack install \
         && pnpm install --frozen-lockfile \
         && { [ -n "$VITE_WHATSAPP" ] || unset VITE_WHATSAPP; } \
         && VITE_USE_MOCKS="$VITE_USE_MOCKS" pnpm run build \
         && cp -r dist/. /out/; \
       else \
         echo "AVISO: no hay frontend/ en el contexto; la imagen solo sirve la API."; \
       fi

# --- Etapa 2: Flask + gunicorn (1 worker, varios hilos) ---
FROM python:3.12-slim AS backend
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .
RUN rm -rf frontend
COPY --from=frontend-build /out ./frontend_dist

ENV FLASK_ENV=production \
    PYTHONUNBUFFERED=1 \
    FRONTEND_DIST_DIR=/app/frontend_dist

RUN useradd --system --no-create-home app
USER app

# Render define PORT; en local es 8000 (gunicorn.conf.py).
EXPOSE 8000

# Antes de arrancar por primera vez (o en el "pre-deploy command" de Render):
#   flask --app app db upgrade
CMD ["gunicorn", "-c", "gunicorn.conf.py", "wsgi:app"]
