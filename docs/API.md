# API del backend de Rosas Eternas

Contrato vigente (actualizado el 3 dic 2026), sobre el esquema v2.4 de `DataBase/`. Para Leonardo.
Los ejemplos salen del backend real con un pey falso. Reemplaza a la sección 4 de
`DISENO_BACKEND_DAVID.md` donde difieran.

## 1. Levantar el backend en desarrollo (puerto 8080)

El proxy de Vite apunta a `127.0.0.1:8080` (el 5000 lo usa macOS).

```bash
cd Backend
python -m venv .venv && source .venv/bin/activate      # una sola vez
pip install -r requirements-dev.txt                    # una sola vez
cp .env.example .env     # si no existe; deja FLASK_ENV=development (sin definir se asume production)
docker compose up -d db                                # o cualquier Postgres 16 local
flask db upgrade                                       # crea el esquema v2.4 (migraciones 0001 a 0003)
psql "postgresql://rosas:rosas@127.0.0.1:5433/rosas_eternas" -f ../DataBase/seed.sql       # obligatorio
psql "postgresql://rosas:rosas@127.0.0.1:5433/rosas_eternas" -f ../DataBase/seed_data.sql  # arreglos de ejemplo
flask create-user miguel                               # pide la contraseña (10+ caracteres)
python wsgi.py                                         # http://127.0.0.1:8080
```

- En la máquina del equipo con `~/.rosas-tools`, en lugar del entorno virtual:
  `source ~/.rosas-tools/env.sh`.
- Los comandos `flask ...` se corren desde `Backend/` (usan `.flaskenv` y `.env`).
- En vez de `flask create-user` se puede llenar `ADMIN_PASSWORD` en `.env`: si no hay
  usuarios, `python wsgi.py` crea `ADMIN_USERNAME` al arrancar.
- Una base local que tenga el borrador v1 (revisión `fadbb84c40bc`) se recrea:
  borrar el esquema `public` y volver a correr `flask db upgrade`.
- Pruebas: `python -m pytest` (usa `TEST_DATABASE_URL`, que **se borra** en cada corrida).

### Comprobar las credenciales de pey

```bash
cd Backend && flask pey-check
```

Hace un solo `GET /transaction/api-key` (no crea cobros). Muestra el código de estado y
un mensaje: `200 OK`, `401` (llave rechazada), `429`, `5xx` o error de red. No imprime
la llave ni datos de pagadores. Sale con código 0 solo si pey aceptó la llave.
No comprueba `PEY_WEBHOOK_SECRET`.

### Detrás del proxy de Vite

- Abrir el front en **`http://localhost:5173`** (el valor de `APP_ORIGIN`). Si se abre con
  `127.0.0.1` u otra IP (celular en la red local), agregar ese origen separado por comas:
  `APP_ORIGIN=http://localhost:5173,http://127.0.0.1:5173`. Si no, todo POST responde 403.
- La cookie es `HttpOnly`, `SameSite=Lax` y sin `Secure` en desarrollo; viaja por el proxy
  con `credentials: 'include'` (lo que ya hace `api/client.ts`). No hay CORS.

## 2. Reglas generales

- JSON. Dinero como **string** con 2 decimales (`"350.00"`), salvo en las rutas del contrato
  heredado del front (`/api/pedidos`, `/api/pagos/*`, campos en español de productos y
  catálogos), que usan números. Fechas ISO 8601 UTC con `Z`.
- Los montos los calcula el servidor. Un `total`, precio o `pagadoHoy` del cliente se ignora.
- Auth: **P** pública (con límite de peticiones), **S** sesión de Miguel, **F** firma de pey,
  **T** header `X-Internal-Token`.
- Errores:

```json
{"error": "El monto ($999.00) es mayor al saldo pendiente ($490.00).",
 "code": "AMOUNT_EXCEEDS_BALANCE", "details": {"balance": "490.00"}, "request_id": "ab786c5c"}
```

| HTTP | `code` | Cuándo |
|---|---|---|
| 400 | `VALIDATION_ERROR` | Datos inválidos (`details.fields`) |
| 400 | `INVALID_IMAGE` | La imagen no es JPG/PNG/WebP, pesa más de 5 MB o está dañada |
| 400 | `PEY_MAX_AMOUNT` | Ambiente de pruebas: el cobro supera `PEY_MAX_AMOUNT` (0.01) |
| 401 | `UNAUTHENTICATED`, `INVALID_CREDENTIALS`, `INVALID_SIGNATURE` | Sin sesión, login fallido, firma de webhook |
| 403 | `FORBIDDEN_ORIGIN` | `Origin` distinto de `APP_ORIGIN` |
| 404 / 405 | `NOT_FOUND`, `METHOD_NOT_ALLOWED` | |
| 409 | `OUT_OF_STOCK`, `PRICE_CHANGED`, `SALE_NOT_PAYABLE`, `AMOUNT_EXCEEDS_BALANCE`, `INVALID_TRANSITION`, `CONFLICT` | |
| 422 | `IDEMPOTENCY_KEY_REUSED` | La misma `Idempotency-Key` ya se usó con otra petición (sección "Idempotencia") |
| 413 | `PAYLOAD_TOO_LARGE` | Más de 6 MB (imágenes) o 256 KB (JSON) |
| 429 | `RATE_LIMITED` | Demasiadas peticiones |
| 502 | `PEY_REJECTED` | pey respondió 4xx (`details.pey_status`) |
| 503 | `PEY_UNAVAILABLE`, `STORAGE_UNAVAILABLE`, `DB_UNAVAILABLE`, `NOT_CONFIGURED` | pey (sin llave, caído o sin respuesta), R2, base, webhook sin secreto |
| 500 | `INTERNAL_ERROR` | Cualquier otro |

### Idempotencia (`Idempotency-Key`)

Para que un doble clic, un reintento de red o un doble envío no creen dos ventas ni dos cobros,
el front manda la cabecera **`Idempotency-Key: <UUID>`** (8 a 80 caracteres `A-Za-z0-9_-`) en
estos POST: `/api/sales`, `/api/sales/:id/payments`, `/api/pedidos`, `/api/pedidos/:folio/liquidar`,
`/api/pagos/solicitar-codi`, `/api/pagos/solicitar-qr`, `/api/printable-qrs`,
`/api/shop/orders` y `/api/shop/orders/:token/payments`.

