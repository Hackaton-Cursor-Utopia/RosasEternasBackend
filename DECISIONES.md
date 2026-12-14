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
- **Decisión.** Redondeo **por renglón sobre el precio unitario final** (`unit_gross` redondeado, `line_total = unit_gross × qty`), vive solo en `app/services/pricing.py` como función pura. **Confirmado por José el 3 dic 2026** (ver D24).
- **Porqué.** El total cobrado siempre coincide con el precio que ve el cliente en el catálogo; evita confusión con "3 × $350".
- **Estado.** Definitiva (José, 3 dic 2026).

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
- **Estado.** Definitiva (José, 3 dic 2026): `ROUNDING = "line"` no se cambia.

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


---

## 30 nov 2026: backend sobre la v2.3 y la documentación de pey

Las decisiones marcadas **pendiente** toman el valor por defecto del diseño, viven en un
solo lugar y necesitan confirmación. El contrato vigente está en [docs/API.md](docs/API.md).

### D15. El modelo de datos manda desde `DataBase/` (v2.3)
- **Contexto.** Los modelos mezclaban nombres v2.2 con alias v1, los servicios usaban nombres inexistentes y la migración seguía en el borrador v1 en inglés.
- **Decisión.** Modelos reescritos sin alias, espejo de `DataBase/schema_v2.2.sql`. La migración inicial `0001_v2_3` ejecuta una **copia literal** de ese SQL (CHECK, identities, triggers, índices y vistas) y reemplaza al borrador, que nunca se aplicó en Render. Una prueba compara ambos esquemas y que los modelos no difieran.
- **Cambios de BD.** BE-001 y BE-002 (aplicados por el agente de BD). Estado en `DataBase/solicitudes/`.
- **Cómo cambiar el esquema.** Nueva solicitud y nueva migración `0002_...`; no editar la 0001 una vez desplegada.

### D16. pey según su documentación (reemplaza los supuestos ⚠ de D6, D9 y 4.11)
- `amount` es número JSON exacto desde Decimal; `expiration` en **segundos** (0 o >= 360); `numRef` string `^[0-9]{1,7}$`; `phoneNumber`; la respuesta del QR es `id` y `qrString`; la del push, `transactionId` y `codiId`.
- El webhook trae los campos en la raíz (sin `data`), con `codiQrId`, `metadata.externalMetadata` (todo string) y `datePaid` en segundos Unix. El push llega como `codi.pn.payment_received`.
- pey no devuelve el vencimiento: se calcula al crear el cobro.
- El `transactionId` del push se guarda en `pagos.codiqrid` desde que se crea.
- Lo no documentado queda marcado en `app/integrations/pey_client.py`.

### D17. Reintentos: nunca se repite a ciegas un POST
- **Contexto.** Notion pide reintentar el 503; la documentación advierte que no hay idempotencia al crear.
- **Decisión.** Los `GET` reintentan 429, 5xx, timeout y red (0.5 s y 1 s). Los `POST` **solo** con 429. Un 503, timeout o corte en un POST devuelve 503 al front, se deshace todo y la persona decide reintentar.
- **Consecuencia.** Si pey sí creó el cobro y la respuesta se perdió, su pago llega como "pago sin pedido" (venta nueva) o se identifica por `metadata`; el dinero no se pierde de vista.

### D18. Identificar un pago (actualiza D6)
- `codiQrId` o `transactionId` del push, luego `metadata.paymentId` (con `saleId` y folio), luego `numRef` + monto único, luego QR imprimible.
- Las coincidencias que **no** usan el id de pey exigen que el pago no sea anterior al cobro (tolerancia 10 min): la conciliación recorre todo el historial de la API key y los ids se repiten si se recrea una base.

