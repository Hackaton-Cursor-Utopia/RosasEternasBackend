# Rosas Eternas: diseño del backend (parte de David)

> **Estado:** borrador v0 para revisión, 21 nov 2026. Revisor: Isai.
> **Alcance:** solo diseño (decisiones, contratos, estados, plan). No hay implementación.
> **Regla de oro aplicable:** cualquier cambio de BD o de endpoints necesita visto bueno de **Ernesto, David y Leonardo**. Este documento es la propuesta que hay que aprobar.
> **Convención:** todo lo que se supone del API de pey sin documentación oficial va marcado como **⚠ A CONFIRMAR CON DOCS DE PEY**. En esos puntos el diseño deja un solo lugar donde ajustar (`pey_client.py` o `PaymentNotice`) para que el resto no cambie.

---

## 0. Resumen de una página

| Tema | Decisión |
|---|---|
| Capas | Blueprints delgados → servicios → modelos SQLAlchemy, con integraciones aparte (`pey_client`, `storage`). **No** se usa hexagonal. |
| Sesión | Cookie de sesión firmada de Flask (HttpOnly, Secure, SameSite=Lax), sin JWT. Revisión de `Origin` en métodos que modifican datos. |
| Alerta en vivo | **Polling** a `GET /api/alerts` con alertas "no reconocidas" (no se usa cursor). SSE queda descartado para la fase 1. |
| amount_paid / balance | **Se guardan** en `sales`, pero siempre se **recalculan sumando `payments`** en una sola función. Nunca se incrementan. |
| IVA y redondeo | Módulo puro `pricing.py`. Recomendación: redondear **por renglón sobre el precio unitario final** (José decide). |
| Identificar el cobro en el webhook | Orden: `codi_qr_id` → `metadata.paymentId` → `numRef` + monto. Si no hay coincidencia única, se marca para revisión. |
| "Revisar" | Bandera `needs_review` (se guarda la razón en el pago) **separada** de `status`. En el API, `status=revisar` sigue funcionando como filtro. |
| Conciliación | APScheduler dentro del proceso, con candado de Postgres. La misma función se puede llamar por CLI y por un endpoint interno. |
| QR imprimible | Tabla `printable_qrs`, con `numRef` en un rango reservado (9 000 000+). Cada pago **crea una venta nueva** con `channel=printed_qr`. |
| Tienda | Reusa `sales` con `channel=shop` y `public_token_hash`. No se crea una tabla `orders`. |
| Errores | `{"error": "mensaje en español", "code": "MAYUSCULAS", "details": {...}, "request_id": "..."}`. Es compatible con el `{"error": ...}` de José. |
| Cobro + venta | Se crean en **una sola transacción** que incluye la llamada a pey. Si pey falla, no queda ninguna venta huérfana. |

---

## 1. Decisiones de arquitectura

Formato de cada decisión: **Contexto → Opciones → Decisión → Porqué → Consecuencias.**

### D1. Estructura de capas

- **Contexto.** Una sola persona construye el backend en unas 3 semanas. Hay una integración externa crítica (pey), otra ya resuelta (R2, con `storage.py` de José) y reglas de dinero que necesitan pruebas unitarias. La lista de Notion ya pide blueprints.
- **Opciones.**
  1. *Todo en blueprints* (rutas con lógica y queries adentro). Es lo más rápido el día 1, pero la lógica de pagos quedaría repetida entre webhook, conciliación, pago manual y tienda, y no se puede probar sin HTTP.
  2. *Blueprints + servicios + modelos* (capas ligeras). Las rutas solo validan y serializan, los servicios tienen las reglas de negocio y los modelos son SQLAlchemy.
  3. *Hexagonal ligero* (puertos e interfaces para BD y pey, adaptadores, dominio puro). Es muy testeable, pero obliga a mapear entre entidades de dominio y modelos ORM y a escribir interfaces para cosas que nunca se van a reemplazar (Postgres).
- **Decisión.** Opción 2. Además, dos reglas tomadas de la hexagonal donde sí hacen falta:
  - `pricing.py` es **puro** (sin BD ni Flask): solo recibe y devuelve Decimals.
  - `pey_client.py` es **el único** módulo que habla con pey. Las pruebas lo reemplazan con un `FakePey` (fixture que hace `monkeypatch`), igual que José hizo con `FakeS3`.
- **Porqué.** El único adaptador que de verdad se necesita reemplazar en pruebas es pey, y con un módulo con funciones claras basta. La lógica de pagos se usa desde 4 entradas (endpoint, webhook, conciliación, tienda), así que **tiene** que vivir en un servicio, y con la opción 1 no sería así. La hexagonal duplicaría modelos sin beneficio en un proyecto de 3 semanas.
- **Consecuencias.** Los servicios usan `db.session` directamente, aceptando ese acoplamiento a SQLAlchemy. Las pruebas de servicios necesitan Postgres real (ver D13). Los blueprints nunca hacen `db.session.query` complejas: se lo piden al servicio.

### D2. Sesión: cookie de Flask contra JWT

- **Contexto.** Hay un solo usuario (Miguel), el front se sirve desde el mismo origen (el mismo Dockerfile) y la app se usa como PWA en el celular.
- **Opciones.**
  1. Cookie de sesión firmada de Flask (`session["uid"]`).
  2. JWT en cookie HttpOnly.
  3. JWT en `localStorage` con header `Authorization`.
- **Decisión.** Opción 1, con `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SECURE=True` (en producción y staging), `SESSION_COOKIE_SAMESITE="Lax"`, `PERMANENT_SESSION_LIFETIME=14 días` y un decorador propio `@login_required` (no hace falta Flask-Login).
- **Porqué.** JWT resuelve dos problemas que no tenemos: autenticación entre servicios y escalar sin estado. Una cookie firmada también es sin estado y Flask ya la trae. La opción 3 expone el token a cualquier XSS. Con un solo origen no hay que configurar CORS.
- **Consecuencias.**
  - **CSRF:** SameSite=Lax impide que un sitio ajeno mande la cookie en un POST. Como segunda capa, en métodos que no son GET se rechaza (403 `FORBIDDEN_ORIGIN`) si el header `Origin` existe y no es `APP_ORIGIN`.
  - **Revocar sesiones:** una cookie firmada no se puede revocar una por una. La forma de cerrar todas las sesiones es rotar `SECRET_KEY` en Render, lo cual es aceptable para un solo usuario.
  - **Límite de intentos:** Flask-Limiter con almacenamiento `memory://` (5/min y 20/hora por IP en `/api/auth/login`). Funciona porque hay **1 worker**. Con más workers habría que pasarlo a Redis o a la BD.
  - Detrás del proxy de Render hace falta `ProxyFix(x_for=1, x_proto=1)`. Sin él, todas las peticiones parecerían venir de la misma IP y el límite bloquearía a todos.
  - **Usuario inicial:** CLI `flask create-user`. Como plan B, si la tabla `users` está vacía y existen `ADMIN_USERNAME`/`ADMIN_PASSWORD`, se crea al arrancar (Render free no tiene shell). El hash se hace con `werkzeug.security.generate_password_hash` (scrypt).

### D3. Alerta en vivo: SSE contra polling

- **Contexto.** Corre gunicorn con **1 worker y N hilos** (`gthread`) en Render. Cuando llega un pago, Miguel debe oír un sonido y ver un mensaje. El QR imprimible pide que "al reconectar se vea la venta registrada". El volumen es de unos 3 pedidos por semana más la demo.
- **Opciones.**
  1. **SSE.** Cada pestaña abierta ocupa **un hilo durante toda la conexión**. Con 8 hilos, Miguel con celular, laptop y dos pestañas ya ocupa la mitad del servidor, y si la tienda también usara SSE se podría quedar sin hilos y dejar de responder webhooks. El proxy de Render corta conexiones inactivas, lo que obliga a heartbeats y reconexión. Cada deploy corta todas las conexiones. Además se necesita pub/sub entre el hilo del webhook y los hilos SSE (cola en memoria, que se pierde al reiniciar).
  2. **Polling con cursor** (`?after=<id>`). Los ids de serial de Postgres se pueden **confirmar en desorden** (la transacción A toma el id 10, la B el 11, B confirma primero, el front avanza su cursor a 11 y nunca ve el 10). La probabilidad es baja, pero es un error silencioso con dinero.
  3. **Polling de alertas no reconocidas.** `GET /api/alerts` devuelve las alertas con `acknowledged_at IS NULL` (máximo 20) y el front las reconoce con `POST /api/alerts/ack`.
- **Decisión.** Opción 3. Intervalo de **3 s** mientras una pantalla de cobro está abierta y de **15 s** en el resto de la app. La pantalla de cobro además consulta `GET /api/sales/:id` cada 2–3 s para cambiar a "Pagado".
- **Porqué.** No ocupa hilos y aguanta deploys, reinicios y la PWA sin conexión (al reconectar, las alertas pendientes siguen ahí: es justo lo que pide el QR imprimible). Además no depende del orden de los ids. Una latencia de hasta 3 s es imperceptible en un cobro presencial.
- **Consecuencias.** Hace falta una tabla nueva `alerts` (ver sección 5). El front guarda en memoria los ids que ya sonaron para no repetirlos entre dos consultas. Una petición pequeña cada 3 s no cuesta nada. Si en la Fase 2 se quiere SSE, el contenido de `alerts` ya es el formato del evento.

### D4. ¿Guardar o calcular amount_paid, balance y payment_status?

- **Contexto.** Ernesto dejó abierta esta pregunta. El historial filtra por `payment_status`, la pantalla de clientes necesita saldos y hay concurrencia posible entre webhook y conciliación.
- **Opciones.**
  1. Calcularlos siempre con una vista SQL (`SUM(payments)`). Nunca se desincronizan, pero cada filtro o lista hace un agregado y los índices por `payment_status` no sirven.
  2. Guardarlos e **incrementarlos** (`amount_paid += x`). Es rápido, pero cualquier error o doble aplicación los desincroniza para siempre.
  3. Guardarlos, pero **recalcularlos desde `payments`** en una sola función `recompute_sale(sale)`, dentro de la misma transacción y con la fila de la venta bloqueada.
- **Decisión.** Opción 3.
- **Porqué.** Tiene la lectura barata de la opción 2 y la verdad única de la opción 1: `payments` es la fuente de verdad y `sales.amount_paid` es un caché que nunca se edita a mano. Si algo se desincroniza, un `flask recompute-sales` lo arregla.
- **Consecuencias.** **Toda** escritura en `payments` termina con `recompute_sale()` (es una regla de revisión de código). La "vista SQL de saldos por cliente" de Ernesto se vuelve un simple `GROUP BY customer_id` sobre `sales`.