- Se genera **un UUID por intento** del usuario (al abrir el cobro o al pulsar "Registrar") y se
  reutiliza solo para reenviar ese mismo intento. Una venta nueva lleva una clave nueva.
- Misma clave + mismo método, ruta, sesión y cuerpo: devuelve **la misma respuesta con el mismo
  status** (por ejemplo 201 con el mismo `order_token`) y la cabecera `Idempotent-Replayed: true`;
  no crea nada ni llama a pey. Dos envíos simultáneos con la misma clave se serializan.
- Misma clave con otro cuerpo, otra ruta u otra sesión: **422** `IDEMPOTENCY_KEY_REUSED`.
- Clave con formato inválido: 400 `VALIDATION_ERROR`.
- Solo se guardan respuestas 2xx: si falló (pey caído, 409, 429), la misma clave se puede reintentar.
  Las claves se conservan 24 horas.
- Sin la cabecera todo funciona como antes (el doble envío con push sigue detectándose por cuerpo
  idéntico en 60 s).

El backend **nunca** repite solo un `POST` a pey (salvo 429). Si un cobro **QR** falla con
502/503 no queda venta ni cobro guardado y se puede reintentar.

**Con notificación push es distinto:** si pey no responde (503 con
`details.push_may_have_been_sent: true`), la notificación **puede haber llegado** al celular.
No se guarda la venta ni el cobro, pero sí el intento: hay que revisar el celular antes de
reenviar. El servidor rechaza otro envío a ese número durante 60 s (429) y admite como máximo
**3 intentos por teléfono cada 10 minutos** con la sesión de Miguel, contando los fallidos
(`details.retry_after_seconds`). **Sin sesión (tienda pública)** es más estricto: **1 notificación
por teléfono cada 30 minutos**, máximo **3 por teléfono y 10 por IP al día** (`SHOP_PUSH_PER_PHONE_DAILY`,
`SHOP_PUSH_PER_IP_DAILY`) y `SHOP_ALLOW_PUSH=0` la apaga (409 `CONFLICT`, `details.fields.pay_method: "qr"`).
Todos esos 429 traen `details.retry_after_seconds`; el front debe ofrecer pagar con QR. Si esa notificación perdida se paga, entra por el webhook o la
conciliación (como cobro de la venta o como "pago sin pedido").

## 3. Tabla de endpoints

### Salud y sesión

| Método y ruta | Auth | Cuerpo / query | Respuesta | Errores |
|---|---|---|---|---|
| `GET /api/health` | P | | 200 `{status, db, version}` | 503 |
| `POST /api/auth/login` | P (5/min, 20/h) | `{username, password}` | 200 `{user:{id,username,name,role}}` + cookie | 401, 429 |
| `POST /api/auth/logout` | S | | 204 | 401 |
| `GET /api/auth/me` | S | | 200 `{user}` | 401 |

Tras 10 contraseñas erróneas la cuenta se bloquea 15 minutos (mismo mensaje genérico). El bloqueo
no aplica a un equipo donde ya se inició sesión (cookie `rosas_device`, 180 días, se invalida al
cambiar la contraseña), para que un tercero no deje fuera a Miguel.

### Productos, catálogos e imágenes

| Método y ruta | Auth | Cuerpo / query | Respuesta | Errores |
|---|---|---|---|---|
| `GET /api/products` | P / S | `?q&category&seasonal&out_of_stock&limit&offset`; con sesión, `?active` | 200 **arreglo** de Producto. Sin sesión solo activos | |
| `GET /api/products/:id` | P / S | | 200 Producto | 404 |
| `POST /api/products` | S | `name`/`nombre`, `price_net` **o** `precioUnitario` (con IVA), `stock`, `description`, `image_url`, `piezas`, `categoria`, `ocasion`, `coleccion` (claves), `color`, `badge`, `tipo`, `tax_rate`, `montoAnticipo`, `is_seasonal`, `estado` (`activo`,`inactivo`,`agotado`), `sku` | 201 Producto | 400, 409 SKU |
| `PUT /api/products/:id` | S | Los mismos, parciales (`is_active:false` desactiva) | 200 Producto; borra la foto anterior de R2 después de guardar | 400, 404, 409 |
| `POST /api/uploads/image` | S | multipart, campo `imagen` | 201 `{url}` | 400, 413, 503 |
| `GET /api/catalogos` | P / S | | 200 `{catálogo: [Opción]}`; sin sesión solo activas | |
| `GET /api/catalogos/:nombre` | P / S | | 200 `[Opción]` | |
| `POST /api/catalogos/:nombre` | S | `{nombre, clave?, valorhex?, icono?, valornumerico?, precioextra?, orden?, activo?, image_url?}` | 201 Opción | 400, 404 |
| `PUT`/`PATCH /api/catalogos/items/:id` | S | Parciales | 200 Opción | 400, 404 |
| `DELETE /api/catalogos/items/:id` | S | | 200 (solo desactiva) | 404 |

No existe `DELETE` de productos. `precioextra` es **sin IVA**. Con `precioUnitario` se guarda
`precio / 1.16`, así que algunos precios finales pueden diferir en $0.01.

Producto (extracto):

```json
{"id": "1", "sku": "DE-001", "nombre": "Ramo Café Toffee", "piezas": 12, "stock": 5,
 "estado": "activo", "precioUnitario": 350, "montoAnticipo": 175, "tasaIva": 0.16,
 "image_url": null, "ocasion": null, "coleccion": null,
 "name": "Ramo Café Toffee", "price_net": "301.72", "tax_rate": "0.16",
 "tax_amount": "48.28", "price_final": "350.00", "is_active": true}
```

### Ventas (panel)

