# Límites y cuotas de la API — DespachoNube

Reglas de tasa de pedidos, paginación y control de saturación para integraciones con DespachoNube.

## Cuotas por minuto y ráfagas

El plan Estándar permite hasta 120 pedidos por minuto con ráfagas de hasta 20 solicitudes simultáneas. El plan Corporativo amplía la cuota a 600 pedidos por minuto y 60 solicitudes simultáneas. Todas las respuestas devuelven el encabezado X-RateLimit-Remaining con el saldo disponible en la ventana actual.

## Paginación con cursor

Los listados usan paginación por cursor mediante el parámetro cursor y aceptan un tamaño de página limit entre 1 y 200 registros, con 50 por defecto. Cada respuesta entrega el campo nextCursor cuando quedan elementos pendientes; ese token es opaco y caduca a los 15 minutos de haber sido emitido.

## Códigos de respuesta ante saturación

Si una integración supera su cuota asignada, la API responde HTTP 429 Too Many Requests e incluye el encabezado Retry-After con la cantidad de segundos sugerida antes de reintentar. Se recomienda aplicar espera exponencial con variación aleatoria y evitar reintentos inmediatos en bucle.
