# Integración por webhooks — DespachoNube

Guía para recibir notificaciones automáticas de eventos de envío en sistemas externos.

## Eventos disponibles

DespachoNube envía notificaciones HTTP POST en formato JSON UTF-8 ante cambios de estado de un envío. Los eventos habilitados son `envio.creado`, `envio.despachado`, `envio.entregado` y `envio.devuelto`. Cada mensaje incluye `eventId`, `occurredAt` en formato ISO-8601 y el identificador de seguimiento `trackingCode`.

## Verificación de firma HMAC

Cada notificación incluye el header X-Despacho-Signature calculado con HMAC-SHA256 sobre el cuerpo crudo del pedido usando el secreto del webhook configurado en el panel. Para evitar ataques de repetición, el receptor debe descartar cualquier mensaje cuyo encabezado X-Despacho-Timestamp difiera en más de 5 minutos de la hora actual.

## Reintentos y pausa automática

Si el servidor no responde 2xx en 5 segundos, DespachoNube realiza hasta 5 reintentos con espera exponencial (1 minuto, 5 minutos, 15 minutos, 1 hora y 4 horas). Cuando un endpoint acumula 20 fallos consecutivos, el sistema lo pausa automáticamente y avisa al correo técnico configurado para su reactivación manual.