### D19. Estados y revisión con la v2.3 (actualiza 3.1 a 3.3)
- `pagos.estado`: Pendiente, Pagado, Vencido, Cancelado (un cobro reemplazado queda Cancelado). `pedidos.estadopago` incluye `revisar`.
- No cuentan hasta aceptarlos: MontoDistinto, QRPagadoDosVeces, PagoDeMas, PagoTrasCancelar. Cuentan salvo rechazo: SinStock, QRInactivo.
- QR pagado dos veces: fila nueva con `codiqrid` nulo y el id en `referenciapago` (la unicidad de `codiqrid` se mantiene).
- "Vencida" (`status=expired`) se deriva; no se guarda en `pedidos`.
- Los canales son `TiendaWeb`, `PuntoVenta` y `Express`; la venta por QR impreso es `PuntoVenta` y se reconoce por el pago (`channel=printed_qr` en el filtro).

### D20. Dinero: total, envío, extras y anticipos
- `total = subtotal + costoextras + iva + costoenvio`.
- Redondeo por renglón (D5, definitivo). Los precios del catálogo de Miguel incluyen IVA (D24). Extras y tarifa por rosa son sin IVA y se les suma 16%.
- Envío: se cobra el valor de `configuracionnegocio.CostoEnvioCDMX` como precio final, **sin desglosar IVA** (`app/services/settings.py`). Antes había $99 fijos en el código y $120 en front y base.
- La v2.3 no guarda el monto del anticipo si la venta se crea sin cobro.
- El precio se guarda sin IVA; capturar el precio final puede mover $0.01.
- El cargo por pliego combinado ($35) del front no está en la base y no se cobra.

### D21. Valores por defecto de las reglas de negocio
| Regla | Por defecto | Dónde |
|---|---|---|
| Stock al cancelar | se regresa si no está entregada (definitivo, 3 dic) | `RESTOCK_ON_CANCEL` |
| Anticipo en la tienda (D11) | permitido (100 % o anticipo); el saldo se cobra con push al entregar | `SHOP_ALLOW_DEPOSIT=1` |
| Pago manual | permitido, con sesión (definitivo, 3 dic) | `ALLOW_MANUAL_PAYMENTS` |
| Push desde la tienda | permitido, con límites (D25) | `SHOP_ALLOW_PUSH` |
| Columnas del CSV (José) | por pago, desde `vw_contabilidad_pagos` | `app/services/csv_export.py` |
| Vigencia del QR | 15 min | `QR_DEFAULT_EXPIRATION_MIN` |
| Tope de pruebas | $0.01 si no se define | `PEY_MAX_AMOUNT` |

### D22. Seguridad del contrato heredado del front
- **Contexto.** `/api/pedidos`, `/api/products` y `/api/catalogos` no pedían sesión, el total lo mandaba el navegador, "liquidar" marcaba pagado sin crear un pago, había respuestas de cobro simuladas y las subidas fallidas guardaban cualquier archivo en disco.
- **Decisión.** Todo lo administrativo exige sesión; los montos salen del servidor; "liquidar" crea un pago manual; sin respuestas simuladas; las imágenes solo van a R2 con `storage.py`.
- **Consecuencia.** El panel del front necesita el login real (docs/API.md, sección 4).
- Público con límite: crear pedido, pedir push (solo al teléfono del pedido, la tienda tiene límites más estrictos, ver D25) y consultar estado por folio (sin datos personales).

### D23. Webhook y datos del pagador
- Se verifica sobre los bytes crudos. Sin `PEY_WEBHOOK_SECRET` responde 503 para que pey reintente.
- El cuerpo se guarda con la **CLABE enmascarada** (difiere de "cuerpo completo" del diccionario).
- Los logs guardan plantilla de ruta, estado y duración; nunca llave, cabeceras, teléfonos ni cuerpos.

### D24. Conciliación y arranque
- APScheduler solo lo arranca `wsgi.py` con `SCHEDULER_ENABLED=1`; también `flask reconcile` y `POST /api/internal/reconcile`.
- Antes de vencer un cobro se consulta ese QR o push; si pey no responde, no se vence.
- La imagen compila el front solo si existe `frontend/` en el contexto — **pendiente (José)**.

### D25. Cotización sin crear la venta — **pendiente (visto bueno por ser endpoint nuevo)**
- **Contexto.** El front necesita mostrar envío, IVA y total antes de confirmar y no debe calcular precios.
- **Decisión.** `POST /api/shop/quote` (solo lectura, 60/min sin sesión) reusa `services.sales.quote`. No crea nada ni valida stock; con sesión admite renglones express.