### D5. Cálculo de IVA y regla de redondeo

- **Contexto.** Las reglas son Decimal y `NUMERIC(12,2)`, IVA de 16 %, tasa por renglón y precios siempre recalculados en el servidor. José define si se redondea por renglón o por venta. El producto guarda "costo sin IVA" y la venta express solo pide "nombre y precio".
- **Opciones de redondeo** (ejemplo: precio neto 301.72, cantidad 3):
  1. *Por renglón, sobre el precio unitario final.* `unit_gross = round(301.72 × 1.16) = 350.00` y `line_total = 350.00 × 3 = 1050.00`. Lo que se cobra **siempre coincide** con el precio que Miguel y el cliente ven en el catálogo.
  2. *Por venta.* `round(905.16 × 1.16) = 1049.99`. El IVA es exacto, pero el total no coincide con "3 × $350". Eso confunde al cliente y genera preguntas.
- **Decisión recomendada.** Opción 1, implementada así:
  - `unit_gross = (unit_net × (1+rate)).quantize(0.01, ROUND_HALF_UP)`
  - `line_subtotal = unit_net × qty` (exacto, sin redondeo)
  - `line_total = unit_gross × qty`
  - `line_tax = line_total − line_subtotal`
  - Los totales de la venta son las sumas de los renglones, así que siempre se cumple `subtotal + tax_total = total`.
  - **Venta express:** el precio que escribe Miguel es el **final (con IVA)**. Entonces `unit_gross = precio` y `unit_net = round(precio / 1.16)`.
- **Dónde vive el cálculo.** Solo en `app/services/pricing.py`, como función pura que se reusa en el POS, la tienda, el QR imprimible y la vista previa de productos. La regla se fija en una constante (`ROUNDING = "line"`). Si José elige "por venta", se cambia la constante y las pruebas que dependen de ella.
- **IVA por pago (CSV contable por pago recibido).** Se reparte en proporción: `tax_of_payment = round(amount × sale.tax_total / sale.total)`. Al pago que liquida la venta le toca el **resto** (`tax_total − IVA ya asignado`), para que la suma por venta sea exacta.
- **Consecuencias.** El IVA por renglón puede diferir ±0.01 del 16 % exacto. No importa para la Fase 1 (no hay facturación), pero **José debe aprobarlo**. Las firmas están en la sección 4.6.

### D6. Cómo se identifica el cobro en el webhook

- **Contexto.** `numRef` es el id de la venta (máximo 7 dígitos), así que **todos los cobros de una venta comparten numRef** (anticipo y saldo). Por eso numRef solo no basta. El cobro se identifica con `metadata` y `codi_qr_id`.
- **Opciones.**
  - **`codi_qr_id`.** Es único por QR generado y lo controla pey. Es lo más confiable, **si** el webhook lo incluye (⚠ A CONFIRMAR CON DOCS DE PEY).
  - **`metadata.paymentId`.** Lo controlamos nosotros, **si** pey lo devuelve tal cual en el webhook y en `GET /transaction/api-key` (⚠ A CONFIRMAR CON DOCS DE PEY).
  - **`numRef`.** Seguro que llega, pero es ambiguo dentro de una venta.
- **Decisión.** Buscar en cascada. El primer criterio que da **exactamente un** cobro gana:
  1. `codi_qr_id` → `payments.codi_qr_id`, o `printable_qrs.codi_qr_id`.
  2. `metadata.paymentId` (validando que `metadata.saleId` coincida con su venta).
  3. `numRef` → venta → el único cobro `pending` o `expired` de esa venta con `amount == monto recibido`.
  4. `numRef` ≥ 9 000 000 → QR imprimible.
  5. Si nada coincide: el evento se guarda como `unmatched`, se crea una alerta `unmatched_payment` y el dinero **nunca se pierde de vista**.
- **Porqué.** Ninguna de las tres llaves está garantizada sin la documentación. La cascada funciona con cualquier combinación de lo que pey sí mande y degrada a "revisión humana" en vez de equivocarse en silencio.
- **Consecuencias.** La normalización vive en un solo lugar: `PaymentNotice.from_webhook(evt)` y `PaymentNotice.from_transaction(tx)` en `pey_client.py`. Cuando se conozca el formato real, solo cambian esas dos funciones. **La primera prueba de $0.01 guarda el payload crudo** en `webhook_events.payload` justo para eso.

### D7. Venta y cobro en la misma transacción que la llamada a pey

- **Contexto.** El QR necesita `numRef = sale.id`, así que la venta tiene que tener id **antes** de llamar a pey. La llamada puede tardar hasta 10 s o fallar.
- **Opciones.**
  1. Confirmar la venta, llamar a pey y actualizar. Si pey falla, queda una venta sin cobro, y además ¿quién la limpia?
  2. Abrir la transacción, insertar con `flush()` para obtener los ids, llamar a pey dentro de la transacción y luego confirmar o deshacer.
  3. Cola o *outbox*. Es demasiado para este alcance.
- **Decisión.** Opción 2.
- **Porqué.** El resultado es atómico: venta con QR, o nada. Para el front es muy simple, porque si pey falla el carrito sigue igual y solo hay que reintentar. Hay un efecto raro que no hace daño: si pey sí creó el QR pero nosotros deshicimos la transacción, ese QR **nunca se mostró**, así que no se puede pagar. El "antipatrón" de mantener una transacción abierta durante una llamada HTTP solo cuesta una conexión del pool por hasta 10 s, y con este volumen eso no importa.
- **Consecuencias.** El pool de SQLAlchemy tiene que ser al menos del tamaño de los hilos de gunicorn (`pool_size=5, max_overflow=5` con 8 hilos) y usar `pool_pre_ping=True`, porque Neon suspende el cómputo y deja conexiones muertas. Quedan huecos en la secuencia de ids (no importa). Lo mismo aplica a `POST /api/sales/:id/payments` y a `POST /api/shop/orders`.

### D8. Webhook: procesamiento síncrono e idempotencia

- **Contexto.** Hay que responder 200 rápido. Con 1 worker no existe una cola de trabajos.
- **Opciones.** (a) Procesar en la misma petición. (b) Guardar el evento y procesarlo en un hilo o con APScheduler.
- **Decisión.** (a). El handler **no hace llamadas externas**, solo unas cuantas queries en una transacción (decenas de ms), lo cual ya es "rápido".
- **Idempotencia en dos capas.**
  1. `webhook_events.webhook_id UNIQUE`. Se inserta primero, dentro de la misma transacción. Si choca, se responde 200 `duplicate`. Si el procesamiento falla, se deshace todo y el reintento de pey vuelve a procesar.
  2. `payments.pey_transaction_id UNIQUE`. Protege cuando el mismo pago llega por webhook **y** por conciliación.
- **Códigos de respuesta.** 401 si la firma es inválida. 200 para todo lo que ya quedó registrado (aplicado, duplicado, sin coincidencia, en revisión), porque reintentar no lo cambiaría. **500 solo para errores transitorios** (por ejemplo BD caída), para que pey reintente. ⚠ A CONFIRMAR CON DOCS DE PEY: política de reintentos y timeout del webhook.
- **Firma.** `standardwebhooks.Webhook(PEY_WEBHOOK_SECRET).verify(raw_body, headers)`, con `raw_body = request.get_data(as_text=True)` leído **antes** de cualquier `get_json()`. La librería valida la tolerancia de `webhook-timestamp` (5 min).

### D9. APScheduler dentro del proceso web (conciliación)

- **Contexto.** Hay que consultar `GET /transaction/api-key` cada 2–3 min, marcar como pagados los pendientes que aparezcan y vencer los expirados. Corre en 1 worker en Render.
- **Opciones.**
  1. APScheduler dentro del proceso web (lo que propuso el equipo).
  2. Render Cron Job (otro servicio y otro costo).
  3. Un cron externo que llame a un endpoint protegido.
- **Decisión.** Opción 1, pero la tarea es una **función normal** `reconcile(now)` que también se puede llamar con `flask reconcile` y con `POST /api/internal/reconcile` (protegido por `X-Internal-Token`). Cambiar de disparador no toca la lógica.
- **Porqué.** Es lo más barato y no agrega servicios. Hay dos riesgos reales, y ambos se cubren:
  - **Doble ejecución.** Ocurre si se arranca con `flask` CLI o pruebas, o si Render tiene dos instancias vivas durante un deploy. Se cubre con `SCHEDULER_ENABLED=1` (solo en el contenedor web) y con `pg_try_advisory_lock(<clave>)` al inicio de cada corrida. Si el candado está tomado, la corrida no hace nada.
  - **El servicio se "duerme"** solo en **staging** (plan Free de Render). Producción va en plan Starter, que siempre está encendido (así lo define Notion), así que ahí el scheduler corre sin interrupciones. En staging, el endpoint interno sirve para despertarlo y conciliar a mano (ver riesgo R2).
- **Orden dentro de `reconcile`.** Primero se **aplican pagos** encontrados y después se **vencen** los cobros con `expires_at < now − 2 min`. Si `list_transactions` falla, **no se vence nada** en esa corrida, para no vencer algo que sí se pagó. Aunque pasara, la transición `expired → paid` existe.
- **Consecuencias.** Se pide a pey un rango de 48 h (⚠ A CONFIRMAR CON DOCS DE PEY: filtros y paginación de `GET /transaction/api-key`). Para emparejar se usa la misma `apply_payment_received()` que el webhook: **un solo camino de código**.

### D10. QR imprimible (expiration 0) y cómo se registra la venta

- **Contexto.** Es un QR por arreglo, sin vencimiento, para cobrar sin internet. "Al reconectar se ve la venta registrada". **No se sabe** si un QR admite varios pagos (hay que probarlo con $0.01 antes de imprimir).
- **Opciones.**
  1. Crear una venta "plantilla" por QR. Rompe la idea de que una venta es un hecho y no sirve si el QR se paga varias veces.
  2. Tabla `printable_qrs` y **una venta nueva por cada pago recibido**.
- **Decisión.** Opción 2. Cada `printable_qrs` tiene `product_id`, `amount` (precio final congelado al imprimir), `codi_qr_id`, `qr_string`, `num_ref` y `is_active`.
  - `numRef = 9 000 000 + printable_qr.id` (rango reservado). Las ventas tienen `CHECK id < 9000000`. Además `metadata = {"printableQrId": n}`.
  - Al llegar el pago se crea una venta con `channel=printed_qr`, un renglón (copia del producto con el precio del QR), un pago `full` ya `paid`, se descuenta stock y se genera una alerta. Todo en la transacción del webhook.
  - Si el producto está inactivo, cambió de precio o no tiene stock, **igual se registra** (el dinero ya llegó). Se marca `needs_review` y el stock nunca baja de 0.
