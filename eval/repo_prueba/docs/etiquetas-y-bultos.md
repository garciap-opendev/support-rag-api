# Etiquetas y bultos — DespachoNube

Especificaciones de impresión de rótulos y restricciones físicas para despachar paquetes.

## Formatos de etiqueta térmica

El servicio genera rótulos en formato ZPL a 203 dpi para impresoras térmicas y en PDF tamaño A6 para impresoras láser. La medida estándar es 100 por 150 milímetros e incluye un código de barras Code 128 con el número de seguimiento del bulto. No se recomienda escalar el archivo al imprimir para no deformar la lectura óptica.

## Límites de peso y volumen

Cada bulto admite un peso máximo de 30 kg y un lado mayor de hasta 120 cm. La suma de largo, ancho y alto no puede superar los 220 cm por paquete. Cuando el volumen excede el peso real, la tarifa se calcula por peso volumétrico dividiendo largo por ancho por alto en centímetros sobre 4000.

## Reimpresión y anulación de guías

Una guía ya generada puede reimprimirse sin cargo hasta 72 horas después de su emisión desde el detalle del envío. La anulación solo está habilitada mientras el paquete figure en estado pendiente de retiro; una vez escaneado por el correo en sucursal o domicilio, la guía queda bloqueada.