| Método y ruta | Auth | Cuerpo / query | Respuesta | Errores |
|---|---|---|---|---|
| `POST /api/sales` | S | Ver abajo | 201 `{sale, payment\|null, order_token}`; **200** si era un doble envío con push (`order_token: null`) | 400, 404, 409, 429, 502, 503 |
| `GET /api/sales` | S | `?period=today\|week\|month` (hora CDMX; semana desde el lunes, mes desde el día 1) o `?from&to` (AAAA-MM-DD, hora CDMX; tienen prioridad), `status` (`pending`,`paid`,`expired`,`cancelled`,`revisar`), `order_status`, `payment_status` (`pending`,`partial`,`paid`,`revisar`), `channel` (`pos`,`express`,`shop`,`printed_qr`), `customer_id`, `needs_review`, `q`, `limit`, `offset` | 200 `{items, total, limit, offset, summary:{count,total,tax_total,amount_paid,balance}}`. No incluye pedidos de ningún canal sin ningún pago (aparecen al pagar el anticipo o el total). El resumen se calcula en el servidor sobre **todo el filtro** (no solo la página) y no suma canceladas; `tax_total` es el IVA trasladado de las ventas del filtro. Cada venta de `items` trae `items:[{name,qty,line_total}]` e `items_summary` | 400 |
| `GET /api/sales/:id` | S | | 200 Venta completa. **Polling de la pantalla de cobro** (2–3 s) | 404 |
| `POST /api/sales/:id/payments` | S | `{method: qr\|push\|manual, amount?, phone?, expiration_minutes?, manual_method?: cash\|transfer, note?, force_new?}`; sin `amount` = saldo | 201 `{sale, payment}`; **200** si ya había un cobro igual pendiente y vigente (no se crea otro) | 400, 404, 409, 429, 502, 503 |
| `POST /api/sales/:id/cancel` | S | `{reason, restock?}` | 200 Venta | 400, 404, 409 |
| `PATCH /api/sales/:id/status` | S | `{status: pendiente\|taller\|listo\|envio\|entregado, delivery_code?, skip_code_reason? (5-300)}` | 200 Venta + `balance_charge` (ver abajo) | 400 (`DELIVERY_CODE_REQUIRED`, `DELIVERY_CODE_INVALID`, `INVALID_TRANSITION` pickup a `envio`), 404, 409 (`INVALID_TRANSITION`) |
| `POST /api/payments/:id/review` | S | `{decision: accept\|reject, note?}` | 200 `{sale, payment}` | 404, 409 |
| `GET /api/sales/export.csv` | S | `?by=payment\|sale` y los mismos filtros de la lista (incluido `period`) | CSV UTF-8 con BOM | 400 |
| `GET /api/payments/:id/print-data` | S | | 200 datos para imprimir el QR de un cobro pendiente (abajo) | 404, 409 |

Cuerpo de `POST /api/sales`:

```json
{
  "payment_plan": "deposit",
  "deposit": {"type": "percent", "value": 30},
  "items": [
    {"product_id": 1, "qty": 2},
    {"product_id": 1, "qty": 1, "made_to_order": true},
    {"express": {"name": "Ramo por encargo", "unit_price_net": "300.00", "save_to_inventory": false}},
    {"custom": {"roses": 12, "ribbon": "morado", "paper": "marfil", "rose_color": "vino-tinto"},
     "extras": [{"key": "perlas"}], "dedication": {"to": "Ana", "from": "Luis", "message": "..."}}
  ],
  "customer": {"name": "Laura Pérez", "phone": "5512345678", "email": null, "accepts_whatsapp": false},
  "charge": {"method": "qr", "expiration_minutes": 15},
  "delivery": {"type": "delivery", "address": {"street": "Amsterdam 88", "neighborhood": "Condesa", "postal_code": "06100"}},
  "expected_total": null,
  "immediate_delivery": false,
  "contact_origin": "WhatsApp",
  "notes": ""
}
```

- `immediate_delivery` (por omisión `false`): marca una **venta de vitrina que se entrega al momento**.
  Cuando la venta se liquida (webhook, conciliación, pago manual o al aceptar un pago en revisión),
  el **servidor** pasa `order_status` de `Pendiente` a `Entregado` (y el envío, si hay), aunque la pantalla de cobro ya
  esté cerrada. Es venta de panel: no pide código de entrega. Con `immediate_delivery: true` el pago debe ser
  completo: con `payment_plan: "deposit"` responde 400 `VALIDATION_ERROR` ("Si se lo lleva ahora, el pago es completo."). La respuesta de la venta trae
  `immediate_delivery`. La tienda pública lo ignora.
- Venta manual rápida desde inventario ("Lo vendí por otro medio"): `POST /api/sales` con
  `{"items":[{"product_id":N,"qty":1}],"charge":{"method":"manual","manual_method":"cash"},"immediate_delivery":true}`
  (sin `customer` = cliente de mostrador). Queda pagada, descuenta stock y termina en `Entregado`.
  No existe `manual_method: "other"` porque `pagos.metodopago` tiene un CHECK en la base de datos.
- Un pedido sin ningún pago no aparece en el libro, el historial ni la ficha del cliente (sí en `GET /api/sales/:id`,
  para seguir el cobro). Si pasan `DELIVERY_HOLD_MINUTES` sin pago ni cobro CoDi vigente, la conciliación lo cancela
  sola (nota "Cancelado automáticamente: no se recibió ningún pago."; `reconcile` devuelve `abandoned`).
- Punto de venta: varios renglones con cantidades en `items`; venta express por nombre y **precio sin IVA**
  con `express: {name, unit_price_net, save_to_inventory}` (con `true` crea el arreglo en inventario con
  stock 0 y `preciosiniva = unit_price_net`). El servidor calcula el IVA (16 %, redondeo por renglón)
  y el total: `unit_price_net: "300.00"` da IVA 48.00 y total 348.00. Por compatibilidad sigue
  aceptándose `unit_price` (precio final con IVA) en lugar de `unit_price_net`, pero se manda
  exactamente uno de los dos (si no, 400); anticipo con `deposit: {type: "percent", value: 30|50|n}` o `{type: "amount", value}`
  (cualquier monto mayor que 0 y menor que el total).
- Foto opcional del ramo express: `express.image_url` (la URL que devuelve `POST /api/uploads/image`; misma regla que
  el `image_url` de un producto: `http(s)://` o ruta que empieza con `/`, máx. 500 caracteres; si no, 400). Se guarda en
  `detallepedido.imagenurl` y, con `save_to_inventory: true`, también es la imagen del producto nuevo. Sale como
  `image_url` en cada renglón de `GET /api/sales/:id` (`items[]`) y como `imagenUrl` en `lineas[]` de `PedidoGuardado`
  (si el renglón no tiene foto propia, cae a la imagen del producto; si tampoco, `null`).

- `payment_plan`: `full` (por omisión) o `deposit`. Con anticipo se manda `deposit_amount`
  (`0 < x < total`) o `deposit` (`percent`/`amount`), y `customer` es obligatorio.