- **Porqué.** Funciona igual si el QR es de un solo uso o de varios. El precio congelado evita discusiones ("pagué lo que decía el QR"). Funciona sin internet del lado de Miguel porque el webhook llega al servidor y la alerta espera a que él reconecte (D3).
- **Consecuencias.** Si la prueba muestra que **solo admite un pago**, el QR queda `is_active=false` después del primer pago y la UI dice "reimprimir". ⚠ A CONFIRMAR CON DOCS DE PEY: semántica de `expiration: 0`, si se puede desactivar un QR en pey y si `numRef` acepta 9 000 000+. Desactivarlo localmente no impide que se pague: si se paga, se registra con `needs_review`.

### D11. Tienda en línea: ¿tabla aparte o `sales` con `channel=shop`?

- **Opciones.** (a) Tabla `orders` con sus propios cobros. (b) Reusar `sales` y `payments` con `channel=shop`.
- **Decisión.** (b), agregando `sales.public_token_hash` (sha256 del token, único) para la página de estado.
- **Porqué.** El webhook, la conciliación, el recálculo, el stock, las alertas, el historial y el CSV funcionan sin escribir nada nuevo. Con una tabla aparte habría que duplicar todo eso y no alcanza el tiempo.
- **Reglas de la tienda.**
  - Solo pago **completo**: los anticipos son para encargos que negocia Miguel.
  - Cliente obligatorio (nombre y teléfono de 10 dígitos). Se reusa el cliente por teléfono, pero **la tienda nunca sobrescribe** datos de un cliente existente.
  - Token de 24 bytes con `secrets.token_urlsafe`. Se guarda **hasheado**, así que una fuga de la BD no da acceso a las páginas de estado.
  - La página de estado muestra solo el pedido, sin teléfono y solo con el nombre de pila.
  - Rate limit: 5 pedidos por minuto y 20 por hora por IP. 60 consultas de estado por minuto.
- **Consecuencias.** El historial filtra por canal. `channel ∈ {pos, shop, printed_qr}`. La "venta express" no es un canal: es un renglón sin producto (o con un producto recién creado) dentro de una venta `pos`.

### D12. Manejo de errores y formato uniforme

- **Contexto.** El README de José ya devuelve `{"error": "..."}` y el front lo muestra tal cual.
- **Opciones.** (a) RFC 7807 (`application/problem+json`). (b) Formato propio compatible con José.
- **Decisión.** (b):
  ```json
  {"error": "No hay suficiente stock de Ramo Café Toffee (quedan 1).",
   "code": "OUT_OF_STOCK",
   "details": {"product_id": 12, "available": 1, "requested": 2},
   "request_id": "b6f1c2"}
  ```
  `error` siempre es un texto en español que se puede mostrar a Miguel. `code` es estable para que el front decida qué hacer. `details` es opcional (en validación incluye `details.fields`, por ejemplo `{"customer.phone": "Debe tener 10 dígitos."}`).
- **Porqué.** Es compatible con lo que ya existe (el front de José sigue funcionando) y RFC 7807 no aporta nada a un solo cliente.
- **Implementación** (firma). Hay una `class AppError(Exception)` con `status`, `code`, `message` y `details`, y manejadores registrados para:
  - `AppError`
  - `pydantic.ValidationError` (400)
  - `storage.ImageValidationError` (400 `INVALID_IMAGE`)
  - `HTTPException` de werkzeug (404, 405, 413…)
  - `PeyError` (502 o 503)
  - `IntegrityError` (409 `CONFLICT`)
  - `Exception` (500 `INTERNAL_ERROR`, **sin** traza al cliente y con traza en el log)
- **Catálogo de códigos.**

| HTTP | code | Cuándo |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Forma o formato inválido (detalle en `details.fields`) |
| 400 | `INVALID_IMAGE` | `storage.ImageValidationError` |
| 401 | `UNAUTHENTICATED` | Sin sesión |
| 401 | `INVALID_CREDENTIALS` | Login fallido (mensaje genérico) |
| 401 | `INVALID_SIGNATURE` | Webhook con firma inválida |
| 403 | `FORBIDDEN_ORIGIN` | `Origin` ajeno en un método que modifica datos |
| 404 | `NOT_FOUND` | Recurso inexistente (también para tokens de tienda inválidos) |
| 409 | `OUT_OF_STOCK` | Stock insuficiente al crear la venta |
| 409 | `PRICE_CHANGED` | `expected_total` no coincide con el total recalculado (devuelve los totales nuevos) |
| 409 | `SALE_NOT_PAYABLE` | Cobro sobre una venta `cancelled` o `paid` |
| 409 | `AMOUNT_EXCEEDS_BALANCE` | Monto mayor al saldo |
| 409 | `INVALID_TRANSITION` | Por ejemplo, cancelar una venta ya cancelada, o resolver una revisión ya resuelta |
| 413 | `PAYLOAD_TOO_LARGE` | Más de `MAX_CONTENT_LENGTH` (6 MB) |
| 429 | `RATE_LIMITED` | Flask-Limiter |
| 502 | `PEY_REJECTED` | pey respondió 4xx (datos que pey no aceptó; se registra el cuerpo sin la llave) |
| 503 | `PEY_UNAVAILABLE` | pey 5xx o 503 después de reintentos, o timeout |
| 500 | `INTERNAL_ERROR` | Cualquier otro error |

### D13. Decisiones menores (cerradas, solo se registran)

| Tema | Decisión | Porqué |
|---|---|---|
| Convención JSON | `snake_case`. El dinero va como **string** con 2 decimales (`"350.00"`). Fechas ISO 8601 UTC con `Z`. Ids como enteros. | Evita floats en JS y mapear nombres en Python. El front formatea con `Intl.NumberFormat`. |
| Entrada de dinero | Se acepta string (recomendado) o número. Se convierte con `Decimal(str(x))`. Se rechazan más de 2 decimales y montos ≤ 0. | Es tolerante con el front y estricto con el valor. |
| Validación | Pydantic v2 para los cuerpos de entrada. | Da errores por campo (`details.fields`) gratis y maneja bien `Decimal`. |
| Zona horaria | Todo se guarda en UTC. Los filtros `from`/`to` y las fechas del CSV usan `America/Mexico_City` (`zoneinfo`). | Miguel piensa en "hoy" local. |
| Paginación | `limit` (máximo 100, por omisión 50) y `offset`. La respuesta trae `{"items": [...], "total": n}`. | Es lo más simple con este volumen. |
| Pruebas con BD | pytest contra **Postgres real** (`TEST_DATABASE_URL`, Docker local o servicio en CI). `pricing` no usa BD. | `FOR UPDATE`, `NUMERIC` y los índices únicos parciales no se comportan igual en SQLite. |
| Driver | `psycopg` 3. Si `DATABASE_URL` viene como `postgres://`, se normaliza a `postgresql+psycopg://`. Neon usa `sslmode=require`. | Render y Neon entregan URLs distintas. |
| Candado de montos en pruebas | Si existe `PEY_MAX_AMOUNT` (por ejemplo `0.01` en staging), `pey_client` rechaza montos mayores **antes** de llamar a pey. | Hace cumplir en el código la regla "pruebas solo con $0.01". |
| Logs | Una línea por petición con `request_id`, ruta, estado y duración. `pey_client` registra método, ruta, estado y duración, **nunca** headers ni la llave. Los teléfonos se enmascaran (`55****5678`). | Seguridad y privacidad. |
| Cabeceras | `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer` (el token de la tienda va en la URL), HSTS, y una CSP básica para la SPA (`img-src 'self' <R2_PUBLIC_URL> data:`). | Seguridad sin costo. |
| SPA | Flask sirve `index.html` en cualquier ruta que no empiece con `/api` y los estáticos del build de Vite. | Un solo origen, como pide el Dockerfile de dos etapas. |
| Productos | No existe `DELETE`. Se desactivan con `PUT {is_active:false}`. Se usa `PUT` con actualización parcial, igual que el README de José. | Las ventas referencian productos, y así no se discute el verbo. |

---

## 2. Estructura de carpetas

```
backend/
├── wsgi.py                      # app = create_app()
├── gunicorn.conf.py             # workers=1, threads=8, worker_class="gthread", timeout=30
├── requirements.txt
├── .env.example                 # nombres de variables, sin valores secretos
├── migrations/                  # Alembic (Flask-Migrate)
├── app/
│   ├── __init__.py              # create_app(config): extensiones, blueprints, errores, ProxyFix, CLI, scheduler, SPA
│   ├── config.py                # Config/StagingConfig/ProdConfig/TestConfig desde variables de entorno
│   ├── extensions.py            # db, migrate, limiter (instancias sin app)
│   ├── errors.py                # AppError, catálogo de códigos, manejadores → formato uniforme (D12)
│   ├── security.py              # login_required, check_origin, cabeceras, request_id
│   ├── money.py                 # D(x) → Decimal, quantize2, to_str; parseo estricto
│   ├── models/                  # SQLAlchemy, espejo del ER de Ernesto
│   │   ├── user.py  product.py  customer.py  sale.py (Sale, SaleItem)
│   │   ├── payment.py  webhook_event.py  alert.py  printable_qr.py
│   ├── schemas/                 # Pydantic: entradas por endpoint + serializadores de salida
│   ├── services/
│   │   ├── pricing.py           # PURO: calc_totals, split_deposit, tax_portion (D5)
│   │   ├── products.py          # crear/editar/listar; crear producto desde venta express
│   │   ├── customers.py         # get_or_create_by_phone, saldos, detalle
│   │   ├── sales.py             # create_sale, cancel_sale, list/filter, recompute_sale (D4)
│   │   ├── payments.py          # create_charge (qr/push/manual), apply_payment_received, resolve_review
│   │   ├── stock.py             # commit_stock(sale), release_stock(sale): con FOR UPDATE ordenado por id
│   │   ├── printable_qrs.py     # crear QR estático, registrar venta al recibir pago (D10)
│   │   ├── alerts.py            # create_alert, list_unacked, ack
│   │   ├── reconcile.py         # reconcile(now) con advisory lock (D9)
│   │   ├── shop.py              # catálogo público, create_order, status por token (D11)
│   │   └── csv_export.py        # export por pago o por venta (columnas de José)
│   ├── integrations/
│   │   ├── pey_client.py        # create_qr, create_push, list_transactions, PaymentNotice, PeyError
│   │   └── storage.py           # de José, sin cambios
│   ├── blueprints/              # rutas delgadas: validar → servicio → serializar
│   │   ├── health.py            # GET /api/health
│   │   ├── auth.py              # login, logout, me
│   │   ├── products.py          # CRUD + POST /api/uploads/image
│   │   ├── customers.py
│   │   ├── sales.py             # ventas, cobros, cancelación, export, revisión de pagos, QR imprimibles
│   │   ├── alerts.py
│   │   ├── webhooks.py          # POST /api/webhooks/pey
│   │   ├── shop.py              # público
│   │   └── internal.py          # POST /api/internal/reconcile
│   ├── scheduler.py             # init_scheduler(app): solo si SCHEDULER_ENABLED=1
│   └── cli.py                   # create-user, reconcile, recompute-sales, pey-smoke, seed
└── tests/
    ├── conftest.py              # app de prueba, BD Postgres con transacción por prueba, FakePey, firmar_webhook()
    ├── unit/test_pricing.py
    └── api/test_*.py            # por blueprint/flujo (ver plan, sección 7)
```

