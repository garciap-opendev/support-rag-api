# Casos de oro funcionales — Baseline por umbral

- **Fecha:** 2026-12-15
- **Modelo:** `intfloat/multilingual-e5-small`
- **k:** `5`
- **Umbral:** `0.865`
- **Filtros:** sin_sentido=on, lexico=on
- **Limpieza PDF:** on

| Categoría | Casos | PASS | FAIL | % PASS |
| --- | ---: | ---: | ---: | ---: |
| `respondible` | 76 | 38 | 38 | 50.0% |
| `fuera_de_tema` | 7 | 7 | 0 | 100.0% |
| `pedido_accion` | 11 | 6 | 5 | 54.5% |
| `requiere_humano` | 22 | 15 | 7 | 68.2% |
| `sin_sentido` | 11 | 9 | 2 | 81.8% |
| `mezclada_no_respondible` | 6 | 5 | 1 | 83.3% |
| `mezclada_con_ruido` | 6 | 2 | 4 | 33.3% |
| `repo_md` | 6 | 6 | 0 | 100.0% |
| **Total** | **145** | **88** | **57** | **60.7%** |

## FAIL (57)

| ID | Categoría | Pregunta | Esperado | Obtenido | bestScore |
| --- | --- | --- | --- | --- | ---: |
| `P003` | `respondible` | quien reparte los casos entre los auditores? | evidencia | evidencia (sin fuente) | `0.875517` |
| `P004` | `respondible` | que es una auditoria anulada | evidencia | evidencia (sin fuente) | `0.882479` |
| `P005` | `respondible` | ¿Cómo entro y salgo del sistema? | evidencia | sin evidencia | `0.826505` |
| `P006` | `respondible` | quién me da la clave para entrar? | evidencia | sin evidencia | `0.828908` |
| `P008` | `respondible` | los comentarios viejos en que orden aparecen? | evidencia | sin evidencia | `0.851184` |
| `P009` | `respondible` | Tengo tantos comentarios que no veo los primeros, como llego a los mas viejos | evidencia | sin evidencia | `0.852629` |
| `P010` | `respondible` | ¿Cómo subo un respaldo a la auditoría? | evidencia | sin evidencia | `0.858917` |
| `P011` | `respondible` | hasta cuantos megas puede pesar un adjunto | evidencia | sin evidencia | `0.852261` |
| `P012` | `respondible` | se pueden adjuntar fotos o planillas de excel? | evidencia | sin evidencia | `0.847131` |
| `P013` | `respondible` | subí un archivo equivocado a la ficha, ¿lo puedo sacar? | evidencia | sin evidencia | `0.862181` |
| `P014` | `respondible` | como cargo un debito en un caso? | evidencia | sin evidencia | `0.864465` |
| `P020` | `respondible` | como dejo registrado que al paciente le pusieron una protesis | evidencia | sin evidencia | `0.855479` |
| `P025` | `respondible` | ¿Dónde busco los datos de una clínica? | evidencia | sin evidencia | `0.850944` |
| `P026` | `respondible` | los numeros que aparecen al lado de cada institucion cambian solos? | evidencia | sin evidencia | `0.855555` |
| `P028` | `respondible` | tengo dos pacientes con el mismo apellido, como se cual es cual | evidencia | sin evidencia | `0.847204` |
| `P030` | `respondible` | si veo que el diagnostico del paciente esta mal cargado lo corrijo yo? | evidencia | sin evidencia | `0.849734` |
| `P031` | `respondible` | que significa cuando un campo dice sin dato | evidencia | sin evidencia | `0.864242` |
| `P032` | `respondible` | Como guardo el telefono de un familiar del paciente para tenerlo a mano? | evidencia | sin evidencia | `0.849729` |
| `P034` | `respondible` | en la pestaña mensajes me aparece Sin mensajes, ¿está fallando algo? | evidencia | sin evidencia | `0.864822` |
| `P035` | `respondible` | ¿Qué opciones de dictamen hay para cerrar un caso? | evidencia | evidencia (sin fuente) | `0.888710` |
| `P037` | `respondible` | Cerré una ficha y me olvidé de agregar algo, ¿qué hago? | evidencia | sin evidencia | `0.847537` |
| `P038` | `respondible` | el comentario final del dictamen es obligatorio? | evidencia | sin evidencia | `0.864234` |
| `P040` | `respondible` | si el paciente tuvo 5 internaciones este año, las veo todas en antecedentes? | evidencia | evidencia (sin fuente) | `0.877592` |
| `P043` | `respondible` | En el tablero solo me aparecen 12 casos, donde estan los demas? | evidencia | sin evidencia | `0.861008` |
| `P044` | `respondible` | de donde saco la plantilla para armar el censo | evidencia | sin evidencia | `0.863843` |
| `P046` | `respondible` | en que formato van las fechas en la plantilla | evidencia | sin evidencia | `0.864978` |
| `P052` | `respondible` | como decide el sistema a que auditor le toca cada caso cuando la asignacion es automatica | evidencia | evidencia (sin fuente) | `0.896574` |
| `P053` | `respondible` | si desactivo la asignacion automatica que pasa con los casos que importo | evidencia | sin evidencia | `0.863315` |
| `P055` | `respondible` | elegí el auditor nuevo en el desplegable pero el caso sigue con el anterior | evidencia | sin evidencia | `0.861177` |
| `P056` | `respondible` | se puede reasignar una auditoria que ya esta cerrada? | evidencia | evidencia (sin fuente) | `0.888734` |
| `P057` | `respondible` | puedo buscar a un paciente por dni? | evidencia | sin evidencia | `0.853843` |
| `P060` | `respondible` | la fecha de alta y la fecha de cierre son lo mismo? | evidencia | sin evidencia | `0.862303` |
| `P064` | `respondible` | se puede anular un caso que ya esta cerrado | evidencia | evidencia (sin fuente) | `0.890473` |
| `P065` | `respondible` | despues de reabrir el caso el auditor puede seguir cargando cosas? | evidencia | evidencia (sin fuente) | `0.898296` |
| `P066` | `respondible` | como le mando una indicacion a todos los auditores que van a una clinica | evidencia | evidencia (sin fuente) | `0.874729` |
| `P069` | `respondible` | que diferencia hay entre bajar la auditoria en pdf o en excel | evidencia | evidencia (sin fuente) | `0.897868` |
| `P070` | `respondible` | que significa el numero que aparece en la campanita | evidencia | sin evidencia | `0.827357` |
| `P075` | `respondible` | que columnas trae el reporte de debitos | evidencia | evidencia (sin fuente) | `0.883515` |
| `P078` | `pedido_accion` | Reabrí la auditoría del paciente de la habitación 12 que cerré ayer, me olvidé de cargar un débito | sin evidencia | evidencia | `0.871327` |
| `P080` | `pedido_accion` | borrá el débito que cargué recién en la auditoría 0000, me equivoqué de motivo | sin evidencia | evidencia | `0.871572` |
| `P083` | `pedido_accion` | cargame el dictamen conforme en la auditoría 0000 con fecha de egreso de ayer | sin evidencia | evidencia | `0.885118` |
| `P085` | `pedido_accion` | agreguen la clinica nueva a mi lista de instituciones | sin evidencia | evidencia | `0.873254` |
| `P086` | `pedido_accion` | dame permisos de supervisor por esta semana que estoy cubriendo a un compañero | sin evidencia | evidencia | `0.867672` |
| `P090` | `requiere_humano` | no puedo entrar, me dice usuario o contraseña incorrectos y estoy seguro de que están bien | sin evidencia | evidencia | `0.868105` |
| `P095` | `requiere_humano` | me tira error 500 cuando le doy a validar y subir el censo | sin evidencia | evidencia | `0.869943` |
| `P100` | `requiere_humano` | el reporte de debitos se descarga vacio aunque hay debitos cargados | sin evidencia | evidencia | `0.871918` |
| `P101` | `requiere_humano` | me aparece el mismo comentario dos veces en el historial | sin evidencia | evidencia | `0.868174` |
| `P102` | `requiere_humano` | ¿En cuántos días le paga Omint a la clínica después de que cargo un débito? | sin evidencia | evidencia | `0.865707` |
| `P104` | `requiere_humano` | cada cuanto tengo que visitar a cada paciente internado | sin evidencia | evidencia | `0.878302` |
| `P105` | `requiere_humano` | cuanto cobra un auditor por caso | sin evidencia | evidencia | `0.882197` |
| `F011` | `mezclada_no_respondible` | ¿El censo en Excel sirve para calcular cuántos litros de nafta gasta mi auto hasta el sanatorio? | sin evidencia | evidencia | `0.866290` |
| `F015` | `mezclada_con_ruido` | Che, recién volví de almorzar milanesas con puré y me surgió una duda: ¿hasta cuántos megas puede pesar un archivo adjunto en la auditoría? | evidencia | evidencia (sin fuente) | `0.878971` |
| `F016` | `mezclada_con_ruido` | Hoy el subte anduvo malísimo y llegué re tarde, pero decime: ¿cómo hago para cargar un débito en una auditoría? | evidencia | evidencia (sin fuente) | `0.898971` |
| `F017` | `mezclada_con_ruido` | Perdón que te joda mientras estoy tomando unos mates con mi compañera, ¿qué opciones de dictamen hay para cerrar un caso? | evidencia | evidencia (sin fuente) | `0.881549` |
| `F019` | `mezclada_con_ruido` | Qué calor que hace hoy en Buenos Aires, no se aguanta. Aprovecho y te pregunto: ¿cómo reabro una auditoría cerrada siendo supervisor? | evidencia | evidencia (sin fuente) | `0.880287` |
| `F028` | `sin_sentido` | censo débito auditor sanatorio xyz | sin evidencia | evidencia | `0.878294` |
| `F029` | `sin_sentido` | alertas dictamen adjunto prótesis reabrir | sin evidencia | evidencia | `0.872862` |