- Cada renglón lleva exactamente uno de `product_id`, `express` (`unit_price_net` sin IVA, `image_url` opcional; `unit_price` con IVA solo por compatibilidad) o
  `custom` (tarifa por rosa sin IVA, desde `TarifasPorRosa`).
- `charge.method`: `qr`, `push`, `manual` (efectivo o transferencia, queda pagado) o `none`.
  Vigencia: 6 minutos a 7 días (por omisión 15 min).
- `delivery` omitido = recoger en la sucursal por omisión. `pickup` acepta `branch_id` o `branch_name`.
- `total = subtotal + extras_total + tax_total + shipping_cost`.
- Si se usa `payment_plan: deposit` con `charge.method: none`, el monto del anticipo no se
  guarda: se manda como `amount` al cobrar.

Respuesta (extracto de un anticipo de $210 ya pagado):

```json
{"id": 1, "folio": "DE-261130-5653B", "channel": "pos",
 "status": "pending", "order_status": "Pendiente", "payment_status": "partial", "needs_review": false,
 "payment_plan": "deposit", "deposit_amount": "210.00",
 "subtotal": "603.44", "extras_total": "0.00", "shipping_cost": "0.00", "tax_total": "96.56", "total": "700.00",
 "amount_paid": "210.00", "balance": "490.00",
 "customer": {"id": 3, "name": "Laura Pérez", "phone": "5512345678", "walk_in": false},
 "items": [{"id": 1, "product_id": 1, "name": "Ramo Café Toffee", "qty": 2, "from_stock": true,
            "stock_taken": 2, "unit_price": "350.00", "unit_price_net": "301.72", "tax_rate": "0.16",
            "line_subtotal": "603.44", "line_tax": "96.56", "line_total": "700.00",
            "personalization": null, "extras": [], "dedication": null, "description": null, "image_url": null}],
 "payments": [{"id": 1, "kind": "deposit", "method": "codi_qr", "status": "paid",
               "amount": "210.00", "amount_received": "210.00", "num_ref": "1",
               "codi_qr_id": "…", "qr_string": null, "expires_at": "2026-11-30T07:44:50Z",
               "pey_transaction_id": "01…", "tracking_key": "0192191042", "paid_at": "2026-11-30T07:29:50Z",
               "counted": true, "review_reason": null, "review_resolution": null}],
 "delivery": {"type": "pickup", "branch": {"id": 1, "name": "Local Dulce Eternidad (UPIICSA)"}, "address": null, "scheduled_at": null},
 "stock_committed_at": "2026-11-30T07:29:50Z", "settled_at": null, "cancelled_at": null, "cancel_reason": null}
```

Estados:

- `status`: `pending`, `paid`, `expired` (el cobro venció sin ningún pago) o `cancelled`.
- `order_status`: avance del taller (`Pendiente`, `Taller`, `Listo`, `EnRuta`, `Entregado`, `Cancelado`).
- `payment_status`: `pending`, `partial`, `paid` o `revisar`.
- Cobro `status`: `pending`, `paid`, `expired`, `cancelled`. El QR se dibuja con `qr_string`
  **tal cual** (`qrcode.react`, nivel M); solo viene mientras el cobro se pueda pagar.
- `review_reason`: `amount_mismatch`, `qr_paid_twice`, `exceeds_balance`, `paid_after_cancel`
  (no cuentan hasta aceptarlos), `insufficient_stock`, `printed_qr_inactive` (cuentan).
- Repetir un cobro igual (mismo método, monto y teléfono) devuelve el vigente, solo si hay saldo y
  el monto cabe en él (si no, 409 `SALE_NOT_PAYABLE` o `AMOUNT_EXCEEDS_BALANCE`). Para reenviar o
  generar otro se manda `force_new: true`.
- Un cobro pendiente que ya no cabe en el saldo, o cuyo cobro sustituido ya se pagó, pasa a
  `cancelled` (sin `qr_string`) en la venta y en la tienda. Es local: si se paga, va a revisión.
- Un cobro nuevo cancela localmente el pendiente anterior. pey no permite anular un QR:
  si alguien paga el anterior, se registra igual. Si se pagan el reemplazado y el que lo
  sustituyó (o se cobra en efectivo y luego llega el QR), el segundo queda en revisión
  (`exceeds_balance`) y no suma.
- Doble envío: un segundo `POST /api/sales` con push **idéntico** (mismo canal y mismo cuerpo
  completo: renglones, colores, extras, dedicatoria, entrega, notas, cliente y cobro) en menos de
  60 s devuelve la venta ya creada. Si algo cambia, es otra venta. Un pedido web no cuenta como
  duplicado del punto de venta.
- Cancelar conserva los pagos recibidos; la devolución se hace fuera del sistema. Regresa
  stock salvo que ya esté entregada (o `restock:false`).

CSV `by=payment` (una fila por pago recibido; **para sumar, filtrar `estatus = Pagado`**):

```
fecha,folio,tipo_cobro,concepto,subtotal,iva,total,metodo,id_transaccion,estatus,clave_rastreo,venta_id,canal_cobro,cliente,estatus_venta,monto_esperado
2026-11-30,DE-261130-5653B,Anticipo,Dulce Eternidad #1,181.03,28.97,210.00,CoDi,01…,Pagado,0192191042,1,QR,Laura Pérez,Pendiente,210.00
```

### Clientes y saldos

| Método y ruta | Auth | Query / cuerpo | Respuesta |
|---|---|---|---|
| `GET /api/customers` | S | `?q&phone&limit&offset` (autocompletar). `q` busca en nombre o teléfono (aunque se escriba "55 1234" o "55-1234"); `phone` acepta con o sin espacios: con 10 dígitos es exacto y con menos, "empieza con" (se normaliza `+52`) | 200 `{items:[Customer], total}` |
| `GET /api/customers/balances` | S | `?status=pending\|settled&q` (`q` como arriba) | 200 `{items, summary:{customers,balance}}` (`balance` = total por cobrar del filtro) |
| `GET /api/customers/:id` | S | | 200 `{customer, sales, payments, totals}`: `sales` son ventas con `folio`, `items:[{name,qty,line_total}]`, `total`, `amount_paid`, `balance`; `payments` traen `kind`, `method`, `status`, `amount`, `paid_at` y `folio`; `totals:{total,amount_paid,balance}` (sin canceladas) |
| `PUT /api/customers/:id` | S | `{name?, notes?}` (el teléfono no se edita) | 200 Customer |

