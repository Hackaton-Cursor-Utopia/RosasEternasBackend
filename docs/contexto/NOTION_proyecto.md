# Rosas Eternas — resumen fiel de la página de Notion del equipo (hackatón pey/Banxico, 14 nov – 12 dic 2026)

## Hackatón
- Construir algo real donde cobrar con CoDi (API de pey) sea el corazón del proyecto. CoDi: instantáneo, sin comisión, por QR, notificación push o enlace.
- Evaluación: Uso de CoDi y API de pey 30%, Impacto 25%, Ejecución técnica 15%, Experiencia y diseño (incl. momento de pagar) 15%, Originalidad 15%.
- Postulación: 10 dic 2026 23:59 CDMX. Entrega: 12 dic 23:59. Lo que más pesa: que el cobro CoDi funcione de verdad en producción.

## Proyecto
Sistema de ventas y cobro con CoDi para Rosas Eternas, negocio real de arreglos florales de tela de Miguel Ángel (~3 pedidos/semana por WhatsApp y Facebook). Inventario, venta física o por encargo, cobro con QR CoDi (pey), alerta automática al recibir pago, tienda en línea sencilla.

Equipo: José (R2, despliegue, contabilidad, coordinación), Miguel (dueño, cuentas pey), Leonardo (vistas React+Vite), **David (lógica: backend Flask y apoyo en vistas)**, Ernesto (BD, diagrama ER, puente vistas-lógica).

Stack Fase 1: React + Vite (PWA), Flask, PostgreSQL, Cloudflare R2 (fotos), Render (producción y staging). Staging DB en Neon Free; producción en Render Postgres. Un solo Dockerfile en dos etapas (compila React y arma Flask con gunicorn, 1 worker y varios hilos). Health check /api/health.

## Fase 1 (qué se va a hacer)
- Acceso: login para Miguel (un solo usuario vendedor).
- Inventario: alta, edición, desactivación. Campos: nombre, descripción, imagen, costo sin IVA, stock, temporada (y cuál). IVA 16% y precio final se calculan solos.
- Venta express: venta por encargo con lo mínimo (nombre y precio); interruptor para guardar o no en inventario.
- Punto de venta: buscador, carrito con cantidades, total con IVA, botón cobrar.
- Cobro con CoDi: QR con API de pey mostrado grande.
- QR imprimible: QR de un arreglo sin vencimiento para cobrar sin internet; al reconectar se ve la venta registrada.
- Alerta de pago: webhook marca venta pagada y avisa a Miguel con sonido y mensaje.
- Anticipos y saldos: pago completo o anticipo (30%, 50% u otro monto). Guarda cliente (nombre, teléfono) y su saldo. Resto se cobra con nuevo QR o push al teléfono. Pantalla de clientes: Con saldo pendiente / Liquidados.
- Registro de ventas: historial con filtros, totales, IVA trasladado, export CSV.
- Tienda en línea sencilla (al final): catálogo público, carrito, pago QR o push, página de estado del pedido.
- Fase 2 (NO ahora): agente WhatsApp/Messenger IA, envíos, facturación.

## Reglas de oro
- Precios y totales siempre se recalculan en el servidor.
- Dinero con Decimal en Python y NUMERIC(12,2) en BD. Nunca float.
- API key de pey y secretos solo en variables de entorno de Render.
- Pruebas de cobro solo con $0.01.
- Cambios de BD o endpoints se avisan en Notion y requieren visto bueno de Ernesto, David y Leonardo.
- Ramas: main (prod), staging, feature/nombre con PR y revisión.

## Hitos
1. 16–22 nov: cuentas listas, contrato de endpoints y diagrama ER aprobados, esqueleto en staging, primera prueba de $0.01.
2. 23–29 nov: login e inventario completos (imagen e IVA automático) y pantallas POS con datos de prueba.
3. 30 nov–6 dic: venta, cobro CoDi, anticipos y saldos, webhook, alerta, historial y QR imprimible en producción con ventas reales.
4. 7–12 dic: tienda en línea, pulido, video, postulación y entrega.