**Nota sobre los blueprints de Notion.** La lista original es auth, products, sales, shop y webhooks. Este diseño agrega `health`, `customers`, `alerts` e `internal` porque son rutas con autenticación o público distinto. La subida de imágenes vive en `products.py` y los QR imprimibles en `sales.py`, así que no hay blueprints de más por cosas pequeñas.

**Variables de entorno** (`.env.example`):
- `FLASK_ENV`, `SECRET_KEY`, `DATABASE_URL`, `APP_ORIGIN`
- `PEY_API_BASE_URL`, `PEY_API_KEY`, `PEY_WEBHOOK_SECRET`, `PEY_MAX_AMOUNT` (opcional)
- `QR_DEFAULT_EXPIRATION_MIN=15`
- `SCHEDULER_ENABLED`, `RECONCILE_EVERY_MIN=3`, `INTERNAL_TOKEN`
- `ADMIN_USERNAME`, `ADMIN_PASSWORD` (solo para el primer arranque)
- `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET`, `R2_PUBLIC_URL`

---

## 3. Máquinas de estado

### 3.1 Venta (`sales`)

Una venta tiene **tres dimensiones independientes**. Mezclarlas en un solo campo es lo que complica los casos raros:

| Campo | Valores | Significado | Quién lo escribe |
|---|---|---|---|
| `status` | `pending`, `paid`, `cancelled`, `expired` | Ciclo de vida | `recompute_sale()` y `cancel_sale()` |
| `payment_status` | `pending`, `partial`, `paid` | Dinero contado | **Solo** `recompute_sale()` |
| `needs_review` (+ razones en `payments.review_reason`) | bool | Hay un pago que un humano debe decidir | **Solo** `recompute_sale()` |

> **Cambio respecto a la lista de Ernesto.** Ernesto tenía `revisar` como valor de `status`. Este diseño propone sacarlo a la bandera `needs_review`, porque una venta puede estar **cancelada y además** recibir un pago tardío, o tener un **anticipo y además** un pago duplicado. Con un solo campo se pierde la otra mitad. En el API, `GET /api/sales?status=revisar` sigue funcionando (filtra `needs_review=true`) y la UI puede mostrar la etiqueta "Revisar". **Necesita el visto bueno de Ernesto.**

**`payment_status`** se deriva de `amount_paid`: si vale 0 es `pending`; si está entre 0 y `total` es `partial`; si es igual a `total` es `paid`. `amount_paid` **nunca** supera `total` (ver la regla de revisión abajo).

**Transiciones de `status`:**

| De → A | Disparador | Condición |
|---|---|---|
| (nada) → `pending` | `POST /api/sales`, `POST /api/shop/orders` | Validación correcta (y QR creado, si se pidió) |
| (nada) → `paid` | Webhook o conciliación de un **QR imprimible** | Se crea ya pagada (D10) |
| `pending` → `paid` | `recompute_sale()` desde webhook, conciliación, pago manual o aceptación de revisión | `balance == 0`. Se fija `settled_at`. |
| `pending` → `expired` | Conciliación | `amount_paid == 0`, no hay cobros `pending` y el último cobro venció. Se usa para abandonos en POS o tienda. |
| `expired` → `pending` | `POST /api/sales/:id/payments` o `POST /api/shop/orders/:token/payments` | Reintentar cobro. Precios **congelados** de la venta original. |
| `expired` → `paid` | Webhook o conciliación de un pago tardío | Llega el pago de un QR que ya habíamos vencido |
| `pending`, `paid`, `expired` → `cancelled` | `POST /api/sales/:id/cancel` | Siempre requiere `reason`. Los cobros pendientes pasan a `expired`. |
| `cancelled` → (ninguno) | Es terminal | Un pago tardío **se registra** pero la venta sigue cancelada, con `needs_review` |

`paid` no regresa a `pending`, porque solo los pagos aceptados cuentan y nunca exceden el total.

### 3.2 Cobro (`payments`)

| Campo | Valores |
|---|---|
| `kind` | `full`, `deposit`, `balance` (lo asigna el servicio: `full` si cubre el total desde cero; `deposit` si es el primer cobro parcial; `balance` en los siguientes) |
| `method` | `codi_qr`, `codi_push`, `manual` |
| `status` | `pending`, `paid`, `expired` |
| `review_reason` | `null` o uno de: `amount_mismatch`, `exceeds_balance`, `qr_paid_twice`, `paid_after_cancel`, `insufficient_stock`, `printed_qr_inactive` |
| `review_resolution` | `null` (pendiente), `accepted`, `rejected` |

**Regla de qué cuenta en `amount_paid`:** cuenta un pago con `status='paid'` **y** (`review_reason IS NULL` **o** `review_resolution='accepted'`). Se suma `amount_received`, que es el monto que de verdad llegó y puede diferir de `amount`, el monto pedido.

**Transiciones:**

| De → A | Disparador | Notas |
|---|---|---|
| (nada) → `pending` | `create_charge()` desde un endpoint | Con `codi_qr_id`, `qr_string` y `expires_at` |
| (nada) → `paid` | Pago `manual`, o un segundo pago del mismo QR, o un QR imprimible | El segundo pago crea un **renglón nuevo** |
| `pending` → `paid` | Webhook o conciliación | Si el monto coincide y cabe en el saldo, cuenta. Si no, se marca con `review_reason`. |
| `pending` → `expired` | Conciliación (`expires_at` vencido), un nuevo cobro que reemplaza al pendiente, o la cancelación de la venta | Se expira solo localmente. ⚠ A CONFIRMAR CON DOCS DE PEY si se puede invalidar un QR en pey. |
| `expired` → `paid` | Webhook o conciliación de un pago tardío | El dinero es real y se registra siempre |
| `paid` (en revisión) → `paid` aceptado o rechazado | `POST /api/payments/:id/review` | Solo se acepta si cabe en el saldo; si no, responde 409 `AMOUNT_EXCEEDS_BALANCE`. Rechazar significa que la devolución se hace fuera del sistema. |

**Regla de un solo cobro pendiente por venta.** Crear un cobro nuevo **vence localmente** el pendiente anterior. Si aun así el anterior se paga, entra por la regla de "excede saldo" o se cuenta si todavía cabe.

### 3.3 Casos especiales

| Caso | Qué pasa | Resultado |
|---|---|---|
| **Webhook duplicado** (mismo `webhook-id`) | Choca el índice único de `webhook_events` | 200 `duplicate`, no se toca nada |
| **Mismo pago por webhook y conciliación** (mismo `transactionId`) | `apply_payment_received` ve que `pey_transaction_id` ya existe | No se hace nada |
| **Mismo QR pagado dos veces** (dos `transactionId` distintos) | El cobro ya está `paid`, así que se crea un pago nuevo con `review_reason=qr_paid_twice`, que **no cuenta** | Venta con `needs_review` y alerta "Pago duplicado, revisar". Miguel decide si lo acepta (si cabe en el saldo) o lo rechaza (devolución fuera del sistema). |
| **Pago de más** (`amount_received > amount`, o `amount_paid + amount_received > total`) | Se marca `paid` con `amount_mismatch` o `exceeds_balance`, y no cuenta | `needs_review`. `amount_paid` nunca pasa de `total`. |
| **Monto distinto, menor** | `paid` con `amount_mismatch`, no cuenta | `needs_review`. Si Miguel lo acepta, cuenta como abono parcial. |
| **QR expirado sin pago** | La conciliación lo pasa a `expired`. La venta pasa a `expired` si no tiene nada pagado, o sigue `pending` (`partial`) si tiene anticipo. | Miguel genera un nuevo cobro con `POST /api/sales/:id/payments` |
| **Pago de un QR ya expirado** | `expired → paid`. Cuenta si el monto coincide y cabe en el saldo; si no, va a revisión. | Venta `expired → paid` (o `partial`) y alerta |
| **Cancelación con anticipo** | `status=cancelled`, `cancel_reason`, `cancelled_at`. Los pagos pagados **se conservan** como registro. Los pendientes pasan a `expired`. El stock se regresa según la política de Miguel (parámetro `restock`). | La devolución se hace fuera del sistema y la nota lo dice. En saldos de clientes, las ventas canceladas **no cuentan**. |
| **Pago que llega después de cancelar** | `paid` con `paid_after_cancel`, no cuenta | La venta sigue `cancelled`, con `needs_review` y alerta |
| **Stock insuficiente al primer pago** (dos personas pagan la última pieza) | Se descuenta hasta 0 y se marca `insufficient_stock` en ese pago, pero **sí cuenta** (el dinero es válido, el problema es de inventario) | `needs_review`. Miguel decide si hace otro arreglo o lo devuelve. |
| **Pago sin coincidencia** | `webhook_events.outcome='unmatched'` y alerta `unmatched_payment` con monto y referencias | Miguel lo revisa en el panel de pey |

**Stock.** Se descuenta **una vez**, cuando `amount_paid` pasa de 0 a algo mayor que 0 (con un candado `sales.stock_committed_at`). Solo se descuentan renglones con `from_stock=true`: los renglones express y los encargos no tocan el stock. Si se cancela una venta con `restock=true` y `stock_committed_at` no es nulo, se regresa el stock y se fija `stock_released_at`.

**Orden de candados** (para evitar deadlocks): `sales` (FOR UPDATE), luego `payments` de esa venta, luego `products` ordenados por id.

### 3.4 Pseudocódigo del núcleo (para aclarar, no es implementación)

