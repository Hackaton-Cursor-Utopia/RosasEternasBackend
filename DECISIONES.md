# Decisiones de arquitectura — Rosas Eternas

> Registro vivo. Desde la preparación del entorno (21 nov 2026), Isai registra aquí cada decisión nueva de arquitectura, con el formato: **Contexto → Decisión → Porqué**.
> Fuente original de D1–D13: [docs/DISENO_BACKEND_DAVID.md](docs/DISENO_BACKEND_DAVID.md) (borrador v0 de David, 21 nov 2026).
> Las decisiones marcadas **"Propuesta - pendiente de visto bueno de Ernesto y Leonardo"** tocan la BD o los endpoints y no se implementan como definitivas hasta ese visto bueno.

---

### D1. Estructura de capas — 21 nov 2026
- **Contexto.** Una sola persona (David) construye el backend en ~3 semanas, con una integración externa crítica (pey) y reglas de dinero que necesitan pruebas unitarias.
- **Decisión.** Blueprints delgados → servicios → modelos SQLAlchemy (no hexagonal). `pricing.py` puro (sin BD ni Flask). `pey_client.py` es el único módulo que habla con pey, sustituible en pruebas por un `FakePey`.
- **Porqué.** La lógica de pagos se usa desde 4 entradas (endpoint, webhook, conciliación, tienda) y necesita vivir en un servicio; hexagonal duplicaría modelos sin beneficio en 3 semanas.
- **Estado.** Cerrada (decisión de David, sin impacto en BD/endpoints expuesto al equipo).

### D2. Sesión: cookie de Flask contra JWT — 21 nov 2026
- **Contexto.** Un solo usuario (Miguel), front servido desde el mismo origen, app usada como PWA.
- **Decisión.** Cookie de sesión firmada de Flask (`HttpOnly`, `Secure`, `SameSite=Lax`, 14 días), con `@login_required` propio. CSRF cubierto con SameSite + verificación de `Origin`. Rate limit con Flask-Limiter (`memory://`, 1 worker).
- **Porqué.** No hay necesidad de autenticación entre servicios ni de escalar sin estado; JWT no aporta nada aquí y expone más superficie.
- **Estado.** Cerrada.

### D3. Alerta en vivo: SSE contra polling — 21 nov 2026
- **Contexto.** Gunicorn con 1 worker y N hilos en Render; SSE ocuparía un hilo por conexión abierta.
- **Decisión.** Polling a `GET /api/alerts` por alertas "no reconocidas" (`acknowledged_at IS NULL`), 3 s en pantalla de cobro y 15 s en el resto. Se descarta SSE y el polling con cursor (riesgo de ids confirmados en desorden).
- **Porqué.** No ocupa hilos, aguanta deploys/reinicios y funciona con la PWA sin conexión al reconectar.
- **Estado.** Cerrada.

### D4. ¿Guardar o calcular amount_paid, balance y payment_status? — 21 nov 2026
- **Contexto.** Pregunta abierta de Ernesto; hay concurrencia posible entre webhook y conciliación.
- **Decisión.** Se guardan en `sales`, pero se **recalculan siempre** desde `payments` con una sola función `recompute_sale()`, dentro de la misma transacción y con la fila bloqueada. Nunca se incrementan a mano.
- **Porqué.** `payments` es la fuente de verdad; `sales.amount_paid` es un caché que nunca se edita directamente, evitando desincronización silenciosa.
- **Estado.** **Propuesta - pendiente de visto bueno de Ernesto y Leonardo.**

### D5. Cálculo de IVA y regla de redondeo — 21 nov 2026
- **Contexto.** Decimal y `NUMERIC(12,2)`, IVA 16% por renglón, precios siempre recalculados en el servidor.
- **Decisión recomendada.** Redondeo **por renglón sobre el precio unitario final** (`unit_gross` redondeado, `line_total = unit_gross × qty`), vive solo en `app/services/pricing.py` como función pura. Decisión final de redondeo (por renglón vs. por venta) la toma José.
- **Porqué.** El total cobrado siempre coincide con el precio que ve el cliente en el catálogo; evita confusión con "3 × $350".
- **Estado.** **Propuesta - pendiente de visto bueno de Ernesto y Leonardo** (y de José para la constante de redondeo).

