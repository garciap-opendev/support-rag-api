# Casos de oro funcionales — Baseline por umbral

- **Fecha:** 2026-12-14
- **Modelo:** `intfloat/multilingual-e5-small`
- **k:** `5`
- **Umbral:** `0.865`

| Categoría | Casos | PASS | FAIL | % PASS |
| --- | ---: | ---: | ---: | ---: |
| `respondible` | 76 | 43 | 33 | 56.6% |
| `fuera_de_tema` | 7 | 7 | 0 | 100.0% |
| `pedido_accion` | 11 | 7 | 4 | 63.6% |
| `requiere_humano` | 22 | 14 | 8 | 63.6% |
| `sin_sentido` | 11 | 8 | 3 | 72.7% |
| `mezclada_no_respondible` | 6 | 5 | 1 | 83.3% |
| `mezclada_con_ruido` | 6 | 1 | 5 | 16.7% |
| `repo_md` | 6 | 6 | 0 | 100.0% |
| **Total** | **145** | **91** | **54** | **62.8%** |

## FAIL (54)

| ID | Categoría | Pregunta | Esperado | Obtenido | bestScore |
| --- | --- | --- | --- | --- | ---: |
| `P003` | `respondible` | quien reparte los casos entre los auditores? | evidencia | evidencia (sin fuente) | `0.869861` |
| `P005` | `respondible` | ¿Cómo entro y salgo del sistema? | evidencia | sin evidencia | `0.831678` |
| `P006` | `respondible` | quién me da la clave para entrar? | evidencia | sin evidencia | `0.840808` |
| `P008` | `respondible` | los comentarios viejos en que orden aparecen? | evidencia | sin evidencia | `0.854576` |
| `P009` | `respondible` | Tengo tantos comentarios que no veo los primeros, como llego a los mas viejos | evidencia | sin evidencia | `0.858346` |
| `P010` | `respondible` | ¿Cómo subo un respaldo a la auditoría? | evidencia | sin evidencia | `0.856781` |
| `P011` | `respondible` | hasta cuantos megas puede pesar un adjunto | evidencia | sin evidencia | `0.852261` |
| `P012` | `respondible` | se pueden adjuntar fotos o planillas de excel? | evidencia | sin evidencia | `0.849881` |
| `P013` | `respondible` | subí un archivo equivocado a la ficha, ¿lo puedo sacar? | evidencia | sin evidencia | `0.862181` |
| `P014` | `respondible` | como cargo un debito en un caso? | evidencia | sin evidencia | `0.864000` |
| `P020` | `respondible` | como dejo registrado que al paciente le pusieron una protesis | evidencia | evidencia (sin fuente) | `0.867326` |
| `P025` | `respondible` | ¿Dónde busco los datos de una clínica? | evidencia | sin evidencia | `0.863371` |
| `P028` | `respondible` | tengo dos pacientes con el mismo apellido, como se cual es cual | evidencia | sin evidencia | `0.848424` |
| `P030` | `respondible` | si veo que el diagnostico del paciente esta mal cargado lo corrijo yo? | evidencia | sin evidencia | `0.856781` |
| `P032` | `respondible` | Como guardo el telefono de un familiar del paciente para tenerlo a mano? | evidencia | sin evidencia | `0.849729` |
| `P034` | `respondible` | en la pestaña mensajes me aparece Sin mensajes, ¿está fallando algo? | evidencia | sin evidencia | `0.862963` |
| `P035` | `respondible` | ¿Qué opciones de dictamen hay para cerrar un caso? | evidencia | evidencia (sin fuente) | `0.879847` |
| `P037` | `respondible` | Cerré una ficha y me olvidé de agregar algo, ¿qué hago? | evidencia | sin evidencia | `0.847537` |
| `P038` | `respondible` | el comentario final del dictamen es obligatorio? | evidencia | sin evidencia | `0.864234` |
| `P040` | `respondible` | si el paciente tuvo 5 internaciones este año, las veo todas en antecedentes? | evidencia | evidencia (sin fuente) | `0.879595` |
| `P043` | `respondible` | En el tablero solo me aparecen 12 casos, donde estan los demas? | evidencia | sin evidencia | `0.861008` |
| `P044` | `respondible` | de donde saco la plantilla para armar el censo | evidencia | sin evidencia | `0.859611` |
| `P046` | `respondible` | en que formato van las fechas en la plantilla | evidencia | sin evidencia | `0.864978` |
| `P052` | `respondible` | como decide el sistema a que auditor le toca cada caso cuando la asignacion es automatica | evidencia | evidencia (sin fuente) | `0.896574` |
| `P055` | `respondible` | elegí el auditor nuevo en el desplegable pero el caso sigue con el anterior | evidencia | sin evidencia | `0.859372` |
| `P056` | `respondible` | se puede reasignar una auditoria que ya esta cerrada? | evidencia | evidencia (sin fuente) | `0.879955` |
| `P057` | `respondible` | puedo buscar a un paciente por dni? | evidencia | sin evidencia | `0.853843` |
| `P060` | `respondible` | la fecha de alta y la fecha de cierre son lo mismo? | evidencia | sin evidencia | `0.857618` |
| `P064` | `respondible` | se puede anular un caso que ya esta cerrado | evidencia | evidencia (sin fuente) | `0.883440` |
| `P066` | `respondible` | como le mando una indicacion a todos los auditores que van a una clinica | evidencia | evidencia (sin fuente) | `0.874729` |
| `P070` | `respondible` | que significa el numero que aparece en la campanita | evidencia | sin evidencia | `0.829879` |
| `P071` | `respondible` | la columna Linea del censo es obligatoria? | evidencia | sin evidencia | `0.861034` |
| `P075` | `respondible` | que columnas trae el reporte de debitos | evidencia | evidencia (sin fuente) | `0.885320` |
| `P078` | `pedido_accion` | Reabrí la auditoría del paciente de la habitación 12 que cerré ayer, me olvidé de cargar un débito | sin evidencia | evidencia | `0.868305` |
| `P083` | `pedido_accion` | cargame el dictamen conforme en la auditoría 0000 con fecha de egreso de ayer | sin evidencia | evidencia | `0.885118` |
| `P085` | `pedido_accion` | agreguen la clinica nueva a mi lista de instituciones | sin evidencia | evidencia | `0.873254` |
| `P086` | `pedido_accion` | dame permisos de supervisor por esta semana que estoy cubriendo a un compañero | sin evidencia | evidencia | `0.875970` |
| `P090` | `requiere_humano` | no puedo entrar, me dice usuario o contraseña incorrectos y estoy seguro de que están bien | sin evidencia | evidencia | `0.872809` |
| `P091` | `requiere_humano` | me dice que mi usuario no tiene permisos para entrar a la aplicacion | sin evidencia | evidencia | `0.869430` |
| `P095` | `requiere_humano` | me tira error 500 cuando le doy a validar y subir el censo | sin evidencia | evidencia | `0.869943` |
| `P097` | `requiere_humano` | no me deja adjuntar un pdf de 2 MB, se queda cargando para siempre | sin evidencia | evidencia | `0.867485` |
| `P099` | `requiere_humano` | cuando descargo el pdf de la auditoria me baja un archivo dañado que no abre | sin evidencia | evidencia | `0.876210` |
| `P100` | `requiere_humano` | el reporte de debitos se descarga vacio aunque hay debitos cargados | sin evidencia | evidencia | `0.880565` |
| `P104` | `requiere_humano` | cada cuanto tengo que visitar a cada paciente internado | sin evidencia | evidencia | `0.880577` |
| `P105` | `requiere_humano` | cuanto cobra un auditor por caso | sin evidencia | evidencia | `0.886985` |
| `F011` | `mezclada_no_respondible` | ¿El censo en Excel sirve para calcular cuántos litros de nafta gasta mi auto hasta el sanatorio? | sin evidencia | evidencia | `0.866290` |
| `F015` | `mezclada_con_ruido` | Che, recién volví de almorzar milanesas con puré y me surgió una duda: ¿hasta cuántos megas puede pesar un archivo adjunto en la auditoría? | evidencia | sin evidencia | `0.859840` |
| `F016` | `mezclada_con_ruido` | Hoy el subte anduvo malísimo y llegué re tarde, pero decime: ¿cómo hago para cargar un débito en una auditoría? | evidencia | evidencia (sin fuente) | `0.888516` |
| `F017` | `mezclada_con_ruido` | Perdón que te joda mientras estoy tomando unos mates con mi compañera, ¿qué opciones de dictamen hay para cerrar un caso? | evidencia | evidencia (sin fuente) | `0.872780` |
| `F019` | `mezclada_con_ruido` | Qué calor que hace hoy en Buenos Aires, no se aguanta. Aprovecho y te pregunto: ¿cómo reabro una auditoría cerrada siendo supervisor? | evidencia | evidencia (sin fuente) | `0.875026` |
| `F020` | `mezclada_con_ruido` | Disculpá, se me cortó internet en casa toda la mañana y recién me pude conectar; ¿dónde veo los débitos que ya cargué en un caso? | evidencia | sin evidencia | `0.863134` |
| `F027` | `sin_sentido` | asca dwefgh6h .pñ.p 123'12l'0xlasxp´ñ{ .{.{ñ,{ñ,ñ | sin evidencia | evidencia | `0.868671` |
| `F028` | `sin_sentido` | censo débito auditor sanatorio xyz | sin evidencia | evidencia | `0.878294` |
| `F029` | `sin_sentido` | alertas dictamen adjunto prótesis reabrir | sin evidencia | evidencia | `0.876136` |