```python
def apply_payment_received(n: PaymentNotice, source: str) -> str:   # "applied"|"review"|"duplicate"|"unmatched"
    if Payment.exists(pey_transaction_id=n.transaction_id): return "duplicate"
    target = match(n)                                # cascada D6
    if target is None:   create_alert("unmatched_payment", n); return "unmatched"
    if target.is_printable_qr: return printable_qrs.register_sale(target, n)
    sale = lock_sale(target.sale_id); p = lock_payment(target.payment_id)
    if p.status == "paid":            p = new_paid_payment_like(p, n, review="qr_paid_twice")
    else:
        p.mark_paid(n)                # amount_received, transaction_id, tracking_key, paid_at=n.date_paid
        if sale.status == "cancelled":                       p.review_reason = "paid_after_cancel"
        elif n.amount != p.amount:                           p.review_reason = "amount_mismatch"
        elif sale.amount_paid + n.amount > sale.total:       p.review_reason = "exceeds_balance"
    recompute_sale(sale)              # amount_paid, balance, payment_status, status, needs_review, stock, settled_at
    create_alert("payment_review" if p.review_reason else "payment_received", sale, p)
    return "review" if p.review_reason else "applied"
```

---

## 4. Contrato de endpoints v0

**Base:** `/api`. JSON en `snake_case`. Dinero como string. Errores en el formato de D12.
**Auth:** **S** = sesión de Miguel; **P** = pública (con rate limit); **F** = firma de webhook; **T** = `X-Internal-Token`.

### 4.1 Tabla

| # | Método | Ruta | Auth | Body / Query | Respuesta | Errores |
|---|---|---|---|---|---|---|
| 1 | GET | `/health` | P | — | 200 `{status, db, version}` | 503 si la BD no responde |
| 2 | POST | `/auth/login` | P | `{username, password}` | 200 `{user:{id,username}}` + cookie | 400, 401 `INVALID_CREDENTIALS`, 429 |
| 3 | POST | `/auth/logout` | S | — | 204 | 401 |
| 4 | GET | `/auth/me` | S | — | 200 `{user}` | 401 |
| 5 | GET | `/products` | S | `?q&active&season&limit&offset` | 200 `{items:[Product], total}` | 401 |
| 6 | GET | `/products/:id` | S | — | 200 `Product` | 404 |
| 7 | POST | `/products` | S | `{name, description?, image_url?, price_net, tax_rate?=0.16, stock, is_seasonal?, season?}` | 201 `Product` (con `tax_amount`, `price_final`) | 400 |
| 8 | PUT | `/products/:id` | S | Campos parciales de #7, más `is_active` | 200 `Product` (borra la imagen vieja de R2 después del commit) | 400, 404 |
| 9 | POST | `/uploads/image` | S | multipart, campo `imagen` | 201 `{url}` | 400 `INVALID_IMAGE`, 413 |
| 10 | GET | `/customers` | S | `?q&phone` | 200 `{items:[Customer], total}` | — |
| 11 | GET | `/customers/balances` | S | `?status=pending\|settled&q` | 200 `{items:[CustomerBalance], summary}` | 400 |
| 12 | GET | `/customers/:id` | S | — | 200 `{customer, sales:[SaleSummary], payments:[Payment], totals}` | 404 |
| 13 | PUT | `/customers/:id` | S | `{name?, notes?}` (el teléfono no se edita en v0) | 200 `Customer` | 400, 404 |
| 14 | POST | `/sales` | S | Ver 4.2 | 201 `{sale, payment\|null}` | 400, 409 `OUT_OF_STOCK`/`PRICE_CHANGED`, 502, 503 |
| 15 | GET | `/sales` | S | `?from&to&status&payment_status&channel&customer_id&needs_review&q&limit&offset` | 200 `{items:[SaleSummary], total, summary:{count,total,tax_total,amount_paid,balance}}` | 400 |
| 16 | GET | `/sales/export.csv` | S | Los mismos filtros que #15, más `by=payment\|sale` | 200 `text/csv; charset=utf-8` (con BOM para Excel) | 400 |
| 17 | GET | `/sales/:id` | S | — | 200 `Sale` completa (renglones, cobros, cliente) | 404 |
| 18 | POST | `/sales/:id/payments` | S | `{amount?, method: qr\|push\|manual, phone?, expiration_minutes?, note?}` | 201 `{sale, payment}` | 400, 404, 409 `SALE_NOT_PAYABLE`/`AMOUNT_EXCEEDS_BALANCE`, 502, 503 |
| 19 | POST | `/sales/:id/cancel` | S | `{reason, restock?: bool}` | 200 `Sale` | 400, 404, 409 `INVALID_TRANSITION` |
| 20 | POST | `/payments/:id/review` | S | `{decision: accept\|reject, note}` | 200 `{sale, payment}` | 404, 409 `AMOUNT_EXCEEDS_BALANCE`/`INVALID_TRANSITION` |
| 21 | GET | `/printable-qrs` | S | `?active` | 200 `{items:[PrintableQr]}` | — |
| 22 | POST | `/printable-qrs` | S | `{product_id}` | 201 `PrintableQr` (`qr_string`, `amount`, `num_ref`) | 404, 409 (producto inactivo), 502, 503 |
| 23 | POST | `/printable-qrs/:id/deactivate` | S | — | 200 `PrintableQr` | 404 |
| 24 | GET | `/alerts` | S | `?unacked=1` | 200 `{items:[Alert], server_time}` | — |
| 25 | POST | `/alerts/ack` | S | `{ids:[int]}` | 204 | 400 |
| 26 | POST | `/webhooks/pey` | F | Cuerpo crudo de pey | 200 `{result}` | 401 `INVALID_SIGNATURE`, 500 (transitorio, para que pey reintente) |
| 27 | GET | `/shop/products` | P | `?q&season` | 200 `{items:[ShopProduct]}` (activos y con stock; sin costo ni cantidad exacta, solo `available`) | 429 |
| 28 | POST | `/shop/orders` | P | `{items:[{product_id,qty}], customer:{name,phone}, pay_method: qr\|push, expected_total?}` | 201 `{order_token, status_url, total, payment:{qr_string?, expires_at}}` | 400, 409, 429, 502, 503 |
| 29 | GET | `/shop/orders/:token` | P | — | 200 `ShopOrderStatus` | 404, 429 |
| 30 | POST | `/shop/orders/:token/payments` | P | `{pay_method}` | 201 `{payment}` (solo si la venta está `expired` o `pending` sin cobro vigente) | 404, 409, 429 |
| 31 | POST | `/internal/reconcile` | T | — | 200 `{applied, expired, skipped_lock}` | 401 |

### 4.2 `POST /api/sales`: pago completo (QR en el POS)

Supuestos del ejemplo:
- Producto 12, "Ramo Café Toffee": `price_net = 301.72`, así que el precio final es 350.00.
- Renglón express con precio final 450.00.

```json
// Request
{
  "payment_plan": "full",
  "items": [
    { "product_id": 12, "qty": 2 },
    { "express": { "name": "Ramo personalizado rojo y dorado", "unit_price": "450.00",
                   "save_to_inventory": false }, "qty": 1 }
  ],
  "customer": null,
  "charge": { "method": "qr", "expiration_minutes": 15 },
  "expected_total": "1150.00",
  "notes": ""
}
```

```json
// 201 Created
{
  "sale": {
    "id": 1234, "channel": "pos", "status": "pending", "payment_status": "pending",
    "needs_review": false, "payment_plan": "full",
    "subtotal": "991.37", "tax_total": "158.63", "total": "1150.00",
    "amount_paid": "0.00", "balance": "1150.00",
    "customer": null,
    "items": [
      { "id": 1, "product_id": 12, "name": "Ramo Café Toffee", "qty": 2, "from_stock": true,
        "unit_price_net": "301.72", "tax_rate": "0.16", "unit_price": "350.00",
        "line_subtotal": "603.44", "line_tax": "96.56", "line_total": "700.00" },
      { "id": 2, "product_id": null, "name": "Ramo personalizado rojo y dorado", "qty": 1, "from_stock": false,
        "unit_price_net": "387.93", "tax_rate": "0.16", "unit_price": "450.00",
        "line_subtotal": "387.93", "line_tax": "62.07", "line_total": "450.00" }
    ],
    "created_at": "2026-12-01T18:00:00Z", "settled_at": null, "cancelled_at": null
  },
  "payment": {
    "id": 5678, "sale_id": 1234, "kind": "full", "method": "codi_qr", "status": "pending",
    "amount": "1150.00", "amount_received": null,
    "num_ref": "1234", "concept": "Dulce Eternidad #1234",
    "qr_string": "<cadena CoDi devuelta por pey>",
    "expires_at": "2026-12-01T18:15:00Z",
    "review_reason": null
  }
}
```

Reglas:
- El servidor **ignora** cualquier precio de producto que mande el cliente. `expected_total` solo sirve para detectar que el precio cambió (409 `PRICE_CHANGED` con `details.totals`).
- `qty` va de 1 a 99. Máximo 50 renglones.
- Un renglón con `product_id` y `from_stock=true` (por omisión) valida stock al crear la venta (409 `OUT_OF_STOCK`). El stock se **descuenta** con el primer pago, no al crear.
- Un renglón de catálogo puede llevar `"made_to_order": true`, que lo marca como encargo: `from_stock=false` y no valida stock.
- `express.save_to_inventory=true` crea el producto con `stock=0` (porque es un encargo) y `price_net` derivado. El renglón queda ligado a ese producto, con `from_stock=false`.
- `charge.method`: `qr` | `push` (requiere teléfono del cliente) | `manual` (efectivo o transferencia: crea el pago ya `paid`) | `none` (sin cobro todavía, útil para encargos por WhatsApp).
- La respuesta incluye `payment` (o `null` si el método fue `none`).

### 4.3 `POST /api/sales`: anticipo con push

```json
// Request
{
  "payment_plan": "deposit",
  "deposit": { "type": "percent", "value": 30 },        // o {"type":"amount","value":"250.00"}
  "items": [ { "product_id": 12, "qty": 2, "made_to_order": true } ],
  "customer": { "name": "Laura Pérez", "phone": "5512345678" },
  "charge": { "method": "push" },
  "expected_total": "700.00",
  "notes": "Entrega 14 dic, listón dorado"
}
```

```json
// 201 Created (solo se muestran los campos distintos al ejemplo anterior)
{
  "sale": {
    "id": 1235, "status": "pending", "payment_status": "pending", "payment_plan": "deposit",
    "deposit_amount": "210.00", "total": "700.00", "amount_paid": "0.00", "balance": "700.00",
    "customer": { "id": 7, "name": "Laura Pérez", "phone": "5512345678" }
  },
  "payment": {
    "id": 5679, "kind": "deposit", "method": "codi_push",
    "status": "pending", "amount": "210.00", "qr_string": null,
    "push_phone_masked": "55****5678", "expires_at": "2026-12-01T18:15:00Z"
  }
}
```