### D6. Cómo se identifica el cobro en el webhook — 21 nov 2026
- **Contexto.** `numRef` es el id de la venta y se repite entre anticipo y saldo; no basta por sí solo.
- **Decisión.** Búsqueda en cascada: `codi_qr_id` → `metadata.paymentId` (validando `saleId`) → `numRef` + monto único pendiente/expirado → `numRef ≥ 9 000 000` (QR imprimible) → si nada coincide, `unmatched` con alerta. Normalización centralizada en `PaymentNotice.from_webhook/from_transaction` en `pey_client.py`.
- **Porqué.** Ninguna de las tres llaves está garantizada sin documentación oficial de pey; la cascada degrada a revisión humana en vez de fallar en silencio. ⚠ A CONFIRMAR CON DOCS DE PEY.
- **Estado.** Cerrada en diseño, con puntos ⚠ A CONFIRMAR CON DOCS DE PEY (no definitivos hasta confirmar).

### D7. Venta y cobro en la misma transacción que la llamada a pey — 21 nov 2026
- **Contexto.** El QR necesita `numRef = sale.id`, así que la venta debe existir antes de llamar a pey; la llamada puede tardar hasta 10 s o fallar.
- **Decisión.** Transacción abierta: `flush()` para obtener ids, llamar a pey dentro de la transacción, confirmar o deshacer. Pool de SQLAlchemy ≥ hilos de gunicorn, `pool_pre_ping=True`.
- **Porqué.** Resultado atómico (venta con QR, o nada); si pey falla, no queda venta huérfana.
- **Estado.** Cerrada.

### D8. Webhook: procesamiento síncrono e idempotencia — 21 nov 2026
- **Contexto.** Hay que responder 200 rápido; con 1 worker no hay cola de trabajos.
- **Decisión.** Procesamiento en la misma petición (sin llamadas externas en el handler). Idempotencia en dos capas: `webhook_events.webhook_id UNIQUE` y `payments.pey_transaction_id UNIQUE`. 401 si firma inválida, 200 para todo lo ya registrado, 500 solo en errores transitorios.
- **Porqué.** El handler solo hace queries internas (decenas de ms); separar en cola añadiría complejidad innecesaria con este volumen.
- **Estado.** Cerrada en diseño, con política de reintentos/timeout ⚠ A CONFIRMAR CON DOCS DE PEY.

### D9. APScheduler dentro del proceso web (conciliación) — 21 nov 2026
- **Contexto.** Hay que consultar `GET /transaction/api-key` cada 2–3 min para aplicar pagos y vencer expirados, en 1 worker.
- **Decisión.** APScheduler dentro del proceso, como función normal `reconcile(now)` también invocable por CLI y por `POST /api/internal/reconcile` (protegido). Doble ejecución cubierta con `SCHEDULER_ENABLED=1` + `pg_try_advisory_lock`.
- **Porqué.** Es lo más barato y no agrega servicios; los riesgos de doble ejecución y de "dormir" en staging quedan cubiertos explícitamente.
- **Estado.** Cerrada en diseño, con filtros/paginación de pey ⚠ A CONFIRMAR CON DOCS DE PEY.

### D10. QR imprimible (expiration 0) y registro de venta — 21 nov 2026
- **Contexto.** QR por arreglo, sin vencimiento, para cobrar sin internet; no se sabe si admite varios pagos.
- **Decisión.** Tabla `printable_qrs` (precio congelado al imprimir) y **una venta nueva por cada pago recibido**, con `numRef = 9 000 000 + printable_qr.id` (rango reservado) y `channel=printed_qr`.
- **Porqué.** Funciona igual si el QR es de un solo uso o de varios; el precio congelado evita discusiones.
- **Estado.** **Propuesta - pendiente de visto bueno de Ernesto y Leonardo**, con semántica de `expiration: 0` y rango de `numRef` ⚠ A CONFIRMAR CON DOCS DE PEY.

### D11. Tienda en línea: ¿tabla aparte o `sales` con `channel=shop`? — 21 nov 2026
- **Decisión.** Reusar `sales`/`payments` con `channel=shop` y `sales.public_token_hash` (sha256 del token) para la página de estado, en vez de una tabla `orders` aparte.
- **Porqué.** El webhook, la conciliación, el stock, las alertas y el CSV funcionan sin duplicar lógica; no alcanza el tiempo para mantener dos caminos.
- **Estado.** **Propuesta - pendiente de visto bueno de Ernesto y Leonardo** (agrega columna `public_token_hash`).