### D26. Correcciones de la revisión de backend (30 nov 2026) — endpoints: **pendiente de visto bueno**
- **Datos de clientes.** Las rutas públicas no devuelven nada guardado de un cliente. Se quita `customer_first_name`; sin sesión se ignoran `folio` y `notaInterna`. Un pedido web sin pagos no entra en la ficha del cliente. (El pedido sigue ligado al cliente por teléfono: `sujetos.telefono` es único.)
- **Notificaciones (cambia D7 y D17).** Cada intento se anota antes de llamar a pey, en su propia transacción (`webhookeventos`, `tipoevento='intento.push'`, huella del teléfono; sin cambio de esquema). Máximo 3 por teléfono cada 10 min, contando fallidos y con candado consultivo; tras uno sin respuesta se espera 60 s. La venta y el cobro siguen deshaciéndose si pey falla. **Avisar a Ernesto** de este uso de la tabla.
- **Doble cobro.** Se reutiliza el cobro pendiente igual (`force_new` para otro); un segundo envío idéntico de venta con push en 60 s no crea otra; si se pagan un cobro y su sustituto, el segundo va a revisión. Los cobros sustituidos se anotan en `pagos.nota` ("Sustituye a los cobros #n."): no editar esa línea.
- **Estado por folio.** `APROBADO` solo con el saldo pagado.
- **Conciliación.** No vence un cobro si pey lista un pago que no se puede leer.
- **Sesión.** El bloqueo por cuenta no aplica a equipos donde ya se inició sesión. Sin `FLASK_ENV` se asume producción.

### D27. Ajustes de la segunda revisión (30 nov 2026)
- El doble envío compara la huella (sha256) de la petición completa y el canal, guardada en el intento de push. Sin cambios de BD.
- `recompute_order` cancela localmente los cobros pendientes que ya no caben en el saldo o cuyo sustituido ya se pagó.


---

## 3 dic 2026: decisiones de José y correcciones de riesgos

### D24. Precios con IVA, redondeo por renglón, stock al cancelar y pago manual (definitivas)
- **Contexto.** Cuatro puntos marcados "pendiente" (D5, D20, D21) esperaban a José.
- **Decisión (José, 3 dic 2026).**
  - Los precios del catálogo de Miguel (Excel) **incluyen IVA**; los seeds guardan `preciosiniva = precio / 1.16`. 12 rosas = $348.
  - IVA redondeado **por renglón** (`ROUNDING = "line"`).
  - Regresar stock al cancelar (`RESTOCK_ON_CANCEL=1`) y permitir pago manual (`ALLOW_MANUAL_PAYMENTS=1`).
- **Porqué.** Es lo que Miguel cobra y lo que ve el cliente; el total siempre coincide con el catálogo.
- **Verificación.** `tests/test_precios_excel.py`: cada arreglo del seed (por ejemplo $348, $383, $464, $696) y un ramo personalizado de 12 rosas se cobran exactamente a su precio con 1 y 3 piezas.
- **Estado.** Cerrada. Sin cambio de BD ni de contrato.

### D26. Idempotencia con la cabecera `Idempotency-Key`
- **Contexto.** Solo la notificación push estaba protegida contra el doble envío; con QR o pago manual, dos POST idénticos creaban dos ventas o dos pagos.
- **Decisión.** El front genera un UUID por intento y lo manda en `POST /api/sales`, `/api/sales/:id/payments`, `/api/pedidos` y `/liquidar`, `/api/pagos/solicitar-codi|qr`, `/api/printable-qrs`, `/api/shop/orders` y `/api/shop/orders/:token/payments`. Misma clave y mismo cuerpo (y ruta y actor): misma respuesta y mismo status, sin crear nada (`Idempotent-Replayed: true`). Misma clave y otra petición: 422 `IDEMPOTENCY_KEY_REUSED`. Sin cabecera: igual que antes.
- **Cómo.** Tabla `idempotenciaclaves` (BE-003, migración 0002). La petición toma un candado consultivo por clave en una transacción propia durante toda la vista, así dos envíos simultáneos se serializan y el segundo recibe la respuesta guardada. Solo se guardan respuestas 2xx (un error no se guarda y la clave se puede reintentar); se borran a las 24 h. `app/services/idempotency.py`.
- **Límite conocido.** Si el servidor cae justo entre confirmar la venta y guardar la respuesta, el reintento con la misma clave crearía otra venta (ventana de milisegundos).
- **Porqué.** Es el mecanismo estándar y no depende de que el front deshabilite el botón.

