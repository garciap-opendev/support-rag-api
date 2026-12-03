![Tests](https://github.com/garciap-opendev/support-rag-api/actions/workflows/tests.yml/badge.svg)

# support-rag-api

API de ingesta documental (MVP1) construida con **Python 3.12**, **FastAPI**, **PostgreSQL + pgvector** y **Docker**. Permite subir archivos PDF por cliente, extraer su texto por página, dividirlo en fragmentos (chunks), generar embeddings y persistirlos de forma idempotente y transaccional.

## Requisitos previos

- [Docker Desktop](https://www.docker.com/products/docker-desktop/) instalado y en ejecución.

## Configuración

1. Copiar el archivo de variables de entorno de ejemplo a `.env`:

```bash
cp .env.example .env
```

En Windows PowerShell:

```powershell
Copy-Item .env.example .env
```

2. Verificar las variables definidas en `.env` (los valores por defecto funcionan localmente con Docker Compose):
   - `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`
   - `DATABASE_URL`
   - `EMBEDDING_PROVIDER` (`sentence-transformers` por defecto; también disponible `fake` para desarrollo/tests)
   - `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small` por defecto)
   - `EMBEDDING_DIMENSION` (`384` por defecto, correspondiente a `intfloat/multilingual-e5-small`)
   - `CHUNK_SIZE` (`500` por defecto) y `CHUNK_OVERLAP` (`100` por defecto)
   - `MAX_UPLOAD_MB` (`12` por defecto): tamaño máximo del archivo subido, en MB; si se supera, la API responde 413 `FILE_TOO_LARGE`
   - `JWT_SECRET` (obligatoria, sin valor por defecto; mínimo 32 caracteres/bytes para `HS256`): clave secreta simétrica para JWT. Reemplazar el placeholder de `.env.example` por un secreto aleatorio local (por ejemplo con `python -c "import secrets; print(secrets.token_urlsafe(32))"`) y nunca versionar `.env` ni compartir el valor en logs o repositorios
   - `JWT_ALGORITHM` (`HS256` por defecto): algoritmo simétrico usado para JWT

## Levantar el proyecto

Desde la raíz del proyecto, ejecutar:

```bash
docker compose up --build
```

Esto iniciará PostgreSQL con `pgvector` en el puerto `5432` y la API FastAPI en `http://localhost:8000`.

> **Nota sobre el modelo de embeddings y el volumen de PostgreSQL:**
> - El modelo definido en `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small` por defecto) se descarga y precarga **durante el build de la imagen Docker** en `/opt/huggingface/hub` (`HF_HOME=/opt/huggingface`, `HF_HUB_CACHE=/opt/huggingface/hub`, `SENTENCE_TRANSFORMERS_HOME=/opt/huggingface/hub`, fuera de `/app` para no verse afectado por el volumen `.:/app`). De este modo, `docker compose up` arranca e ingesta documentos sin descargar el modelo en runtime.
> - Las tablas e índices se crean automáticamente al iniciar la API (`Base.metadata.create_all`). Si ya tenías un volumen previo de PostgreSQL creado con un esquema anterior (por ejemplo otra dimensión de embeddings o sin las columnas `content`/`source`/`repo`/`path`/`commit_sha` ni el índice `HNSW`), ejecutá `docker compose down -v` antes de volver a levantar para recrear las tablas e índices desde cero.

### Esquema de base de datos

- **`documents`**: guarda metadatos y texto completo del documento (`id`, `client_id` indexado, `filename`, `file_hash`, `content`, `source` (`"upload"` / `"github"`), `repo`, `path`, `commit_sha`, `created_at`). Mantiene `UNIQUE (client_id, file_hash)` y un índice único parcial por `(client_id, repo, path)` para documentos de GitHub (`WHERE repo IS NOT NULL AND path IS NOT NULL`), permitiendo múltiples uploads con `repo`/`path` en `NULL`.
- **`chunks`**: guarda los fragmentos del documento (`id`, `document_id`, `chunk_index`, `page_number`, `content`, `embedding` `VECTOR(384)`) junto a un índice `HNSW` sobre `embedding` con clase de operador `vector_cosine_ops`.

### Métricas del build de la imagen Docker (modelo precargado)

El primer build descarga dependencias (`torch` CPU-only + `sentence-transformers`, sin ruedas NVIDIA CUDA/Triton) y el modelo `intfloat/multilingual-e5-small`; los builds siguientes reutilizan las capas cacheadas de Docker mientras no cambien `requirements.txt` ni `EMBEDDING_MODEL`.