### D12. Manejo de errores y formato uniforme — 21 nov 2026
- **Decisión.** Formato propio compatible con José: `{"error", "code", "details", "request_id"}`, con `AppError` y manejadores para validación, `ImageValidationError`, `HTTPException`, `PeyError`, `IntegrityError` y errores genéricos. Catálogo de códigos fijo (ver diseño, sección D12).
- **Porqué.** Compatible con el front existente; RFC 7807 no aporta nada a un solo cliente.
- **Estado.** Cerrada (contrato de endpoints, se avisa en Notion).

### D13. Decisiones menores (cerradas, solo se registran) — 21 nov 2026
- JSON en `snake_case`; dinero como string con 2 decimales; fechas ISO 8601 UTC con `Z`.
- Entrada de dinero: string o número, convertido con `Decimal(str(x))`, rechaza >2 decimales y montos ≤ 0.
- Validación con Pydantic v2.
- Todo se guarda en UTC; filtros y CSV usan `America/Mexico_City`.
- Paginación con `limit` (máx. 100, por omisión 50) y `offset`.
- Pruebas con Postgres real (`TEST_DATABASE_URL`); `pricing.py` no usa BD.
- Driver `psycopg` 3; normaliza `postgres://` a `postgresql+psycopg://`.
- `PEY_MAX_AMOUNT` (p. ej. `0.01` en staging) hace cumplir en código la regla de pruebas solo con $0.01.
- Logs: una línea por petición con `request_id`; `pey_client` nunca registra headers ni la llave; teléfonos enmascarados.
- Cabeceras de seguridad estándar (`nosniff`, `DENY`, `no-referrer`, HSTS, CSP básica).
- SPA servida por Flask fuera de `/api`.
- Productos: no hay `DELETE`, se desactivan con `PUT {is_active:false}`.
- **Estado.** Cerradas, sin impacto en BD/endpoints más allá de lo ya aprobado.

---

## Registro de construcción (Isai) — a partir del 22 nov 2026

Desviaciones e implementaciones de bajo nivel surgidas al construir el esqueleto, los modelos y `pey_client`/`pricing` (pasos 1.2–1.4 y 2.2). Ninguna toca BD ni contrato de endpoints expuesto; se registran por transparencia, no porque necesiten visto bueno de Ernesto/Leonardo.

### Dockerfile y .dockerignore en la raíz del repo, no en backend/ — 22 nov 2026
- **Contexto.** El Dockerfile de dos etapas necesita tanto `frontend/` (build de Vite) como `backend/` (imagen de Flask) en el mismo contexto de build.
- **Decisión.** `Dockerfile` y `.dockerignore` viven en la raíz de `Rosas-Eternas-CoDi/`, no dentro de `backend/`.
- **Porqué.** Un Dockerfile dentro de `backend/` no podría `COPY frontend/...` sin salir del contexto de build.

### Blueprints registrados sin `url_prefix` — 22 nov 2026
- **Contexto.** Algunos endpoints no comparten prefijo con el blueprint que los implementa según la sección 2 del diseño (`POST /api/uploads/image` vive en `products.py`; los QR imprimibles en `sales.py` responden en `/api/printable-qrs`, no en `/api/sales/printable-qrs`).
- **Decisión.** Los 9 blueprints se registran sin `url_prefix`; cada ruta se declara con su path completo (`/api/...`) dentro de su propio archivo.
- **Porqué.** Evita el conflicto de prefijos sin crear blueprints adicionales solo por eso.

### `pricing.py`: redondeo "por renglón" fijado en la constante `ROUNDING` — 22 nov 2026
- **Contexto.** D5 recomienda redondear por renglón sobre el precio unitario final, pero la decisión final de José (por renglón vs. por venta) sigue abierta.
- **Decisión.** Se implementó únicamente la opción "por renglón" (`ROUNDING = "line"` en `app/services/pricing.py`). Si `ROUNDING` cambia a otro valor, `_calc_line` lanza `NotImplementedError` explícito en vez de calcular algo incorrecto.
- **Estado.** **Propuesta - pendiente de confirmación de José.** Si José elige "por venta", solo cambia la constante y la función `_calc_line`; las pruebas de `test_pricing.py` que dependen del redondeo por renglón (`test_iva_por_renglon_350`, `test_express_precio_final`) se actualizan en ese momento.

### Migración BORRADOR aplicada solo en Postgres local (Docker), nunca en Render — 22 nov 2026
- **Contexto.** El paso 1.3 pide generar la migración baseline del ER v1 sin aplicarla a staging ni producción.
- **Decisión.** `docker-compose.yml` levanta un Postgres 16 propio en el puerto **5433** (el 5432 del host ya estaba ocupado por el Postgres de otro proyecto local). La migración baseline se aplicó ahí y en una base temporal que crea y borra `test_migrations_upgrade_head`; en ningún momento se tocó Render.
- **Porqué.** Es la única forma de verificar de verdad que la migración sube limpio (D13: nada de SQLite) sin arriesgar staging/producción antes del visto bueno de Ernesto.