### D27. La venta de vitrina pasa a "Listo" en el servidor
- **Decisión.** `POST /api/sales` acepta `immediate_delivery: true` (por omisión `false`; la tienda pública lo ignora). Se guarda en `pedidos.entregainmediata` (BE-004, migración 0003). Cuando la venta se liquida (webhook, conciliación, pago manual o aceptar un pago en revisión), `recompute_order` pasa `Pendiente` a `Listo`. Con anticipo, ocurre al liquidar el saldo. Una venta cancelada o ya avanzada no cambia.
- **Porqué.** Antes dependía de que la pantalla de cobro siguiera abierta.

### D25. Notificación push desde la tienda pública: límites más estrictos
- **Contexto.** Cualquiera podía mandar hasta 3 push cada 10 min a un teléfono ajeno.
- **Decisión.** Sin sesión (tienda, checkout y "solicitar-codi" sin login): como máximo **1 push por teléfono cada 30 min**, tope diario **3 por teléfono** y **10 por IP** (`SHOP_PUSH_PER_PHONE_DAILY`, `SHOP_PUSH_PER_IP_DAILY`), y `SHOP_ALLOW_PUSH` (por omisión 1) para apagarla: con 0 el pago con push responde 409 `CONFLICT` (`details.fields.pay_method = "qr"`). Los 429 traen `details.retry_after_seconds`. Con sesión de Miguel se conserva el límite anterior (3 cada 10 min por teléfono). De la IP solo se guarda una huella en `webhookeventos.payload`, nunca la IP.
- **Porqué.** Mantiene la función y limita el abuso contra un número ajeno.

## 6 dic 2026

### D28. La venta express se captura sin IVA
- **Contexto.** Miguel escribía el precio final (con IVA) del arreglo express; José lo corrigió: el campo debe ser el precio sin IVA y el sistema calcula el IVA.
- **Decisión.** `express` recibe `unit_price_net` (Decimal sin IVA). El servidor calcula `unit_gross = round(net × 1.16)` por renglón (D24), IVA y total; el front solo muestra una vista previa y el servidor confirma (`POST /api/shop/quote` y la respuesta de la venta). Con `save_to_inventory`, `preciosiniva = unit_price_net`. Se **conserva** `unit_price` (con IVA) por compatibilidad con clientes viejos; se manda exactamente uno de los dos (400 si faltan o vienen ambos). Los precios del Excel de Miguel siguen incluyendo IVA y los seeds guardan `precio / 1.16`; no cambian.
- **Porqué.** Es como Miguel piensa el precio de un encargo; el redondeo por renglón y los montos Decimal siguen siendo del servidor.

### D29. `GET /api/dashboard` para el Resumen del panel — **pendiente de visto bueno por ser endpoint nuevo**
- **Contexto.** Miguel pidió que el panel muestre solo datos útiles. Con los endpoints existentes el front tendría que pedir y sumar varias listas, y el IVA del mes, el stock bajo y lo más vendido no tenían endpoint.
- **Decisión.** Un solo `GET /api/dashboard` (sesión, solo lectura, sin cambios de base de datos) que calcula todo en el servidor con el ORM y las vistas existentes, en hora de CDMX y con Decimal: ventas de hoy, semana y mes (cobrado, número y ticket promedio), por cobrar, IVA trasladado del mes, pagos en revisión, pedidos por estado y entregas próximas, agotados y stock bajo, y arreglos más vendidos del mes. Código en `app/services/dashboard.py`; contrato en `docs/API.md`.
- **Reglas.** "Venta" = pedido no cancelado con `montopagado > 0` (como `DataBase/reports.sql`). El IVA sale de `vw_contabilidad_pagos` por fecha de pago, igual que el CSV, así que cuadra con contabilidad (anticipos incluidos: el tratamiento de anticipos sigue pendiente de José). Stock bajo = 1 a 3 piezas. "Pedidos en marcha" cuenta solo los que ya recibieron dinero.
- **Porqué.** Una sola petición, cifras que no dependen de la paginación y que cuadran con el CSV y las consultas de reportes. `tests/test_dashboard.py` lo comprueba contra datos reales de la base de pruebas.