```json
{"items": [{"customer": {"id": 3, "name": "Laura Pérez", "phone": "5512345678"},
   "status": "pending", "status_label": "Anticipo pagado", "sales": 1, "open_sales": 1,
   "products": ["Ramo Café Toffee"], "total": "700.00", "amount_paid": "210.00", "balance": "490.00",
   "last_payment_at": "2026-11-30T07:29:50Z", "settled_at": null}],
 "summary": {"customers": 1, "balance": "490.00"}}
```

Solo aparecen clientes con algún pago recibido (un pedido sin pagar no es deuda todavía).
Para **cobrar el saldo** de una venta con QR o push: `POST /api/sales/:id/payments` con
`{method: "qr"}` o `{method: "push", phone?}` (sin `amount` = todo el saldo).

### Resumen del panel

| Método y ruta | Auth | Respuesta | Errores |
|---|---|---|---|
| `GET /api/dashboard` | S | 200 con todo el Resumen de Modo Administrar (abajo). Solo lectura: no cambia nada | 401 |

Todo lo calcula el servidor en hora de la Ciudad de México y con Decimal (los montos van como texto
con 2 decimales). Una **venta** es un pedido no cancelado con dinero recibido (`montopagado > 0`), la
misma regla de `DataBase/reports.sql`; un pedido sin pagar no cuenta.

```json
{
  "generated_at": "2026-12-07T04:13:00Z", "today": "2026-12-06",
  "sales": {"today": {"from": "2026-12-06", "to": "2026-12-06", "count": 1, "total": "696.00",
                      "amount_paid": "696.00", "average_ticket": "696.00"},
            "week": {...}, "month": {...}},
  "receivable": {"customers": 2, "balance": "847.96"},
  "tax_month": {"from": "2026-12-01", "to": "2026-12-06", "payments": 3, "base": "899.00",
                "tax": "143.84", "collected": "1042.84"},
  "reviews": {"count": 1, "items": [{"payment_id": 10, "sale_id": 8, "folio": "DE-...", "customer": "...",
              "expected": "348.00", "received": "338.00", "reason": "amount_mismatch", "paid_at": "..."}]},
  "orders": {"by_status": {"pending": 0, "workshop": 1, "ready": 1, "en_route": 0}, "total": 2,
             "overdue_deliveries": 0,
             "upcoming_deliveries": [{"sale_id": 8, "folio": "DE-...", "customer": "...",
                                      "delivery_at": "...Z", "delivery_type": "delivery|pickup",
                                      "order_status": "Taller", "balance": "0.00"}]},
  "inventory": {"low_threshold": 3, "out_of_stock": 1, "low_stock": 3,
                "attention_items": [{"product_id": 4, "sku": "DE-004", "name": "...", "stock": 2}]},
  "top_products_month": [{"name": "Ramo ...", "units": 2, "revenue": "696.00"}]
}
```

- `sales.*`: hoy, semana (desde el lunes) y mes (desde el día 1), por la fecha del pedido. `total` es lo
  vendido con IVA, `amount_paid` lo ya cobrado de esas ventas y `average_ticket` = `total / count` (0.00 sin ventas).
- `receivable`: clientes con saldo y su total (`vw_saldos_clientes`, igual que `GET /api/customers/balances?status=pending`).
- `tax_month`: IVA trasladado según la **fecha de cada pago** (`vw_contabilidad_pagos`, estatus `Pagado`,
  como el CSV); incluye anticipos de ventas luego canceladas, porque el dinero se recibió.
- `reviews`: pagos con `motivorevision` y sin resolver (máx. 5 en `items`, `count` es el total);
  `reason` usa los mismos códigos que `payments[].review_reason`.
- `orders`: pedidos con dinero recibido y estado Pendiente, Taller, Listo o EnRuta. `upcoming_deliveries`
  (máx. 5) son los activos con `fechaentregaprogramada` de hoy en adelante; `overdue_deliveries` cuenta los activos cuya fecha ya pasó.
- `inventory`: arreglos activos; agotado = stock 0, stock bajo = de 1 a 3. `attention_items` (máx. 6) pone primero los agotados.
- `top_products_month`: 5 arreglos con más unidades del mes (ventas con dinero recibido).

### Alertas (aviso "Recibiste $X")

Se usa **consulta periódica** (no SSE): cada 3 s con una pantalla de cobro abierta y cada 15 s
en el resto. Sonar una vez por `id` y reconocer al cerrar.

| Método y ruta | Auth | Cuerpo / query | Respuesta |
|---|---|---|---|
| `GET /api/alerts` | S | `?unacked=1` (por omisión), `limit` (20) | 200 `{items, server_time}` |
| `POST /api/alerts/ack` | S | `{ids:[1,2]}` | 204 |

```json
{"items": [{"id": 1, "kind": "payment_received", "title": "Recibiste $210.00",
   "message": "Laura Pérez pagó $210.00 (venta DE-261130-5653B). Saldo: $490.00.",
   "amount": "210.00", "sale_id": 1, "folio": "DE-261130-5653B", "payment_id": 1,
   "created_at": "2026-11-30T07:29:50Z", "acknowledged_at": null}],
 "server_time": "2026-11-30T07:29:51Z"}
```

`kind`: `payment_received`, `payment_review`, `unmatched_payment`.

### QR imprimible

| Método y ruta | Auth | Cuerpo / query | Respuesta | Errores |
|---|---|---|---|---|
| `GET /api/printable-qrs` | S | `?active&product_id&q` (`q` busca por nombre del arreglo) | 200 `{items}` | |
| `GET /api/printable-qrs/:id` | S | | 200 QR imprimible | 404 |
| `POST /api/printable-qrs` | S | `{product_id, force_new?}` | 201 nuevo, o 200 si ya había uno vigente al mismo precio | 404, 409, 502, 503 |
| `POST /api/printable-qrs/:id/deactivate` | S | | 200 | 404 |

```json
{"id": 1, "product_id": 1, "product_name": "Ramo Café Toffee", "product_sku": "DE-001",
 "product_image_url": null, "amount": "350.00",
 "num_ref": "9000000", "codi_qr_id": "…", "qr_string": "{\"TYP\":20, …}", "is_active": true}
```

`GET /api/payments/:id/print-data` (QR de un cobro, para imprimir; solo si el cobro es QR, está
pendiente y vigente; si no, 409 `SALE_NOT_PAYABLE`):