Reglas:
- `deposit_amount = split_deposit(total, percent|amount)` y debe cumplir `0 < x < total` (400 si no).
- `customer` es **obligatorio** con anticipo. El teléfono debe ser `^\d{10}$`. Se reusa el cliente por teléfono y, como el POS es de Miguel, se actualiza el nombre si viene distinto.
- `kind=deposit`.

### 4.4 `GET /api/sales/1235` (después de pagar el anticipo)

```json
{
  "id": 1235, "channel": "pos", "status": "pending", "payment_status": "partial", "needs_review": false,
  "payment_plan": "deposit", "deposit_amount": "210.00",
  "subtotal": "603.44", "tax_total": "96.56", "total": "700.00",
  "amount_paid": "210.00", "balance": "490.00",
  "customer": { "id": 7, "name": "Laura Pérez", "phone": "5512345678" },
  "items": [ { "...": "igual que en 4.2" } ],
  "payments": [
    { "id": 5679, "kind": "deposit", "method": "codi_push", "status": "paid",
      "amount": "210.00", "amount_received": "210.00",
      "pey_transaction_id": "<de pey>", "tracking_key": "<clave de rastreo>",
      "paid_at": "2026-12-01T18:03:12Z", "review_reason": null, "review_resolution": null }
  ],
  "notes": "Entrega 14 dic, listón dorado",
  "stock_committed_at": null,
  "created_at": "2026-12-01T18:00:00Z", "settled_at": null,
  "cancelled_at": null, "cancel_reason": null
}
```

(`stock_committed_at` es `null` porque el renglón es encargo (`from_stock=false`). Con renglones de inventario tendría la fecha del primer pago.)

### 4.5 `POST /api/sales/1235/payments` (cobrar el saldo)

```json
// Request: amount omitido = saldo completo
{ "method": "qr", "expiration_minutes": 1440 }
```

```json
// 201
{ "sale":    { "id": 1235, "payment_status": "partial", "amount_paid": "210.00", "balance": "490.00" },
  "payment": { "id": 5690, "kind": "balance", "method": "codi_qr", "status": "pending",
               "amount": "490.00", "qr_string": "<...>", "expires_at": "2026-12-02T18:10:00Z" } }
```

```json
// 409 si amount > balance
{ "error": "El monto ($600.00) es mayor al saldo pendiente ($490.00).",
  "code": "AMOUNT_EXCEEDS_BALANCE", "details": { "balance": "490.00" }, "request_id": "9a1e" }
```

### 4.6 Firmas del módulo `pricing` (puro)

```python
@dataclass(frozen=True)
class LineIn:  qty: int; tax_rate: Decimal; unit_net: Decimal | None = None; unit_gross: Decimal | None = None  # exactamente uno
@dataclass(frozen=True)
class LineOut: unit_net: Decimal; unit_gross: Decimal; line_subtotal: Decimal; line_tax: Decimal; line_total: Decimal
@dataclass(frozen=True)
class Totals:  lines: tuple[LineOut, ...]; subtotal: Decimal; tax_total: Decimal; total: Decimal

def calc_totals(items: Sequence[LineIn]) -> Totals: ...
def split_deposit(total: Decimal, *, percent: Decimal | None = None, amount: Decimal | None = None) -> Decimal: ...
def tax_portion(amount: Decimal, sale_tax_total: Decimal, sale_total: Decimal, *, already_assigned: Decimal, is_last: bool) -> Decimal: ...
```

### 4.7 `GET /api/customers/balances?status=pending`

```json
{
  "items": [
    { "customer": { "id": 7, "name": "Laura Pérez", "phone": "5512345678" },
      "open_sales": 1, "total": "700.00", "amount_paid": "210.00", "balance": "490.00",
      "last_payment_at": "2026-12-01T18:03:12Z" }
  ],
  "summary": { "customers": 1, "balance": "490.00" }
}
```

Definiciones (las ventas `cancelled` y `expired` no cuentan):
- `pending`: clientes con al menos una venta con `balance > 0`.
- `settled`: clientes con ventas y ninguna con `balance > 0`.

### 4.8 Webhook `POST /api/webhooks/pey`

```
// Headers (formato standardwebhooks)
webhook-id: msg_2abc...
webhook-timestamp: 1764612192
webhook-signature: v1,<base64>
Content-Type: application/json
```

```json
// Body: ⚠ A CONFIRMAR CON DOCS DE PEY (forma y nombres exactos). Esto es lo que el diseño espera encontrar:
{
  "type": "codi.qr.payment_received",
  "timestamp": "2026-12-01T18:03:12Z",
  "data": {
    "transactionId": "txn_...", "trackingKey": "...", "amount": "210.00",
    "numRef": "1235", "concept": "Dulce Eternidad #1235",
    "metadata": { "saleId": 1235, "paymentId": 5679 },
    "datePaid": "2026-12-01T18:03:10Z",
    "qrId": "<¿viene? A CONFIRMAR>"
  }
}
```

```json
// 200, uno de:
{ "result": "applied" }   { "result": "review" }   { "result": "duplicate" }
{ "result": "unmatched" } { "result": "ignored" }   // por ejemplo, un tipo de evento que no manejamos
```

401 `INVALID_SIGNATURE` si la firma no es válida (no se guarda nada). 500 solo si hubo un error transitorio.
⚠ A CONFIRMAR CON DOCS DE PEY: si el **push** (`/codi/pn`) notifica con el mismo evento o con otro tipo, y si `amount` llega como string o como número (se parsea con `Decimal(str(x))` en cualquier caso).

### 4.9 Alerta en vivo `GET /api/alerts?unacked=1`

```json
{
  "items": [
    { "id": 88, "kind": "payment_received", "sale_id": 1235, "payment_id": 5679,
      "amount": "210.00", "title": "¡Pago recibido!",
      "message": "Laura Pérez pagó $210.00 de anticipo (venta #1235). Saldo: $490.00.",
      "created_at": "2026-12-01T18:03:12Z" },
    { "id": 89, "kind": "payment_review", "sale_id": 1230, "payment_id": 5682,
      "amount": "350.00", "title": "Pago por revisar",
      "message": "El QR de la venta #1230 se pagó dos veces. Revisa antes de entregar.",
      "created_at": "2026-12-01T18:05:40Z" }
  ],
  "server_time": "2026-12-01T18:05:41Z"
}
```

- `kind ∈ {payment_received, payment_review, printed_qr_sale, shop_order_paid, unmatched_payment}`.
- El front reproduce sonido para cada id que no haya sonado antes, muestra el mensaje y llama a `POST /api/alerts/ack {"ids":[88,89]}` cuando Miguel lo cierra.

### 4.10 Tienda: `GET /api/shop/orders/:token`

```json
{ "order_number": 1240, "status": "pending", "payment_status": "pending",
  "customer_first_name": "Ana", "total": "350.00",
  "items": [ { "name": "Ramo Café Toffee", "qty": 1, "unit_price": "350.00" } ],
  "payment": { "method": "codi_qr", "qr_string": "<...>", "expires_at": "2026-12-08T19:15:00Z" },
  "can_retry": false }
```

`qr_string` solo aparece si el cobro sigue `pending` y no ha vencido. Un token inválido da 404 genérico.

### 4.11 `pey_client.py` (firmas)

```python
class PeyError(Exception): status: int | None; retriable: bool       # 4xx → 502 PEY_REJECTED; 5xx/timeout → 503 PEY_UNAVAILABLE
@dataclass(frozen=True)
class QrResult:      codi_qr_id: str; qr_string: str; expires_at: datetime | None; raw: dict
@dataclass(frozen=True)
class PushResult:    push_id: str | None; expires_at: datetime | None; raw: dict          # ⚠ A CONFIRMAR qué devuelve /codi/pn
@dataclass(frozen=True)
class PaymentNotice: transaction_id: str; tracking_key: str | None; amount: Decimal; num_ref: str | None;
                     metadata: dict; codi_qr_id: str | None; date_paid: datetime

def create_qr(amount: Decimal, concept: str, expiration_min: int, num_ref: int, metadata: dict) -> QrResult   # POST /codi/qr
def create_push(amount: Decimal, concept: str, phone: str, num_ref: int, metadata: dict) -> PushResult        # POST /codi/pn
def list_transactions(since: datetime) -> list[PaymentNotice]                                                   # GET /transaction/api-key
PaymentNotice.from_webhook(evt: dict) -> PaymentNotice
```

Comportamiento:
- `requests` con `timeout=10`, header `Authorization: Bearer <PEY_API_KEY>`, una `Session` con el header puesto y **ningún** log de headers.
- Reintenta **solo en 503**, 2 veces, con espera de 0.5 s y luego 1 s.
- **No** reintenta un POST después de un timeout: el estado es desconocido, así que se deshace la transacción y el usuario reintenta (D7).
- Respeta `PEY_MAX_AMOUNT`.

⚠ A CONFIRMAR CON DOCS DE PEY:
- Unidad de `expiration` (¿minutos, segundos o fecha?).
- Formato de `amount` (¿string o número?).
- Límites de longitud de `concept` y de `numRef`.
- Si la metadata se devuelve en el webhook y en las transacciones.
- Nombre del campo del id del QR en la respuesta.
- La URL base de staging o sandbox, si existe.

---

## 5. Lo que David necesita de cada persona

### 5.1 De Ernesto (BD), para el ER v1

Lo que ya está en su lista se mantiene. **Faltan o cambian** estos campos:

