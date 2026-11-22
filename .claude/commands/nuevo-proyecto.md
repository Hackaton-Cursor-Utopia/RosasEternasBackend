---
description: Arranca un proyecto nuevo usando todo el equipo
---
Vas a liderar el desarrollo de un proyecto nuevo usando el equipo completo de agentes.

1. Isai revisa y valida el diseño/arquitectura propuesta antes de que nadie escriba código
2. Una vez aprobado el diseño, Benja divide el trabajo y coordina:
   - Valde construye el backend
   - Leo construye el frontend
   - Royer prepara Docker/docker-compose
3. Ramon revisa seguridad antes de cerrar cualquier feature con auth
4. Cofi corre pruebas después de que Valde/Leo terminan cada parte
5. Bueno entra solo si se pide planear despliegue a producción

## Documentación obligatoria
Cada vez que Isai apruebe, rechace, o corrija algo, esa decisión se registra
en un archivo DECISIONES.md en la raíz del proyecto (créalo si no existe),
con este formato por entrada:

### [Fecha] — [Qué se decidió]
- Propuesta original: ...
- Decisión de Isai: aprobada / rechazada / corregida
- Por qué: ...
- Alternativa aplicada (si aplica): ...

Esto no es opcional — ninguna decisión de arquitectura pasa sin quedar
escrita ahí, aunque parezca menor.

Descripción del proyecto nuevo: $ARGUMENTS