## TAREAS DE DAVID (texto del equipo)
### Base del backend
- Flask con application factory, blueprints (auth, products, sales, shop, webhooks), configuración por variables de entorno y .env.example sin secretos.
- SQLAlchemy y Alembic con los modelos de Ernesto, usando DATABASE_URL.
- Login de Miguel con contraseña con hash y sesión o JWT en cookie HttpOnly. Usuario inicial y límite de intentos de login.
- CRUD de productos. calc_totals(items) con Decimal y ROUND_HALF_UP, con la regla de redondeo que defina José (por renglón o por venta), con pruebas unitarias.
- POST /api/uploads/image usando storage.py de José.
### Ventas y cobro
- POST /api/sales: validar, recalcular precios desde BD, crear venta pending con renglones; si venta express con "guardar en inventario", crear producto.
- numRef = id numérico de la venta (máx 7 dígitos).
- pey_client.py con create_qr, create_push, list_transactions: requests timeout 10 s, Authorization: Bearer, manejo de 400/500/503 (reintentar 503 un par de veces), nunca escribir la API key en logs.
- Al crear venta: POST /codi/qr con amount, concept ("Rosas Eternas #123"), expiration, numRef y metadata con id de venta. Guardar codi_qr_id; devolver qrString y vencimiento.
- QR imprimible: mismo cobro con expiration 0 para un arreglo. Probar con $0.01 si un mismo QR admite varios pagos antes de imprimir nada.
- GET /api/sales/:id, GET /api/sales con filtros (fecha, estatus, canal), POST /api/sales/:id/cancel, export CSV con columnas de José.
### Anticipos y saldos
- POST /api/sales con payment_plan: full o deposit con deposit_amount (0 < x < total). Anticipo exige cliente (nombre, teléfono 10 dígitos), crear o reutilizar por teléfono.
- Cada cobro (anticipo, saldo, total) es fila en payments: tipo, monto, estado (pending, paid, expired), codi_qr_id, método. numRef sigue siendo id de venta; cobro identificado con metadata (saleId, paymentId) y codi_qr_id.
- POST /api/sales/:id/payments: nuevo cobro por el saldo (o menor), con QR o push (POST /codi/pn con teléfono). Rechazar montos mayores al saldo.
- Estado de pago: pending, partial, paid. Devolver siempre total, amount_paid y balance.
- Pago que rebasa saldo (mismo QR pagado dos veces): marcar venta "revisar" y no sumar de más.
- GET /api/customers/balances?status=pending|settled; GET /api/customers/:id con ventas y pagos; filtro payment_status en GET /api/sales.
- Stock se descuenta al primer pago (anticipo o total). Definir con Miguel si regresa al cancelar.
- Cancelar venta con anticipo: cancelled con nota; devolución fuera del sistema.
- Opcional: pago manual (efectivo/transferencia) marcado method=manual.
- Pruebas: anticipo + saldo = total, pago de más, dos parciales, webhook duplicado, cancelación.
### Webhook y alertas
- POST /api/webhooks/pey: cuerpo crudo (request.get_data(as_text=True)), validar firma con standardwebhooks, responder 200 rápido.
- Idempotencia: header webhook-id en tabla con valor único.
- codi.qr.payment_received: buscar venta por metadata o numRef, validar monto contra el cobro generado, marcar cobro pagado, actualizar abonado (partial/paid), guardar transactionId, trackingKey, datePaid; si es primer pago, descontar stock en transacción con bloqueo de filas. Monto no coincide → revisar.
- Conciliación: APScheduler en el mismo servicio (1 worker) cada 2–3 min consulta GET /transaction/api-key, marca pagados los pendientes que aparezcan y vence expirados.
- Alerta en vivo: SSE o polling rápido (coordinar con Leonardo).
### Tienda (al final)
- GET /api/shop/products público (activos y con stock), POST /api/shop/orders crea pedido y QR, opción push.
- Estado del pedido con token imposible de adivinar. Rate limit, validar teléfono, no exponer datos de otros.
### Seguridad y calidad
- Validar entradas, límites de tamaño, sin SQL crudo, CORS cerrado (mismo origen), cabeceras de seguridad.
- pytest: IVA, creación de venta, webhook firmado de prueba, idempotencia, venta con monto distinto. Después prueba real de $0.01.
- Documentar endpoints (tabla u OpenAPI) para Leonardo.

## Lo que hace Ernesto (BD) que afecta a David
- Tablas: users, products, sales, sale_items, payments, webhook_events, customers.
- NUMERIC(12,2), tasa de IVA por renglón, copia de nombre y precio en sale_items, estados fijos (pending, paid, cancelled, expired, revisar), fechas UTC, is_active.
- sale id entero máx 7 dígitos (numRef).
- customers: nombre, teléfono 10 dígitos único, notas; sales.customer_id obligatorio con anticipo.
- payments: kind (deposit, balance, full), amount, status (pending, paid, expired), codi_qr_id, pey_transaction_id, paid_at, method (codi, manual).
- sales: amount_paid, balance, payment_status (pending, partial, paid), settled_at — decidir con David si se guardan o se calculan con vista.
- Vista SQL de saldos por cliente. CSV contable por pago recibido.
- Índices: sales(status, created_at), payments(pey_transaction_id) único, webhook_events(webhook_id) único, products(is_active, name).
- Contrato de endpoints lo escriben Ernesto, David y Leonardo juntos.

## José ya entregó (archivos en esta carpeta)
- storage.py (upload_image / delete_image / ImageValidationError / get_client / load_dotenv), README_imagenes.md, test_storage_local.py, probar_r2.py. Variables R2_*.