## 14 dic 2026

### D30. Horarios de entrega por bloque y código de entrega — **endpoint nuevo, pendiente de visto bueno**
- **Contexto.** Miguel reparte solo: un pedido por horario. Hacía falta elegir fecha y hora en la tienda y una prueba de que el ramo se entregó.
- **Horarios.** `GET /api/shop/slots` ofrece bloques de CDMX configurables (`DELIVERY_SLOTS`, `DELIVERY_WEEKDAYS`, `DELIVERY_MIN_HOURS=3`, `DELIVERY_MADE_TO_ORDER_DAYS=2`, `DELIVERY_HOLD_MINUTES=30`). Un bloque admite un solo pedido (envío o recoger); un pedido de la tienda sin pagar lo aparta 30 min. La tienda debe mandar `delivery.scheduled_at` (400 / 409 `SLOT_TAKEN` / 400 `SLOT_INVALID`); el panel lo manda opcional y sin anticipación mínima. Se guarda en `pedidos.fechaentregaprogramada`: **sin migración**.
- **Carrera.** La revisión y la creación del pedido ocurren en la misma transacción bajo `pg_advisory_xact_lock`, que se suelta al confirmar: dos pedidos simultáneos al mismo bloque se serializan y el segundo recibe 409. No se usó un índice único porque el bloque depende de reglas (cancelados, apartado vencido) y de la configuración.
- **Código.** 4 dígitos = HMAC-SHA256(`SECRET_KEY`, `entrega:<ridpedido>`) mod 10000, sin columna. Lo ve el cliente en su página de estado tras pagar; Miguel lo pide al entregar. Sin código (o sin motivo) no se marca `entregado` un pedido de la tienda; con motivo queda en la nota interna. Rotar `SECRET_KEY` cambia los códigos de pedidos abiertos.
- **Estados.** `entregado` es final (no cambia ni se cancela) y un pedido que se recoge no va `en ruta`.
- **Porqué.** Evita dos entregas a la misma hora y entregas sin verificar al cliente, sin tocar la base de datos.

### D31. En el panel solo existe una venta pagada
- **Contexto.** Miguel cobra únicamente con CoDi (le muestra el QR al cliente); no quiere pedidos "por cobrar" ni "pagó por otro medio" en el panel.
- **Decisión.** (1) Un pedido de **cualquier canal** sin ningún pago (`estadopago = pending` y `montopagado <= 0`) no existe para el taller: no sale en `/api/pedidos`, `/api/sales`, el CSV ni la ficha del cliente (`unpaid_order()`; `unpaid_shop_order` queda como alias). Tampoco aparta horario pasados `DELIVERY_HOLD_MINUTES`. (2) La conciliación cancela esos pedidos si pasan `DELIVERY_HOLD_MINUTES` sin pago recibido, sin pago por revisar y sin cobro CoDi vigente (respeta `RESTOCK_ON_CANCEL`; deja nota). El front también cancela al cerrar el QR sin pago. (3) "Se lo lleva ahora" (`immediate_delivery`) liquidado pasa a **Entregado** (antes Listo) y exige pago completo (400 con anticipo). (4) La acción de inventario "Lo vendí por otro medio" es `POST /api/sales` con cobro manual `cash` y `immediate_delivery`; no se agregó `other` porque `pagos.metodopago` tiene CHECK y requeriría migración. (5) El cobro automático del saldo al entregar aplica a todos los canales con anticipo, saldo y teléfono real.
- **Porqué.** Evita pedidos fantasma y stock o horarios apartados por ventas que nunca se cobraron, sin migración.
