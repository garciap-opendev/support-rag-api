![Tests](https://github.com/garciap-opendev/support-rag-api/actions/workflows/tests.yml/badge.svg)

# support-rag-api

API de ingesta documental (MVP1) construida con **Python 3.12**, **FastAPI**, **PostgreSQL + pgvector** y **Docker**. Permite subir archivos PDF por cliente, extraer su texto por página, dividirlo en fragmentos (chunks), generar embeddings y persistirlos de forma idempotente y transaccional.

## Índice

- [Requisitos previos](#requisitos-previos)
- [Configuración](#configuración)
- [Levantar el proyecto](#levantar-el-proyecto)
  - [Esquema de base de datos](#esquema-de-base-de-datos)
  - [Métricas del build de la imagen Docker (modelo precargado)](#métricas-del-build-de-la-imagen-docker-modelo-precargado)
- [Autenticación](#autenticación)
  - [Generar un token de prueba (30 minutos)](#generar-un-token-de-prueba-30-minutos)
  - [Probar el token en JWT.io](#probar-el-token-en-jwtio)
- [Probar `POST /api/documents` en Postman](#probar-post-apidocuments-en-postman)
  - [Casos de respuesta esperados](#casos-de-respuesta-esperados)
  - [Logs de ingesta](#logs-de-ingesta)
- [Correr los tests](#correr-los-tests)
  - [Tests unitarios (sin Postgres)](#tests-unitarios-sin-postgres)
  - [Tests de integración (PostgreSQL + `pgvector`)](#tests-de-integración-postgresql--pgvector)
  - [CI (GitHub Actions y prueba local con `act`)](#ci-github-actions-y-prueba-local-con-act)
- [Casos de oro](#casos-de-oro)
  - [Preparación](#preparación)
  - [Casos](#casos)
  - [Verificación en la base](#verificación-en-la-base)
  - [Correr de una sola vez los casos que están en Postman](#correr-de-una-sola-vez-los-casos-que-están-en-postman)
  - [Casos de oro pendientes](#casos-de-oro-pendientes)
- [Listar y borrar documentos](#listar-y-borrar-documentos)
- [Búsqueda vectorial](#búsqueda-vectorial)
- [Métricas de base de datos](#métricas-de-base-de-datos)
  - [Valores medidos](#valores-medidos)
- [Errores](#errores)
- [Postman](#postman)
  - [Importar y correr en Postman](#importar-y-correr-en-postman)
  - [Correr con newman](#correr-con-newman)
- [Clientes](#clientes)
- [Tiempos de ingesta (manuales de Omint)](#tiempos-de-ingesta-manuales-de-omint)
  - [Entorno de medición](#entorno-de-medición)
  - [Resultados por manual (`201 Created`)](#resultados-por-manual-201-created)
- [Dependencias y fuentes oficiales](#dependencias-y-fuentes-oficiales)
  - [Plataforma, imágenes base y modelo](#plataforma-imágenes-base-y-modelo)
  - [Dependencias de la API](#dependencias-de-la-api)
  - [Testing y herramientas](#testing-y-herramientas)
  - [Observaciones de soporte](#observaciones-de-soporte)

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

## Autenticación

Todos los endpoints de documentos (`POST /api/documents`, `GET /api/documents` y `DELETE /api/documents/{id}`) requieren un JWT en el header `Authorization`:

```http
Authorization: Bearer <token>
```

`GET /health` sigue siendo público.

- **Algoritmo y clave:** `HS256` firmado con `JWT_SECRET` (rechaza `alg: none` y cualquier otro algoritmo).
- **Payload esperado:** `{"clienteId": "omint", "exp": <timestamp_unix>}` (`exp` es obligatorio). La API opera siempre con el `clienteId` del token (ignora cualquier `clienteId` en form o query) y valida que exista activo en la tabla `clientes`.
- **Orden en `POST /api/documents`:** primero se valida el token y el cliente activo (`Depends(cliente_id_actual)`), y recién después el archivo (presencia, tipo, tamaño 413, vacío y contenido). Así, un archivo de 13 MB o un `.txt` sin token responde **401 `TOKEN_MISSING`** y nuestro código no lo lee ni lo valida (FastAPI parsea el multipart antes de la dependencia; cortarlo antes por `Content-Length` queda como mejora pendiente).

### Generar un token de prueba (30 minutos)

En PowerShell, desde la raíz del repo (lee `JWT_SECRET` de `.env` sin mostrarlo):

```powershell
$TOKEN = .venv\Scripts\python -c "from datetime import UTC, datetime, timedelta; import jwt; s = next(l.split('=',1)[1].strip() for l in open('.env', encoding='utf-8') if l.startswith('JWT_SECRET=')); print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, s, algorithm='HS256'))"
```

### Probar el token en JWT.io

1. Abrí [jwt.io](https://jwt.io/), pegá el valor de `$TOKEN` en **Encoded** y pegá el valor de `JWT_SECRET` de tu `.env` en **Verify Signature** → debe mostrar **"Signature Verified"** y en **Payload** se ven `clienteId` y `exp`.
2. Modificá un carácter de la firma (el tercer bloque después del segundo `.`) y enviá ese token alterado a la API en `Authorization: Bearer <token_alterado>` → responde **401 `TOKEN_INVALID`** con header `WWW-Authenticate: Bearer`.

## Probar `POST /api/documents` en Postman

1. Crear una nueva request en Postman:
   - Método: `POST`
   - URL: `http://localhost:8000/api/documents`
2. Ir a la pestaña **Authorization**, seleccionar **Bearer Token** y pegar un JWT válido (o usar la colección y el environment del repo, que lo generan automáticamente).
3. Ir a la pestaña **Body**, seleccionar **form-data** y agregar el campo:
   - Key: `file` | Tipo: **File** | Value: seleccionar un archivo `.pdf` o `.md` con texto extraíble
4. Enviar la petición (**Send**).

### Casos de respuesta esperados

- **201 Created (documento nuevo):**
  Primera vez que se sube ese archivo para el `clienteId` del token. Devuelve:
  ```json
  {
    "documentId": "uuid-generado",
    "chunksCount": 3,
    "alreadyIndexed": false,
    "message": "Documento indexado correctamente."
  }
  ```

- **200 OK (documento ya indexado):**
  Si se vuelve a enviar el mismo archivo (mismo hash SHA-256) para el mismo cliente, no se reprocesa ni duplica y devuelve:
  ```json
  {
    "documentId": "mismo-uuid",
    "chunksCount": 3,
    "alreadyIndexed": true,
    "message": "El documento ya estaba indexado para este cliente."
  }
  ```

- **401 Unauthorized (token faltante, inválido o vencido):**
  Ocurre si falta el header `Authorization: Bearer <token>`, si la firma o el payload son inválidos o si `exp` está vencido. Responde `TOKEN_MISSING`, `TOKEN_INVALID` o `TOKEN_EXPIRED` con header `WWW-Authenticate: Bearer`.

- **400 Bad Request (validación / cliente / archivo inválido):**
  Ocurre si el `clienteId` del token no existe o está inactivo (`UNKNOWN_CLIENT`), si no se adjunta `file`, si el tipo no está permitido, si el archivo está vacío o si el archivo no es un PDF/MD válido. Ejemplo:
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

El proyecto separa los **tests unitarios** (sin base de datos real) de los **tests de integración** (`tests/integracion/`, marcados con `@pytest.mark.integracion` contra PostgreSQL + `pgvector`). `pytest.ini` excluye `integracion` por defecto (`addopts = -m "not integracion"`).

### Tests unitarios (sin Postgres)

No necesitan la base levantada ni descargar el modelo de embeddings: usan una sesión simulada (`db_falsa`) y el proveedor `fake` / mocks.

```bash
docker compose run --rm --no-deps -e EMBEDDING_PROVIDER=fake api pytest -v
```

Sin Docker (Python 3.12): `pip install -r requirements.txt` y luego `pytest -v` (o explícitamente `pytest -m "not integracion" -v`).

### Tests de integración (PostgreSQL + `pgvector`)

Corren contra una base PostgreSQL real con `pgvector`, crean las tablas con `create_all` (igual que la API al arrancar) y limpian las tablas (`TRUNCATE TABLE chunks, documents, clientes CASCADE`, restaurando el cliente inicial `omint`) antes y después de cada test. Usan `EMBEDDING_PROVIDER=fake` para mantener la suite rápida y determinista mientras validan vectores reales de dimensión 384 en `pgvector`.

> **Ojo:** Nunca apuntes `TEST_DATABASE_URL` (ni `DATABASE_URL`) a tu base de desarrollo (`rag_db`) ni a Neon al correr `-m integracion`, porque el fixture vacía `chunks`, `documents` y `clientes` entre tests.

Con Docker Compose, creando una base dedicada `rag_test` dentro del servicio `db` (sin tocar `rag_db`):

```bash
docker compose up -d db
docker compose exec db psql -U postgres -c "CREATE DATABASE rag_test;"
docker compose run --rm -e TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_test api pytest -m integracion -v
```

(`CREATE DATABASE rag_test;` solo hace falta la primera vez.)

Para correr **todos los tests juntos** (unitarios + integración) contra esa misma base de pruebas:

```bash
docker compose run --rm -e EMBEDDING_PROVIDER=fake -e TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_test api pytest -m "integracion or not integracion" -v
```

Sin Docker (con Postgres + `pgvector` accesible en `localhost:5432` y la base `rag_test` creada):

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/rag_test"
pytest -m integracion -v
```

### CI (GitHub Actions y prueba local con `act`)

En cada PR o push hacia `dev`/`main`, `.github/workflows/tests.yml` levanta un servicio `pgvector/pgvector:pg16` con healthcheck y ejecuta:
1. `pytest -m "not integracion" -v` (unitarios, sin depender de Postgres).
2. `pytest -m integracion -v` (integración contra `rag_test` en Postgres + `pgvector`).

Si tenés [`act`](https://github.com/nektos/act) instalado junto a Docker, podés reproducir el workflow de PR localmente desde la raíz del repo con:

```bash
act pull_request
```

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
$TOKEN = .venv\Scripts\python -c "from datetime import UTC, datetime, timedelta; import jwt; s = next(l.split('=',1)[1].strip() for l in open('.env', encoding='utf-8') if l.startswith('JWT_SECRET=')); print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, s, algorithm='HS256'))"
```

> **`docker compose down -v` borra la base local** (documentos, chunks y clientes agregados a mano). Para no perderla, se pueden correr los casos en un proyecto aparte: bajar el stack normal con `docker compose down`, levantar `docker compose -p casos-de-oro up --build -d`, correr los casos (las consultas a la base con `docker compose -p casos-de-oro exec db ...`) y al terminar `docker compose -p casos-de-oro down -v` y `docker compose up -d`. Usa los mismos puertos (`5432` y `8000`), así que no puede haber otro stack levantado en ellos.

- `grande.pdf` (13 MB, más que el límite) y `justo12.pdf` (12 MB exactos, `12582912` bytes) son archivos llenos de ceros y **no se versionan**. `justo12.pdf` se genera en una carpeta temporal (`$env:TEMP`) para no dejarlo en el repo. En Linux/macOS: `truncate -s 13M postman/archivos/grande.pdf` y `truncate -s 12M /tmp/justo12.pdf`.
- En PowerShell se usa `curl.exe`: `curl` a secas es un alias de `Invoke-WebRequest`. Con `-si` se ve el status en la primera línea de la respuesta.

### Casos

Se corren en orden, sobre una base recién creada: CO-03 depende de CO-02, CO-05 cuenta los chunks de CO-02 y CO-04, y CO-11 y CO-12 usan el `chico.pdf` de `omint` de CO-02.

| ID | Qué valida | Cómo se corre | Resultado esperado | Cubierto por |
|---|---|---|---|---|
| CO-01 | API levantada y conectada a la base (sin token) | `curl.exe -si http://localhost:8000/health` | 200 `{"status":"ok","database":"connected"}` | Postman: Salud / GET /health (200). pytest: `test_health_ok`, `test_health_consulta_la_base` |
| CO-02 | Ingesta de un PDF nuevo | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf $API` | 201, `chunksCount: 1`, `alreadyIndexed: false`, `"message": "Documento indexado correctamente."` | Postman (parcial): Ingesta OK / PDF válido (201 o 200). pytest: `test_post_documents_crea_documento_con_content_y_source_upload`, `test_log_ingesta_documento_nuevo_201` |
| CO-03 | Deduplicación idempotente | El mismo comando de CO-02 | 200, el mismo `documentId` de CO-02, `chunksCount: 1`, `alreadyIndexed: true`, `"message": "El documento ya estaba indexado para este cliente."` | Postman: Ingesta OK / PDF repetido (200). pytest: `test_ingesta_idempotente_no_duplica_documento`, `test_log_ingesta_documento_duplicado_200` |
| CO-04 | Ingesta de un `.md` con secciones `##` | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/rag-docs-01-introduccion.md $API` | 201, `chunksCount: 5` (introducción + 4 secciones `##`, con `CHUNK_SIZE=500` y `CHUNK_OVERLAP=100`), `alreadyIndexed: false` | Postman (parcial): Ingesta OK / Subir .md de rag-docs. pytest: `test_ingesta_md_con_secciones_h2_persiste_documento_y_chunks_por_seccion`, `test_md_valido_se_ingesta_de_punta_a_punta` |
| CO-05 | Vectores guardados, de dimensión 384 (`intfloat/multilingual-e5-small`) | Consultas 1 y 2 de "Verificación en la base", después de CO-04 | Consulta 1: `total = con_vector` y `dims = 384` (con CO-02 y CO-04: total 6, con_vector 6, dims 384). Consulta 2: `chico.pdf` 1 chunk, `rag-docs-01-introduccion.md` 5 chunks | Solo manual. pytest, sin base real: `test_chunk_mantiene_embedding_384_y_define_indice_hnsw`, `test_sentence_transformer_provider_dimension_normalizacion_y_prefijo` |
| CO-06 | Tipo de archivo no permitido | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/invalido.txt $API` | 400 `{"error":"UNSUPPORTED_FILE_TYPE","mensaje":"Tipo de archivo no permitido. Se aceptan .pdf y .md."}` | Postman: Errores / Tipo no permitido .txt. pytest: `test_tipo_no_permitido_400_y_no_ingesta[notas.txt]` |
| CO-07 | Contenido que no coincide con la extensión | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/falso.pdf $API` y lo mismo con `file=@postman/archivos/binario.md` | `falso.pdf`: 400 `INVALID_PDF` `"El archivo no es un PDF válido."`. `binario.md`: 400 `INVALID_MD` `"El archivo .md no es texto UTF-8 válido."` | Postman: Errores / .pdf que no es PDF y .md binario. pytest: `test_pdf_con_contenido_que_no_es_pdf_400_invalid_pdf`, `test_md_binario_o_utf8_invalido_400_invalid_md` |
| CO-08 | Archivos sin contenido útil | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/vacio.pdf $API` y lo mismo con `file=@postman/archivos/sin-texto.pdf` | `vacio.pdf`: 400 `EMPTY_FILE` `"El archivo enviado está vacío."`. `sin-texto.pdf`: 400 `PDF_WITHOUT_TEXT` `"El PDF no contiene texto extraíble."` | Postman: Errores / Archivo vacío y PDF sin texto. pytest: `test_400_archivo_vacio`, `test_400_pdf_sin_texto` |
| CO-09 | Límite de tamaño (12 MB) | `curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/grande.pdf $API` y `curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@$env:TEMP\justo12.pdf" $API` | `grande.pdf`: 413 `FILE_TOO_LARGE` `"El archivo supera el tamaño máximo de 12 MB."`. `justo12.pdf`: 400 `INVALID_PDF` `"El archivo no es un PDF válido."`, porque pasa el límite y falla recién en el contenido (está lleno de ceros) | Postman: Errores / Archivo de más de 12 MB (solo `grande.pdf`; `justo12.pdf` es manual). pytest: `test_413_archivo_mayor_al_limite`, `test_archivo_justo_en_el_limite_no_da_413` |
| CO-10 | Cliente inexistente en el token | Generar `$TOKEN_OMIMT` (igual que `$TOKEN`, con `clienteId: 'omimt'`) y correr `curl.exe -si -H "Authorization: Bearer $TOKEN_OMIMT" -F file=@postman/archivos/chico.pdf $API` | 400 `UNKNOWN_CLIENT` `"El cliente 'omimt' no existe o está inactivo."` | Postman (parcial, usa `no-existe`): Token / Cliente inexistente en el token. pytest: `test_cliente_desconocido_400_y_no_ingesta`, `test_post_token_cliente_inexistente_400_unknown_client` |
| CO-11 | Aislamiento por cliente (token de otro cliente) | Pasos de CO-11, abajo | Subida para `demo`: 201 con **otro** `documentId` (distinto del de `omint`). Listado de `demo`: un solo documento, `chico.pdf`. Consulta 3: una fila de `omint` y una de `demo`. Borrar el documento de `omint` con token de `demo`: 404 `DOCUMENT_NOT_FOUND` `"El documento no existe."` | Solo manual. pytest, sin base real: `test_borrar_de_otro_cliente_404_igual_que_inexistente`, `test_listar_consulta_filtra_por_cliente_ordena_y_no_trae_content` |
| CO-12 | Borrar y volver a subir | Pasos de CO-12, abajo | DELETE: 204 sin cuerpo. El mismo DELETE otra vez: 404 `DOCUMENT_NOT_FOUND`. Consulta 4: 0 chunks de ese documento. Volver a subir: 201, `alreadyIndexed: false`, `documentId` nuevo | Postman: Listar y borrar / Borrar documento (204), Borrar el mismo documento otra vez (404) y Re-subir el PDF borrado (201); los 0 chunks son manuales. pytest: `test_borrar_ok_204_borra_chunks_y_documento`, `test_borrar_inexistente_404`, `test_resubir_despues_de_borrar_da_201` |
| CO-13 | Pedido sin token | `curl.exe -si -F file=@postman/archivos/chico.pdf $API` | 401 `{"error":"TOKEN_MISSING","mensaje":"Se requiere un token Bearer en el header Authorization."}` y header `WWW-Authenticate: Bearer` | Postman: Token / Sin token (401 TOKEN_MISSING). pytest: `test_post_sin_token_401_token_missing`, `test_listar_sin_token_401`, `test_borrar_sin_token_401` |
| CO-14 | Token con firma alterada (ej. en JWT.io) | Cambiar 1 carácter de la firma de `$TOKEN` en `$TOKEN_MALO` y correr `curl.exe -si -H "Authorization: Bearer $TOKEN_MALO" -F file=@postman/archivos/chico.pdf $API` | 401 `{"error":"TOKEN_INVALID","mensaje":"El token de autenticación es inválido."}` y header `WWW-Authenticate: Bearer` | Postman: Token / Firma alterada (401 TOKEN_INVALID). pytest: `test_post_token_firma_alterada_401_token_invalid`, `test_token_firma_alterada_401_token_invalid` |
| CO-15 | Token vencido | Generar `$TOKEN_VENCIDO` con `timedelta(minutes=-5)` y correr `curl.exe -si -H "Authorization: Bearer $TOKEN_VENCIDO" -F file=@postman/archivos/chico.pdf $API` | 401 `{"error":"TOKEN_EXPIRED","mensaje":"El token de autenticación está vencido."}` y header `WWW-Authenticate: Bearer` | Postman: Token / Token vencido (401 TOKEN_EXPIRED). pytest: `test_post_token_expirado_401_token_expired`, `test_token_expirado_401_token_expired` |
| CO-16 | Archivo de 13 MB sin token (401, no 413) | `curl.exe -si -F file=@postman/archivos/grande.pdf $API` | 401 `{"error":"TOKEN_MISSING","mensaje":"Se requiere un token Bearer en el header Authorization."}` y header `WWW-Authenticate: Bearer` (no 413 `FILE_TOO_LARGE`) | Postman: Token / 13 MB sin token (401 TOKEN_MISSING). pytest: `test_post_archivo_13mb_sin_token_da_401_no_413` |

"(parcial)" quiere decir que el pedido de Postman cubre el caso pero no mira el valor exacto (acepta 200 en la primera subida, pide `chunksCount > 1` o usa otro `clienteId`); el valor exacto se confirma con el comando de la tabla.

Pasos de CO-11 (crea el cliente `demo` como en la sección "Clientes" y firma un token para `demo`):

```powershell
docker compose exec db psql -U postgres -d rag_db -c "INSERT INTO clientes (id, nombre) VALUES ('demo', 'Demo');"
$TOKEN_DEMO = .venv\Scripts\python -c "from datetime import UTC, datetime, timedelta; import jwt; s = next(l.split('=',1)[1].strip() for l in open('.env', encoding='utf-8') if l.startswith('JWT_SECRET=')); print(jwt.encode({'clienteId': 'demo', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, s, algorithm='HS256'))"
curl.exe -si -H "Authorization: Bearer $TOKEN_DEMO" -F file=@postman/archivos/chico.pdf $API
curl.exe -s -H "Authorization: Bearer $TOKEN_DEMO" $API
$ID = ((curl.exe -s -H "Authorization: Bearer $TOKEN" $API | ConvertFrom-Json) | Where-Object filename -eq 'chico.pdf').id
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN_DEMO" "$API/$ID"
```

`$ID` es el `documentId` del `chico.pdf` de `omint`. Los paréntesis alrededor de `ConvertFrom-Json` hacen falta en Windows PowerShell 5.1: sin ellos, el filtro no recorre la lista y `$ID` queda vacío.

Pasos de CO-12 (sigue con el `$ID` de CO-11):

```powershell
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "$API/$ID"
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "$API/$ID"
docker compose exec db psql -U postgres -d rag_db -c "select count(*) chunks from chunks where document_id = '$ID';"
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf $API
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

Con la API levantada, desde la raíz del repo (en PowerShell, pasando `JWT_SECRET` desde `.env` sin mostrarlo):

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json --env-var "jwtSecret=$s"
```

Cubre CO-01 a CO-04, CO-06 a CO-08, CO-09 con `grande.pdf`, CO-10, CO-12 (sin el conteo de chunks) y CO-13 a CO-16, con las salvedades de "(parcial)". Quedan solo manuales CO-05, CO-09 con `justo12.pdf` y CO-11. La colección borra y vuelve a subir el `chico.pdf` de `omint`, así que conviene correrla después de los casos manuales o sobre una base limpia.

### Casos de oro pendientes

La consulta (`GET /api/query`) todavía no existe y se completa, con comando y resultado exacto, en M2-22:

| Caso | Resultado esperado |
|---|---|
| `GET /api/query` con una pregunta como "¿cómo registro un débito?" | Devuelve chunks del documento esperado (`05-alertas-y-debitos.md`) |

El set de preguntas de Omint para evaluar la búsqueda y el clasificador Nivel 1 / Nivel 2, y cómo validarlo, está en [`eval/README.md`](eval/README.md).

## Listar y borrar documentos

El `clienteId` se obtiene siempre del header `Authorization: Bearer <token>` en un único lugar (`app/api/cliente_actual.py`): si el token falta, es inválido o está vencido responde `401` (`TOKEN_MISSING`, `TOKEN_INVALID` o `TOKEN_EXPIRED` con `WWW-Authenticate: Bearer`); si el cliente no existe o está inactivo responde `400 UNKNOWN_CLIENT`.

- `GET /api/documents` (con `Authorization: Bearer <token>`) devuelve **200** con los documentos del cliente, del más nuevo al más viejo, sin el texto completo ni los embeddings. Si no tiene ninguno, devuelve `[]`.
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
- `DELETE /api/documents/{id}` (con `Authorization: Bearer <token>`) borra el documento y sus chunks y responde **204** sin cuerpo. Si el documento no existe o es de otro cliente, responde 404 `DOCUMENT_NOT_FOUND`, sin revelar si existe para otro cliente. Si el `id` no es un UUID, responde 422 `VALIDATION_ERROR`. Después de borrarlo, volver a subir el mismo archivo da 201.

## Búsqueda vectorial

El servicio `buscar_fragmentos` (`app/services/busqueda.py`) resuelve la recuperación de fragmentos por cliente sin depender de HTTP (recibe el `cliente_id` ya validado):

- **Flujo:** genera el vector de la pregunta con `get_embedding_provider().embed_query(pregunta)` (que antepone `"query: "` para `intfloat/multilingual-e5-small`), consulta `chunks` en join con `documents` usando distancia coseno de `pgvector` (`<=>`), filtra por `documents.client_id = :cliente_id` (y opcionalmente por `documents.repo IN (...)` si se pasa `repos`) y devuelve hasta `k` objetos `ResultadoBusqueda` ordenados de mayor a menor `score` (o `[]` si el cliente no tiene fragmentos).
- **`score`:** se calcula como `1 - distancia_coseno`. Con embeddings normalizados L2, un valor más cercano a `1.0` indica mayor similitud semántica (una coincidencia exacta da distancia `0` y `score = 1.0`).
- **Escaneo iterativo HNSW (`pgvector >= 0.8`):** por defecto, un índice HNSW recupera solo los ~`ef_search` (`40`) vecinos más cercanos de toda la tabla antes de aplicar el filtro por cliente; en una tabla multicliente eso puede devolver menos de `k` resultados (o ninguno) aunque el cliente tenga fragmentos. Por eso el servicio ejecuta `SET LOCAL hnsw.iterative_scan = strict_order` (orden exacto por distancia) y `SET LOCAL hnsw.ef_search = max(40, k)` antes de la consulta.
- **Alcance y límite:** los `SET LOCAL` aplican únicamente hasta el fin de la transacción activa de la sesión (no se filtran a otras sesiones del pool). El escaneo iterativo tiene un tope configurado en `hnsw.max_scan_tuples` (`20000` por defecto), por lo que un cliente con muy pocos chunks dentro de una tabla enorme podría recibir menos de `k` resultados.

## Métricas de base de datos

Cada request HTTP emite una línea de log (logger `app.metricas_db`, nivel INFO) con cuántas consultas hizo a la base, cuántos megabytes (**MB**) viajaron entre la API y la base, el rendimiento (**MB/s**) y los tiempos asociados (`duracion_ms` y `duracion_s`). Se miden con eventos de SQLAlchemy sobre el engine y un middleware que abre un contexto por request (`app/metricas_db.py`).

```text
Metricas DB metodo=POST ruta=/api/documents status=201 consultas=5 mb_enviados=0.044277 mb_recibidos=0.002099 mb_totales=0.046376 mb_por_segundo=0.138693 duracion_ms=334.38 duracion_s=0.3344
```

- **Criterio de conversión:** se usa megabyte binario (**`1 MB = 1 048 576 bytes = 1024 * 1024`**), el mismo criterio que `MAX_UPLOAD_MB` en `app/api/documents.py`.
- `consultas`: ejecuciones en el cursor. Un `INSERT` de varias filas en un solo `VALUES` (como el de los chunks) cuenta 1. `BEGIN`, `COMMIT` y `ROLLBACK` no cuentan, y las consultas del arranque (`init_db`) no se asignan a ningún request.
- `mb_enviados`: tráfico enviado a la base en MB (largo en UTF-8 del SQL más el tamaño de los parámetros: texto en UTF-8, bytes, números como texto, UUID 36). Los embeddings se miden como el texto que manda pgvector (`[0.0123,...]`): unos `0.007057 MB` (~7,4 KB) por chunk con `intfloat/multilingual-e5-small`.
- `mb_recibidos`: tráfico recibido desde la base en MB, calculado a partir de la suma del largo de cada valor de las filas tal como llega del servidor (`cursor.pgresult`). **Solo se mide con psycopg (Postgres)**; con otro driver (por ejemplo, SQLite en los tests) da `0.000000`.
- `mb_totales`: suma de `mb_enviados + mb_recibidos` en el request.
- `mb_por_segundo`: rendimiento total del tráfico DB (`mb_totales / duracion_s`) en **MB/s**. Si el volumen es `0` o la duración es menor a `1 µs` (`1e-6 s`), devuelve `0.000000` para evitar división por cero o tasas artificialmente infladas.
- `duracion_ms` y `duracion_s`: duración total del request en milisegundos (`%.2f`) y segundos (`%.4f`).
- `ruta` es la plantilla (`/api/documents/{document_id}`), nunca la URL real: no incluye ids ni query string. Si la ruta no existe, `ruta=-`.
- Se emite también para `/health`, para los errores 4xx/5xx y para los requests sin consultas (`consultas=0`).
- Nunca se loguea el SQL, los parámetros, el `clienteId`, el nombre ni el contenido del archivo, los embeddings ni la `DATABASE_URL`.
- Se apaga con `METRICAS_DB=false` (por defecto `true`).

> Los valores en MB son una **estimación del contenido** (SQL, parámetros y valores de las filas), no el tráfico real de red: no incluyen el overhead del protocolo de Postgres ni TLS.

Para verlas:

```powershell
docker compose logs api | Select-String "Metricas DB"
```

### Valores medidos

Base local recién creada, cliente `omint`, `EMBEDDING_PROVIDER=sentence-transformers`, `CHUNK_SIZE=500` y `CHUNK_OVERLAP=100` (conversión binaria `1 MB = 1 048 576 bytes`):

| Operación | Status | Consultas | MB enviados | MB recibidos | MB totales |
|---|---|---:|---:|---:|---:|
| `GET /health` | 200 | 1 | 0.000008 | 0.000001 | 0.000009 |
| `POST /api/documents` con `chico.pdf` nuevo (1 chunk) | 201 | 5 | 0.009461 | 0.000381 | 0.009843 |
| `POST /api/documents` con `chico.pdf` repetido | 200 | 3 | 0.000621 | 0.000355 | 0.000976 |
| `POST /api/documents` con `rag-docs-01-introduccion.md` nuevo (5 chunks) | 201 | 5 | 0.044277 | 0.002099 | 0.046376 |
| `POST /api/documents` con `rag-docs-01-introduccion.md` repetido | 200 | 3 | 0.000621 | 0.002072 | 0.002693 |
| `GET /api/documents` (2 documentos) | 200 | 2 | 0.000445 | 0.000332 | 0.000777 |
| `DELETE /api/documents/{document_id}` | 204 | 4 | 0.000525 | 0.000072 | 0.000597 |
| `POST /api/documents` sin `clienteId` | 400 | 0 | 0.000000 | 0.000000 | 0.000000 |
| `POST /api/documents` con cliente desconocido | 400 | 1 | 0.000126 | 0.000000 | 0.000126 |
| Ruta inexistente | 404 | 0 | 0.000000 | 0.000000 | 0.000000 |

- **Rendimiento (`MB/s`):** varía con la duración de cada request (por ejemplo, en el `POST` nuevo de `rag-docs-01-introduccion.md` con `duracion_ms=334.38` / `duracion_s=0.3344`, el rendimiento registrado es **`0.138693 MB/s`**).
- **POST nuevo:** cliente, documento por hash, `INSERT documents`, `INSERT chunks` (una sola ejecución con todas las filas; en el `.md`, 5) y un `SELECT` del documento (ver la mejora de abajo). Casi todo lo enviado son los embeddings.
- **POST repetido:** cliente, documento por hash y cantidad de chunks. La búsqueda por hash trae la fila entera, con `content`; por eso el `.md` repetido recibe unos `0.002072 MB`.
- **DELETE:** cliente, `SELECT` del id, `DELETE chunks` y `DELETE documents`.

> **Mejora detectada:** después del `db.commit()`, `_ingest_document` (`app/services/ingestion.py`) lee `doc.id`. Como la sesión expira los objetos al commitear (`expire_on_commit=True`), eso dispara un `SELECT` extra que vuelve a traer el documento entero, con `content`: es la quinta consulta del POST nuevo y la mayor parte de sus MB recibidos (`0.002099 MB` en el `.md`). Se resuelve guardando el id antes del commit; queda para una tarjeta aparte.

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
| `BAD_REQUEST` | 400 | Falta el archivo `file` en `POST /api/documents`. |
| `EMPTY_FILE` | 400 | El archivo enviado está vacío (o el `.md` solo contiene espacios/saltos de línea). |
| `UNSUPPORTED_FILE_TYPE` | 400 | El archivo no es `.pdf` ni `.md`. |
| `INVALID_PDF` | 400 | El archivo `.pdf` no es un PDF válido o está corrupto. |
| `INVALID_MD` | 400 | El archivo `.md` no es texto UTF-8 válido (por ejemplo, es binario). |
| `PDF_WITHOUT_TEXT` | 400 | El PDF no tiene texto extraíble (por ejemplo, escaneado sin OCR). |
| `UNKNOWN_CLIENT` | 400 | El `clienteId` del token no existe en la tabla `clientes` o está inactivo. |
| `TOKEN_MISSING` | 401 | Falta el header `Authorization: Bearer <token>` o está vacío (incluye `WWW-Authenticate: Bearer`). |
| `TOKEN_INVALID` | 401 | Token mal formado, algoritmo distinto de `HS256` (incluido `alg: none`), firma inválida, falta `exp` o `clienteId` inválido (incluye `WWW-Authenticate: Bearer`). |
| `TOKEN_EXPIRED` | 401 | El token tiene firma válida pero está vencido según su claim `exp` (incluye `WWW-Authenticate: Bearer`). |
| `UNAUTHORIZED` | 401 | Error genérico de autenticación (`HTTPException` 401); los rechazos de token Bearer usan `TOKEN_MISSING`, `TOKEN_INVALID` o `TOKEN_EXPIRED`. |
| `FORBIDDEN` | 403 | Reservado para permisos sobre recursos. |
| `NOT_FOUND` | 404 | La ruta no existe. |
| `DOCUMENT_NOT_FOUND` | 404 | `DELETE /api/documents/{id}`: el documento no existe o es de otro cliente. |
| `METHOD_NOT_ALLOWED` | 405 | Método HTTP no soportado en esa ruta. |
| `FILE_TOO_LARGE` | 413 | El archivo supera MAX_UPLOAD_MB (12 MB por defecto). |
| `VALIDATION_ERROR` | 422 | Los datos no pasan la validación de FastAPI; el mensaje indica qué campo falló. |
| `INTERNAL_ERROR` | 500 | Error inesperado del servidor (base de datos, embeddings, etc.). |

## Postman

La colección del proyecto está en `postman/support-rag-api.postman_collection.json` (formato Collection v2.1) y tiene los casos de aceptación del MVP1, en cinco carpetas: **Salud**, **Ingesta OK**, **Token**, **Errores** y **Listar y borrar**. Cada pedido tiene tests en *Scripts > Post-response*.

- Autenticación a nivel colección: **Bearer Token** con `{{token}}` (`/health`, 404 y 405 usan `No Auth`). Un script *Pre-request* a nivel colección firma con `CryptoJS` (HS256) los tokens necesarios (`token`, `tokenAlterado`, `tokenExpirado`, `tokenClienteDesconocido`) cuando `jwtSecret` está cargado en el environment local.
- Variables: `baseUrl` (`http://localhost:8000`), `clienteId` (`omint`), `jwtSecret` y `token`. En `postman/local.postman_environment.json` tanto `jwtSecret` como `token` están vacíos: nunca se versionan secretos ni tokens reales.
- Archivos de prueba: `postman/archivos/` (PDF con texto, PDF sin texto, `.md`, `.txt` y un archivo vacío). Las rutas son relativas a la raíz del repo.
- El archivo de 13 MB para los casos de 413 y de 13 MB sin token **no se versiona**. Generarlo desde la raíz del repo antes de correr la colección:

```powershell
fsutil file createnew postman\archivos\grande.pdf 13631488
```

En Linux/macOS: `truncate -s 13M postman/archivos/grande.pdf`.

### Importar y correr en Postman

1. Levantar la API con `docker compose up --build -d`.
2. En Postman: **Import** y elegir `postman/support-rag-api.postman_collection.json` y `postman/local.postman_environment.json`.
3. En el environment **support-rag-api local**, pegar el `JWT_SECRET` de tu `.env` **solo en el *Current Value*** de `jwtSecret` (nunca en *Initial Value* ni en el JSON del repo). Si preferís probar un pedido suelto con un token manual, dejá `jwtSecret` vacío y pegá el JWT en el *Current Value* de `token`.
4. En **Settings > General > Working directory**, poner la carpeta del repo, para que encuentre los archivos de `postman/archivos/`.
5. Seleccionar el environment **support-rag-api local** y correr la colección con **Run collection**, en orden: "PDF repetido" usa el `documentId` que guarda "PDF válido".

### Correr con newman

Desde la raíz del repo, con la API levantada (en PowerShell, pasando `JWT_SECRET` desde `.env` sin mostrarlo):

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json --env-var "jwtSecret=$s"
```

## Clientes

Todos los endpoints protegidos (`POST`, `GET` y `DELETE /api/documents`) validan que el `clienteId` del token exista en la tabla `clientes` (`id`, `nombre`, `activo`, `created_at`) y esté activo; si no, responden 400 `UNKNOWN_CLIENT` y no guardan ni modifican nada. `documents.client_id` tiene clave foránea a `clientes.id`.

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

Tamaños expresados en megabytes binarios (`1 MB = 1 048 576 bytes`):

| Archivo / tipo | Tamaño (MB) | Fragmentos | Tiempo total (HTTP / API) | Rendimiento (HTTP / API) | Tiempo por fragmento |
| --- | ---: | ---: | --- | --- | --- |
| `test_manual_auditoria.md` (`.md`) | `0.017186 MB` | 47 | **1.41 s** (`1383.33 ms` en API) | **0.0122 MB/s** (`0.0124 MB/s` en API) | **30.0 ms** (`29.4 ms` en API) |
| `Manual_OMINT_Auditor (5).pdf` (`.pdf`) | `0.410454 MB` | 45 | **1.87 s** (`1846.13 ms` en API) | **0.2195 MB/s** (`0.2223 MB/s` en API) | **41.6 ms** (`41.0 ms` en API) |

> **Nota (*cold start*):** la primera ingesta después de levantar el contenedor `api` (`test_manual_auditoria.md`, `201 Created`) tardó **11.57 s** (`11 554.86 ms` en API, `246.2 ms/fragmento`) porque el modelo `intfloat/multilingual-e5-small` se carga de forma perezosa en RAM en el primer request (`~10.2 s` de overhead único por proceso, incluyendo consultas de verificación al Hub de Hugging Face).

> **Riesgo de latencia (> 30 s):** ninguno de los dos manuales de prueba superó el umbral de **30 segundos** (ambos finalizaron en `< 2 s` con el modelo cargado, y en `11.57 s` en frío). Sin embargo, como la ingesta es **síncrona dentro del request HTTP** y calcula embeddings en **CPU**, documentos más extensos (~750–1000 fragmentos, o varios cientos de páginas aún por debajo de `MAX_UPLOAD_MB=12`) o ejecuciones en hardware con menos CPU pueden **superar los 30 segundos** y provocar timeouts en clientes/proxies (especialmente si coinciden con un *cold start*). Como mitigación futura conviene precargar el modelo al iniciar la API (con `HF_HUB_OFFLINE=1`) y/o mover ingestas pesadas a procesamiento asíncrono.

## Dependencias y fuentes oficiales

Verificación de enlaces oficiales y estado de mantenimiento/soporte de las dependencias declaradas en `requirements.txt`, `Dockerfile`, `docker-compose.yml` y `postman/`, ordenadas de mayor a menor jerarquía dentro del stack (`2026-12-07`).

### Plataforma, imágenes base y modelo

| Componente | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `python:3.12-slim` | Imagen base de la API (`Dockerfile`) | [Docker Hub](https://hub.docker.com/_/python) · [Ciclo de vida](https://devguide.python.org/versions/) | **Soporte de seguridad** — Python 3.12 tiene EOL en **octubre de 2028** (tag flotante). |
| `pgvector/pgvector:pg16` | PostgreSQL 16 + extensión `pgvector` (`docker-compose.yml`) | [Docker Hub](https://hub.docker.com/r/pgvector/pgvector) · [GitHub](https://github.com/pgvector/pgvector) · [Soporte PostgreSQL](https://www.postgresql.org/support/versioning/) | **Activo** — `pgvector` `v0.8.7` sobre PostgreSQL 16 (EOL **noviembre de 2028**; tag flotante). |
| `intfloat/multilingual-e5-small` | Modelo de embeddings de 384 dimensiones | [Hugging Face](https://huggingface.co/intfloat/multilingual-e5-small) · [Paper](https://arxiv.org/abs/2402.05672) | **Estático / maduro** — pesos publicados (Microsoft E5, licencia MIT); requiere prefijos `passage: ` y `query: `. |

### Dependencias de la API

| Dependencia | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `fastapi` | Framework web / API REST | [GitHub](https://github.com/fastapi/fastapi) · [Docs](https://fastapi.tiangolo.com/) · [PyPI](https://pypi.org/project/fastapi/) | **Activo** (`0.165.x`; compatible con Python 3.12). |
| `uvicorn[standard]` | Servidor ASGI (`app.main:app`) | [GitHub](https://github.com/Kludex/uvicorn) · [Docs](https://www.uvicorn.dev/) · [PyPI](https://pypi.org/project/uvicorn/) | **Activo** (migrado a `Kludex/uvicorn`; `0.55.0`). |
| `sqlalchemy` | ORM, esquema y eventos de métricas DB | [GitHub](https://github.com/sqlalchemy/sqlalchemy) · [Docs](https://www.sqlalchemy.org/docs/) · [PyPI](https://pypi.org/project/SQLAlchemy/) | **Activo / maduro** (`2.0.59` en mantenimiento; `2.1.10` activa). |
| `psycopg[binary]` | Driver PostgreSQL (Psycopg 3) | [GitHub](https://github.com/psycopg/psycopg) · [Docs](https://www.psycopg.org/psycopg3/docs/) · [PyPI](https://pypi.org/project/psycopg/) | **Activo / maduro** (`3.3.9`; en producción estricta evaluar `psycopg[c]` con `libpq` del sistema). |
| `pgvector` | Tipo `Vector` para SQLAlchemy | [GitHub](https://github.com/pgvector/pgvector-python) · [PyPI](https://pypi.org/project/pgvector/) | **Activo** (`0.5.1`). |
| `sentence-transformers` | Carga de modelo y generación de embeddings | [GitHub](https://github.com/huggingface/sentence-transformers) · [Docs](https://sbert.net/) · [PyPI](https://pypi.org/project/sentence-transformers/) | **Activo** (Hugging Face; `6.3.0`; mantener actualizado por parches de seguridad). |
| `torch` *(CPU-only)* | Motor de inferencia CPU (`Dockerfile`) | [GitHub](https://github.com/pytorch/pytorch) · [Docs](https://pytorch.org/docs/) · [PyPI](https://pypi.org/project/torch/) · [Índice CPU](https://download.pytorch.org/whl/cpu) | **Activo / maduro** (PyTorch Foundation; ruedas CPU-only sin CUDA). |
| `pydantic-settings` | Configuración desde entorno y `.env` | [GitHub](https://github.com/pydantic/pydantic-settings) · [Docs](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) · [PyPI](https://pypi.org/project/pydantic-settings/) | **Activo** (`2.16.3`). |
| `PyJWT` | Validación de tokens JWT (`HS256`) | [GitHub](https://github.com/jpadilla/pyjwt) · [Docs](https://pyjwt.readthedocs.io/en/stable/) · [PyPI](https://pypi.org/project/PyJWT/) | **Activo / maduro** (`2.15.1`). |
| `pypdf` | Validación y extracción de texto PDF | [GitHub](https://github.com/py-pdf/pypdf) · [Docs](https://pypdf.readthedocs.io/) · [PyPI](https://pypi.org/project/pypdf/) | **Activo** (`7.2.0`; PDFs cifrados con AES requieren `pypdf[crypto]`). |
| `python-multipart` | Parseo de `multipart/form-data` (`UploadFile`) | [GitHub](https://github.com/Kludex/python-multipart) · [Docs](https://multipart.fastapiexpert.com/) · [PyPI](https://pypi.org/project/python-multipart/) | **Activo** (`0.0.34`). |

### Testing y herramientas

| Herramienta | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `pytest` | Suite de tests unitarios e integración | [GitHub](https://github.com/pytest-dev/pytest) · [Docs](https://docs.pytest.org/en/stable/) · [PyPI](https://pypi.org/project/pytest/) | **Activo / maduro** (`9.2.0`). |
| `httpx` | Cliente HTTP usado por `TestClient` | [GitHub](https://github.com/encode/httpx) · [Docs](https://www.python-httpx.org/) · [PyPI](https://pypi.org/project/httpx/) | **Mantenimiento acotado** (`0.29.0`; issues/discusiones restringidas en upstream; uso acotado a tests). |
| Docker / Docker Compose | Build de imágenes y entorno local | [Docs](https://docs.docker.com/compose/) · [GitHub](https://github.com/docker/compose) · [Docker Desktop](https://www.docker.com/products/docker-desktop/) | **Activo / maduro**. |
| Postman y Newman | Colección funcional v2.1 y ejecución CLI (`npx newman`) | [Postman](https://www.postman.com/) · [GitHub (`newman`)](https://github.com/postmanlabs/newman) · [npm](https://www.npmjs.com/package/newman) | **Activo** (Postman) / **Mantenimiento acotado** (Newman; Postman impulsa Postman CLI como sucesor). |

### Observaciones de soporte

- **Versiones y tags sin fijar:** `requirements.txt`, `torch` y los tags `python:3.12-slim` / `pgvector/pgvector:pg16` no fijan versión exacta ni *digest*; conviene fijarlos antes de pasar a producción para asegurar builds reproducibles.
- **Ventana de soporte:** Python 3.12 (octubre 2028) y PostgreSQL 16 (noviembre 2028) mantienen soporte oficial vigente.
- **Puntos a monitorear:** `httpx` (actividad upstream acotada), `psycopg[binary]` (evaluar `psycopg[c]` en producción) y eventual migración de `newman` a Postman CLI si se amplía la automatización.
