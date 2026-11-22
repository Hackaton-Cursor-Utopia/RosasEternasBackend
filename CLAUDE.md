# Rosas Eternas — CoDi

## Qué es el proyecto
Sistema de ventas y cobro con CoDi (API de pey) para Rosas Eternas, negocio real de arreglos florales de tela de Miguel Ángel (~3 pedidos/semana por WhatsApp y Facebook). Hackatón pey/Banxico: postulación **10 dic 2026 23:59 CDMX**, entrega **12 dic 2026 23:59 CDMX**. Lo que más pesa en la evaluación es que el cobro CoDi funcione de verdad en producción.

Incluye: inventario, punto de venta, cobro con QR CoDi, QR imprimible para cobrar sin internet, alerta automática al recibir pago, anticipos y saldos de clientes, historial con export CSV, y una tienda en línea sencilla al final.

## Equipo y mi alcance
- **José** — R2 (storage de imágenes), despliegue, contabilidad, coordinación.
- **Miguel** — dueño del negocio, cuentas de pey.
- **Leonardo** — frontend (React + Vite, PWA).
- **David (yo)** — lógica de negocio: **backend Flask** y apoyo en vistas.
- **Ernesto** — base de datos, diagrama ER, puente entre vistas y lógica.

Mi responsabilidad es el backend: **Flask + SQLAlchemy + Alembic + PostgreSQL**. El frontend React+Vite es de Leonardo y la base de datos la modela Ernesto; yo coordino con ambos pero no construyo esas partes.

Stack completo: React + Vite (PWA), Flask, PostgreSQL, Cloudflare R2 (fotos), Render (staging y producción). Un solo Dockerfile en dos etapas (compila React, arma Flask con gunicorn a 1 worker y varios hilos).

## Reglas de oro
- **Precios y totales siempre se recalculan en el servidor.** Nunca se confía en lo que manda el cliente.
- **Dinero con `Decimal` en Python y `NUMERIC(12,2)` en la base de datos. Nunca `float`.**
- **Secretos solo en variables de entorno** (Render/local `.env`), **nunca en git**. El `.env` está en `.gitignore`.
- **Pruebas de cobro real solo con $0.01.**
- **Cambios de base de datos o de endpoints se avisan en Notion y necesitan visto bueno de Ernesto, David y Leonardo** antes de implementarse como definitivos.
- **Ramas:** `main` (producción), `staging`, `feature/nombre` con PR y revisión. Nada se mergea directo a `main`.

## Fuente de verdad
- El diseño del backend vive en [docs/DISENO_BACKEND_DAVID.md](docs/DISENO_BACKEND_DAVID.md) (borrador de David, pendiente de revisión de Isai y del equipo).
- Las decisiones de arquitectura, aprobadas o propuestas, están en [DECISIONES.md](DECISIONES.md). Isai registra ahí cada decisión nueva.
- Todo lo marcado **"⚠ A CONFIRMAR CON DOCS DE PEY"** en el diseño es un supuesto sin documentación oficial: no se programa como definitivo hasta confirmarlo (el diseño deja un solo lugar para ajustar — `pey_client.py` o `PaymentNotice` — cuando se confirme).

## Forma de trabajar
- Primero se cierra el diseño, luego se construye. **Yo aviso cuando pasamos a construir.** Hasta entonces, no se escribe código de implementación del backend.
- No preguntes "¿seguimos?" en cada paso; avanza según lo acordado y reporta al final o si algo bloquea de verdad.
- Los cambios de BD/endpoints se documentan y se espera el visto bueno antes de tratarlos como cerrados.

## Hitos (fuente: docs/contexto/NOTION_proyecto.md)
1. **16–22 nov:** cuentas listas, contrato de endpoints y diagrama ER aprobados, esqueleto en staging, primera prueba de $0.01.
2. **23–29 nov:** login e inventario completos (imagen e IVA automático) y pantallas POS con datos de prueba.
3. **30 nov–6 dic:** venta, cobro CoDi, anticipos y saldos, webhook, alerta, historial y QR imprimible en producción con ventas reales.
4. **7–12 dic:** tienda en línea, pulido, video, postulación y entrega.