```json
{"payment_id": 1, "sale_id": 1, "folio": "DE-261130-5653B", "concept": "Dulce Eternidad #1",
 "kind": "deposit", "amount": "210.00", "sale_total": "700.00", "balance": "700.00",
 "qr_string": "{\"TYP\":20, …}", "expires_at": "2026-11-30T07:44:50Z",
 "customer_name": "Laura Pérez", "items": [{"name": "Ramo Café Toffee", "qty": 2}],
 "printed_at": "2026-11-30T07:30:00Z"}
```
`customer_name` es `null` para el cliente de mostrador. Dibujar el QR con `qr_string` tal cual.
Cada pago de un QR impreso crea una venta nueva. Según la documentación de pey un QR se puede
pagar varias veces; **falta comprobarlo con $0.01 antes de imprimir** (pasos en la sección 6).

### Tienda pública

| Método y ruta | Auth | Cuerpo / query | Respuesta | Errores |
|---|---|---|---|---|
| `GET /api/shop/products` | P (60/min) | `?q&seasonal` | 200 `{items:[{id,name,description,category,pieces,color,badge,image_url,price,is_seasonal,available}]}` (activos y con stock) | 429 |
| `POST /api/shop/quote` | P (60/min) / S | `{items:[{product_id\|custom, qty, extras?}], delivery_type?: pickup\|delivery}`; con sesión también renglones `express` | 200 desglose (abajo). No crea nada ni valida stock | 400, 404, 429 |
| `GET /api/shop/slots` | P (60/min) | `?days=21` (1 a 60) `&made_to_order=0\|1` | 200 `{timezone, days:[{date, slots:[{start, end, label, available}]}]}` (ver "Horarios de entrega") | 400, 429 |
| `POST /api/shop/orders` | P (5/min, 20/h) | `{items:[{product_id\|custom, qty, extras?, dedication?}], customer:{name,phone}, delivery:{type, scheduled_at (obligatorio), address?}, pay_method: qr\|push, payment_plan?, expected_total?, notes?}` | 201 `{order_token, folio, order_number, status_api, status_url, total, shipping_cost, payment}` | 400 (`VALIDATION_ERROR` sin horario, `SLOT_INVALID`), 409 (`SLOT_TAKEN`), 429, 502, 503 |
| `GET /api/shop/orders/:token` | P (60/min) | | 200 estado, **sin datos del cliente**; incluye `scheduled_at`, `delivery_type` (`pickup`\|`delivery`) y `delivery_code` (4 dígitos, solo si ya pagó algo y no está cancelado; si no, `null`) | 404, 429 |
| `POST /api/shop/orders/:token/payments` | P (5/min, 20/h) | `{pay_method}` (solo sin cobro vigente) | 201 `{payment}` | 404, 409, 429 |

```json
{"order_number": 2, "folio": "DE-261130-WWXN6", "status": "pending", "payment_status": "pending",
 "order_status": "Pendiente", "total": "350.00", "shipping_cost": "0.00",
 "amount_paid": "0.00", "balance": "350.00",
 "items": [{"name": "Ramo Café Toffee", "qty": 1, "unit_price": "350.00", "extras": []}],
 "payment": {"method": "codi_qr", "status": "pending", "amount": "350.00",
             "qr_string": "{\"TYP\":20, …}", "push_phone_masked": null, "expires_at": "2026-11-30T07:44:50Z"},
 "can_retry": false}
```

Respuesta de `POST /api/shop/quote` (para mostrar totales antes de confirmar):

```json
{"items": [{"name": "Ramo personalizado 12 rosas", "qty": 1, "unit_price": "348.00", "line_total": "348.00",
            "extras": [{"key": "perlas", "name": "Corona de Perlas Artesanal", "qty": 1, "line_total": "174.00"}]}],
 "subtotal": "300.00", "extras_total": "150.00", "tax_total": "72.00", "shipping_cost": "120.00",
 "total": "642.00", "deposit_allowed": false, "deposit_percent": "50", "deposit_amount": null}
```

`subtotal` y `extras_total` van sin IVA; `unit_price` y `line_total`, con IVA.
`deposit_allowed` es verdadero con sesión o con `SHOP_ALLOW_DEPOSIT=1` (valor por omisión). Con sesión (o con anticipo
permitido) también viene `deposit_options: [{"percent": 30, "amount": "..."}, {"percent": 50, "amount": "..."}]`
para los botones del punto de venta (si no, `[]`); el renglón `express` se cotiza sin guardarse. Para confirmar, se puede
mandar `total` como `expected_total` y recibir 409 `PRICE_CHANGED` si cambió.

Las rutas públicas nunca devuelven datos guardados de un cliente (el teléfono puede ser de otra
persona): el nombre para la pantalla lo conserva el navegador. Un pedido sin ningún pago (de cualquier canal) no
aparece en la ficha del cliente ni cambia sus datos; si el nombre capturado difiere, queda en las
notas de la venta. Un segundo pedido web idéntico (todo el cuerpo igual) con push en menos de 60 s responde 429.

La tienda cobra el total o, a elección del cliente, un anticipo (`payment_plan: "deposit"`, `SHOP_ALLOW_DEPOSIT=1` por omisión; con `0` solo el total). `GET /api/shop/orders/:token` incluye `payment_plan` (`deposit`/`full`). Notificaciones push desde la tienda:
1 por teléfono cada 30 minutos y tope diario por teléfono y por IP (429 con
`details.retry_after_seconds`); con `SHOP_ALLOW_PUSH=0`, `pay_method: "push"` responde 409
(ver sección 2). `status_url` supone la ruta `/pedidos?token=…`: la define el front.

### Contrato heredado del front actual

Funciona sin cambiar el front, salvo el login (sección 4).