| Métrica | Valor registrado | Comando de referencia |
| --- | --- | --- |
| Tiempo del primer build (`api`) | **~2 min 46 s** (`166 s` en BuildKit: `62.6 s` `pip install`, `36.2 s` precarga de `intfloat/multilingual-e5-small`, `65.8 s` export/unpack de capas; antes con CUDA: `~8 min 50 s`) | `Measure-Command { docker compose build --no-cache api }` (PowerShell) / `time docker compose build --no-cache api` (bash) |
| Peso de la imagen (`api`) | **2.92 GB** en `docker images` (`1.5 GB` `site-packages` con `torch` CPU-only + `471 MB` modelo precargado + imagen base `python:3.12-slim`; antes con CUDA: `10.4 GB`) | `docker images support-rag-api-api` |

Para verificar que el modelo carga directamente desde el caché de la imagen sin acceso a Hugging Face en runtime:

```bash
docker compose run --rm --no-deps -e HF_HUB_OFFLINE=1 api python -c "from app.services.embeddings import _load_sentence_transformer; m = _load_sentence_transformer('intfloat/multilingual-e5-small'); print('OK', m.get_embedding_dimension())"
```

Puedes verificar que la API y la base de datos responden consultando:

- `GET http://localhost:8000/health` → `{"status": "ok", "database": "connected"}`

## Probar `POST /api/documents` en Postman

1. Crear una nueva request en Postman:
   - Método: `POST`
   - URL: `http://localhost:8000/api/documents`
2. Ir a la pestaña **Body** y seleccionar **form-data**.
3. Agregar los siguientes campos:
   - Key: `clienteId` | Tipo: **Text** | Value: por ejemplo `cliente-demo`
   - Key: `file` | Tipo: **File** | Value: seleccionar un archivo `.pdf` con texto extraíble
4. Enviar la petición (**Send**).

### Casos de respuesta esperados

- **201 Created (documento nuevo):**
  Primera vez que se sube ese PDF para ese `clienteId`. Devuelve:
  ```json
  {
    "documentId": "uuid-generado",
    "chunksCount": 3,
    "alreadyIndexed": false,
    "message": "Documento indexado correctamente."
  }
  ```

- **200 OK (documento ya indexado):**
  Si se vuelve a enviar el mismo archivo PDF (mismo hash SHA-256) para el mismo `clienteId`, no se reprocesa ni duplica y devuelve:
  ```json
  {
    "documentId": "mismo-uuid",
    "chunksCount": 3,
    "alreadyIndexed": true,
    "message": "El documento ya estaba indexado para este cliente."
  }
  ```

- **400 Bad Request (validación / PDF inválido):**
  Ocurre si falta `clienteId` o está vacío, si no se adjunta `file`, si el archivo está vacío o si el archivo no es un PDF válido / está corrupto. Ejemplo:
  ```json
  {
    "error": "INVALID_PDF",
    "mensaje": "El archivo no es un PDF válido."
  }
  ```

### Logs de ingesta

Cada solicitud a `POST /api/documents` (exitosa `201`/`200` o con error `4xx`/`5xx`) emite una línea estructurada a través del logger estándar de Python (visible en `docker compose logs api`), sin exponer credenciales, tokens ni contenido del archivo:

```text
Ingesta POST /api/documents clienteId=cliente-demo archivo=manual.pdf fragmentos=3 estado=nuevo codigo=201 duracion_ms=42.15
```

## Correr los tests

```bash
docker compose run --rm api pytest -v
```

Los tests no necesitan la base de datos levantada ni descargar el modelo de embeddings: usan una sesión simulada y el proveedor `fake` / mocks por defecto.

Sin Docker (Python 3.12): `pip install -r requirements.txt` y después `pytest -v`. Los mismos tests corren en GitHub Actions en cada PR hacia `dev`/`main` (ver `.github/workflows/tests.yml`).

## Casos de oro

Los casos de oro son un set chico y fijo de casos críticos, cada uno con su entrada, su comando y su resultado esperado exacto, que se corren contra la API y la base reales en Docker. Tienen que pasar siempre: antes de abrir un PR, después de un merge a `dev` y cada vez que cambia el chunker, el extractor o el modelo de embeddings. Son la línea base contra regresiones; los tests de pytest no los reemplazan porque usan una base simulada (`tests/conftest.py`). Si un caso da otro resultado, es una regresión o un cambio intencional; si es intencional, se actualiza el valor esperado en esta sección en el mismo PR que lo cambia.