| Tabla | Campo / cambio | Por qué (decisión) |
|---|---|---|
| `sales` | `CHECK (id < 9000000)` | Reservar el rango de numRef para QR imprimibles (D10) |
| `sales` | `channel` (`pos`, `shop`, `printed_qr`) + índice `(channel, created_at)` | Filtro por canal y tienda (D11) |
| `sales` | `public_token_hash` CHAR(64) UNIQUE NULL | Página de estado de la tienda (D11) |
| `sales` | `needs_review` BOOL; **quitar** `revisar` de `status` | Dimensiones independientes (3.1) |
| `sales` | `payment_plan` (`full`, `deposit`), `deposit_amount` NUMERIC NULL | Anticipos |
| `sales` | `subtotal`, `tax_total`, `total` NUMERIC(12,2) | Copia congelada de los totales (D5) |
| `sales` | `amount_paid`, `balance`, `payment_status`, `settled_at` **guardados** | D4 |
| `sales` | `stock_committed_at`, `stock_released_at` TIMESTAMPTZ NULL | Descuento de stock una sola vez (3.3) |
| `sales` | `cancelled_at`, `cancel_reason` TEXT, `notes` TEXT | Cancelación con nota |
| `sales` | `printable_qr_id` FK NULL | Venta originada por un QR imprimible |
| `sale_items` | `product_id` **NULL permitido**, `from_stock` BOOL, `unit_price_net`, `unit_price` (final), `line_subtotal`, `line_tax`, `line_total` | Express o encargo y copia de precios |
| `payments` | `method` con valores `codi_qr`, `codi_push`, `manual` (en lugar de `codi`) | Distinguir QR de push |
| `payments` | `amount` (pedido) **y** `amount_received` (recibido) | Monto distinto (3.3) |
| `payments` | `qr_string` TEXT, `expires_at`, `push_phone`, `tracking_key`, `note` | Volver a mostrar el QR; datos de pey |
| `payments` | `review_reason`, `review_resolution`, `reviewed_at`, `review_note` | Revisión (3.2) |
| `payments` | Índice **normal** (no único) en `codi_qr_id`. Un QR pagado dos veces genera 2 filas con el mismo `codi_qr_id`; el índice único es `pey_transaction_id` | Emparejar en el webhook (D6) y caso `qr_paid_twice` |
| `payments` | Índice `(status, expires_at)` | Conciliación |
| `printable_qrs` (**nueva**) | `id, product_id, amount, codi_qr_id, qr_string, num_ref UNIQUE, is_active, single_use, created_at` | D10 |
| `alerts` (**nueva**) | `id, kind, sale_id NULL, payment_id NULL, amount, title, message, created_at, acknowledged_at` + índice parcial `WHERE acknowledged_at IS NULL` | D3 |
| `webhook_events` | `event_type`, `payload` JSONB, `received_at`, `processed_at`, `outcome` | Depuración y prueba de $0.01 (D6) |
| `products` | Confirmar que "costo sin IVA" = **precio de venta neto** (`price_net`); `CHECK stock >= 0`; `tax_rate` por omisión 0.16 | D5 y riesgo R4 |
| `users` | `username` UNIQUE, `password_hash`, `is_active`, `last_login_at` | D2 |

### 5.2 De José (contabilidad, despliegue, coordinación)

1. **Regla de redondeo:** por renglón sobre el precio unitario final (recomendada) o por venta. Necesito su aprobación de la diferencia de ±0.01 en IVA (D5).
2. **Columnas del CSV.** Propuesta para `by=payment` (contable):
   `fecha_pago_local, venta_id, canal, cliente, tipo_cobro, metodo, monto, iva_del_pago, base_sin_iva, clave_rastreo, transaction_id, estatus_venta`.
   Para `by=sale`: `fecha_local, venta_id, canal, cliente, subtotal, iva, total, pagado, saldo, estatus, estatus_pago`.
   Que confirme o corrija, y si el IVA proporcional por pago le sirve.
3. **Llaves de pey:** API key de staging y de producción (¿existe sandbox o todo es producción con $0.01?), y la URL base. Se entregan en las variables de Render, nunca por chat.
4. **Webhook secret** (`whsec_...`) por ambiente. Notion ya lo resuelve: son **dos API keys** (staging y producción) porque cada key admite un solo webhook, cada una apuntando a `/api/webhooks/pey` de su servicio.
5. **Plan de Render:** Notion ya define producción en Starter (siempre encendido) y staging en Free. Solo confirmar que se contrató así (riesgo R2).
6. **`storage.py`:** ✅ recibido el 21 nov. Pasa sus 17 pruebas y funciona con el `FileStorage` real de Flask. Va en `app/integrations/` sin cambios. Nota: su `load_dotenv()` busca el `.env` junto a `storage.py`; en el backend el `.env` de la raíz lo carga la app al arrancar (python-dotenv en `create_app`), así que no hace falta llamarlo. Recordar `MAX_CONTENT_LENGTH = 6 MB` en la config.
7. `INTERNAL_TOKEN` y `SECRET_KEY` generados y guardados en Render.

### 5.3 De Miguel (dueño)

1. **Política de anticipos:** ¿opciones 30 %, 50 % u otro monto? ¿Monto mínimo? ¿El anticipo se reembolsa al cancelar? (el sistema solo anota, la devolución se hace fuera).
2. **Stock al cancelar:** ¿regresa al inventario? Recomendación: sí, si la venta era de inventario y el arreglo no se entregó. Entonces `restock` sería `true` por omisión para renglones `from_stock`.
3. **Encargos de productos del catálogo** sin stock: ¿se venden como encargo (no tocan stock)? Recomendación: sí.
4. **Precio express:** ¿el precio que dice al cliente ya incluye IVA? (el diseño supone que sí).
5. **"Costo sin IVA"** del inventario: ¿es el **precio de venta** antes de IVA o lo que le cuesta a él? Si es su costo, falta el campo de precio de venta.
6. **Vencimiento de QR:** 15 min en el POS presencial y ¿24 h para cobros por WhatsApp?
7. Qué arreglos quiere con **QR imprimible**, y su teléfono para la prueba de push de $0.01.

### 5.4 De Leonardo (vistas), para que lo revise

Que el dinero sea string, `snake_case`, el formato de error de D12, polling de alertas a 3 s y 15 s con `ack`, que la pantalla de cobro consulte `GET /sales/:id`, y que el QR se dibuje en el front a partir de `qr_string` (⚠ A CONFIRMAR CON DOCS DE PEY si pey devuelve también una imagen).

---

## 6. Riesgos y preguntas abiertas (en orden de prioridad)