| Método y ruta | Auth | Cuerpo | Respuesta | Errores |
|---|---|---|---|---|
| `GET /api/pedidos` | S | `?limit&offset` | 200 arreglo `PedidoGuardado`. Los pedidos de la tienda aparecen hasta que tienen algún pago | 401 |
| `POST /api/pedidos` | P (5/min, 20/h) / S | `PedidoGuardado`; opcionales `productoId`, `cantidad`, `extras` (claves), `fechaEntrega` (ISO con zona; inicio del bloque; obligatorio sin sesión) | 201 `PedidoGuardado` con montos del servidor | 400, 404, 409, 429 |
| `PATCH /api/pedidos/:folio/estado` | S | `{estado: taller\|listo\|envio\|entregado, codigoEntrega?, sinCodigoMotivo? (5-300)}` | 200 `{ok, pedido, cobroSaldo}` (ver abajo) | 400 (`DELIVERY_CODE_REQUIRED`, `DELIVERY_CODE_INVALID`, `INVALID_TRANSITION` si se recoge y pasa a `envio`), 404, 409 (`INVALID_TRANSITION`) |
| `POST /api/pedidos/:folio/liquidar` | S | `{metodo?: efectivo\|transferencia, nota?}` | 200 `{ok, paymentId, pedido}`. **Registra un pago manual** por el saldo (no es CoDi) | 404, 409 |
| `POST /api/pagos/solicitar-codi` | P (5/min, 30/h) / S | `{folio, telefono, monto?}` (sin sesión el teléfono debe ser el del pedido y `monto` se ignora) | 200 `{ok, mensaje, estatus:"SOLICITUD_ENVIADA", pushId, paymentId, montoCobrado, expiresAt}` | 400, 404, 409, 429, 502, 503 |
| `POST /api/pagos/solicitar-qr` | S | `{folio, monto?}` de un pedido **ya registrado** | 200 `{ok, folio, qrString, codiQrId, paymentId, montoCobrado, montoOriginal, expiresAt}` | 400, 404, 409, 502, 503 |
| `GET /api/pagos/estado/:folio` | P (60/min) | | 200 `{folio, estatus: PENDIENTE\|APROBADO, monto, saldo, anticipoPagado, revisar, fechaPago}`. `APROBADO` solo con el saldo pagado | 429 |

- El arreglo se identifica por `productoId` o por nombre exacto. Un nombre
  `Ramo [Personalizado] N Rosas …` se cobra con la tarifa por rosa.
- `pagadoHoy` en la respuesta del `POST` es lo que **toca pagar**; en los listados, lo ya
  pagado. Campos nuevos sin ambigüedad: `montoPagado` y `montoPorPagar`.
- `estadoPago`: `pendiente`, `pagado` o `verificando` (en revisión).
- Un segundo clic en menos de 60 s no manda otra notificación; un QR vigente por el mismo
  monto se reutiliza. Sin sesión, "reenviar" una notificación solo se admite pasados 30 minutos
  (429 con `retry_after_seconds`; ver sección 2).
- **Sin sesión** se ignoran `folio` y `notaInterna` (el folio lo asigna el servidor: usar el de
  la respuesta) y `clienteNombre`, `clienteTelefono` y `clienteCorreo` son los que se mandaron.

### pey y tareas internas

| Método y ruta | Auth | Descripción |
|---|---|---|
| `POST /api/webhooks/pey` | F | 200 `{result: applied\|review\|duplicate\|unmatched\|ignored\|error}`; 401 firma inválida; 503 sin secreto; 500 error transitorio (pey reintenta) |
| `POST /api/internal/reconcile` | T | 200 `{applied, review, unmatched, duplicate, expired, errors, list_ok, skipped_lock}` |

## 4. Pendiente en el front (para Leonardo)

Lista escrita el 30-nov-2026 sobre el front de ese momento; confirmar cuáles siguen abiertas.
Además, por la revisión de backend: no existe `customer_first_name` en la tienda; mostrar el
503 con `push_may_have_been_sent` como "revisa tu celular antes de reenviar" (no como fallo
limpio); respetar `retry_after_seconds` en los 429; "Reenviar" en `/api/sales/:id/payments`
necesita `force_new: true`; y en el checkout heredado usar el folio que devuelve el servidor.

1. **Login real.** El panel (`pages/equipo/EquipoApp.tsx`) valida `miguel / 1234` en el
   navegador. Ahora el servidor exige sesión en todo lo administrativo, así que hay que
   llamar a `POST /api/auth/login` con `{username, password}`, usar `GET /api/auth/me` al
   abrir y `POST /api/auth/logout` al salir. Además `api/client.ts` redirige a `/login`
   (no existe) ante cualquier 401.
2. Quitar los **éxitos simulados** de `api/payments.ts` (push "enviado" y QR falso cuando
   la API falla) y el botón "Simular que el cliente autorizó".
3. `api/orders.ts` traga los errores y deja el pedido solo en el navegador: mostrar el error.
4. `VendedorExpress` pide el QR **antes** de registrar la venta (ahora 404) y dibuja un QR
   propio con una URL. Primero registrar la venta y dibujar `qrString`.
5. Mandar `productoId`; para ramos personalizados mandar `extras` (o usar `POST /api/shop/orders`
   con `custom`). Hoy los extras y el pliego combinado ($35) no se cobran.
6. Precios de ramos personalizados: el servidor usa la tarifa por rosa de la base (12 rosas =
   $348.00); `lib/atelier.ts` muestra $850.
7. La tienda ofrece "Anticipo 50%": hoy el servidor lo rechaza (decisión del diseño).
8. Pantalla de cobro, alerta con sonido, clientes y saldos, historial y CSV: usar las rutas
   `/api/sales`, `/api/alerts` y `/api/customers/*`.
9. `frontend/node_modules` instalado en otra plataforma no arranca Vite en Mac: reinstalar.

## 5. Despliegue

- Imagen: `docker build -t rosas-eternas Backend/`. **No se ha probado con Docker.** Si hay una
  carpeta `frontend/` dentro del contexto se compila; si no, la imagen solo sirve la API.
- Variables obligatorias: `FLASK_ENV=production` (ya en la imagen), `DATABASE_URL`,
  `SECRET_KEY` (32+), `APP_ORIGIN`, `PEY_API_KEY`, `PEY_WEBHOOK_SECRET`, `INTERNAL_TOKEN`,
  `R2_*`, `SCHEDULER_ENABLED=1`.
- `PEY_MAX_AMOUNT` vale `0.01` si no se define. En producción, tras las pruebas reales,
  poner `0` para quitar el tope.
- Antes del primer arranque (pre-deploy): `flask --app app db upgrade` y cargar
  `DataBase/seed.sql`.
- Usuario: `ADMIN_USERNAME` y `ADMIN_PASSWORD` (solo la primera vez) o
  `DataBase/crear_usuario.py`.
- Webhook en el portal de pey: `https://<servicio>/api/webhooks/pey` (una API key por ambiente).
- 1 solo worker de gunicorn (límites en memoria y conciliación dentro del proceso).

## 6. Pruebas reales con $0.01 (las hace una persona)