### Paso 2.6 construido sin esperar el payload real de pey ni el visto bueno del ER — 25 nov 2026
- **Contexto.** El plan original decía "no hagas todavía... aplicar pagos del webhook... hasta confirmar el payload real del webhook y el ER con Ernesto" (R1). David pidió seguir con el 2.6 antes de esas dos confirmaciones.
- **Decisión.** Se construyó `apply_payment_received` (cascada de D6, idempotencia de D8, casos de 3.3) exactamente como lo describe el diseño, con el mismo patrón que `pey_client.py`: toda la forma asumida del payload vive en `PaymentNotice.from_webhook`, un solo lugar para ajustar cuando se confirme el formato real.
- **Porqué.** Es la misma lógica que de todas formas había que escribir; lo único en duda es si el payload de pey trae exactamente esos campos. Si no, solo cambia `PaymentNotice.from_webhook`.
- **Estado.** **Propuesta - pendiente de visto bueno de Ernesto** sobre el ER (sección 5.1) y de la prueba real de $0.01 para confirmar el payload. No se ha probado contra pey real, solo con `PaymentNotice` construido a mano en las pruebas.

### Simplificaciones de `apply_payment_received` (paso 2.6) — 25 nov 2026
- **Contexto.** El pseudocódigo de la sección 3.4 supone piezas que todavía no existen: no hay `POST /api/sales` (paso 2.5) para crear ventas de verdad, ni conciliación con `pg_try_advisory_lock` (paso 3.3), ni QR imprimible (paso 3.5).
- **Decisión.**
  - Las pruebas crean la venta y el cobro directo por ORM (fixture `sale_factory` en `conftest.py`), no vía API.
  - El candado de filas usa `with_for_update` sobre lo ya encontrado por la cascada de matching, no un candado desde el inicio de la búsqueda. Sin conciliación corriendo todavía, no hay concurrencia real que proteger.
  - La rama `numRef >= 9_000_000` (QR imprimible) queda escrita tal como la describe D6, pero no puede alcanzarse en la práctica hasta el paso 3.5.
  - `recompute_sale` solo cubre la transición `pending`/`expired` → `paid` por saldo en cero; cancelación y vencimiento (3.2, 3.3) no están todavía.
- **Porqué.** Construir 2.5, 3.3 y 3.5 completos antes de poder probar 2.6 habría significado adelantar pasos que el plan deja para después a propósito (R1: 2.6 es lo más riesgoso y no depende de las pantallas).
- **Estado.** Cerrada para este alcance; se revisa cuando lleguen los pasos 2.5, 3.2, 3.3 y 3.5.

### Paso 2.5 construido sin login (`@login_required` pendiente del paso 2.1) — 25 nov 2026
- **Contexto.** `POST /api/sales` está marcado como **S** (sesión de Miguel) en la tabla de endpoints (4.1), pero el login (paso 2.1) todavía no existe.
- **Decisión.** El endpoint queda abierto por ahora, sin decorador de autenticación. Se deja comentado en el propio blueprint para que no se olvide.
- **Estado.** **Resuelto el 25 nov 2026** (paso 2.1): `@login_required` ya está en `POST/GET /api/sales`.

### `get_or_create_by_phone` mínimo para anticipos (sin CRUD de clientes todavía) — 25 nov 2026
- **Contexto.** El paso 2.5 (anticipos) necesita reusar o crear un cliente por teléfono, pero el CRUD completo de clientes es el paso 2.4, no construido.
- **Decisión.** Se escribió solo `services/customers.py::get_or_create_by_phone`, lo mínimo que usa `create_sale`. No hay `GET /customers` ni `PUT /customers/:id` todavía.
- **Estado.** Cerrada para este alcance; el paso 2.4 construye el resto sobre esta misma función.