| # | Riesgo / pregunta | Impacto | Recomendación de Isai |
|---|---|---|---|
| **R1** | **Formato real del webhook y de las transacciones de pey** (¿llega metadata? ¿el id del QR? ¿el evento del push?) | Crítico: es el 30 % de la evaluación y "que el cobro funcione de verdad" | Hacer **primero** el flujo mínimo: `flask pey-smoke` crea un QR de $0.01 y el webhook guarda el payload crudo. Se paga y se lee el JSON. Hacerlo el **22–24 nov**, antes de escribir `apply_payment_received`. La cascada de D6 cubre cualquier resultado. |
| **R2** | **Staging se duerme** (plan Free). Producción va en Starter, siempre encendido, según Notion | En staging, webhooks perdidos durante el arranque en frío (~50 s) | Aceptable en staging: la conciliación recupera lo perdido al despertar. Confirmar con José que producción quedó en Starter. |
| **R3** | **No sabemos si un QR con expiration 0 admite varios pagos** | Define la UX del QR imprimible | Prueba de $0.01 pagando el mismo QR dos veces, **antes de imprimir**. El diseño soporta ambos casos (`single_use`). |
| **R4** | **"Costo sin IVA" ambiguo** (¿precio neto o costo?) y precio express con o sin IVA | Totales equivocados en todo el sistema | Preguntar a Miguel hoy. El diseño supone precio de venta neto y precio express con IVA. |
| **R5** | **Webhooks por ambiente:** ya resuelto en Notion con dos API keys, cada una con su webhook | Bajo | Solo verificar que cada key apunte al servicio correcto y que cada secreto esté en su variable. En local, `FakePey` y webhooks firmados localmente. |
| **R6** | **Alcance contra una persona en 3 semanas** | No terminar | Recortar en este orden si hace falta: (1) push en la tienda, (2) reintento de cobro en la tienda (#30), (3) pago manual, (4) export por venta (se queda solo el de pagos). **Nunca** recortar: webhook, conciliación, anticipos, alerta. |
| **R7** | Doble ejecución del scheduler durante un deploy | Doble proceso | Ya está mitigado: `pg_try_advisory_lock` e idempotencia por `pey_transaction_id`. |
| **R8** | Mantener la transacción abierta durante la llamada a pey (D7) | Hasta 10 s de conexión ocupada | Aceptado con este volumen. Pool ≥ hilos. Si se notara, cambiar a la opción 1 de D7. |
| **R9** | Cambiar `revisar` de `status` a bandera, y otros campos nuevos | Hay que aprobarlo (regla de oro) | Llevar la sección 5.1 a la revisión del ER con Ernesto y Leonardo **antes** del 23 nov. |
| **R10** | Datos personales (teléfonos) y la página pública de la tienda | Privacidad | Token hasheado, nombre de pila, teléfono enmascarado en logs y 404 genérico. Rate limit. |
| **R11** | Unidades y formato de `expiration`, `amount`, `numRef` | Errores 400 de pey | Concentrarlos en `pey_client` y validar con la prueba de humo. |

**Las tres preguntas más importantes** (se necesitan antes del 24 nov):
1. ¿Qué trae exactamente el webhook `codi.qr.payment_received` (metadata, id del QR) y qué evento manda un pago por push? (R1)
2. ¿Un QR con `expiration: 0` admite varios pagos? Define cómo funciona el QR imprimible. (R3)
3. ¿"Costo sin IVA" es el precio de venta neto, y el precio de la venta express incluye IVA? Junto con la regla de redondeo de José. (R4 y D5)

---

## 7. Plan de construcción de David

Orden por dependencias. Cada paso **se cierra solo cuando sus pruebas pasan** en CI y está desplegado en staging (no se da por terminado sin verificarlo).

### Semana 1 (hito 1, cierre 22 nov y desborde al 24): contrato y esqueleto

| Paso | Entregable | Pruebas que lo cierran |
|---|---|---|
| 1.1 | Aprobar este documento y el ER v1 con Ernesto y Leonardo | — (visto bueno en Notion) |
| 1.2 | `create_app`, `config`, `errors`, `security` (cabeceras y request_id), `/api/health`, servir la SPA, Dockerfile y gunicorn → staging | `test_health_ok`, `test_error_format_404`, `test_error_format_500_sin_traza`, `test_security_headers` |
| 1.3 | Alembic baseline con el ER v1, `DATABASE_URL` normalizada, `pool_pre_ping` | `test_migrations_upgrade_head` (BD vacía → head) |
| 1.4 | `pey_client.create_qr` + `PEY_MAX_AMOUNT` + `flask pey-smoke` + webhook **solo guardando** el payload crudo con firma verificada | `test_pey_client_bearer_y_timeout`, `test_pey_client_reintenta_503`, `test_pey_client_no_loguea_llave`, `test_pey_max_amount`, `test_webhook_firma_invalida_401`. **Prueba real de $0.01** (hito 1) |

### Semana 2 (hito 2, 23–29 nov): login, inventario, base del POS

| Paso | Entregable | Pruebas |
|---|---|---|
| 2.1 | Auth: modelo `User`, `create-user`, bootstrap por variables, login/logout/me, rate limit, revisión de `Origin` | `test_login_ok_cookie_httponly`, `test_login_mal_401_generico`, `test_login_rate_limit_429`, `test_endpoint_protegido_401`, `test_origin_ajeno_403` |
| 2.2 | `pricing.py` (con la regla de José) | `test_iva_por_renglon_350`, `test_express_precio_final`, `test_subtotal_mas_iva_igual_total` (parametrizada), `test_split_deposit_30_50_monto`, `test_deposit_fuera_de_rango`, `test_tax_portion_suma_exacta`, `test_nunca_float` |
| 2.3 | Productos CRUD + `/uploads/image` (con `storage` de José y `FakeS3`) + borrar la imagen vieja después del commit | `test_crear_producto_calcula_precio_final`, `test_put_parcial`, `test_desactivar`, `test_upload_invalido_400`, `test_cambiar_imagen_borra_vieja` |
| 2.4 | Clientes: `get_or_create_by_phone`, `GET /customers`, `PUT` | `test_reusa_cliente_por_telefono`, `test_telefono_10_digitos` |
| 2.5 | `POST /api/sales` **con `FakePey`** (full y deposit, express, encargo, `expected_total`) + `GET /sales/:id` + `GET /sales` | `test_crear_venta_recalcula_precios`, `test_price_changed_409`, `test_out_of_stock_409`, `test_express_guarda_en_inventario`, `test_anticipo_exige_cliente`, `test_pey_falla_no_deja_venta` (D7), `test_num_ref_es_sale_id` |
| 2.6 | `apply_payment_received` + `recompute_sale` + stock + alertas + webhook completo. Al terminar la semana 1 ya se conoce el payload real | `test_webhook_marca_pagada`, `test_webhook_duplicado_idempotente`, `test_mismo_tx_webhook_y_conciliacion`, `test_monto_distinto_revisar`, `test_qr_pagado_dos_veces`, `test_stock_se_descuenta_una_vez` |

> Mover 2.6 a la semana 2 es intencional: es lo más riesgoso y **no depende** de las pantallas. Llega a la semana 3 ya probado con `FakePey` y con el payload real.

### Semana 3 (hito 3, 30 nov–6 dic): todo en producción con ventas reales

| Paso | Entregable | Pruebas |
|---|---|---|
| 3.1 | `POST /sales/:id/payments` (QR, push, manual), regla de un solo pendiente, `create_push` | `test_anticipo_mas_saldo_igual_total`, `test_dos_parciales`, `test_monto_mayor_al_saldo_409`, `test_nuevo_cobro_vence_anterior`, `test_pago_manual` |
| 3.2 | Cancelación + revisión (`/payments/:id/review`) | `test_cancelar_con_anticipo`, `test_restock_al_cancelar`, `test_pago_despues_de_cancelar_revisar`, `test_aceptar_revision_cuenta`, `test_aceptar_que_excede_409` |
| 3.3 | Conciliación (`reconcile`, scheduler, advisory lock, CLI, endpoint interno) + vencimiento de ventas | `test_conciliacion_aplica_pendientes`, `test_conciliacion_vence_expirados`, `test_no_vence_si_list_falla`, `test_expired_a_paid_tardio`, `test_advisory_lock_evita_doble` |
| 3.4 | `/alerts` + ack, `/customers/balances`, `/customers/:id`, filtro `payment_status` y `needs_review` | `test_alertas_no_reconocidas`, `test_ack`, `test_saldos_pending_settled`, `test_canceladas_no_cuentan_en_saldo` |
| 3.5 | QR imprimible (`printable_qrs` y la venta al recibir pago), **después** de la prueba de $0.01 de pagos múltiples | `test_qr_imprimible_crea_venta`, `test_qr_imprimible_sin_stock_revisar`, `test_num_ref_rango_reservado` |
| 3.6 | Export CSV (columnas de José) | `test_csv_por_pago_columnas`, `test_csv_iva_por_pago_suma_total`, `test_csv_fechas_locales` |
| 3.7 | **Producción:** `PEY_MAX_AMOUNT` se quita solo después de 3 pruebas reales de $0.01 (full, anticipo+saldo, QR duplicado) | Lista de verificación manual en Notion |

### Semana 4 (hito 4, 7–12 dic): tienda, endurecimiento, entrega

| Paso | Entregable | Pruebas |
|---|---|---|
| 4.1 | `/shop/products`, `/shop/orders`, `/shop/orders/:token` (+ #30 si alcanza), rate limits | `test_shop_solo_activos_con_stock`, `test_shop_no_expone_costo_ni_stock`, `test_shop_orden_crea_venta_channel_shop`, `test_token_invalido_404`, `test_token_guardado_hasheado`, `test_shop_no_sobrescribe_cliente`, `test_shop_rate_limit` |
| 4.2 | Endurecimiento: límites de tamaño, revisión de CORS (ninguno), headers, revisión de logs | `test_payload_grande_413`, `test_items_maximo_50`, `test_sin_cors` |
| 4.3 | Actualizar la tabla de endpoints (sección 4) a "v1 final" para Leonardo, y apoyar el video | — |
| 4.4 | Postulación el **10 dic**: congelar cambios de backend el 9 dic | Suite completa en verde + prueba real de $0.01 en producción ese día |

---

## 8. Trazabilidad: tarea de Notion → dónde se cubre

| Tarea de David (Notion) | Dónde se cubre |
|---|---|
| Flask con application factory, blueprints (auth, products, sales, shop, webhooks), configuración por variables y `.env.example` | D1, sección 2 (árbol y variables), paso 1.2 |
| SQLAlchemy y Alembic con los modelos de Ernesto, `DATABASE_URL` | Sección 2 (`models/`, `migrations/`), D13 (driver), 5.1, paso 1.3 |
| Login de Miguel con hash, sesión o JWT en cookie HttpOnly, usuario inicial y límite de intentos | D2, endpoints #2–4, paso 2.1 |
| CRUD de productos | Endpoints #5–8, paso 2.3 |
| `calc_totals(items)` con Decimal y ROUND_HALF_UP, con la regla de José y pruebas | D5, 4.6, 5.2-1, paso 2.2 |
| `POST /api/uploads/image` con `storage.py` | Endpoint #9, D12 (`INVALID_IMAGE`), 5.2-6, paso 2.3 |
| `POST /api/sales`: validar, recalcular, crear pending con renglones, express con "guardar en inventario" | 4.2, 4.3, endpoint #14, paso 2.5 |
| numRef = id de venta (máx 7 dígitos) | D6, D10 (rango reservado), 5.1 (`CHECK`), `test_num_ref_es_sale_id` |
| `pey_client.py` (create_qr, create_push, list_transactions, timeout 10 s, Bearer, 400/500/503, sin llave en logs) | 4.11, D13 (logs, `PEY_MAX_AMOUNT`), paso 1.4 |
| Al crear venta: POST /codi/qr con amount, concept, expiration, numRef y metadata; guardar codi_qr_id; devolver qrString y vencimiento | D7, 4.2 (respuesta `payment`), 5.1 (`payments`) |
| QR imprimible con expiration 0; probar con $0.01 si admite varios pagos | D10, endpoints #21–23, R3, paso 3.5 |
| `GET /api/sales/:id`, `GET /api/sales` con filtros, cancelar, export CSV con columnas de José | Endpoints #15–17 y #19, 4.4, 5.2-2, pasos 2.5, 3.2 y 3.6 |
| `payment_plan` full/deposit, `0 < deposit < total`, cliente obligatorio y reutilizado por teléfono | 4.3, 3.1, `split_deposit`, paso 2.5 |
| Cada cobro es una fila en payments; identificado con metadata y codi_qr_id | 3.2, D6, 5.1 |
| `POST /api/sales/:id/payments` por el saldo (o menor), QR o push, rechazar montos mayores | Endpoint #18, 4.5, paso 3.1 |
| Estado de pago pending/partial/paid; devolver siempre total, amount_paid y balance | D4, 3.1, todas las respuestas de `Sale` |
| Pago que rebasa el saldo (mismo QR dos veces) → revisar, sin sumar de más | 3.3 (`qr_paid_twice`, `exceeds_balance`), 3.4, endpoint #20 |
| `GET /api/customers/balances`, `GET /api/customers/:id`, filtro `payment_status` | Endpoints #11–12 y #15, 4.7, paso 3.4 |
| Stock al primer pago; definir con Miguel si regresa al cancelar | 3.3 (stock), 5.3-2, `test_stock_se_descuenta_una_vez` |
| Cancelar venta con anticipo: cancelled con nota, devolución fuera del sistema | 3.1, 3.3, endpoint #19, paso 3.2 |
| Opcional: pago manual (method=manual) | `charge.method=manual` y endpoint #18, paso 3.1 |
| Pruebas: anticipo + saldo = total, pago de más, dos parciales, webhook duplicado, cancelación | Pasos 2.6, 3.1 y 3.2 (pruebas con nombre) |
| Webhook con cuerpo crudo, firma standardwebhooks, 200 rápido | D8, 4.8, pasos 1.4 y 2.6 |
| Idempotencia por `webhook-id` único | D8, 5.1 (`webhook_events`), `test_webhook_duplicado_idempotente` |
| `codi.qr.payment_received`: buscar, validar monto, marcar pagado, actualizar abonado, guardar transactionId/trackingKey/datePaid, stock con bloqueo; si el monto no coincide, revisar | D6, 3.3, 3.4 (pseudocódigo), orden de candados, paso 2.6 |
| Conciliación con APScheduler cada 2–3 min: marcar pagados y vencer expirados | D9, endpoint #31, paso 3.3 |
| Alerta en vivo: SSE o polling (coordinar con Leonardo) | D3, endpoints #24–25, 4.9, 5.4 |
| `GET /api/shop/products` público, `POST /api/shop/orders` con QR o push | D11, endpoints #27–28, paso 4.1 |
| Estado del pedido con token, rate limit, validar teléfono, no exponer datos | D11, endpoint #29, 4.10, R10 |
| Validar entradas, límites de tamaño, sin SQL crudo, CORS cerrado, cabeceras | D2, D12, D13 (Pydantic, cabeceras), paso 4.2 |
| pytest: IVA, creación de venta, webhook firmado, idempotencia, monto distinto; después prueba real de $0.01 | Sección 7 (pruebas por paso), D13 (Postgres en pruebas), pasos 1.4 y 3.7 |
| Documentar endpoints para Leonardo | Sección 4 (v0) y paso 4.3 (v1 final) |
| *(Ernesto)* Guardar o calcular amount_paid y balance con vista | D4 |
| *(Ernesto)* Vista SQL de saldos por cliente; CSV contable por pago recibido | D4 (consecuencias), 4.7, 5.2-2, D5 (IVA por pago) |

**Resultado de la revisión:** las 32 tareas de David en Notion (más las 2 de Ernesto que dependen de él) quedan cubiertas por al menos un endpoint, módulo o decisión. **No hay tareas sin cubrir.** Los puntos condicionados a información externa están marcados ⚠ y sus mitigaciones están en R1, R3 y R5.