Con `PEY_MAX_AMOUNT=0.01`, un servicio público con HTTPS y el webhook dado de alta.
La cuenta de pruebas de pey es de un tercero y **no devuelve** el dinero.

1. `flask pey-check` debe responder 200.
2. Venta express de `0.01` con `charge.method: qr`; pagar; verificar que la venta pasa a
   pagada y llega la alerta. Revisar en la base `webhookeventos.payload` (forma real del aviso).
3. Venta express de `0.02` con anticipo `0.01` y luego el saldo con `method: push`.
4. Pagar dos veces el mismo QR: la venta debe quedar en `revisar` sin sumar de más.
5. QR imprimible: producto con precio final `0.01`, `POST /api/printable-qrs`, pagarlo dos
   veces; deben salir dos ventas. Avisar el resultado al equipo antes de imprimir.
6. Con el webhook desactivado, pagar y correr `flask reconcile`: la venta debe quedar pagada.

### Cobro automático del saldo al entregar (tienda)

Al pasar un pedido a `entregado` (`PATCH /api/pedidos/:folio/estado` o `PATCH /api/sales/:id/status`),
si no está cancelado (cualquier canal: tienda, punto de venta o express), ya tiene un pago (`montopagado > 0`), conserva
saldo, no está en revisión y el cliente tiene teléfono, el servidor manda una notificación push de CoDi
por el saldo (con las reglas del panel; reutiliza un push vigente igual). El cliente debe aceptarla en su
banco. El cambio de estado nunca falla por esto: si el cobro falla, `enviado`/`sent` es `false`.
Solo se intenta al cambiar a `entregado` (no si ya lo estaba). Pedidos liquidados o de cliente de mostrador (sin teléfono real): `null`.

- `/api/pedidos/:folio/estado` agrega `"cobroSaldo": null | {"enviado": bool, "monto": number, "mensaje": string}`.
- `/api/sales/:id/status` agrega `"balance_charge": null | {"sent": bool, "amount": "0.18", "message": string}`.

### Horarios de entrega (un pedido por bloque)

Bloques en hora de CDMX, por configuración: `DELIVERY_SLOTS="10:00-13:00,13:00-16:00,16:00-19:00"`,
`DELIVERY_WEEKDAYS="0,1,2,3,4,5"` (lunes=0; domingo cerrado), `DELIVERY_MIN_HOURS=3`,
`DELIVERY_MADE_TO_ORDER_DAYS=2`, `DELIVERY_HOLD_MINUTES=30`.

`GET /api/shop/slots?days=21&made_to_order=0|1` (público):

```json
{"timezone": "America/Mexico_City",
 "days": [{"date": "2026-12-15", "slots": [
   {"start": "2026-12-15T10:00:00-06:00", "end": "2026-12-15T13:00:00-06:00", "label": "10:00 – 13:00", "available": true}]}]}
```

Empieza hoy (CDMX) y cubre `days` días naturales. Los días cerrados se omiten; con `made_to_order=1` también
los días anteriores a hoy + 2. Un bloque pasado o demasiado pronto sale con `available: false` (existencia:
debe empezar al menos 3 h después de ahora). Nunca dice quién apartó un bloque.

Un bloque está ocupado si algún pedido tiene `fechaentregaprogramada` dentro de él, no está cancelado y no es un
pedido (de cualquier canal) sin ningún pago con más de 30 min de creado (ese pedido aparta el horario mientras se paga).
Cada bloque admite un solo pedido, a domicilio o para recoger.

Validación de `delivery.scheduled_at` (se compara el instante; cualquier zona sirve):

| Quién | Regla | Error |
|---|---|---|
| Tienda (`POST /api/shop/orders`, `POST /api/pedidos` sin sesión) | Obligatorio | 400 `VALIDATION_ERROR` "Elige la fecha y el horario de entrega." |
| Tienda | Debe ser el inicio de un bloque de un día abierto, con la anticipación de existencia (3 h) o bajo pedido (hoy + 2 días; si algún renglón es un ramo personalizado) | 400 `SLOT_INVALID` |
| Panel (`POST /api/sales`, `POST /api/pedidos` con sesión) | Opcional; si viene, inicio de un bloque de un día abierto y en el futuro (sin anticipación mínima) | 400 `SLOT_INVALID` |
| Ambos | Bloque libre | 409 `SLOT_TAKEN` "Ese horario ya no está disponible. Elige otro." |

### Código de entrega

Código de 4 dígitos por pedido (HMAC-SHA256 de `SECRET_KEY` y el id del pedido; no se guarda). El cliente lo ve en
`GET /api/shop/orders/:token` (`delivery_code`) cuando ya pagó algo; nunca aparece en respuestas del panel.
Marcar `entregado` un pedido de la tienda exige `codigoEntrega` / `delivery_code` correcto, o un motivo
(`sinCodigoMotivo` / `skip_code_reason`, 5 a 300 caracteres) que se agrega a la nota interna como
"Entregado sin código: <motivo>". Sin ninguno: 400 `DELIVERY_CODE_REQUIRED` ("Pide al cliente su código de
entrega."); código equivocado: 400 `DELIVERY_CODE_INVALID` ("El código de entrega no coincide."). Los pedidos de
mostrador/express no piden código.

Reglas de estado: `entregado` es final (cambiar el estado o cancelar un pedido entregado: 409
`INVALID_TRANSITION`, "El pedido ya se entregó; ya no cambia de estado."); un pedido sin envío no pasa a `envio`
(400 `INVALID_TRANSITION`). Ambos PATCH de estado tienen límite de 60 por minuto.

### `PedidoGuardado`: claves nuevas (GET /api/pedidos, PATCH estado)

`canal` (`tienda`\|`mostrador`\|`express`), `entregaProgramada` (ISO UTC o `null`), `requiereCodigoEntrega`
(tienda sin entregar ni cancelar), `direccionDetalle` (`null` si se recoge, o `{calle, interior, colonia, alcaldia, cp,
referencias, recibe, telRecibe}`) y `lineas`: un objeto por renglón `{nombre, cantidad, piezas, precioUnitario, total,
personalizado, colorRosas, colorRosas2, colorPapel, colorPapel2, colorMono, extras: [string], imagenUrl}` (los
colores salen del texto del renglón, donde "A + B (Bicolor)" se separa en color y color2, o del catálogo del ramo
personalizado; `null` si no se conocen).