### Preparación

Siempre igual, en PowerShell desde la raíz del repo y con el `.env` en los valores de `.env.example` (`DATABASE_URL` a la base `db` de Docker, `EMBEDDING_PROVIDER=sentence-transformers`, `CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, `MAX_UPLOAD_MB=12`):

```powershell
docker compose down -v
docker compose up --build -d
fsutil file createnew postman\archivos\grande.pdf 13631488
fsutil file createnew "$env:TEMP\justo12.pdf" 12582912
$API = "http://localhost:8000/api/documents"
```

> **`docker compose down -v` borra la base local** (documentos, chunks y clientes agregados a mano). Para no perderla, se pueden correr los casos en un proyecto aparte: bajar el stack normal con `docker compose down`, levantar `docker compose -p casos-de-oro up --build -d`, correr los casos (las consultas a la base con `docker compose -p casos-de-oro exec db ...`) y al terminar `docker compose -p casos-de-oro down -v` y `docker compose up -d`. Usa los mismos puertos (`5432` y `8000`), así que no puede haber otro stack levantado en ellos.

- `grande.pdf` (13 MB, más que el límite) y `justo12.pdf` (12 MB exactos, `12582912` bytes) son archivos llenos de ceros y **no se versionan**. `justo12.pdf` se genera en una carpeta temporal (`$env:TEMP`) para no dejarlo en el repo. En Linux/macOS: `truncate -s 13M postman/archivos/grande.pdf` y `truncate -s 12M /tmp/justo12.pdf`.
- En PowerShell se usa `curl.exe`: `curl` a secas es un alias de `Invoke-WebRequest`. Con `-si` se ve el status en la primera línea de la respuesta.
- Dentro de comillas, una variable seguida de `?` va con llaves: `"$API/${ID}?clienteId=omint"`. Sin llaves, PowerShell toma el `?` como parte del nombre de la variable y la URL queda rota.

### Casos

Se corren en orden, sobre una base recién creada: CO-03 depende de CO-02, CO-05 cuenta los chunks de CO-02 y CO-04, y CO-11 y CO-12 usan el `chico.pdf` de `omint` de CO-02.

| ID | Qué valida | Cómo se corre | Resultado esperado | Cubierto por |
|---|---|---|---|---|
| CO-01 | API levantada y conectada a la base | `curl.exe -si http://localhost:8000/health` | 200 `{"status":"ok","database":"connected"}` | Postman: Salud / GET /health (200). pytest: `test_health_ok`, `test_health_consulta_la_base` |
| CO-02 | Ingesta de un PDF nuevo | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/chico.pdf $API` | 201, `chunksCount: 1`, `alreadyIndexed: false`, `"message": "Documento indexado correctamente."` | Postman (parcial): Ingesta OK / PDF válido (201 o 200). pytest: `test_post_documents_crea_documento_con_content_y_source_upload`, `test_log_ingesta_documento_nuevo_201` |
| CO-03 | Deduplicación idempotente | El mismo comando de CO-02 | 200, el mismo `documentId` de CO-02, `chunksCount: 1`, `alreadyIndexed: true`, `"message": "El documento ya estaba indexado para este cliente."` | Postman: Ingesta OK / PDF repetido (200). pytest: `test_ingesta_idempotente_no_duplica_documento`, `test_log_ingesta_documento_duplicado_200` |
| CO-04 | Ingesta de un `.md` con secciones `##` | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/rag-docs-01-introduccion.md $API` | 201, `chunksCount: 5` (introducción + 4 secciones `##`, con `CHUNK_SIZE=500` y `CHUNK_OVERLAP=100`), `alreadyIndexed: false` | Postman (parcial): Ingesta OK / Subir .md de rag-docs. pytest: `test_ingesta_md_con_secciones_h2_persiste_documento_y_chunks_por_seccion`, `test_md_valido_se_ingesta_de_punta_a_punta` |
| CO-05 | Vectores guardados, de dimensión 384 (`intfloat/multilingual-e5-small`) | Consultas 1 y 2 de "Verificación en la base", después de CO-04 | Consulta 1: `total = con_vector` y `dims = 384` (con CO-02 y CO-04: total 6, con_vector 6, dims 384). Consulta 2: `chico.pdf` 1 chunk, `rag-docs-01-introduccion.md` 5 chunks | Solo manual. pytest, sin base real: `test_chunk_mantiene_embedding_384_y_define_indice_hnsw`, `test_sentence_transformer_provider_dimension_normalizacion_y_prefijo` |
| CO-06 | Tipo de archivo no permitido | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/invalido.txt $API` | 400 `{"error":"UNSUPPORTED_FILE_TYPE","mensaje":"Tipo de archivo no permitido. Se aceptan .pdf y .md."}` | Postman: Errores / Tipo no permitido .txt. pytest: `test_tipo_no_permitido_400_y_no_ingesta[notas.txt]` |
| CO-07 | Contenido que no coincide con la extensión | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/falso.pdf $API` y lo mismo con `file=@postman/archivos/binario.md` | `falso.pdf`: 400 `INVALID_PDF` `"El archivo no es un PDF válido."`. `binario.md`: 400 `INVALID_MD` `"El archivo .md no es texto UTF-8 válido."` | Postman: Errores / .pdf que no es PDF y .md binario. pytest: `test_pdf_con_contenido_que_no_es_pdf_400_invalid_pdf`, `test_md_binario_o_utf8_invalido_400_invalid_md` |
| CO-08 | Archivos sin contenido útil | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/vacio.pdf $API` y lo mismo con `file=@postman/archivos/sin-texto.pdf` | `vacio.pdf`: 400 `EMPTY_FILE` `"El archivo enviado está vacío."`. `sin-texto.pdf`: 400 `PDF_WITHOUT_TEXT` `"El PDF no contiene texto extraíble."` | Postman: Errores / Archivo vacío y PDF sin texto. pytest: `test_400_archivo_vacio`, `test_400_pdf_sin_texto` |
| CO-09 | Límite de tamaño (12 MB) | `curl.exe -si -F clienteId=omint -F file=@postman/archivos/grande.pdf $API` y `curl.exe -si -F clienteId=omint -F "file=@$env:TEMP\justo12.pdf" $API` | `grande.pdf`: 413 `FILE_TOO_LARGE` `"El archivo supera el tamaño máximo de 12 MB."`. `justo12.pdf`: 400 `INVALID_PDF` `"El archivo no es un PDF válido."`, porque pasa el límite y falla recién en el contenido (está lleno de ceros) | Postman: Errores / Archivo de más de 12 MB (solo `grande.pdf`; `justo12.pdf` es manual). pytest: `test_413_archivo_mayor_al_limite`, `test_archivo_justo_en_el_limite_no_da_413` |
| CO-10 | Cliente obligatorio y válido | `curl.exe -si -F file=@postman/archivos/chico.pdf $API` y `curl.exe -si -F clienteId=omimt -F file=@postman/archivos/chico.pdf $API` | Sin `clienteId`: 400 `BAD_REQUEST` `"El campo 'clienteId' es obligatorio y no puede estar vacío."`. `omimt`: 400 `UNKNOWN_CLIENT` `"El cliente 'omimt' no existe o está inactivo."` | Postman (parcial, usa `no-existe`): Errores / Sin clienteId y Cliente desconocido. pytest: `test_400_sin_cliente_id`, `test_cliente_desconocido_400_y_no_ingesta` |
| CO-11 | Aislamiento por cliente | Pasos de CO-11, abajo | Subida para `demo`: 201 con **otro** `documentId` (distinto del de `omint`). Listado de `demo`: un solo documento, `chico.pdf`. Consulta 3: una fila de `omint` y una de `demo`. Borrar el documento de `omint` con `clienteId=demo`: 404 `DOCUMENT_NOT_FOUND` `"El documento no existe."` | Solo manual. pytest, sin base real: `test_borrar_de_otro_cliente_404_igual_que_inexistente`, `test_listar_consulta_filtra_por_cliente_ordena_y_no_trae_content` |
| CO-12 | Borrar y volver a subir | Pasos de CO-12, abajo | DELETE: 204 sin cuerpo. El mismo DELETE otra vez: 404 `DOCUMENT_NOT_FOUND`. Consulta 4: 0 chunks de ese documento. Volver a subir: 201, `alreadyIndexed: false`, `documentId` nuevo | Postman: Listar y borrar / Borrar documento (204), Borrar el mismo documento otra vez (404) y Re-subir el PDF borrado (201); los 0 chunks son manuales. pytest: `test_borrar_ok_204_borra_chunks_y_documento`, `test_borrar_inexistente_404`, `test_resubir_despues_de_borrar_da_201` |

"(parcial)" quiere decir que el pedido de Postman cubre el caso pero no mira el valor exacto (acepta 200 en la primera subida, pide `chunksCount > 1` o usa otro `clienteId`); el valor exacto se confirma con el comando de la tabla.

Pasos de CO-11 (crea el cliente `demo` como en la sección "Clientes"):

```powershell
docker compose exec db psql -U postgres -d rag_db -c "INSERT INTO clientes (id, nombre) VALUES ('demo', 'Demo');"
curl.exe -si -F clienteId=demo -F file=@postman/archivos/chico.pdf $API
curl.exe -s "${API}?clienteId=demo"
$ID = ((curl.exe -s "${API}?clienteId=omint" | ConvertFrom-Json) | Where-Object filename -eq 'chico.pdf').id
curl.exe -si -X DELETE "$API/${ID}?clienteId=demo"
```

`$ID` es el `documentId` del `chico.pdf` de `omint`. Los paréntesis alrededor de `ConvertFrom-Json` hacen falta en Windows PowerShell 5.1: sin ellos, el filtro no recorre la lista y `$ID` queda vacío.

Pasos de CO-12 (sigue con el `$ID` de CO-11):

```powershell
curl.exe -si -X DELETE "$API/${ID}?clienteId=omint"
curl.exe -si -X DELETE "$API/${ID}?clienteId=omint"
docker compose exec db psql -U postgres -d rag_db -c "select count(*) chunks from chunks where document_id = '$ID';"
curl.exe -si -F clienteId=omint -F file=@postman/archivos/chico.pdf $API
```

### Verificación en la base

```powershell
# 1. Todos los chunks tienen vector y son de dimensión 384 (CO-05)
docker compose exec db psql -U postgres -d rag_db -c "select count(*) total, count(embedding) con_vector, min(vector_dims(embedding)) dims from chunks;"
# 2. Chunks por documento de omint (CO-05)
docker compose exec db psql -U postgres -d rag_db -c "select d.filename, count(c.id) chunks from documents d join chunks c on c.document_id = d.id where d.client_id = 'omint' group by d.filename order by d.filename;"
# 3. El mismo archivo guardado por separado para cada cliente (CO-11)
docker compose exec db psql -U postgres -d rag_db -c "select client_id, filename from documents where filename = 'chico.pdf';"
# 4. Chunks del documento borrado (CO-12, con el $ID de CO-11)
docker compose exec db psql -U postgres -d rag_db -c "select count(*) chunks from chunks where document_id = '$ID';"
```

Para dejar la base limpia al terminar, borrar `demo` y sus documentos (los chunks se borran en cascada) y el archivo temporal:

```powershell
docker compose exec db psql -U postgres -d rag_db -c "delete from documents where client_id = 'demo';" -c "delete from clientes where id = 'demo';"
Remove-Item "$env:TEMP\justo12.pdf"
```

O, si no importa perder lo indexado, `docker compose down -v`.

### Correr de una sola vez los casos que están en Postman

Con la API levantada, desde la raíz del repo:

```bash
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json
```

Cubre CO-01 a CO-04, CO-06 a CO-08, CO-09 con `grande.pdf`, CO-10 y CO-12 (sin el conteo de chunks), con las salvedades de "(parcial)". Quedan solo manuales CO-05, CO-09 con `justo12.pdf` y CO-11. La colección borra y vuelve a subir el `chico.pdf` de `omint`, así que conviene correrla después de los casos manuales o sobre una base limpia.

### Casos de oro pendientes

La autenticación por token y la consulta (`GET /api/query`) todavía no existen. Estos casos se completan, con comando y resultado exacto, en JWT-3 (token) y M2-22 (consulta):

| Caso | Resultado esperado |
|---|---|
| Pedido sin token | 401 `UNAUTHORIZED` |
| Token con la firma alterada o vencido | 401 |
| Token de otro cliente | 403 o 404, según lo que se defina en JWT-0 |
| `GET /api/query` con una pregunta como "¿cómo registro un débito?" | Devuelve chunks del documento esperado (`05-alertas-y-debitos.md`) |

## Listar y borrar documentos

Por ahora el `clienteId` va como parámetro de query y se valida igual que en la subida: si falta da 400 `BAD_REQUEST` y, si no existe o está inactivo, 400 `UNKNOWN_CLIENT`. Se obtiene en un solo lugar (`app/api/cliente_actual.py`); cuando llegue el JWT, se va a leer del token.

- `GET /api/documents?clienteId=omint` devuelve **200** con los documentos del cliente, del más nuevo al más viejo, sin el texto completo ni los embeddings. Si no tiene ninguno, devuelve `[]`.
  ```json
  [
    {
      "id": "uuid",
      "filename": "manual.pdf",
      "fileHash": "sha256-del-archivo",
      "source": "upload",
      "chunksCount": 3,
      "createdAt": "2026-12-02T12:00:00Z"
    }
  ]
  ```
- `DELETE /api/documents/{id}?clienteId=omint` borra el documento y sus chunks y responde **204** sin cuerpo. Si el documento no existe o es de otro cliente, responde 404 `DOCUMENT_NOT_FOUND`, sin revelar si existe para otro cliente. Si el `id` no es un UUID, responde 422 `VALIDATION_ERROR`. Después de borrarlo, volver a subir el mismo archivo da 201.

## Métricas de base de datos

Cada request HTTP emite una línea de log (logger `app.metricas_db`, nivel INFO) con cuántas consultas hizo a la base y cuántos bytes viajaron entre la API y la base. Se miden con eventos de SQLAlchemy sobre el engine y un middleware que abre un contexto por request (`app/metricas_db.py`).

```text
Metricas DB metodo=POST ruta=/api/documents status=201 consultas=5 bytes_enviados=46428 bytes_recibidos=2201 duracion_ms=334.38
```

- `consultas`: ejecuciones en el cursor. Un `INSERT` de varias filas en un solo `VALUES` (como el de los chunks) cuenta 1. `BEGIN`, `COMMIT` y `ROLLBACK` no cuentan, y las consultas del arranque (`init_db`) no se asignan a ningún request.
- `bytes_enviados`: largo en UTF-8 del SQL más el tamaño de los parámetros (texto en UTF-8, bytes, números como texto, UUID 36). Los embeddings se miden como el texto que manda pgvector (`[0.0123,...]`): unos 7,4 KB por chunk con `intfloat/multilingual-e5-small`.
- `bytes_recibidos`: suma del largo de cada valor de las filas tal como llega del servidor (`cursor.pgresult`). **Solo se mide con psycopg (Postgres)**; con otro driver (por ejemplo, SQLite en los tests) da 0.
- `ruta` es la plantilla (`/api/documents/{document_id}`), nunca la URL real: no incluye ids ni query string. Si la ruta no existe, `ruta=-`.
- Se emite también para `/health`, para los errores 4xx/5xx y para los requests sin consultas (`consultas=0`).
- Nunca se loguea el SQL, los parámetros, el `clienteId`, el nombre ni el contenido del archivo, los embeddings ni la `DATABASE_URL`.
- Se apaga con `METRICAS_DB=false` (por defecto `true`).

> Los bytes son una **estimación del contenido** (SQL, parámetros y valores de las filas), no los bytes reales de red: no incluyen el overhead del protocolo de Postgres ni TLS.

Para verlas:

```powershell
docker compose logs api | Select-String "Metricas DB"
```

### Valores medidos

Base local recién creada, cliente `omint`, `EMBEDDING_PROVIDER=sentence-transformers`, `CHUNK_SIZE=500` y `CHUNK_OVERLAP=100`:

| Operación | Status | Consultas | Bytes enviados | Bytes recibidos |
|---|---|---:|---:|---:|
| `GET /health` | 200 | 1 | 8 | 1 |
| `POST /api/documents` con `chico.pdf` nuevo (1 chunk) | 201 | 5 | 9921 | 400 |
| `POST /api/documents` con `chico.pdf` repetido | 200 | 3 | 651 | 372 |
| `POST /api/documents` con `rag-docs-01-introduccion.md` nuevo (5 chunks) | 201 | 5 | 46428 | 2201 |
| `POST /api/documents` con `rag-docs-01-introduccion.md` repetido | 200 | 3 | 651 | 2173 |
| `GET /api/documents` (2 documentos) | 200 | 2 | 467 | 348 |
| `DELETE /api/documents/{document_id}` | 204 | 4 | 550 | 76 |
| `POST /api/documents` sin `clienteId` | 400 | 0 | 0 | 0 |
| `POST /api/documents` con cliente desconocido | 400 | 1 | 132 | 0 |
| Ruta inexistente | 404 | 0 | 0 | 0 |

- **POST nuevo:** cliente, documento por hash, `INSERT documents`, `INSERT chunks` (una sola ejecución con todas las filas; en el `.md`, 5) y un `SELECT` del documento (ver la mejora de abajo). Casi todo lo enviado son los embeddings.
- **POST repetido:** cliente, documento por hash y cantidad de chunks. La búsqueda por hash trae la fila entera, con `content`; por eso el `.md` repetido recibe unos 2 KB.
- **DELETE:** cliente, `SELECT` del id, `DELETE chunks` y `DELETE documents`.

> **Mejora detectada:** después del `db.commit()`, `_ingest_document` (`app/services/ingestion.py`) lee `doc.id`. Como la sesión expira los objetos al commitear (`expire_on_commit=True`), eso dispara un `SELECT` extra que vuelve a traer el documento entero, con `content`: es la quinta consulta del POST nuevo y la mayor parte de sus bytes recibidos (2201 en el `.md`). Se resuelve guardando el id antes del commit; queda para una tarjeta aparte.

## Errores

Todos los errores de la API (incluidos los 422 de validación y los 500) responden con el mismo formato:

```json
{
  "error": "CODIGO",
  "mensaje": "Texto para humanos."
}
```

Los 500 nunca exponen el detalle interno: devuelven un mensaje genérico y el error completo (con traceback) queda en el log del servidor. Los códigos están definidos en `app/errors.py`.

`POST /api/documents` acepta archivos **`.pdf` y `.md`**: el tipo se decide por la extensión (sin importar mayúsculas) y se confirma por el contenido; el `Content-Type` que manda el cliente no se usa. Los `.md` se leen en UTF-8 (`utf-8-sig`) y se dividen por secciones `##` (y luego por `CHUNK_SIZE` / `CHUNK_OVERLAP` si una sección supera el tamaño configurado).

| Código | Status | Cuándo pasa |
|---|---|---|
| `BAD_REQUEST` | 400 | Falta `clienteId` (o está vacío) o falta el archivo `file`. |
| `EMPTY_FILE` | 400 | El archivo enviado está vacío (o el `.md` solo contiene espacios/saltos de línea). |
| `UNSUPPORTED_FILE_TYPE` | 400 | El archivo no es `.pdf` ni `.md`. |
| `INVALID_PDF` | 400 | El archivo `.pdf` no es un PDF válido o está corrupto. |
| `INVALID_MD` | 400 | El archivo `.md` no es texto UTF-8 válido (por ejemplo, es binario). |
| `PDF_WITHOUT_TEXT` | 400 | El PDF no tiene texto extraíble (por ejemplo, escaneado sin OCR). |
| `UNKNOWN_CLIENT` | 400 | El `clienteId` no existe en la tabla `clientes` o está inactivo. |
| `UNAUTHORIZED` | 401 | Reservado: falta autenticación (todavía no hay auth). |
| `FORBIDDEN` | 403 | Reservado: sin permiso sobre el recurso (todavía no hay auth). |
| `NOT_FOUND` | 404 | La ruta no existe. |
| `DOCUMENT_NOT_FOUND` | 404 | `DELETE /api/documents/{id}`: el documento no existe o es de otro cliente. |
| `METHOD_NOT_ALLOWED` | 405 | Método HTTP no soportado en esa ruta. |
| `FILE_TOO_LARGE` | 413 | El archivo supera MAX_UPLOAD_MB (12 MB por defecto). |
| `VALIDATION_ERROR` | 422 | Los datos no pasan la validación de FastAPI; el mensaje indica qué campo falló. |
| `INTERNAL_ERROR` | 500 | Error inesperado del servidor (base de datos, embeddings, etc.). |

## Postman

La colección del proyecto está en `postman/support-rag-api.postman_collection.json` (formato Collection v2.1) y tiene los casos de aceptación del MVP1, en cuatro carpetas: **Salud**, **Ingesta OK**, **Errores** y **Listar y borrar**. Cada pedido tiene tests en *Scripts > Post-response*.

- Variables: `baseUrl` (`http://localhost:8000` por defecto) y `clienteId` (`omint`). Están en la colección y en el environment `postman/local.postman_environment.json`.
- Archivos de prueba: `postman/archivos/` (PDF con texto, PDF sin texto, `.md`, `.txt` y un archivo vacío). Las rutas son relativas a la raíz del repo.
- El archivo de 13 MB para el caso 413 **no se versiona**. Generarlo desde la raíz del repo antes de correr la colección:

```powershell
fsutil file createnew postman\archivos\grande.pdf 13631488
```

En Linux/macOS: `truncate -s 13M postman/archivos/grande.pdf`.

### Importar y correr en Postman

1. Levantar la API con `docker compose up --build -d`.
2. En Postman: **Import** y elegir `postman/support-rag-api.postman_collection.json` y `postman/local.postman_environment.json`.
3. En **Settings > General > Working directory**, poner la carpeta del repo, para que encuentre los archivos de `postman/archivos/`.
4. Seleccionar el environment **support-rag-api local** y correr la colección con **Run collection**, en orden: "PDF repetido" usa el `documentId` que guarda "PDF válido".

### Correr con newman

Desde la raíz del repo, con la API levantada:

```bash
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json
```

## Clientes

`POST /api/documents` solo acepta un `clienteId` que exista en la tabla `clientes` (`id`, `nombre`, `activo`, `created_at`) y esté activo; si no, responde 400 `UNKNOWN_CLIENT` y no guarda nada. `documents.client_id` tiene clave foránea a `clientes.id`.

- La tabla se crea sola al levantar la API y se carga el cliente `omint` (`OMINT`, activo). La carga es idempotente: levantar varias veces no lo duplica.
- No hay endpoints para administrar clientes. Para agregar uno a mano:

```bash
docker compose exec db psql -U postgres -d rag_db -c "INSERT INTO clientes (id, nombre) VALUES ('nuevo-cliente', 'Nuevo Cliente');"
```

- Para darlo de baja sin borrar sus documentos: `UPDATE clientes SET activo = false WHERE id = 'nuevo-cliente';`

> **Base local existente:** `create_all` no agrega la clave foránea a una tabla `documents` que ya existe. Después de este cambio hay que recrear la base local con `docker compose down -v` (se pierden los documentos indexados y hay que volver a subirlos).

## Tiempos de ingesta (manuales de Omint)

Mediciones realizadas contra `POST http://localhost:8000/api/documents` con `clienteId=omint`, registrando ingestas nuevas (`201 Created`) con el modelo ya cargado en memoria (*warm*). El PDF ya figuraba indexado previamente con el mismo SHA-256, por lo que se eliminó antes con `DELETE /api/documents/{id}?clienteId=omint` para medir una ingesta nueva real y no un `200 OK` idempotente.

### Entorno de medición

- **Máquina host:** Windows 11 Pro (`10.0.26200`, 64 bits) · Intel Core i7-1255U (10 núcleos / 12 hilos) · 15.73 GB RAM.
- **Docker:** Docker Desktop `4.55.0` (Engine `29.1.3`, contenedores `linux/amd64` con `12 vCPU` y `7.62 GiB` RAM asignados; servicios `api` y `db` `pgvector/pgvector:pg16` vía `docker compose`).
- **Configuración activa:** `EMBEDDING_PROVIDER=sentence-transformers` (CPU), `EMBEDDING_MODEL=intfloat/multilingual-e5-small` (`EMBEDDING_DIMENSION=384`), `CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, `MAX_UPLOAD_MB=12`.

### Resultados por manual (`201 Created`)

| Archivo / tipo | Tamaño | Fragmentos | Tiempo total (HTTP / API) | Tiempo por fragmento |
| --- | --- | ---: | --- | --- |
| `test_manual_auditoria.md` (`.md`) | 17.6 KB (`18 021 B`) | 47 | **1.41 s** (`1383.33 ms` en API) | **30.0 ms** (`29.4 ms` en API) |
| `Manual_OMINT_Auditor (5).pdf` (`.pdf`) | 420.3 KB (`430 392 B`) | 45 | **1.87 s** (`1846.13 ms` en API) | **41.6 ms** (`41.0 ms` en API) |

> **Nota (*cold start*):** la primera ingesta después de levantar el contenedor `api` (`test_manual_auditoria.md`, `201 Created`) tardó **11.57 s** (`11 554.86 ms` en API, `246.2 ms/fragmento`) porque el modelo `intfloat/multilingual-e5-small` se carga de forma perezosa en RAM en el primer request (`~10.2 s` de overhead único por proceso, incluyendo consultas de verificación al Hub de Hugging Face).

> **Riesgo de latencia (> 30 s):** ninguno de los dos manuales de prueba superó el umbral de **30 segundos** (ambos finalizaron en `< 2 s` con el modelo cargado, y en `11.57 s` en frío). Sin embargo, como la ingesta es **síncrona dentro del request HTTP** y calcula embeddings en **CPU**, documentos más extensos (~750–1000 fragmentos, o varios cientos de páginas aún por debajo de `MAX_UPLOAD_MB=12`) o ejecuciones en hardware con menos CPU pueden **superar los 30 segundos** y provocar timeouts en clientes/proxies (especialmente si coinciden con un *cold start*). Como mitigación futura conviene precargar el modelo al iniciar la API (con `HF_HUB_OFFLINE=1`) y/o mover ingestas pesadas a procesamiento asíncrono.