### Paso 2.1: login construido, `/api/sales` ahora exige sesión — 25 nov 2026
- **Contexto.** D2: cookie de sesión firmada (no JWT), con `login_required` propio, límite de intentos y revisión de `Origin`. `POST /api/sales` (paso 2.5) había quedado sin autenticación porque el login no existía todavía.
- **Decisión.**
  - `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/me` con cookie `HttpOnly`/`SameSite=Lax`, rate limit de Flask-Limiter (5/min, 20/hora) y mensaje de error genérico (no distingue usuario inexistente de contraseña mala).
  - Revisión de `Origin` como chequeo global (`before_request`): cualquier método que no sea GET/HEAD/OPTIONS se rechaza con 403 `FORBIDDEN_ORIGIN` si el header `Origin` existe y no es `APP_ORIGIN`. No afecta al webhook de pey porque ese nunca manda `Origin`.
  - `flask create-user` (interactivo) y un "plan B" en `app/bootstrap.py` (crea un usuario desde `ADMIN_USERNAME`/`ADMIN_PASSWORD` si la tabla está vacía), llamado solo desde `wsgi.py`, nunca desde `create_app`, para que las pruebas no necesiten Postgres solo para crear la app.
  - Se agregó `@login_required` a los 3 endpoints de `/api/sales` (quedaban marcados "S" en la tabla de endpoints pero abiertos desde el paso 2.5).
- **Porqué.** Es exactamente D2: un solo usuario, mismo origen, sin necesidad de JWT ni de Flask-Login.
- **Estado.** Cerrada. Las pruebas de ventas ahora inician sesión primero (fixture `logged_in_client` en `conftest.py`).

### Paso 2.3: CRUD de productos + subida de imágenes — 26 nov 2026
- **Contexto.** `POST/PUT /api/products` necesita devolver `tax_amount` y `price_final` calculados, y `PUT` tiene que borrar la imagen vieja de R2 **después** del commit si cambia `image_url` (5.2-6).
- **Decisión.**
  - `tax_amount`/`price_final` se calculan al serializar (no se guardan): `tax_amount = quantize2(price_net * tax_rate)`, `price_final = price_net + tax_amount`.
  - `PUT` es actualización parcial (Pydantic `exclude_unset`); no existe `DELETE`, solo `is_active=false` (D13).
  - `storage.delete_image(old_image_url)` se llama **después** de `db.session.commit()`, nunca antes, para no perder la imagen vieja si el commit fallara.
  - `POST /api/uploads/image` reusa `storage.upload_image` de José sin tocarlo; el `fake_s3` de pruebas parchea `app.integrations.storage.get_client` (el módulo que de verdad importa el blueprint), no el `storage` suelto que usa `test_storage_local.py` por `sys.path` — son dos objetos de módulo distintos aunque sea el mismo archivo en disco.
- **Porqué.** Es justo lo que pide 5.2-6, y evita que una prueba futura confunda ambos módulos de `storage`.
- **Estado.** Cerrada. 5 pruebas nuevas (71 en total).

### Paso 2.4: clientes (lista y edición, sin saldos todavía) — 26 nov 2026
- **Contexto.** El plan separa `GET /customers` y `PUT /customers/:id` (paso 2.4) de `GET /customers/balances` y el detalle con ventas/pagos de `GET /customers/:id` (paso 3.4, que necesita agregar saldos).
- **Decisión.** Solo se construyó la lista simple y la edición de `name`/`notes`. **No** hay campo `phone` en `CustomerUpdateIn`: el teléfono no se edita en v0 (4.1 #13). `get_or_create_by_phone` ya existía desde el paso 2.5; aquí solo se le agregó prueba directa.
- **Estado.** Cerrada para este alcance; saldos y detalle llegan en el paso 3.4. 5 pruebas nuevas (76 en total).

### D14. Actualización del Modelo ER v2 Unificado (Front + Back) — 26 nov 2026
- **Contexto.** El frontend de Leonardo (`RosasEternasVistas`) introdujo requerimientos operativos y visuales específicos de floristería y taller que no estaban en el borrador v1: folios de venta legibles (`DE-...`), personalización artesanal (colores de rosas bicolores, papel coreano, moño, dedicatoria de caligrafía), catálogo enriquecido (`sku`, `piezas`, `ocasion`, `coleccion`, `badge`, `status`), correo en cliente para envío de ticket digital, y estados operativos de taller (`taller`, `listo`, `envio`, `entregado`).
- **Decisión.** Se formaliza el modelo ER v2 en `docs/ER_MODELO_DATOS.md` extendiendo las tablas `products`, `sales`, `sale_items` y `customers` para albergar todos estos campos sin romper la precisión financiera (`Decimal`, `NUMERIC(12,2)`), la idempotencia de Pey ni las 76 pruebas de David.
- **Estado.** Aprobado en la rama `Dev-Leonardo`. Se procederá a actualizar los modelos SQLAlchemy y generar la migración correspondiente.

