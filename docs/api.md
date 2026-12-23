# Referencia de la API

Contrato completo de los endpoints HTTP, autenticación, códigos de error, logs y administración de clientes.

## Índice

- [Autenticación](#autenticación)
- [Salud y página de prueba](#salud-y-página-de-prueba)
- [Documentos](#documentos)
- [Consulta](#consulta)
- [Respuesta](#respuesta)
- [Chat](#chat)
- [Repositorios](#repositorios)
- [Códigos de error](#códigos-de-error)
- [Clientes](#clientes)

## Autenticación

Todos los endpoints bajo `/api/*` —salvo [`POST /api/login`](#post-apilogin), que es público porque emite el token— requieren un JWT en el header `Authorization`:

```http
Authorization: Bearer <token>
```

- **Algoritmo y clave:** `HS256` firmado con `JWT_SECRET` (rechaza `alg: none` y cualquier otro algoritmo).
- **Payload esperado:** `{"clienteId": "omint", "exp": <timestamp_unix>}` (`exp` y `clienteId` no vacío son obligatorios).
- **Aislamiento:** el `clienteId` sale únicamente del token (`app/api/cliente_actual.py`), ignorando cualquier `clienteId` en form, body o query. La API verifica que exista y esté activo en la tabla `clientes`; si no, responde `400 UNKNOWN_CLIENT`.
- **Orden de validación:** primero se valida el token y el cliente activo (`Depends(cliente_id_actual)`), y recién después el archivo o los campos del body. Así, un archivo de 13 MB o un JSON con campos inválidos sin token responde `401 TOKEN_MISSING`. Excepción: un body que no es JSON válido en endpoints JSON responde `422 VALIDATION_ERROR` incluso sin token, porque FastAPI parsea el cuerpo antes de ejecutar dependencias.

Para generar un token de prueba local, ver el paso 5 del [Inicio rápido](../README.md#inicio-rápido).

### Probar el token en JWT.io

1. Abrí [jwt.io](https://jwt.io/), pegá `$TOKEN` en **Encoded** y el valor de `JWT_SECRET` de `.env` en **Verify Signature** → debe mostrar **"Signature Verified"** y en **Payload** se ven `clienteId` y `exp`.
2. Modificá un carácter de la firma (tercer bloque después del segundo `.`) y enviá el token alterado en `Authorization: Bearer <token_alterado>` → responde `401 TOKEN_INVALID` con header `WWW-Authenticate: Bearer`.

### `POST /api/login`

Endpoint público (no requiere header `Authorization`). Valida usuario y contraseña contra la tabla `usuarios`, verifica que tanto el usuario como su cliente asociado en `clientes` estén activos, y emite el mismo JWT `HS256` (`{clienteId, exp}`) con vigencia `LOGIN_HORAS` (`8` horas por defecto).

#### Alta y administración de usuarios (CLI)

Los usuarios se administran desde consola con `app.scripts.crear_usuario` (pide la contraseña dos veces sin mostrarla en pantalla, exige al menos 8 caracteres y nunca imprime la clave ni el hash):

```powershell
# Crear un usuario nuevo asociado a un cliente activo
docker compose exec api python -m app.scripts.crear_usuario --usuario ana --cliente omint

# Cambiar la contraseña de un usuario existente y reactivarlo
docker compose exec api python -m app.scripts.crear_usuario --usuario ana --cliente omint --actualizar

# Desactivar un usuario existente (no pide contraseña)
docker compose exec api python -m app.scripts.crear_usuario --usuario ana --desactivar
```

#### Request

```json
{
  "usuario": "ana",
  "password": "<contraseña>"
}
```

- `usuario` *(obligatorio, string de 1 a 100 caracteres)*: se recorta con `strip()` y se busca en minúsculas.
- `password` *(obligatorio, string de 1 a 200 caracteres)*: contraseña del usuario (nunca se guarda en texto plano ni se registra en logs).
- Campos extra o tipos incompatibles → `422 VALIDATION_ERROR` (`extra="forbid"`).

Ejemplo en PowerShell:

```powershell
[IO.File]::WriteAllText("$PWD\login.json", '{"usuario": "ana", "password": "<contraseña>"}')
curl.exe -s -X POST -H "Content-Type: application/json" --data-binary "@login.json" http://localhost:8000/api/login
```

#### Response (`200 OK`)

```json
{
  "token": "<jwt>",
  "tipo": "Bearer",
  "expiraEn": 28800,
  "usuario": "ana",
  "clienteId": "omint"
}
```

- `token` (`string`): JWT `HS256` listo para enviar en `Authorization: Bearer <token>`.
- `tipo` (`"Bearer"`): esquema de autenticación.
- `expiraEn` (`int`): vigencia del token en segundos (`LOGIN_HORAS * 3600`).
- `usuario` (`string`): nombre de usuario normalizado en minúsculas.
- `clienteId` (`string`): identificador del cliente asociado al usuario.

#### Errores posibles

| Status | Código | Cuándo pasa |
| ---: | --- | --- |
| `401` | `LOGIN_INVALID` | Usuario inexistente, contraseña incorrecta, usuario inactivo o cliente inactivo. Devuelve siempre `"Usuario o contraseña incorrectos."` y verifica contra un hash señuelo si el usuario no existe para no filtrar existencia por tiempo de respuesta. |
| `405` | `METHOD_NOT_ALLOWED` | Método HTTP distinto de `POST`. |
| `422` | `VALIDATION_ERROR` | JSON mal formado, campos faltantes o vacíos, tipos inválidos, largos mayores a 100/200 caracteres o campos extra. |
| `500` | `INTERNAL_ERROR` | Error inesperado del servidor (sin detalle sensible al cliente). |

#### Log de login

Cada intento (`200` en `INFO`; `401` en `WARNING`) registra una sola línea en `app.api.login` con el nombre de usuario normalizado y recortado, sin incluir nunca la contraseña, el cuerpo de la solicitud ni el token:

```text
Login usuario=ana resultado=ok duracion_ms=142.35
```

## Salud y página de prueba

### `GET /health`

Endpoint público (sin autenticación). Ejecuta `SELECT 1` contra PostgreSQL y devuelve `200 OK`:

```json
{"status": "ok", "database": "connected"}
```

### `GET /ui`

Página HTML simple para probar `POST /api/query` y `POST /api/responder` lado a lado desde el navegador sin Postman (excluida del esquema OpenAPI). Habla únicamente con la API en el mismo origen, sin configuración de URL del agente ni CORS.

- **Deshabilitada por defecto:** con `UI_HABILITADA=false`, responde `404 NOT_FOUND`. Con `UI_HABILITADA=true`, responde `200 OK` con `Content-Type: text/html; charset=utf-8` sin requerir token para cargar el HTML. No habilitarla en producción.
- **Cómo habilitarla:** configurar `UI_HABILITADA=true` en `.env` y recrear el contenedor (`docker compose up -d --force-recreate api`); luego abrir `http://localhost:8000/ui`. Para obtener la respuesta redactada en la columna derecha, el servicio del agente tiene que estar levantado en la red interna (`docker compose up -d`).
- **Uso:** pegá un token generado como en el paso 5 del [Inicio rápido](../README.md#inicio-rápido), escribí la pregunta y elegí `k` (`20` por defecto, rango `1..20`). El token no se guarda en `localStorage`, `sessionStorage` ni cookies: vive solo en memoria mientras la página está abierta.
- **Flujo lado a lado (`POST /api/query` → `POST /api/responder`):** al pulsar **Consultar**, la página llama primero a `POST /api/query`. Si `/api/query` falla, muestra el error y no llama a `/api/responder`. Si responde `200 OK`, muestra de inmediato la columna izquierda y llama a `POST /api/responder` (en el mismo origen) con la misma pregunta, el mismo token `Bearer` y los `evidenceIds` devueltos por la API (incluso si `evidenceIds` viene vacío, caso en el que el agente responde sin invocar al LLM). La solicitud desde el navegador usa un timeout de 100 segundos (algo mayor que `AGENTE_TIMEOUT_SEGUNDOS=90` en la API); si `/api/responder` responde error (por ejemplo `503 AGENT_UNAVAILABLE` si el agente está apagado, `504 AGENT_TIMEOUT` o un error propagado del agente) o la API no responde, el error aparece solo en la columna derecha y la izquierda queda intacta.
- **Qué muestra:** dos columnas lado a lado (en pantallas angostas se apilan una debajo de la otra):
  - **Modelo 1 (API):** aviso de **Evidencia suficiente** o **Falta evidencia**, mejor score contra el umbral, motivo legible, sección de evidencia seleccionada (`evidence`, con cantidad de fragmentos y total de caracteres, o el motivo si queda vacía), tiempo en milisegundos y todas las fuentes revisadas (`results`) con página (`.pdf`, tanto en uploads como en repos de GitHub o GitLab) o sección (`.md`), marcando con **En evidencia** las que entraron a `evidence`.
  - **Sistema 2 (agente):** estado **Generando respuesta…** mientras espera; luego el texto de `answer`, la lista numerada de citas (`[n]` con archivo, página o ruta y repositorio), modelo, duración (`durationMs`) y fragmentos leídos sobre solicitados (`fragmentsRead` de `fragmentsRequested`). Cuando no se llama al modelo porque la evidencia no alcanza muestra *"No se llamó al modelo: la evidencia no alcanza."* Si `inventedCitations` trae números inexistentes, muestra una advertencia visible y los marca dentro del texto.

### `GET /plataforma`

Pantalla HTML de una sola página (HTML, CSS y JS puro sin frameworks ni CDNs externos, excluida del esquema OpenAPI) que simula la plataforma de soporte de un cliente con login y chat a pantalla completa.

- **Deshabilitada por defecto:** con `PLATAFORMA_HABILITADA=false`, responde `404 NOT_FOUND`. Con `PLATAFORMA_HABILITADA=true`, responde `200 OK` con `Content-Type: text/html; charset=utf-8`. No habilitarla en producción.
- **Cómo habilitarla:** configurar `PLATAFORMA_HABILITADA=true` en `.env`, recrear `api` (`docker compose up -d --force-recreate api`), crear al menos un usuario con `python -m app.scripts.crear_usuario` y abrir `http://localhost:8000/plataforma`.
- **Vista de login:** solicita usuario y contraseña contra [`POST /api/login`](#post-apilogin), muestra el mensaje devuelto por la API ante error sin indicar qué campo falló y guarda la sesión en `sessionStorage` (se elimina al cerrar la pestaña). Sin sesión válida no se muestra la vista de chat.
- **Vista de chat a pantalla completa:** muestra en el encabezado el usuario autenticado, el `clienteId` y los botones **Nueva conversación** y **Cerrar sesión**; alinea los mensajes del usuario a la derecha y las respuestas a la izquierda con indicador *escribiendo…*; y debajo de cada respuesta lista las **Fuentes** (archivo o `repo/path` y página o sección, sin puntajes ni fragmentos). Todo dato proveniente del usuario o del servidor se renderiza con `textContent`.
- **Historial y envío de mensajes:** guarda la conversación en `sessionStorage` y en cada turno envía `{message, history: [{role, content}, ...]}`. Con la constante interna `USAR_API_CHAT = false` responde en el navegador con una respuesta simulada y una fuente de ejemplo indicando cuántos mensajes de historial recibió; en `true` llama a `POST /api/chat` enviando `Authorization: Bearer <token>`.
- **Vencimiento de sesión:** si el claim `exp` del JWT ya venció en el navegador o una llamada HTTP responde `401` (`TOKEN_EXPIRED`, `TOKEN_INVALID` o `TOKEN_MISSING`), borra `sessionStorage` y vuelve al login mostrando *"Su sesión venció. Vuelva a ingresar."*

## Documentos

`POST /api/documents` y `PUT /api/documents/{id}` aceptan archivos `.pdf` y `.md` enviados como `multipart/form-data` en el campo `file`. El tipo se decide por extensión (sin distinguir mayúsculas) y se confirma por contenido (`%PDF-` o UTF-8 válido sin bytes nulos), ignorando `Content-Type`.

### `POST /api/documents`

Ingesta un documento para el cliente autenticado de forma idempotente por hash SHA-256 (entre uploads del mismo cliente).

```powershell
curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/chico.pdf" http://localhost:8000/api/documents
```

- **201 Created (documento nuevo):**

```json
{
  "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
  "chunksCount": 1,
  "alreadyIndexed": false,
  "message": "Documento indexado correctamente."
}
```

- **200 OK (documento ya indexado):** si el mismo contenido (SHA-256) ya está indexado como upload del cliente, no se reprocesa y devuelve `warning` indicando cómo actualizarlo con `PUT`:

```json
{
  "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
  "chunksCount": 1,
  "alreadyIndexed": true,
  "message": "El documento ya estaba indexado para este cliente.",
  "warning": "El documento no se volvió a procesar porque su contenido ya estaba indexado. Si querés actualizarlo con una nueva versión, usá PUT /api/documents/b5289814-1579-4517-a029-3f3ba51fb6f4 adjuntando el archivo nuevo en 'file'."
}
```

- **Errores posibles:** `401` (`TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED`), `400` (`UNKNOWN_CLIENT`, `BAD_REQUEST`, `EMPTY_FILE`, `UNSUPPORTED_FILE_TYPE`, `INVALID_PDF`, `INVALID_MD`, `PDF_WITHOUT_TEXT`), `413 FILE_TOO_LARGE`, `422 VALIDATION_ERROR`, `500 INTERNAL_ERROR`.

### `GET /api/documents`

Devuelve los documentos del cliente autenticado del más nuevo al más viejo (`created_at DESC`), sin texto completo ni embeddings. Si no tiene documentos, devuelve `[]`.

```powershell
curl.exe -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/documents
```

```json
[
  {
    "id": "b5289814-1579-4517-a029-3f3ba51fb6f4",
    "filename": "chico.pdf",
    "fileHash": "sha256-del-archivo",
    "source": "upload",
    "repo": null,
    "path": null,
    "commitSha": null,
    "chunksCount": 1,
    "createdAt": "2026-12-15T12:00:00Z"
  }
]
```

En documentos sincronizados desde GitHub o GitLab, `source` vale `"github"` o `"gitlab"` y `repo`, `path` y `commitSha` vienen poblados.

### `PUT /api/documents/{id}`

Reemplaza el contenido de un documento existente del cliente manteniendo su `documentId`. Recalcula texto, fragmentos y embeddings antes de escribir y actualiza metadatos y chunks en una transacción atómica (`SELECT ... FOR UPDATE`).

```powershell
curl.exe -si -X PUT -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/chico.pdf" "http://localhost:8000/api/documents/$ID"
```

- **200 OK (`updated: true`):**

```json
{
  "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
  "chunksCount": 4,
  "updated": true,
  "message": "Documento actualizado correctamente."
}
```

- **200 OK (`updated: false`):** el archivo tiene el mismo SHA-256 que el ya indexado para ese documento; no se reprocesa:

```json
{
  "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
  "chunksCount": 4,
  "updated": false,
  "message": "El archivo enviado es idéntico al ya indexado; no se realizaron cambios."
}
```

- **Errores posibles:** `404 DOCUMENT_NOT_FOUND` (no existe o es de otro cliente, sin revelarlo), `409 DUPLICATE_DOCUMENT` (el contenido ya está indexado en otro upload del mismo cliente), `400 BAD_REQUEST` si se omite el campo `file` (`"Debe adjuntar un archivo .pdf o .md."`), y las mismas validaciones de token (`401`), cliente (`400 UNKNOWN_CLIENT`), UUID (`422`) y archivo (`400`/`413`/`500`) que `POST /api/documents`.

### `DELETE /api/documents/{id}`

Borra el documento del cliente autenticado y sus fragmentos. Responde **204 No Content** sin cuerpo.

```powershell
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/documents/$ID"
```

- **404 `DOCUMENT_NOT_FOUND`:** no existe o pertenece a otro cliente (sin revelar existencia).
- **422 `VALIDATION_ERROR`:** `id` no es un UUID válido.
- Luego de borrarlo, volver a subir el mismo archivo responde `201 Created`.

### Re-procesar un PDF ya cargado

Como el `file_hash` (SHA-256) se calcula sobre los bytes del archivo original, volver a enviar el mismo PDF por `POST /api/documents` (`alreadyIndexed: true`) o por `PUT /api/documents/{id}` (`updated: false`) no lo vuelve a procesar. Para re-extraer, re-fragmentar y re-calcular embeddings (por ejemplo, después de habilitar la limpieza de pies repetidos en PDF), hay que **borrarlo y volver a subirlo**:

- Al borrar y volver a subir el PDF **cambia su `documentId`** (y durante el breve lapso entre ambos pedidos no aparece en búsquedas).
- **No hace falta** para archivos `.md` (subidos o sincronizados desde repositorios): la limpieza de encabezados y pies repetidos aplica solo a PDFs.

**Paso a paso en PowerShell:**

```powershell
# 1. Listar documentos del cliente y ubicar el id del PDF
curl.exe -s -H "Authorization: Bearer <token>" "<baseUrl>/api/documents"

# 2. Borrar el documento y sus fragmentos (responde 204 No Content)
curl.exe -si -X DELETE -H "Authorization: Bearer <token>" "<baseUrl>/api/documents/<id>"

# 3. Volver a subir el mismo PDF (responde 201 Created con un nuevo documentId)
curl.exe -si -H "Authorization: Bearer <token>" -F "file=@C:\ruta\manuales\documento.pdf" "<baseUrl>/api/documents"
```

**Paso a paso en Postman:**

1. Ejecutá `GET <baseUrl>/api/documents` con `Authorization: Bearer <token>` y copiá el `id` del PDF.
2. Ejecutá `DELETE <baseUrl>/api/documents/<id>` y verificá `204 No Content`.
3. Ejecutá `POST <baseUrl>/api/documents` adjuntando el PDF en `form-data` (`file`) y verificá `201 Created` con el nuevo `documentId`.

### Logs de ingesta

Cada solicitud a `POST /api/documents` o `PUT /api/documents/{id}` (éxito o error) emite una línea estructurada en `app.api.documents`, sin tokens ni contenido del archivo:

```text
Ingesta POST /api/documents clienteId=omint archivo=chico.pdf fragmentos=1 estado=nuevo codigo=201 duracion_ms=42.15
```

Estados posibles: `nuevo`, `duplicado`, `actualizado`, `sin_cambios`, `error`.

## Consulta

### `POST /api/query`

Busca los fragmentos más similares en los documentos del cliente autenticado, decide si la evidencia recuperada alcanza y devuelve tanto los candidatos revisados (`results`) como la evidencia filtrada (`evidence`). Es `POST` (y no `GET`) para evitar que el texto de la pregunta aparezca en URLs, proxies y logs de acceso.

#### Request

```json
{
  "question": "¿Cómo reinicio el equipo?"
}
```

- `question` *(obligatorio, string)*: se recorta con `strip()`. Vacío o tipo inválido → `422 VALIDATION_ERROR`. Largo mayor a `MAX_QUERY_CHARS` (`1000` por defecto) → `400 QUERY_TOO_LONG`.
- `k` *(opcional, entero estricto `1..20`, default `20`)*: cantidad máxima de fragmentos candidatos a recuperar. Fuera de rango, decimal, string o booleano → `422 VALIDATION_ERROR`.
- `repos` *(opcional, `list[str] | null`, entre `1` y `10` elementos)*: si se omite o es `null`, busca en toda la documentación del cliente (uploads y repos); si se envía una lista, restringe la búsqueda únicamente a esos repositorios de GitHub o GitLab (**excluye uploads**) y devuelve los nombres exactos configurados en `REPOS_POR_CLIENTE`.
- Campos extra en el body → `422 VALIDATION_ERROR` (`extra="forbid"`).

Ejemplo en PowerShell (UTF-8 sin BOM para preservar tildes) y variante filtrando por repositorio:

```powershell
[IO.File]::WriteAllText("$PWD\consulta.json", '{"question": "¿Cómo reinicio el equipo?"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@consulta.json" http://localhost:8000/api/query

[IO.File]::WriteAllText("$PWD\consulta-repo.json", '{"question": "¿Cómo reinicio el equipo?", "repos": ["owner/nombre"]}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@consulta-repo.json" http://localhost:8000/api/query
```

#### Response (`200 OK`)

Respuesta real medida con `postman/archivos/chico.pdf` indexado y `intfloat/multilingual-e5-small`:

```json
{
  "question": "¿Cómo reinicio el equipo?",
  "k": 20,
  "repos": null,
  "sufficientEvidence": true,
  "bestScore": 0.8967,
  "threshold": 0.865,
  "reason": "score_suficiente",
  "message": "Se encontró evidencia suficiente en la documentación.",
  "resultsCount": 1,
  "results": [
    {
      "content": "Manual de soporte de prueba (support-rag-api). Para reiniciar el equipo mantenga presionado el boton de encendido diez segundos. Si el problema persiste, contacte a la mesa de ayuda.",
      "score": 0.8967,
      "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
      "filename": "chico.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 1,
      "chunkIndex": 0,
      "chunkId": "7f526df8-df1d-4c85-8a49-61f0aa287d63"
    }
  ],
  "evidenceCount": 1,
  "evidence": [
    {
      "content": "Manual de soporte de prueba (support-rag-api). Para reiniciar el equipo mantenga presionado el boton de encendido diez segundos. Si el problema persiste, contacte a la mesa de ayuda.",
      "score": 0.8967,
      "documentId": "b5289814-1579-4517-a029-3f3ba51fb6f4",
      "filename": "chico.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 1,
      "chunkIndex": 0,
      "chunkId": "7f526df8-df1d-4c85-8a49-61f0aa287d63"
    }
  ],
  "evidenceIds": [
    "7f526df8-df1d-4c85-8a49-61f0aa287d63"
  ]
}
```

**Campos de la respuesta:**

- `question` (`string`): pregunta normalizada (`strip()`).
- `k` (`int`): cantidad máxima de candidatos solicitada (`1..20`, default `20`).
- `repos` (`list[str] | null`): lista de repositorios filtrados con sus nombres exactos configurados, o `null` si buscó en toda la documentación del cliente.
- `sufficientEvidence` (`bool`): decisión final del evaluador (`EVIDENCIA_BACKEND`) tras aplicar los filtros deterministas activos.
- `bestScore` (`float | null`): mayor `score` redondeado a 4 decimales (`null` sin resultados). La comparación contra `threshold` usa el valor sin redondear, por lo que en el borde `bestScore` redondeado puede mostrarse igual al umbral aun con `sufficientEvidence: false`.
- `threshold` (`float | null`): `UMBRAL_EVIDENCIA` (`0.865` por defecto), o `null` si `EVIDENCIA_BACKEND=desactivado`.
- `reason` (`string`) y `message` (`string`): motivo de la decisión y texto para mostrar (ver tabla siguiente).
- `resultsCount` (`int`) y `results` (`list`): todos los candidatos recuperados ordenados de mayor a menor `score` (también cuando falta evidencia).
- `evidenceCount` (`int`) y `evidence` (`list`): subconjunto filtrado de `results` listo para el paso de generación de respuestas (ver reglas de filtrado en [busqueda-y-evidencia.md](busqueda-y-evidencia.md#selección-de-evidencia)). Si `sufficientEvidence` es `false`, `evidence` siempre es `[]` y `evidenceCount` es `0`.
- `evidenceIds` (`list[UUID]`): lista de `chunkId` de los fragmentos de `evidence` en el mismo orden (`[]` si `sufficientEvidence` es `false`), para identificar cada fragmento seleccionado y leerlo después por id sin reenviar el contenido. Para generar una respuesta redactada con citas a partir de estos IDs, usá [`POST /api/responder`](#post-apiresponder) (o consultá el servicio agente directamente en el puerto `8001` para pruebas locales; ver [agente.md](agente.md)).

**Campos de cada fragmento en `results` y `evidence`:**

| Campo | Tipo | Detalle |
| --- | --- | --- |
| `content` | `string` | Texto del fragmento recuperado. |
| `score` | `float` | Similitud coseno (`1 - distancia`), redondeada a 4 decimales. |
| `documentId` | `UUID` | Identificador del documento origen. |
| `filename` | `string` | Nombre del archivo. |
| `source` | `string` | `"upload"`, `"github"` o `"gitlab"`. |
| `repo` | `string \| null` | `owner/nombre` (GitHub) o `grupo/.../proyecto` (GitLab) en documentos de repositorios (`null` en uploads). |
| `path` | `string \| null` | Ruta dentro del repositorio en documentos de GitHub o GitLab (`null` en uploads). |
| `page` | `int \| null` | Número de página en `.pdf` o número de sección `##` en `.md` (desde `1`), tanto en uploads manuales como en resultados de repositorios (`source: "github"` o `"gitlab"`). |
| `chunkIndex` | `int` | Índice secuencial del fragmento dentro del documento (desde `0`). |
| `chunkId` | `UUID` | Identificador único del fragmento en la base para leerlo después por id sin reenviar el contenido. |

**Tabla de motivos (`reason`):**

| `reason` | `sufficientEvidence` | `message` | Cuándo pasa |
| --- | :---: | --- | --- |
| `score_suficiente` | `true` | `"Se encontró evidencia suficiente en la documentación."` | `EVIDENCIA_BACKEND=umbral`, `bestScore >= threshold` y pasa los filtros activos. |
| `evaluacion_desactivada` | `true` | `"Se encontró evidencia suficiente en la documentación."` | `EVIDENCIA_BACKEND=desactivado` y hay al menos un fragmento recuperado. |
| `score_bajo_umbral` | `false` | `"No se encontró evidencia suficiente en la documentación para responder la pregunta."` | `EVIDENCIA_BACKEND=umbral` y `bestScore < threshold` (los filtros deterministas no se ejecutan). |
| `pregunta_sin_sentido` | `false` | `"La pregunta no tiene texto reconocible para buscar en la documentación."` | `bestScore >= threshold`, pero `FILTRO_SIN_SENTIDO=true` detecta texto sin palabras/códigos reconocibles o exceso de tokens basura. |
| `sin_coincidencia_lexica` | `false` | `"No se encontró evidencia suficiente en la documentación para responder la pregunta."` | `bestScore >= threshold`, pero `FILTRO_LEXICO=true` no encuentra términos en común entre la pregunta y los fragmentos candidatos (`score >= EVIDENCIA_SCORE_MINIMO`). |
| `sin_resultados` | `false` | `"No hay documentos indexados para responder la pregunta."` | El cliente (o el filtro `repos`) no tiene fragmentos indexados (`bestScore: null`, `results: []`, `evidence: []`). |

#### Errores posibles

| Status | Código | Cuándo pasa |
| --- | --- | --- |
| `401` | `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED` | Falta el Bearer token, es inválido o está vencido. |
| `400` | `UNKNOWN_CLIENT` | El `clienteId` del token no existe o está inactivo. |
| `400` | `QUERY_TOO_LONG` | `question` (tras `strip()`) supera `MAX_QUERY_CHARS`. |
| `400` | `UNKNOWN_REPO` | Alguno de los repos de `repos` no está configurado o está inactivo para el cliente (sin revelar nombres). |
| `422` | `VALIDATION_ERROR` | `question` vacía, `k` fuera de `1..20` o no entero estricto, `repos` vacío o > 10 elementos, o campos extra. |
| `405` | `METHOD_NOT_ALLOWED` | Método HTTP distinto de `POST` (por ejemplo `GET /api/query`). |
| `500` | `INTERNAL_ERROR` | Error inesperado del servidor; el detalle va solo al log. |

#### Log de consulta

Cada consulta respondida (`200` en `INFO`; `400 QUERY_TOO_LONG` y `400 UNKNOWN_REPO` en `WARNING`) emite una línea en `app.api.consulta` sin el texto de la pregunta, sin contenido de documentos y sin nombres de repos:

```text
Consulta POST /api/query clienteId=omint largo_pregunta=25 k=20 repos=- resultados=1 evidencia=1 desc_duplicado=0 desc_score=0 desc_tope=0 mejor_score=0.8967 evidencia_suficiente=true motivo=score_suficiente codigo=200 duracion_ms=63.90
```

En errores `400`, los campos de evidencia, descartes, score y motivo salen como `-`.

## Respuesta

### `POST /api/responder`

Valida el token JWT (y que el cliente esté activo) junto con las validaciones básicas de la pregunta, y reenvía el pedido al servicio interno `agente` (`POST {AGENTE_URL}/responder`) con el mismo header `Authorization` y el mismo cuerpo `{question, evidenceIds}`, usando `AGENTE_TIMEOUT_SEGUNDOS` (`90` s por defecto) y sin reintentos.

Esto permite que la UI (`/ui`) y cualquier cliente hablen con un único servidor (`:8000`) sin exponer la red interna ni requerir CORS en el agente.

#### Request

```json
{
  "question": "¿Cómo reinicio el equipo?",
  "evidenceIds": [
    "7f526df8-df1d-4c85-8a49-61f0aa287d63"
  ]
}
```

- `question` *(obligatorio, string)*: si tras `strip()` queda vacío → `400 BAD_REQUEST` (sin llamar al agente); si supera `MAX_QUERY_CHARS` (`1000` por defecto) → `400 QUERY_TOO_LONG` (sin llamar al agente).
- `evidenceIds` *(obligatorio, `list[str]`)*: puede ser `[]`. La API no duplica la validación de formato UUID ni el límite de IDs únicos: lo delega al servicio agente (`400 INVALID_EVIDENCE_IDS` / `400 TOO_MANY_EVIDENCE_IDS`).
- Campos extra o tipos incompatibles → `422 VALIDATION_ERROR` (`extra="forbid"`).

Ejemplo en PowerShell (UTF-8 sin BOM, con el token en `$env:RAG_TOKEN`):

```powershell
[IO.File]::WriteAllText("$PWD\responder.json", '{"question": "¿Cómo reinicio el equipo?", "evidenceIds": ["7f526df8-df1d-4c85-8a49-61f0aa287d63"]}')
curl.exe -s -X POST -H "Authorization: Bearer $env:RAG_TOKEN" -H "Content-Type: application/json" --data-binary "@responder.json" http://localhost:8000/api/responder
```

#### Response (`200 OK`)

Cuando el agente responde `200 OK`, la API devuelve la misma respuesta JSON sin alterarla:

```json
{
  "answer": "Para reiniciar el equipo, mantenga presionado el botón de encendido durante diez segundos [1]. Si el inconveniente continúa, comuníquese con la mesa de ayuda [1].",
  "sufficientEvidence": true,
  "citations": [
    {
      "n": 1,
      "chunkId": "7f526df8-df1d-4c85-8a49-61f0aa287d63",
      "filename": "chico.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 1
    }
  ],
  "inventedCitations": [],
  "fragmentsRequested": 1,
  "fragmentsRead": 1,
  "model": "gemini-flash-lite-latest",
  "durationMs": 1420
}
```

Si `evidenceIds` viene vacío o ningún fragmento pertenece al cliente autenticado, el agente responde `200 OK` con `sufficientEvidence: false`, `citations: []`, `model: null` y sin invocar al LLM (ver contrato completo en [agente.md](agente.md#post-responder)).

#### Errores posibles

Los errores `{error, mensaje}` devueltos por el agente se propagan con el mismo código HTTP y el mismo cuerpo. Los fallos de comunicación o formato con el agente se traducen a códigos `AGENT_*` sin exponer nunca `AGENTE_URL`, el token ni trazas internas.

| Status | Código | Origen | Cuándo pasa |
| ---: | --- | --- | --- |
| `401` | `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED` | API (o agente) | Falta el Bearer token, es inválido o está vencido (la API rechaza antes de llamar al agente). |
| `400` | `UNKNOWN_CLIENT` | API | El `clienteId` del token no existe o está inactivo (sin llamar al agente). |
| `400` | `BAD_REQUEST` | API (o agente) | `question` vacía o compuesta solo por espacios (sin llamar al agente). |
| `400` | `QUERY_TOO_LONG` | API (o agente) | `question` (tras `strip()`) supera `MAX_QUERY_CHARS` (sin llamar al agente). |
| `400` | `INVALID_EVIDENCE_IDS` | Agente (propagado) | Algún elemento de `evidenceIds` no tiene formato UUID válido. |
| `400` | `TOO_MANY_EVIDENCE_IDS` | Agente (propagado) | La cantidad de UUID únicos en `evidenceIds` supera `AGENTE_MAX_IDS`. |
| `422` | `VALIDATION_ERROR` | API (o agente) | JSON mal formado, faltan campos obligatorios, tipos inválidos o campos extra. |
| `405` | `METHOD_NOT_ALLOWED` | API | Método HTTP distinto de `POST`. |
| `500` | `INTERNAL_ERROR` | API o agente | Error interno inesperado (sin detalle sensible al cliente). |
| `502` | `FRAGMENTS_UNAVAILABLE` | Agente (propagado) | `mcp-postgres` caído, timeout o respuesta ilegible al leer fragmentos. |
| `502` | `LLM_UNAVAILABLE` | Agente (propagado) | Error HTTP distinto de `429`, timeout o respuesta inválida del proveedor del LLM. |
| `502` | `AGENT_INVALID_RESPONSE` | API | El agente devolvió una respuesta que no es JSON o no respeta el formato esperado. |
| `503` | `LLM_RATE_LIMITED` | Agente (propagado) | El proveedor del LLM devolvió `429` (límite de cuota o tasa alcanzado). |
| `503` | `AGENT_UNAVAILABLE` | API | No se pudo conectar con el servicio agente (por ejemplo, contenedor `agente` apagado o caído). |
| `504` | `AGENT_TIMEOUT` | API | El servicio agente superó `AGENTE_TIMEOUT_SEGUNDOS`. |

#### Log de respuesta

Cada solicitud procesada (`200` en `INFO`; errores en `WARNING`) emite una línea en `app.api.respuesta` sin registrar el texto de la pregunta, el token, la respuesta ni `AGENTE_URL`:

```text
Respuesta POST /api/responder clienteId=omint largo_pregunta=25 evidence_ids=1 codigo=200 error=- duracion_ms=1432.50
```

## Chat

### `POST /api/chat`

Recibe un mensaje y el historial opcional de la conversación para responder con citas de la documentación del cliente autenticado. El `clienteId` sale únicamente del token JWT (que se reenvía al servicio agente en `Authorization`).

Flujo interno por solicitud:

1. Si el mensaje completo es solo un saludo, agradecimiento o despedida (sin distinguir tildes, mayúsculas ni signos), responde un texto fijo y cordial sin buscar ni llamar al agente (`citations: []`, `sufficientEvidence: false`, `searchQuestion: null`). Un mensaje que combina saludo y pregunta (por ejemplo `"Hola, ¿cómo registro un débito?"`) continúa el flujo normal.
2. Si `history` tiene mensajes, llama a `POST {AGENTE_URL}/reescribir` para obtener una pregunta autocontenida que se usa solo para buscar evidencia. Si la reescritura falla, devuelve vacío o supera `MAX_QUERY_CHARS`, registra un `WARNING` y busca con el mensaje original. Sin historial, no llama a `/reescribir`.
3. Busca evidencia con esa pregunta usando la misma lógica de búsqueda, evaluación y selección que `POST /api/query` con `k=20`.
4. Si no hay evidencia suficiente, responde un texto fijo de información insuficiente sin llamar a `/responder` (`citations: []`, `sufficientEvidence: false`, `searchQuestion` con la pregunta buscada).
5. Si hay evidencia, llama a `POST {AGENTE_URL}/responder` enviando el mensaje **original**, los `evidenceIds` y el `history`. El agente limpia el historial (conserva hasta los últimos 20 mensajes, descarta un primer mensaje `assistant` y quita citas viejas `[n]`).

#### Request

```json
{
  "message": "¿Y si la orden está cerrada?",
  "history": [
    {"role": "user", "content": "¿Cómo registro un débito?"},
    {"role": "assistant", "content": "Para registrar un débito ingrese a la pestaña Débitos [1]."}
  ]
}
```

- `message` *(obligatorio, string)*: se recorta con `strip()`. Vacío o solo espacios → `400 BAD_REQUEST`. Largo mayor a `MAX_QUERY_CHARS` (`1000` por defecto) → `400 QUERY_TOO_LONG`.
- `history` *(opcional, lista de `{role, content}`, vacía por defecto)*: hasta `200` mensajes; `role` admite `"user"` o `"assistant"` y `content` hasta `8000` caracteres.
- Campos extra o tipos incompatibles → `422 VALIDATION_ERROR` (`extra="forbid"`).

Ejemplo en PowerShell (UTF-8 sin BOM, con el token en `$env:RAG_TOKEN`):

```powershell
[IO.File]::WriteAllText("$PWD\chat.json", '{"message": "¿Cómo reinicio el equipo?", "history": []}')
curl.exe -s -X POST -H "Authorization: Bearer $env:RAG_TOKEN" -H "Content-Type: application/json" --data-binary "@chat.json" http://localhost:8000/api/chat
```

#### Response (`200 OK`)

```json
{
  "answer": "Para reiniciar el equipo, mantenga presionado el botón de encendido durante diez segundos [1].",
  "citations": [
    {
      "n": 1,
      "chunkId": "7f526df8-df1d-4c85-8a49-61f0aa287d63",
      "filename": "chico.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 1
    }
  ],
  "sufficientEvidence": true,
  "searchQuestion": "¿Cómo reinicio el equipo?"
}
```

- `answer` (`string`): texto de la respuesta redactada o respuesta fija (cortesía / falta de evidencia).
- `citations` (`list`): lista de citas numeradas (mismo formato que en `POST /api/responder`).
- `sufficientEvidence` (`bool`): indica si hubo evidencia suficiente para responder con documentación.
- `searchQuestion` (`string | null`): pregunta con la que se buscó evidencia (reescrita u original), o `null` si no hubo búsqueda.

#### Errores posibles

Usa el mismo formato `{error, mensaje}` y los mismos códigos que [`POST /api/responder`](#post-apiresponder): `401` (`TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED`), `400` (`UNKNOWN_CLIENT`, `BAD_REQUEST`, `QUERY_TOO_LONG`), `422` (`VALIDATION_ERROR`), `405` (`METHOD_NOT_ALLOWED`), errores propagados del agente en `/responder` (`502 FRAGMENTS_UNAVAILABLE`, `502 LLM_UNAVAILABLE`, `503 LLM_RATE_LIMITED`, etc.), y fallos de comunicación (`502 AGENT_INVALID_RESPONSE`, `503 AGENT_UNAVAILABLE`, `504 AGENT_TIMEOUT`).

#### Log de chat

Cada solicitud procesada (`200` en `INFO`; errores en `WARNING`) emite una línea en `app.api.chat` sin registrar el mensaje, el historial, `searchQuestion`, la respuesta, el token ni `AGENTE_URL`:

```text
Chat POST /api/chat clienteId=omint mensajes=3 reescrita=true evidencia=2 codigo=200 duracion_ms=1510.40
```

## Repositorios

### `GET /api/repos`

Lista los repositorios configurados en `REPOS_POR_CLIENTE` para el cliente autenticado (en el orden del JSON, incluidos inactivos) junto con su estado calculado desde `documents`. Si no tiene repos configurados, devuelve `200 []` sin consultar `documents`.

```powershell
curl.exe -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/repos
```

```json
[
  {
    "repo": "owner/nombre",
    "branch": "main",
    "folder": "docs",
    "active": true,
    "documentsCount": 12,
    "lastCommitSha": "a1b2c3d4e5f6...",
    "lastSyncAt": "2026-12-10T13:00:00Z"
  },
  {
    "repo": "owner/otro",
    "branch": "main",
    "folder": null,
    "active": true,
    "documentsCount": 0,
    "lastCommitSha": null,
    "lastSyncAt": null
  }
]
```

Errores posibles: `401` (`TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED`), `400 UNKNOWN_CLIENT`.

### `POST /api/repos/sync`

Dispara manualmente la sincronización de un repositorio configurado y activo del cliente autenticado, reutilizando el modelo de embeddings precargado en la API. El proveedor, la URL opcional, la rama y la carpeta salen siempre de `REPOS_POR_CLIENTE` (no se aceptan en el body). Ver el detalle de modos y concurrencia en [sync-repos.md](sync-repos.md).

#### Request

```powershell
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo":"owner/nombre"}' http://localhost:8000/api/repos/sync
```

- `repo` *(obligatorio, string)*: se recorta con `strip()` y se busca sin distinguir mayúsculas. Vacío, tipo inválido o campos extra → `422 VALIDATION_ERROR`.

#### Response (`200 OK`)

```json
{
  "repo": "owner/nombre",
  "branch": "main",
  "folder": "docs",
  "commitSha": "0aface06d646cd89cc2bf9a75ce95859322218bc",
  "mode": "compare",
  "nuevos": 1,
  "actualizados": 2,
  "sinCambios": 0,
  "borrados": 1,
  "erroresCount": 1,
  "errores": [
    {
      "path": "docs/vacio.md",
      "motivo": "El archivo .md no contiene texto para indexar."
    }
  ]
}
```

Si hubo errores puntuales en archivos individuales, igualmente responde `200 OK` con el detalle en `errores`.

#### Errores posibles

| Status | Código | Cuándo pasa |
| --- | --- | --- |
| `401` | `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED` | Falta el Bearer token, es inválido o está vencido. |
| `400` | `UNKNOWN_CLIENT` | El `clienteId` del token no existe o está inactivo. |
| `404` | `REPO_NOT_FOUND` | El repo no está configurado o está inactivo para el cliente (sin revelar si existe para otro). |
| `409` | `SYNC_IN_PROGRESS` | Ya hay otra sincronización en curso para ese cliente y repositorio. |
| `502` | `GITHUB_UNAVAILABLE` | Error de comunicación con GitHub o GitLab (401/403/404/429/5xx, timeout o red); nunca expone `GITHUB_TOKEN` ni `GITLAB_TOKEN`. |
| `422` | `VALIDATION_ERROR` | `repo` faltante, vacío, tipo inválido o campos extra. |
| `500` | `INTERNAL_ERROR` | Error inesperado del servidor; el detalle va solo al log. |

Log emitido por `app.api.repos` (sin token ni JWT):

```text
Sync manual clienteId=omint repo=owner/nombre status=200 modo=compare duracion_ms=842.10
```

## Códigos de error

Todos los errores de la API (incluidos `422` y `500`) usan un único formato JSON definido en `app/errors.py`:

```json
{
  "error": "CODIGO",
  "mensaje": "Texto para humanos."
}
```

Los `500` nunca exponen detalle interno: devuelven un mensaje genérico y el traceback completo queda en el log del servidor.

| Código | Status | Cuándo pasa |
| --- | ---: | --- |
| `BAD_REQUEST` | 400 | Falta el archivo `file` en `POST /api/documents` o `PUT /api/documents/{id}`, `question` vacía en `POST /api/responder`, o `message` vacío en `POST /api/chat`. |
| `EMPTY_FILE` | 400 | El archivo enviado está vacío (o el `.md` solo contiene espacios/saltos de línea). |
| `UNSUPPORTED_FILE_TYPE` | 400 | El archivo no tiene extensión `.pdf` ni `.md`. |
| `INVALID_PDF` | 400 | El `.pdf` no empieza con `%PDF-` o está corrupto. |
| `INVALID_MD` | 400 | El `.md` no es UTF-8 válido o contiene bytes nulos. |
| `PDF_WITHOUT_TEXT` | 400 | El PDF es válido pero no tiene texto extraíble (por ejemplo, escaneado sin OCR). |
| `UNKNOWN_CLIENT` | 400 | El `clienteId` del token no existe en `clientes` o está inactivo. |
| `UNKNOWN_REPO` | 400 | `POST /api/query`: alguno de los repos de `repos` no está configurado o está inactivo para el cliente. |
| `QUERY_TOO_LONG` | 400 | `POST /api/query`, `POST /api/responder` o `POST /api/chat`: el texto enviado (tras `strip()`) supera `MAX_QUERY_CHARS`. |
| `TOKEN_MISSING` | 401 | Falta `Authorization: Bearer <token>` o está vacío (incluye `WWW-Authenticate: Bearer`). |
| `TOKEN_INVALID` | 401 | Token mal formado, algoritmo distinto de `HS256` (incluido `alg: none`), firma inválida, falta `exp` o `clienteId` inválido. |
| `TOKEN_EXPIRED` | 401 | Token con firma válida pero vencido según `exp`. |
| `LOGIN_INVALID` | 401 | `POST /api/login`: usuario inexistente, contraseña incorrecta, usuario inactivo o cliente inactivo (`"Usuario o contraseña incorrectos."`). |
| `UNAUTHORIZED` | 401 | Error genérico de autenticación (`HTTPException` 401). |
| `FORBIDDEN` | 403 | Reservado para permisos sobre recursos. |
| `NOT_FOUND` | 404 | La ruta no existe (o `GET /ui` / `GET /plataforma` con su variable de habilitación en `false`). |
| `DOCUMENT_NOT_FOUND` | 404 | `PUT` o `DELETE /api/documents/{id}`: el documento no existe o es de otro cliente. |
| `REPO_NOT_FOUND` | 404 | `POST /api/repos/sync`: el repo no está configurado o está inactivo para el cliente. |
| `METHOD_NOT_ALLOWED` | 405 | Método HTTP no soportado en esa ruta. |
| `DUPLICATE_DOCUMENT` | 409 | `PUT /api/documents/{id}`: el contenido ya está indexado en otro upload del mismo cliente. |
| `SYNC_IN_PROGRESS` | 409 | `POST /api/repos/sync`: ya hay una sincronización en curso para ese cliente y repo. |
| `FILE_TOO_LARGE` | 413 | El archivo supera `MAX_UPLOAD_MB`. |
| `VALIDATION_ERROR` | 422 | Error de validación de FastAPI/Pydantic; el mensaje indica qué campo falló. |
| `INTERNAL_ERROR` | 500 | Error inesperado del servidor (base de datos, embeddings, etc.). |
| `GITHUB_UNAVAILABLE` | 502 | `POST /api/repos/sync`: fallo al consultar la API de GitHub o GitLab. |
| `AGENT_INVALID_RESPONSE` | 502 | `POST /api/responder` o `POST /api/chat`: el servicio agente devolvió una respuesta no JSON o con formato inesperado. |
| `AGENT_UNAVAILABLE` | 503 | `POST /api/responder` o `POST /api/chat`: no se pudo conectar con el servicio agente. |
| `AGENT_TIMEOUT` | 504 | `POST /api/responder` o `POST /api/chat`: el servicio agente superó `AGENTE_TIMEOUT_SEGUNDOS`. |

Además, `POST /api/responder` y `POST /api/chat` propagan sin cambios los códigos propios del servicio agente (`INVALID_EVIDENCE_IDS`, `TOO_MANY_EVIDENCE_IDS`, `FRAGMENTS_UNAVAILABLE`, `LLM_UNAVAILABLE`, `LLM_RATE_LIMITED`; ver [`POST /api/responder`](#post-apiresponder)).

## Clientes

No hay endpoints HTTP para administrar clientes. Al iniciar la API se crea la tabla `clientes` y se cargan activos de forma idempotente los clientes declarados en la variable `CLIENTES` (`omint:OMINT` por defecto; ver [configuracion.md](configuracion.md#base-de-datos-y-docker-compose)).

Para dar de alta un cliente nuevo sin tocar SQL, agregalo a `CLIENTES` en `.env` (por ejemplo `CLIENTES=omint:OMINT,demo:Demo`) y recreá `api`, o insertalo directamente en local:

```powershell
docker compose exec db psql -U postgres -d rag_db -c "INSERT INTO clientes (id, nombre) VALUES ('nuevo-cliente', 'Nuevo Cliente');"
```

Para desactivar un cliente sin borrar sus documentos:

```powershell
docker compose exec db psql -U postgres -d rag_db -c "UPDATE clientes SET activo = false WHERE id = 'nuevo-cliente';"
```

Ver el esquema de la tabla en [base-de-datos.md](base-de-datos.md).
