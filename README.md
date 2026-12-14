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
- [Actualizar documentos (`PUT /api/documents/{id}`)](#actualizar-documentos-put-apidocumentsid)
- [Ingesta de documentos de repositorios (servicio interno, M2-16)](#ingesta-de-documentos-de-repositorios-servicio-interno-m2-16)
- [Sincronización de repos de GitHub (servicio, M2-17)](#sincronización-de-repos-de-github-servicio-m2-17)
- [Sincronizar un repo desde la API (M2-18)](#sincronizar-un-repo-desde-la-api-m2-18)
- [Búsqueda vectorial](#búsqueda-vectorial)
  - [Evaluación de búsqueda (`hit@k` y `MRR`, M2-08)](#evaluación-de-búsqueda-hitk-y-mrr-m2-08)
- [Consulta (`POST /api/query`)](#consulta-post-apiquery)
- [Página de prueba (`/ui`, M2-21)](#página-de-prueba-ui-m2-21)
- [Evidencia suficiente (M2-09)](#evidencia-suficiente-m2-09)
- [Repositorios de GitHub por cliente (M2-15)](#repositorios-de-github-por-cliente-m2-15)
- [Métricas de base de datos](#métricas-de-base-de-datos)
  - [Entorno de prueba (base remota y base local)](#entorno-de-prueba-base-remota-y-base-local)
  - [Qué se probó y qué mide cada operación](#qué-se-probó-y-qué-mide-cada-operación)
  - [Valores medidos y promedios en base remota (Neon)](#valores-medidos-y-promedios-en-base-remota-neon)
  - [Valores medidos y promedios en base local (Docker)](#valores-medidos-y-promedios-en-base-local-docker)
  - [Promedios comparativos (remota vs. local)](#promedios-comparativos-remota-vs-local)
  - [Conclusiones y análisis de optimización de consultas](#conclusiones-y-análisis-de-optimización-de-consultas)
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
   - `MAX_QUERY_CHARS` (`1000` por defecto): longitud máxima de `question` (luego de `strip()`) en `POST /api/query`; si se supera, la API responde 400 `QUERY_TOO_LONG`
   - `EVIDENCIA_BACKEND` (`umbral` por defecto): estrategia para evaluar si la evidencia recuperada alcanza (`umbral` o `desactivado`; cualquier otro valor frena el arranque; ver [Evidencia suficiente (M2-09)](#evidencia-suficiente-m2-09))
   - `UMBRAL_EVIDENCIA` (`0.865` por defecto, rango `(0, 1]`): score mínimo exigido al mejor fragmento cuando `EVIDENCIA_BACKEND=umbral`
   - `JWT_SECRET` (obligatoria, sin valor por defecto; mínimo 32 caracteres/bytes para `HS256`): clave secreta simétrica para JWT. Reemplazar el placeholder de `.env.example` por un secreto aleatorio local (por ejemplo con `python -c "import secrets; print(secrets.token_urlsafe(32))"`) y nunca versionar `.env` ni compartir el valor en logs o repositorios
   - `JWT_ALGORITHM` (`HS256` por defecto): algoritmo simétrico usado para JWT
   - `GITHUB_TOKEN` (opcional, vacío por defecto): token de solo lectura de GitHub para la sincronización de repositorios; sin token GitHub limita a 60 pedidos por hora (con token, 5000) y es obligatorio para repos privados (`GITHUB_API_URL` y `GITHUB_TIMEOUT_SEGUNDOS` también son configurables)
   - `REPOS_POR_CLIENTE` (opcional, vacío por defecto `{}`): JSON en una sola línea que mapea cada `clienteId` a su lista de repositorios de GitHub (ver [Repositorios de GitHub por cliente (M2-15)](#repositorios-de-github-por-cliente-m2-15))
   - `PRECARGAR_MODELO` (`true` por defecto): precarga el modelo de embeddings al arrancar la API; ponerlo en `false` para arrancar más rápido al desarrollar con `--reload`
   - `UI_HABILITADA` (`false` por defecto): habilita la página de prueba `/ui`; no habilitarla en producción

## Levantar el proyecto

Desde la raíz del proyecto, ejecutar:

```bash
docker compose up --build
```

Esto iniciará PostgreSQL con `pgvector` en el puerto `5432` y la API FastAPI en `http://localhost:8000`.

> **Nota sobre el modelo de embeddings y el volumen de PostgreSQL:**
> - El modelo definido en `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small` por defecto) se descarga y precarga **durante el build de la imagen Docker** en `/opt/huggingface/hub` (`HF_HOME=/opt/huggingface`, `HF_HUB_CACHE=/opt/huggingface/hub`, `SENTENCE_TRANSFORMERS_HOME=/opt/huggingface/hub`, fuera de `/app` para no verse afectado por el volumen `.:/app`). De este modo, `docker compose up` arranca e ingesta documentos sin descargar el modelo en runtime.
> - **Precarga al arrancar (`PRECARGAR_MODELO=true`):** durante el `lifespan` de arranque, la API carga el modelo en memoria, hace un encode de prueba y loguea cuánto tardó (por ejemplo, `Modelo de embeddings precargado (intfloat/multilingual-e5-small) en 7.4 s`). Mientras se carga, `/health` todavía no responde, pero el primer pedido (`POST /api/query` o `POST /api/documents`) ya no tarda de más.
> - **Desarrollo con `--reload`:** como Docker Compose corre Uvicorn con `--reload`, cada cambio de código reinicia el proceso y vuelve a cargar el modelo. Para iterar más rápido, poné `PRECARGAR_MODELO=false` en `.env` (el modelo vuelve a cargarse de forma lazy en el primer pedido).
> - **Modo offline (`HF_HUB_OFFLINE=1`):** el `Dockerfile` activa `HF_HUB_OFFLINE=1` después de descargar el modelo en el build, así en ejecución lee solo los archivos de la imagen sin ir a internet (`huggingface.co`). Si cambiás `EMBEDDING_MODEL`, tenés que reconstruir la imagen (`docker compose build api`).
> - **Sync de GitHub (endpoint vs. CLI):** al sincronizar por `POST /api/repos/sync`, el proceso corre dentro de la API y reutiliza el modelo precargado en memoria; el comando CLI `python -m app.services.github_sync` sigue corriendo en un proceso aparte y carga su propio modelo cuando necesita generar embeddings.
> - Las tablas e índices se crean automáticamente al iniciar la API (`Base.metadata.create_all`). Si ya tenías un volumen previo de PostgreSQL creado con un esquema anterior (por ejemplo otra dimensión de embeddings o sin las columnas `content`/`source`/`repo`/`path`/`commit_sha` ni el índice `HNSW`), ejecutá `docker compose down -v` antes de volver a levantar para recrear las tablas e índices desde cero.

### Esquema de base de datos

- **`documents`**: guarda metadatos y texto completo del documento (`id`, `client_id` indexado, `filename`, `file_hash`, `content`, `source` (`"upload"` / `"github"`), `repo`, `path`, `commit_sha`, `created_at`). Define un índice único parcial `uq_documents_client_hash` sobre `(client_id, file_hash) WHERE source = 'upload'` —porque los documentos de GitHub se identifican por `(client_id, repo, path)` y pueden compartir contenido entre repos/rutas o con un upload— y el índice único parcial `uq_documents_client_repo_path` por `(client_id, repo, path)` (`WHERE repo IS NOT NULL AND path IS NOT NULL`), permitiendo múltiples uploads con `repo`/`path` en `NULL`.
- **`chunks`**: guarda los fragmentos del documento (`id`, `document_id`, `chunk_index`, `page_number`, `content`, `embedding` `VECTOR(384)`) junto a un índice `HNSW` sobre `embedding` con clase de operador `vector_cosine_ops`.

> **Importante al actualizar el esquema:** tras reemplazar la restricción `UNIQUE (client_id, file_hash)` por el índice único parcial `(client_id, file_hash) WHERE source = 'upload'` (M2-03), hay que recrear cualquier base creada antes de ese cambio, porque `Base.metadata.create_all` no modifica tablas ni restricciones ya existentes.
> - **Síntoma en una base vieja:** intentar guardar un documento de GitHub con el mismo contenido que un upload existente (o que otro documento de GitHub) falla con: *"La base tiene la restricción vieja UNIQUE (client_id, file_hash) de antes de M2-03, que impide guardar documentos de GitHub con contenido repetido. Hay que recrear la base (ver README, 'Esquema de base de datos')."*
> - **Cómo verificar si una base es vieja:** ejecutar `SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_documents_client_hash';`. Si el resultado termina en `WHERE (source = 'upload'::text)`, la base está al día; si no aparece el `WHERE`, tiene la restricción vieja y hay que recrearla.
> - **Cómo recrear:** en local, `docker compose down -v` y volver a levantar; en Neon (SQL Editor), ejecutar `DROP TABLE IF EXISTS chunks, documents, clientes CASCADE;` (esto borra todos los documentos cargados) y luego reiniciar la API para que `create_all` recree las tablas/índices y cargue `CLIENTES_INICIALES`.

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

Todos los endpoints de documentos, consulta y repositorios (`POST /api/documents`, `PUT /api/documents/{id}`, `GET /api/documents`, `DELETE /api/documents/{id}`, `POST /api/query`, `GET /api/repos` y `POST /api/repos/sync`) requieren un JWT en el header `Authorization`:

```http
Authorization: Bearer <token>
```

`GET /health` sigue siendo público.

- **Algoritmo y clave:** `HS256` firmado con `JWT_SECRET` (rechaza `alg: none` y cualquier otro algoritmo).
- **Payload esperado:** `{"clienteId": "omint", "exp": <timestamp_unix>}` (`exp` es obligatorio). La API opera siempre con el `clienteId` del token (ignora cualquier `clienteId` en form o query) y valida que exista activo en la tabla `clientes`.
- **Orden en `POST /api/documents` y `PUT /api/documents/{id}`:** primero se valida el token y el cliente activo (`Depends(cliente_id_actual)`), y recién después el archivo (presencia, tipo, tamaño 413, vacío y contenido). Así, un archivo de 13 MB o un `.txt` sin token responde **401 `TOKEN_MISSING`** y nuestro código no lo lee ni lo valida (FastAPI parsea el multipart antes de la dependencia; cortarlo antes por `Content-Length` queda como mejora pendiente).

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
  Si se vuelve a enviar el mismo archivo (mismo hash SHA-256) para el mismo cliente, no se reprocesa ni duplica y devuelve un `warning` indicando cómo actualizarlo con `PUT`:
  ```json
  {
    "documentId": "mismo-uuid",
    "chunksCount": 3,
    "alreadyIndexed": true,
    "message": "El documento ya estaba indexado para este cliente.",
    "warning": "El documento no se volvió a procesar porque su contenido ya estaba indexado. Si querés actualizarlo con una nueva versión, usá PUT /api/documents/mismo-uuid adjuntando el archivo nuevo en 'file'."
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

Cada solicitud a `POST /api/documents` o `PUT /api/documents/{id}` (exitosa `201`/`200` o con error `4xx`/`5xx`) emite una línea estructurada a través del logger estándar de Python (visible en `docker compose logs api`), sin exponer credenciales, tokens ni contenido del archivo:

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
| CO-03 | Deduplicación idempotente | El mismo comando de CO-02 | 200, el mismo `documentId` de CO-02, `chunksCount: 1`, `alreadyIndexed: true`, `"message": "El documento ya estaba indexado para este cliente."` y `"warning"` indicando usar `PUT /api/documents/{id}` | Postman: Ingesta OK / PDF repetido (200). pytest: `test_ingesta_idempotente_no_duplica_documento`, `test_post_documento_ya_indexado_incluye_aviso_de_put`, `test_log_ingesta_documento_duplicado_200` |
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

Cubre CO-01 a CO-04, CO-06 a CO-08, CO-09 con `grande.pdf`, CO-10, CO-12 (sin el conteo de chunks) y CO-13 a CO-16, con las salvedades de "(parcial)". Quedan solo manuales CO-05, CO-09 con `justo12.pdf` y CO-11. La colección borra y vuelve a subir el `chico.pdf` de `omint`, así que conviene correrla después de los casos manuales o sobre una base limpia. En la carpeta **Repos**, el caso `Sync repo del cliente (200)` requiere tener un repo real en `REPOS_POR_CLIENTE` y pasar `--env-var "repoSync=owner/nombre"` (si no está configurado, ese caso falla y es esperable).

### Casos de oro pendientes

El endpoint `POST /api/query` ya está disponible con evaluación de evidencia suficiente (M2-10); los casos de oro completos de consulta (incluido el filtro por `repos`) se completan en M2-22:

| Caso | Cómo se corre | Resultado esperado |
|---|---|---|
| `POST /api/query` con evidencia suficiente (`"¿Cómo registro un débito?"`) | `[IO.File]::WriteAllText("$PWD\consulta.json", '{"question": "¿Cómo registro un débito?", "k": 5}')` y `curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@consulta.json" http://localhost:8000/api/query` | 200 OK; `sufficientEvidence: true`, `reason: "score_suficiente"`, `bestScore >= threshold` (`0.865`), `message: "Se encontró evidencia suficiente en la documentación."`, y hasta 5 chunks del documento esperado (`05-alertas-y-debitos.md` / `Manual_OMINT_Auditor.pdf`) ordenados por `score` descendente |
| `POST /api/query` sin evidencia / fuera de tema (`"¿Quién ganó el mundial de fútbol 2022?"`) | `[IO.File]::WriteAllText("$PWD\consulta.json", '{"question": "¿Quién ganó el mundial de fútbol 2022?", "k": 5}')` y `curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@consulta.json" http://localhost:8000/api/query` | 200 OK (con `EMBEDDING_PROVIDER=sentence-transformers`); `sufficientEvidence: false`, `reason: "score_bajo_umbral"`, `bestScore < threshold`, `message: "No se encontró evidencia suficiente en la documentación para responder la pregunta."`, y `results` sigue trayendo los fragmentos revisados |

El set de preguntas de Omint para evaluar la búsqueda y el clasificador Nivel 1 / Nivel 2, y cómo validarlo, está en [`eval/README.md`](eval/README.md). El informe comparativo del spike de Laya frente al baseline por umbral (M2-11) está en [`docs/spike-laya.md`](docs/spike-laya.md).

## Listar y borrar documentos

El `clienteId` se obtiene siempre del header `Authorization: Bearer <token>` en un único lugar (`app/api/cliente_actual.py`): si el token falta, es inválido o está vencido responde `401` (`TOKEN_MISSING`, `TOKEN_INVALID` o `TOKEN_EXPIRED` con `WWW-Authenticate: Bearer`); si el cliente no existe o está inactivo responde `400 UNKNOWN_CLIENT`.

- `GET /api/documents` (con `Authorization: Bearer <token>`) devuelve **200** con los documentos del cliente, del más nuevo al más viejo, sin el texto completo ni los embeddings. Incluye `repo`, `path` y `commitSha` (`null` en documentos subidos manualmente con `source: "upload"`, poblados en documentos sincronizados con `source: "github"`). Si no tiene ninguno, devuelve `[]`.
  ```json
  [
    {
      "id": "uuid",
      "filename": "manual.pdf",
      "fileHash": "sha256-del-archivo",
      "source": "upload",
      "repo": null,
      "path": null,
      "commitSha": null,
      "chunksCount": 3,
      "createdAt": "2026-12-02T12:00:00Z"
    }
  ]
  ```
- `DELETE /api/documents/{id}` (con `Authorization: Bearer <token>`) borra el documento y sus chunks y responde **204** sin cuerpo. Si el documento no existe o es de otro cliente, responde 404 `DOCUMENT_NOT_FOUND`, sin revelar si existe para otro cliente. Si el `id` no es un UUID, responde 422 `VALIDATION_ERROR`. Después de borrarlo, volver a subir el mismo archivo da 201.

## Actualizar documentos (`PUT /api/documents/{id}`)

Permite reemplazar el contenido de un documento existente del cliente autenticado (`.pdf` o `.md`, enviado como `multipart/form-data` en el campo `file`) manteniendo su `documentId`. Recalcula texto, fragmentos y embeddings antes de escribir y reemplaza los chunks viejos por los nuevos en una única transacción atómica (`SELECT ... FOR UPDATE`, `flush`/`commit`, y `rollback` ante cualquier error).

```powershell
curl.exe -si -X PUT -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf "http://localhost:8000/api/documents/$ID"
```

- **200 OK (`updated: true`):** el documento se actualizó y se recalcularon sus fragmentos y vectores:
  ```json
  {
    "documentId": "uuid-del-documento",
    "chunksCount": 4,
    "updated": true,
    "message": "Documento actualizado correctamente."
  }
  ```
- **200 OK (`updated: false`):** el archivo enviado tiene el mismo SHA-256 que el ya indexado para ese documento; no se reprocesa ni modifica:
  ```json
  {
    "documentId": "uuid-del-documento",
    "chunksCount": 4,
    "updated": false,
    "message": "El archivo enviado es idéntico al ya indexado; no se realizaron cambios."
  }
  ```
- **404 `DOCUMENT_NOT_FOUND`:** el documento no existe o pertenece a otro cliente (sin revelar si existe para otro cliente).
- **409 `DUPLICATE_DOCUMENT`:** el contenido enviado ya está indexado en **otro** upload del mismo cliente (preserva el índice único parcial `(client_id, file_hash) WHERE source = 'upload'`; aplica solo entre uploads).
- **400 / 401 / 413 / 422 / 500:** aplica las mismas validaciones de autenticación, cliente activo, UUID de ruta y archivo (`.pdf` / `.md`, tamaño máximo, vacío, contenido válido) que `POST /api/documents`.

## Ingesta de documentos de repositorios (servicio interno, M2-16)

El servicio `ingest_repo_document(db, client_id, repo, path, commit_sha, file_bytes)` (`app/services/ingestion.py`) ingesta o reemplaza un archivo `.md` proveniente de un repositorio de GitHub e identifica cada documento por `(client_id, repo, path)` con `source = "github"` (no por hash, de modo que el mismo contenido puede coexistir con uploads o en otros repos/paths). Normaliza `path` (reemplaza `\` por `/`, quita `./` y `/` iniciales, rechaza rutas vacías o con `..` y exige extensión `.md`) y devuelve `ResultadoIngestaRepo(document_id, chunks_count, accion)` con una de tres acciones:

- **`"creado"`:** no existía un documento para `(client_id, repo, path)`; extrae el texto, genera chunks y embeddings y persiste el documento y sus fragmentos (con reintento único si ocurre una carrera sobre `uq_documents_client_repo_path`).
- **`"sin_cambios"`:** el documento ya existe con el mismo `file_hash`; no reprocesa ni vuelve a vectorizar (si `commit_sha` cambió, actualiza solo `commit_sha`).
- **`"actualizado"`:** el documento existe con otro `file_hash`; calcula texto y embeddings antes de escribir y, con la fila bloqueada (`SELECT ... FOR UPDATE`), reemplaza los chunks y metadatos en una sola transacción manteniendo el mismo `document_id`.

Este servicio todavía no tiene endpoint HTTP ni descarga archivos desde GitHub: lo consume la sincronización de repositorios (incluido el borrado de archivos eliminados) en **M2-17** (el endpoint HTTP se agrega en **M2-18**).

En bases creadas antes de M2-03 es necesario recrear el esquema para que funcione con contenidos repetidos (ver la nota en [Esquema de base de datos](#esquema-de-base-de-datos)).

## Sincronización de repos de GitHub (servicio, M2-17)

El módulo `app/services/github_sync.py` ofrece el cliente `ClienteGitHub` (sobre `httpx.Client`) y el servicio `sincronizar_repo(db, client_id, repo, rama, carpeta=None, github=None) -> ResumenSync` para sincronizar los archivos `.md` en alcance de un repositorio de GitHub (`owner/nombre`) para un cliente, reutilizando `ingest_repo_document` (M2-16).

- **Alcance:** solo se procesan archivos terminados en `.md` (sin distinguir mayúsculas) y, si se indica `carpeta` (normalizada con `strip()` y sin `/` en los extremos), únicamente los que están dentro de `carpeta/...` (por ejemplo, `docs` no incluye `docs2/a.md`). El resto se ignora.
- **Detección de cambios sin tabla adicional:** no agrega tablas ni columnas. Consulta `SELECT DISTINCT commit_sha FROM documents WHERE client_id = :c AND source = 'github' AND repo = :r` y lo compara contra el `head` de la rama en GitHub para elegir uno de tres modos:
  - **`"sin_cambios"`:** existe un único `commit_sha` guardado y coincide con `head`; devuelve sin pedir árbol, compare ni contenidos.
  - **`"compare"`:** existe un único `commit_sha` distinto de `head`; llama a `GET /repos/{repo}/compare/{base}...{head}` y procesa solo archivos `added`, `modified`, `changed`, `copied`, `removed` y `renamed` en alcance. Si GitHub responde `404`, el `status` no es `"ahead"` o la lista alcanza 300 archivos (límite de GitHub), cae automáticamente a modo `"completo"`.
  - **`"completo"`:** se usa en el primer sync (sin filas), si hay más de un `commit_sha` distinto (un sync anterior quedó a medias) o ante fallback de `compare`. Descarga el árbol recursivo (`git/trees/{head}?recursive=1`), ingesta cada `.md` en alcance y luego borra los documentos ausentes del árbol.
- **Borrado seguro:** borra explícitamente `chunks` y luego `documents` filtrando siempre por `client_id`, `source = 'github'` y `repo` (nunca toca uploads, otros repos del cliente ni documentos de otro cliente). Si `git/trees` falla o llega con `truncated: true`, lanza `GitHubError` **antes** de borrar nada.
- **Errores por archivo:** si un archivo supera `MAX_UPLOAD_MB` o falla su descarga/ingesta (`GitHubError`, `IngestionError`, `ValueError`, `MDWithoutTextError` o `InvalidMDError`), se hace `rollback`, se registra en `resumen.errores` y se continúa con el resto. Cuando no hay errores, se actualiza `commit_sha = head` en todos los documentos del repo; si hubo algún error, `commit_sha` queda en `NULL` en los documentos del repo, para que el próximo sync sea completo y reintente; mientras un archivo siga fallando, cada sync de ese repo es completo, y `GET /api/repos` muestra el último commit vacío.
- **Token y límite de pedidos (`GITHUB_TOKEN`):** es opcional para repos públicos, pero sin token GitHub permite solo **60 pedidos por hora** (con token, **5000**), y es obligatorio para repos privados. El token nunca se loguea ni se incluye en mensajes de error.
- **Concurrencia (lock):** al iniciar toma un advisory lock de PostgreSQL (`pg_try_advisory_lock(hashtext('github_sync:<client_id>:<repo_en_minusculas>'))`) en una conexión dedicada abierta durante todo el sync (liberada en `finally`). Si ya hay un sync corriendo para ese cliente y repo, lanza `SyncEnCursoError`.
- **Ejecución manual desde la terminal:**

```bash
docker compose exec api python -m app.services.github_sync omint owner/repo main docs
```

(El argumento `carpeta` es opcional; imprime el `ResumenSync` en JSON legible y devuelve código de salida `1` si el cliente no existe/está inactivo o ante `GitHubError` / `SyncEnCursoError`.)

El endpoint HTTP para disparar esta sincronización de forma manual está documentado en [Sincronizar un repo desde la API (M2-18)](#sincronizar-un-repo-desde-la-api-m2-18).

### Probar con un repo real

1. Crear un repo **público** en GitHub con algunos `.md` dentro de `docs/` (y un `README.md` en la raíz, que tiene que quedar fuera del sync).
2. En `.env` (no en `.env.example`):
   - Agregar el repo a `REPOS_POR_CLIENTE`, con el mismo `owner/nombre` (y las mismas mayúsculas) que se va a pasar al comando: el comando no lee esa variable, pero `GET /api/repos` sí.
   - Si el repo es privado: `GITHUB_TOKEN` con un *fine-grained token* limitado a ese repo y permiso *Contents: Read-only*.
   - Recrear la API para que tome el `.env`: `docker compose up -d --force-recreate api`.

   > El sync escribe en la base de `DATABASE_URL`: si el `.env` apunta a Neon, los documentos quedan en Neon (y se consultan desde su SQL Editor, no con `docker compose exec db psql`).

3. Primer sync:

   ```bash
   docker compose exec api python -m app.services.github_sync omint owner/nombre main docs
   ```

   Esperado: `"modo": "completo"` y `"nuevos"` igual a la cantidad de `.md` dentro de `docs/`. La primera ejecución tarda unos segundos más porque carga el modelo de embeddings. Ejemplo de salida:

   ```json
   {
     "repo": "owner/nombre",
     "rama": "main",
     "commit_sha": "0aface06d646cd89cc2bf9a75ce95859322218bc",
     "modo": "completo",
     "nuevos": 2,
     "actualizados": 0,
     "sin_cambios": 0,
     "borrados": 0,
     "errores": []
   }
   ```

4. Verificar:
   - En la base: `SELECT repo, filename, path, left(commit_sha, 7) FROM documents WHERE source = 'github' ORDER BY repo, path;`. Solo aparecen los `.md` de `docs/`, todos con el commit del sync.
   - `GET /api/repos`: `documentsCount` y `lastCommitSha` del repo. `lastSyncAt` sale del `created_at` del documento más nuevo, así que **no cambia cuando un documento se actualiza** (limitación conocida, sin cambios de esquema).
   - `POST /api/query` con una pregunta sobre esos `.md`: los resultados traen `source: "github"`, `repo` y `path`. En los `.md`, `page` es el número de sección (`##`), no una página.
5. Repetir el comando sin cambios en GitHub → `"modo": "sin_cambios"` (un solo pedido a GitHub).
6. En GitHub, editar un `.md`, borrar otro y crear uno nuevo; repetir el comando → `"modo": "compare"` con `actualizados: 1`, `borrados: 1` y `nuevos: 1`. El documento editado mantiene su `documentId` y la consulta devuelve el texto nuevo.
7. (Opcional) Agregar un `.md` con solo espacios → aparece en `errores` y `GET /api/repos` muestra `lastCommitSha: null`; al borrarlo o corregirlo, el sync siguiente es `"completo"` y vuelve a quedar al día.
8. Limpieza: `DELETE FROM documents WHERE source = 'github' AND repo = 'owner/nombre';` (los chunks se borran en cascada) y quitar el repo de `REPOS_POR_CLIENTE`.

**Problemas frecuentes:**

- **`GitHub respondió 404` en `branches/main` sin token:** el repo es privado, el nombre o la rama no coinciden, o la cuenta de GitHub está restringida (sus repos públicos no se ven sin sesión). Verificar abriendo `https://api.github.com/repos/owner/nombre` en una ventana de incógnito; si da 404, usar `GITHUB_TOKEN` u otra cuenta.
- **`GET /api/repos` devuelve `[]`:** `REPOS_POR_CLIENTE` no está en `.env`, no se recreó el contenedor, o el token es de otro cliente. Para ver lo que lee la API: `docker compose exec api python -c "from app.config import settings; print(settings.repos_por_cliente)"`.
- **`GitHub respondió 403: límite de pedidos alcanzado`:** sin token hay 60 pedidos por hora (un sync completo usa uno por archivo, más dos). Configurar `GITHUB_TOKEN`.
- **Logs de `huggingface.co` (404, aviso de `HF_TOKEN`):** son chequeos de la librería al cargar el modelo (que ya viene en la imagen); no afectan.

## Sincronizar un repo desde la API (M2-18)

Permite disparar manualmente la sincronización de un repositorio de GitHub configurado para el cliente autenticado (`POST /api/repos/sync`), reutilizando el servicio `sincronizar_repo` (M2-17) y el modelo de embeddings ya precargado en la API.

- El cliente se toma siempre del JWT (`Authorization: Bearer <token>`).
- La `rama` y la `carpeta` se leen desde `REPOS_POR_CLIENTE` para ese cliente (no se aceptan en el body); el nombre del repositorio se busca sin distinguir mayúsculas y se sincroniza usando el nombre exacto configurado.
- El endpoint corre de forma síncrona en el threadpool de FastAPI porque el sync realiza llamadas a GitHub y calcula embeddings.

### Request

```http
POST /api/repos/sync
Authorization: Bearer <token>
Content-Type: application/json

{"repo": "Andony0103/rag-docs"}
```

- `repo` *(obligatorio, string)*: se recorta con `strip()`. Si falta, no es string, queda vacío o llegan campos extra (`rama`, `carpeta`, `clienteId`, etc.) → **422 `VALIDATION_ERROR`**.

Ejemplo en PowerShell (con `$TOKEN` generado como en [Autenticación](#autenticación)):

```powershell
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" -d '{"repo":"owner/nombre"}' http://localhost:8000/api/repos/sync
```

### Response (`200 OK`)

```json
{
  "repo": "Andony0103/rag-docs",
  "branch": "main",
  "folder": "docs",
  "commitSha": "abc123...",
  "mode": "compare",
  "nuevos": 1,
  "actualizados": 2,
  "sinCambios": 0,
  "borrados": 1,
  "erroresCount": 1,
  "errores": [
    {
      "path": "docs/vacio.md",
      "motivo": "El archivo .md no contiene texto."
    }
  ]
}
```

- `mode`: `"sin_cambios"`, `"compare"` o `"completo"`.
- `folder`: carpeta configurada en `REPOS_POR_CLIENTE` o `null` si se sincroniza todo el repo.
- Si hubo errores puntuales en algún archivo, igual responde **200 OK** porque la sincronización terminó y el detalle queda en `errores` (`erroresCount` coincide con `errores.length`).

### Errores posibles

| Status | Código | Cuándo pasa |
| --- | --- | --- |
| `401` | `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED` | Falta el header `Authorization: Bearer <token>`, el token es inválido o está vencido. |
| `400` | `UNKNOWN_CLIENT` | El `clienteId` del token no existe o está inactivo. |
| `404` | `REPO_NOT_FOUND` | El repo no está configurado para ese cliente o está inactivo (no revela si existe para otro cliente). |
| `409` | `SYNC_IN_PROGRESS` | Ya hay otra sincronización en curso para ese cliente y repositorio (advisory lock de PostgreSQL). |
| `502` | `GITHUB_UNAVAILABLE` | Error al comunicarse con GitHub (401/403/404/429/5xx, timeout o error de red); el mensaje nunca expone `GITHUB_TOKEN`. |
| `422` | `VALIDATION_ERROR` | Falta `repo`, está vacío/solo espacios, tipo inválido o incluye campos extra. |
| `500` | `INTERNAL_ERROR` | Error inesperado del servidor; el detalle va solo al log. |

Cada pedido emite una línea de log sin token ni JWT: `Sync manual clienteId=<id> repo=<repo> status=<status> modo=<modo|-> duracion_ms=<ms>`.

### Sync programado (opcional)

- **Cómo se prende:** con `SYNC_INTERVALO_MINUTOS=15` en el `.env`, un hilo de fondo sincroniza cada 15 minutos todos los repos activos de los clientes activos de `REPOS_POR_CLIENTE`. Con `SYNC_AL_ARRANCAR=true`, además corre una ronda apenas arranca la API, sin bloquear el arranque.
- **Default:** `SYNC_INTERVALO_MINUTOS=0` lo apaga. Si no es 0, tiene que estar entre 5 y 1440; si no, la API no arranca.
- **Costo en GitHub:** cada repo sin cambios gasta 1 pedido por ronda; un repo con cambios gasta más (compare y descargas). Sin `GITHUB_TOKEN` el límite es 60 pedidos por hora: por ejemplo, 2 repos cada 5 minutos = 24 por hora.
- **Convive con el sync manual:** gracias al advisory lock, si el repo ya se está sincronizando (`POST /api/repos/sync` u otro proceso), ese repo se saltea en la ronda. Con varios workers o réplicas, cada proceso corre su propio hilo y el lock evita que dos syncs del mismo repo corran juntos.
- **Log:** cada ronda deja `Sync programado ronda terminada repos=<n> ok=<n> sin_cambios=<n> en_curso=<n> errores=<n> archivos_con_error=<n> ...` (con Docker: `docker compose logs api`).

## Búsqueda vectorial

El servicio `buscar_fragmentos` (`app/services/busqueda.py`) resuelve la recuperación de fragmentos por cliente sin depender de HTTP (recibe el `cliente_id` ya validado):

- **Flujo:** genera el vector de la pregunta con `get_embedding_provider().embed_query(pregunta)` (que antepone `"query: "` para `intfloat/multilingual-e5-small`), consulta `chunks` en join con `documents` usando distancia coseno de `pgvector` (`<=>`), filtra por `documents.client_id = :cliente_id` (y opcionalmente por `documents.repo IN (...)` si se pasa `repos`) y devuelve hasta `k` objetos `ResultadoBusqueda` ordenados de mayor a menor `score` (o `[]` si el cliente no tiene fragmentos).
- **`score`:** se calcula como `1 - distancia_coseno`. Con embeddings normalizados L2, un valor más cercano a `1.0` indica mayor similitud semántica (una coincidencia exacta da distancia `0` y `score = 1.0`).
- **Escaneo iterativo HNSW (`pgvector >= 0.8`):** por defecto, un índice HNSW recupera solo los ~`ef_search` (`40`) vecinos más cercanos de toda la tabla antes de aplicar el filtro por cliente; en una tabla multicliente eso puede devolver menos de `k` resultados (o ninguno) aunque el cliente tenga fragmentos. Por eso el servicio ejecuta `SET LOCAL hnsw.iterative_scan = strict_order` (orden exacto por distancia) y `SET LOCAL hnsw.ef_search = max(40, k)` antes de la consulta.
- **Alcance y límite:** los `SET LOCAL` aplican únicamente hasta el fin de la transacción activa de la sesión (no se filtran a otras sesiones del pool). El escaneo iterativo tiene un tope configurado en `hnsw.max_scan_tuples` (`20000` por defecto), por lo que un cliente con muy pocos chunks dentro de una tabla enorme podría recibir menos de `k` resultados.

### Evaluación de búsqueda (`hit@k` y `MRR`, M2-08)

El módulo `python -m eval.busqueda` (`eval/busqueda.py`) evalúa la recuperación sobre las **76 preguntas de Nivel 1** de `eval/preguntas_omint.jsonl` usando la ingesta (`ingest_pdf_document`) y búsqueda reales (`buscar_fragmentos`). Un resultado cuenta como acierto cuando algún fragmento recuperado contiene la `evidencia` literal (con espacios normalizados) de cualquiera de las respuestas esperadas. Cuando se pasa `--manuales`, ingesta los PDF en un **cliente temporal aislado** (`eval-busqueda-<id>`) que se elimina al finalizar sin tocar los datos de `omint`.

```powershell
# Evaluación con la configuración base (CHUNK_SIZE=500, CHUNK_OVERLAP=100) contra la base local de Docker
docker compose run --rm --no-deps `
  -e HF_HUB_OFFLINE=1 `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v C:\ruta\manuales-omint:/manuales:ro `
  api python -m eval.busqueda --manuales /manuales

# Comparación de múltiples configuraciones de chunking + referencia de umbral (M2-09)
docker compose run --rm --no-deps `
  -e HF_HUB_OFFLINE=1 `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v C:\ruta\manuales-omint:/manuales:ro `
  api python -m eval.busqueda --manuales /manuales --config 300:60 --config 500:100 --config 500:150 --config 800:150 --config 1000:200 --evaluar-umbral
```

También acepta variables de entorno (`CHUNK_SIZE` / `CHUNK_OVERLAP`), flags individuales (`--chunk-size` / `--chunk-overlap`) y modo solo lectura sobre un cliente ya indexado omitiendo `--manuales` (`--cliente omint`).

**Resultados iniciales (2026-12-09)** — PostgreSQL 16 + `pgvector` local (`db`), `intfloat/multilingual-e5-small` (384 dims), `Manual_OMINT_Auditor.pdf` y `Manual_OMINT_Supervisor.pdf` (v3.0), `76` preguntas Nivel 1 (`k = 5`):

| `CHUNK_SIZE / OVERLAP` | Chunks | `hit@1` | `hit@3` | `hit@5` | `MRR` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `300 / 60` | 215 | 36.8 % (28/76) | 55.3 % (42/76) | 65.8 % (50/76) | `0.477` |
| **`500 / 100` (base)** | **135** | **42.1 % (32/76)** | **64.5 % (49/76)** | **76.3 % (58/76)** | **`0.544`** |
| `500 / 150` | 144 | 39.5 % (30/76) | 65.8 % (50/76) | 69.7 % (53/76) | `0.523` |
| **`800 / 150`** | **90** | **44.7 % (34/76)** | **67.1 % (51/76)** | **82.9 % (63/76)** | **`0.586`** |
| `1000 / 200` | 73 | 47.4 % (36/76) | 68.4 % (52/76) | 75.0 % (57/76) | `0.586` |

- **Base (`500 / 100`):** acierta el `76.3 %` en top 5 (`42.1 %` en el puesto 1) y parte 1 evidencia entre chunks (`P052`).
- **`800 / 150` (mejor equilibrio para `#24`):** mejora todas las métricas frente a la base (`hit@5` llega a `82.9 %`, `MRR` a `0.586`), no corta ninguna evidencia y guarda un 33 % menos de chunks.
- **`1000 / 200`:** logra el mejor `hit@1` (`47.4 %`) y la mejor separación Nivel 1 vs. Nivel 2 para `M2-09` (`umbral 0.865`), pero pierde recall en `hit@5` (`75.0 %`). Más opciones de uso en [`eval/README.md`](eval/README.md).

## Consulta (`POST /api/query`)

Recibe una pregunta del cliente autenticado, devuelve los fragmentos más similares de sus documentos indexados e informa si la evidencia recuperada alcanza para responder (todavía sin filtro por `repos`).

**Por qué es `POST` y no `GET`:** con `GET /api/query?q=...`, la pregunta queda en la URL y `uvicorn` la escribe en su log de acceso (`docker compose logs api`). Enviarla en el body JSON de un `POST` evita exponer el texto de las consultas en URLs, proxies y logs de acceso.

### Request

```http
POST /api/query
Authorization: Bearer <token>
Content-Type: application/json

{"question": "¿Cómo registro un débito?", "k": 5}
```

- `question` *(obligatorio, string)*: se recorta con `strip()`. Si falta, no es string, queda vacío o solo contiene espacios → **422 `VALIDATION_ERROR`**. Si su largo (tras `strip()`) supera `MAX_QUERY_CHARS` (`1000` por defecto) → **400 `QUERY_TOO_LONG`**.
- `k` *(opcional, entero estricto entre `1` y `20`, por defecto `5`)*: valores fuera de rango, decimales, strings (`"5"`) o booleanos (`true`) → **422 `VALIDATION_ERROR`**.
- Campos extra en el body (por ejemplo `repos`) → **422 `VALIDATION_ERROR`** (`extra="forbid"`).
- **Orden de validación:** primero se valida el token y el cliente activo (`Depends(cliente_id_actual)`), y después los campos del body: sin token y con un JSON de campos inválidos (por ejemplo `{"k": 0}`) responde **401 `TOKEN_MISSING`**. Excepción: un body que **no es JSON válido** responde **422 `VALIDATION_ERROR`** incluso sin token, porque FastAPI parsea el cuerpo antes de ejecutar las dependencias (mismo comportamiento que el multipart en `POST /api/documents`).

Ejemplo en PowerShell (escribe el JSON en UTF-8 sin BOM para que las tildes lleguen bien):

```powershell
[IO.File]::WriteAllText("$PWD\consulta.json", '{"question": "¿Cómo registro un débito?", "k": 3}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@consulta.json" http://localhost:8000/api/query
```

### Response (`200 OK`)

```json
{
  "question": "¿Cómo registro un débito?",
  "k": 5,
  "sufficientEvidence": true,
  "bestScore": 0.8977,
  "threshold": 0.865,
  "reason": "score_suficiente",
  "message": "Se encontró evidencia suficiente en la documentación.",
  "resultsCount": 5,
  "results": [
    {
      "content": "Para registrar un débito ingrese a la pestaña Débitos…",
      "score": 0.8977,
      "documentId": "3f2a…",
      "filename": "Manual_OMINT_Auditor.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 12,
      "chunkIndex": 31
    }
  ]
}
```

- `question`: pregunta ya sin espacios en los extremos.
- `sufficientEvidence` (`bool`): `true` si la evidencia recuperada alcanza según el evaluador configurado (`EVIDENCIA_BACKEND`), `false` en caso contrario.
- `bestScore` (`float | null`): mayor `score` entre los fragmentos recuperados, redondeado a 4 decimales (`null` cuando no hay resultados). La decisión se toma con el score sin redondear, por lo que en casos límite `bestScore` redondeado puede coincidir con `threshold` aun con `sufficientEvidence: false` (por ejemplo, `0.86496` se muestra como `0.865` pero es menor que `0.865`).
- `threshold` (`float | null`): umbral aplicado (`UMBRAL_EVIDENCIA`, `0.865` por defecto), o `null` con `EVIDENCIA_BACKEND=desactivado`.
- `reason` (`string`): motivo de la decisión (`"score_suficiente"`, `"score_bajo_umbral"`, `"sin_resultados"` o `"evaluacion_desactivada"`).
- `message` (`string`): mensaje legible según `reason`:
  - `score_suficiente` / `evaluacion_desactivada` → `"Se encontró evidencia suficiente en la documentación."`
  - `score_bajo_umbral` → `"No se encontró evidencia suficiente en la documentación para responder la pregunta."`
  - `sin_resultados` → `"No hay documentos indexados para responder la pregunta."`
- `results`: siempre se devuelve completo con los hasta `k` fragmentos recuperados ordenados de mayor a menor `score` (redondeado a 4 decimales), **también cuando falta evidencia** (no se filtra por umbral: son las fuentes revisadas). Si el cliente no tiene documentos indexados, responde **200** con `"sufficientEvidence": false`, `"bestScore": null`, `"reason": "sin_resultados"`, `"resultsCount": 0` y `"results": []`.

### Filtrar por repositorios (M2-19)

El body de `POST /api/query` acepta el campo opcional `repos` (`list[str] | null`, entre `1` y `10` elementos):

- Si se omite o es `null`, busca en toda la documentación del cliente (uploads y repos) y responde `"repos": null`.
- Si se indica una lista, restringe la búsqueda únicamente a esos repositorios de GitHub del cliente (**los uploads quedan excluidos**) y devuelve los nombres exactos de `REPOS_POR_CLIENTE` en `"repos"` (normalizando espacios, mayúsculas y duplicados).
- Si algún repo no está configurado para el cliente o está inactivo responde **400 `UNKNOWN_REPO`** (sin revelar nombres). Si la lista es vacía, supera 10 elementos o incluye valores vacíos/no string responde **422 `VALIDATION_ERROR`**.

```json
{"question": "¿Cómo registro un débito?", "k": 5, "repos": ["owner/nombre"]}
```

### Errores posibles

- **401 `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED`:** falta el token Bearer, es inválido o está vencido.
- **400 `UNKNOWN_CLIENT`:** el `clienteId` del token no existe o está inactivo.
- **400 `QUERY_TOO_LONG`:** `question` (tras `strip()`) supera `MAX_QUERY_CHARS`.
- **400 `UNKNOWN_REPO`:** alguno de los repositorios indicados en `repos` no está configurado o está inactivo para el cliente.
- **422 `VALIDATION_ERROR`:** falta `question`, está vacío, `k` fuera de `1..20` o de tipo inválido, `repos` inválido, campo extra o body no JSON.
- **405 `METHOD_NOT_ALLOWED`:** por ejemplo `GET /api/query`.
- **500 `INTERNAL_ERROR`:** error inesperado (por ejemplo falla al calcular el embedding); el detalle va solo al log del servidor.

### Log de consulta

Cada consulta respondida (`200` en nivel `INFO` y `400 QUERY_TOO_LONG` en nivel `WARNING`) emite una línea en el logger `app.api.consulta` **sin el texto de la pregunta** (`mejor_score=-` cuando no hay resultados; `evidencia_suficiente=- motivo=-` en `400 QUERY_TOO_LONG`):

```text
Consulta POST /api/query clienteId=omint largo_pregunta=26 k=5 resultados=5 mejor_score=0.8977 evidencia_suficiente=true motivo=score_suficiente codigo=200 duracion_ms=41.27
```

## Página de prueba (`/ui`, M2-21)

La API incluye una página HTML simple en `GET /ui` pensada para hacer consultas de prueba y demostraciones en vivo contra `POST /api/query` directamente desde el navegador, sin necesidad de abrir Postman.

- **Cómo habilitarla:** agregar `UI_HABILITADA=true` en `.env` (no en `.env.example`) y recrear el contenedor para que lea la nueva variable:

  ```bash
  docker compose up -d --force-recreate api
  ```

- **Acceso:** abrir `http://localhost:8000/ui` en el navegador.
- **Token:** generar un JWT temporal con el comando de [Generar un token de prueba (30 minutos)](#generar-un-token-de-prueba-30-minutos) (sección [Autenticación](#autenticación)) y pegarlo en el campo de token.
- **Qué muestra:** un aviso destacado indicando **Evidencia suficiente** o **Falta evidencia**, el mejor score comparado contra el umbral y el motivo de la decisión, el tiempo de respuesta en milisegundos y todas las fuentes revisadas en orden de score con su página (PDF) o sección (`.md` y repos de GitHub), incluso cuando falta evidencia.
- **Manejo del token:** el campo se oculta por defecto (con botón para mostrar u ocultar) y el token **no se guarda** en `localStorage`, `sessionStorage` ni cookies; vive únicamente en memoria mientras la página permanece abierta.
- **Deshabilitada por defecto:** con `UI_HABILITADA=false`, `GET /ui` responde `404` (`{"error": "NOT_FOUND", ...}`), igual que cualquier ruta inexistente. No habilitarla en producción.

## Evidencia suficiente (M2-09)

El servicio `app/services/evidencia.py` (`get_evaluador_evidencia()`) recibe los fragmentos devueltos por `buscar_fragmentos` y decide si **la evidencia encontrada alcanza** para responder o si **falta evidencia**, devolviendo una `DecisionEvidencia(suficiente, mejor_score, umbral, backend, motivo)` sin acoplarse a HTTP ni a la base de datos. La interfaz abstracta `EvaluadorEvidencia` deja preparada la incorporación futura de otros backends (como Laya) sin modificar a quienes la consumen.

- **Regla con `EVIDENCIA_BACKEND=umbral` (por defecto):** toma el máximo `score` entre los fragmentos recuperados (sin asumir orden). Si `mejor_score >= UMBRAL_EVIDENCIA`, la evidencia alcanza (`suficiente=True`, `motivo="score_suficiente"`); si `mejor_score < UMBRAL_EVIDENCIA`, falta evidencia (`suficiente=False`, `motivo="score_bajo_umbral"`). Si no hubo resultados, devuelve `suficiente=False` con `mejor_score=None` y `motivo="sin_resultados"`.
- **Modo `EVIDENCIA_BACKEND=desactivado`:** pensado para tests y comparaciones; no aplica umbral (`umbral=None`) y considera suficiente cualquier lista con al menos un fragmento (`motivo="evaluacion_desactivada"`), aunque sin resultados sigue devolviendo `suficiente=False` (`motivo="sin_resultados"`).
- **Por qué `0.865`:** ese umbral surge del spike comparativo de Laya frente al baseline por umbral ([`docs/spike-laya.md`](docs/spike-laya.md), M2-11) sobre el set de 116 preguntas de Omint con `intfloat/multilingual-e5-small` y chunking `500/100`. Si cambian el modelo de embeddings o el tamaño/solapamiento de chunks (por ejemplo, M2-08 observó mejor `hit@5` con `800/150`), hay que **volver a medir el umbral** ejecutando `python -m eval.baseline_umbral`.
- **Proveedor `fake`:** con `EMBEDDING_PROVIDER=fake` los vectores son pseudoaleatorios y los `score` no reflejan similitud semántica, por lo que el umbral `0.865` no aplica.
- **Alcance actual:** desde **M2-10**, esta decisión se evalúa en cada consulta de `POST /api/query` y se incluye en su respuesta (`sufficientEvidence`, `bestScore`, `threshold`, `reason`, `message`) y en sus logs (`evidencia_suficiente`, `motivo`).

## Repositorios de GitHub por cliente (M2-15)

Cada cliente puede tener configurada una lista de repositorios de GitHub de los que se indexará documentación (`.md`). **No existe una tabla `repositorios`:** la base ya existe y no se modifica desde la API, así que la lista se define por configuración en `REPOS_POR_CLIENTE` (de forma análoga a `CLIENTES_INICIALES` en `app/database.py`) y el estado de cada repo se calcula dinámicamente desde la tabla `documents` (`source = 'github'`, `repo`, `commit_sha`, `created_at`).

### Configuración (`REPOS_POR_CLIENTE`)

En el `.env` (una sola línea, con comillas simples):

```dotenv
REPOS_POR_CLIENTE='{"omint":[{"repo":"owner/nombre","rama":"main","carpeta":"docs"},{"repo":"owner/otro"}]}'
```

- La clave de primer nivel es el `clienteId` (el mismo de la tabla `clientes` y del JWT).
- Campos por repositorio:
  - `repo` *(obligatorio)*: formato `owner/nombre` (`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`), el mismo string que se guarda en `documents.repo`.
  - `rama` *(opcional, por defecto `"main"`)*: no puede estar vacía.
  - `carpeta` *(opcional, por defecto `null` = todo el repo)*: se quitan `/` al principio y al final; si queda vacía se guarda como `null`.
  - `activo` *(opcional, por defecto `true`)*: un repo inactivo se sigue listando en `GET /api/repos`, pero queda excluido de sincronización y consultas.
- Si la variable está ausente o vacía, vale `{}` y ningún cliente tiene repos configurados.
- **Validaciones al arrancar:** un JSON mal formado, claves de cliente vacías, campos desconocidos, un `repo` con formato inválido o un mismo repo repetido para el mismo cliente (sin distinguir mayúsculas) **frenan el arranque** con un error claro (el mismo repo en dos clientes distintos sí está permitido).
- Si `REPOS_POR_CLIENTE` incluye un `clienteId` que no existe en `clientes` o está inactivo, la API emite un `WARNING` en el log al iniciar y sigue levantando normalmente.

> **Importante con Docker Compose:** después de modificar `REPOS_POR_CLIENTE` (o cualquier variable) en `.env`, hay que recrear el contenedor con `docker compose up -d`. Un `docker compose restart` **no** relee el `.env`.

### Listar repositorios (`GET /api/repos`)

```powershell
curl.exe -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/repos
```

Devuelve los repositorios configurados para el `clienteId` del token en el orden definido en `REPOS_POR_CLIENTE`, junto con su estado calculado sobre `documents` (`client_id = clienteId`, `source = 'github'`, excluyendo uploads y documentos de otros clientes). Si el cliente no tiene repos configurados, responde `200 []` sin consultar `documents`.

#### Response (`200 OK`)

```json
[
  {
    "repo": "owner/nombre",
    "branch": "main",
    "folder": "docs",
    "active": true,
    "documentsCount": 12,
    "lastCommitSha": "a1b2c3…",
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

- `folder`, `lastCommitSha` y `lastSyncAt` pueden ser `null` (un repo sin documentos indexados devuelve `documentsCount: 0`, `lastCommitSha: null`, `lastSyncAt: null`).
- Un cliente nunca ve los repositorios de otro (`clienteId` sale únicamente del token).

#### Errores posibles

- **401 `TOKEN_MISSING` / `TOKEN_INVALID` / `TOKEN_EXPIRED`:** falta el token Bearer, es inválido o está vencido (con header `WWW-Authenticate: Bearer`).
- **400 `UNKNOWN_CLIENT`:** el `clienteId` del token no existe en `clientes` o está inactivo.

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

Para evaluar el ida y vuelta real entre la API y PostgreSQL (consultas, volumen en `MB`, tasa `MB/s` y tiempos), se ejecutó la misma batería HTTP sobre la **base remota activa (Neon)** y, de forma comparativa, sobre la **base local de Docker** (`pgvector/pgvector:pg16`, en una base temporal descartada al finalizar), leyendo los logs reales de `app.metricas_db` y el tiempo HTTP del cliente (`httpx`) con el modelo de embeddings ya cargado (*warm*).

### Entorno de prueba (base remota y base local)

- **Fecha:** `2026-12-07`.
- **Host y Docker:** Windows 11 (`10.0.26200`, `AMD64`, Intel Core de 12.ª gen) · Docker Desktop (Engine `29.1.3`, WSL2, `12 vCPU`, `7.62 GiB` RAM) · contenedor `api` en Python `3.12.16` (`uvicorn` + FastAPI + SQLAlchemy + `psycopg`).
- **Configuración activa:** `EMBEDDING_PROVIDER=sentence-transformers` (CPU), `EMBEDDING_MODEL=intfloat/multilingual-e5-small` (`384` dims), `CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, `MAX_UPLOAD_MB=12`, `METRICAS_DB=true`, `pool_pre_ping=True`, `1 MB = 1 048 576 bytes`.
- **Base remota (entorno activo en `.env`):** **Neon** (PostgreSQL `18.7` + `pgvector 0.8.7`, AWS `sa-east-1`, pooler con TLS `sslmode` y `channel_binding`). Tenía 2 documentos previos de `omint` (`92` chunks), preservados intactos.
- **Base local (comparativa en Docker):** servicio `db` (`pgvector/pgvector:pg16`, PostgreSQL `16.16` + `pgvector 0.8.7`) en la red interna de Docker Compose, sobre una base temporal limpia (`0` documentos previos).
- **Archivos de prueba (`postman/archivos/`):** `chico.pdf` (`771 B`, 1 chunk) y `rag-docs-01-introduccion.md` (`1 998 B`, 5 chunks), con cliente autenticado `omint` (JWT `HS256`).

### Qué se probó y qué mide cada operación

Tras 1 *warm-up* inicial se ejecutaron **5 muestras** de `GET /health`, **3 rondas completas** del ciclo `POST` nuevo → `POST` duplicado → `GET /api/documents` → `DELETE` para ambos archivos, **2 muestras** adicionales de `GET /api/documents` en estado base y **2 muestras** de cada rechazo temprano (`401` y `400`).

| Operación / prueba | Qué hace internamente | Qué se está testeando |
| --- | --- | --- |
| `GET /health` (`200`) | Ejecuta `SELECT 1` sin autenticación. | Latencia base de ida y vuelta (RTT + `pool_pre_ping` + `ROLLBACK` en `db.close()`) de 1 consulta mínima. |
| `POST /api/documents` — `chico.pdf` nuevo (`201`) | Valida JWT y `clientes`, chequea hash en `documents`, extrae texto, calcula 1 embedding (384 dims) en CPU, inserta `documents` y `chunks`, hace `commit` y re-lee `doc.id` (5.ª consulta). | Costo de una ingesta mínima (1 chunk) y efecto del `SELECT` extra post-commit. |
| `POST /api/documents` — `chico.pdf` duplicado (`200`) | Valida `clientes`, busca el documento por `(client_id, file_hash)` trayendo la fila entera y ejecuta `COUNT(chunks.id)`. No calcula embeddings. | Camino idempotente de solo lectura para un archivo chico, aislando el costo de DB sin CPU de embeddings. |
| `POST /api/documents` — `rag-docs-01-introduccion.md` nuevo (`201`) | Mismo flujo sobre un `.md` de 5 secciones (`##`): calcula 5 embeddings e inserta las 5 filas de `chunks` en una sola sentencia `INSERT ... VALUES`. | Cómo escalan `mb_enviados` (embeddings) y el tiempo al pasar de 1 a 5 chunks manteniendo 5 consultas DB. |
| `POST /api/documents` — `rag-docs-01-introduccion.md` duplicado (`200`) | Valida `clientes`, lee el documento por hash (incluida la columna `content` de ~2 KB) y cuenta los 5 chunks. | Impacto en `mb_recibidos` de traer `content` completo en el chequeo de duplicados al crecer el texto. |
| `GET /api/documents` (`200`) | Valida `clientes` y ejecuta `SELECT` de metadatos + `LEFT OUTER JOIN chunks` + `GROUP BY documents.id` (sin `content` ni `embedding`). | Costo de listar el catálogo del cliente proyectando solo metadatos y conteo de chunks. |
| `DELETE /api/documents/{id}` (`204`) | Valida `clientes`, verifica `SELECT documents.id`, ejecuta `DELETE FROM chunks` y `DELETE FROM documents` en una transacción. | Costo de 4 consultas encadenadas de borrado y si varía entre 1 chunk (`chico.pdf`) y 5 chunks (`.md`). |
| `POST /api/documents` sin token (`401`) | Rechaza en la validación Bearer antes de tocar la base. | Confirmar que los rechazos de autenticación no generan consultas ni tráfico DB (`0` consultas, `0 MB`). |
| `POST /api/documents` cliente inexistente (`400`) | Valida firma JWT y consulta `clientes`; al no existir responde `400 UNKNOWN_CLIENT`. | Confirmar corte temprano tras 1 lectura sin procesar archivo ni escribir en la base. |

### Valores medidos y promedios en base remota (Neon)

Entorno activo (**Neon AWS `sa-east-1`**):

| Operación (base **remota — Neon**) | `n` | Consultas | MB env. | MB rec. | MB totales | Prom. `MB/s` | Prom. `duracion_ms` (med.) | Rango `duracion_ms` | Prom. HTTP cliente |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| `GET /health` (`200`) | 5 | 1 | `0.000008` | `0.000001` | `0.000009` | `0.000026` | **409.34 ms** (`308.37 ms`) | `235.80–876.54 ms` | `318.89 ms` |
| `POST` `chico.pdf` nuevo, 1 chunk (`201`) | 3 | 5 | `0.009461` | `0.000381` | `0.009842` | `0.018717` | **623.00 ms** (`429.60 ms`) | `416.72–1022.67 ms` | `553.30 ms` |
| `POST` `chico.pdf` duplicado, 1 chunk (`200`) | 3 | 3 | `0.000621` | `0.000355` | `0.000976` | `0.004115` | **247.19 ms** (`211.79 ms`) | `206.44–323.35 ms` | `214.07 ms` |
| `POST` `rag-docs-01-introduccion.md` nuevo, 5 chunks (`201`) | 3 | 5 | `0.044277` | `0.002099` | `0.046376` | `0.069911` | **663.64 ms** (`667.58 ms`) | `645.30–678.05 ms` | `626.73 ms` |
| `POST` `rag-docs-01-introduccion.md` duplicado, 5 chunks (`200`) | 3 | 3 | `0.000621` | `0.002072` | `0.002693` | `0.012453` | **216.27 ms** (`215.87 ms`) | `215.83–217.11 ms` | `182.29 ms` |
| `GET /api/documents` — 4 docs (`200`) | 3 | 2 | `0.000445` | `0.000640` | `0.001085` | `0.005856` | **185.64 ms** (`182.43 ms`) | `177.48–197.02 ms` | `150.68 ms` |
| `GET /api/documents` — 2 docs base (`200`) | 2 | 2 | `0.000445` | `0.000346` | `0.000792` | `0.004356` | **181.84 ms** (`181.84 ms`) | `177.11–186.57 ms` | `147.72 ms` |
| `DELETE` `chico.pdf`, 1 chunk (`204`) | 3 | 4 | `0.000525` | `0.000072` | `0.000597` | `0.002036` | **317.63 ms** (`254.42 ms`) | `243.76–454.72 ms` | `318.34 ms` |
| `DELETE` `rag-docs-01-introduccion.md`, 5 chunks (`204`) | 3 | 4 | `0.000525` | `0.000072` | `0.000597` | `0.002375` | **251.37 ms** (`251.53 ms`) | `249.00–253.58 ms` | `252.03 ms` |
| `POST` sin token (`401`) | 2 | 0 | `0.000000` | `0.000000` | `0.000000` | `0.000000` | **1.59 ms** (`1.59 ms`) | `1.52–1.67 ms` | `2.58 ms` |
| `POST` cliente inexistente (`400`) | 2 | 1 | `0.000139` | `0.000000` | `0.000139` | `0.000977` | **142.65 ms** (`142.65 ms`) | `139.68–145.61 ms` | `143.86 ms` |

> **Notas sobre Neon (remota):**
> - Los picos puntuales de la ronda 1 (`health_1: 876.54 ms`, `post_pdf_nuevo_r1: 1022.67 ms`, `delete_pdf_r1: 454.72 ms`) corresponden a latencia inicial del enlace/pooler; en régimen estable (rondas 2–3), las medianas marcan el valor típico.
> - En lecturas (`GET /api/documents` y `POST` duplicado), `duracion_ms` del middleware es `~34 ms` mayor que el tiempo HTTP del cliente porque `db.close()` envía `ROLLBACK` al pool remoto tras emitir la respuesta.
> - Referencia adicional observada en Neon con un manual real (`Manual_OMINT_Auditor (5).pdf`, 45 chunks): `POST` nuevo (`201`) mantuvo `5` consultas con **`0.403429 MB`** (`0.387838 MB` env. / `0.015591 MB` rec.), y `POST` duplicado (`200`) usó `3` consultas con **`0.016186 MB`** (`0.000621 MB` env. / `0.015565 MB` rec.) en `~265–279 ms`.

### Valores medidos y promedios en base local (Docker)

Misma batería sobre el contenedor `db` (`pgvector/pgvector:pg16`, base temporal limpia), luego del *warm-up* (`cold start` registrado al cargar el modelo: `11 132.85 ms` en el primer `POST` de 1 chunk):

| Operación (base **local — Docker**) | `n` | Consultas | MB env. | MB rec. | MB totales | Prom. `MB/s` | Prom. `duracion_ms` (med.) | Rango `duracion_ms` | Prom. HTTP cliente |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |
| `GET /health` (`200`) | 5 | 1 | `0.000008` | `0.000001` | `0.000009` | `0.001965` | **4.40 ms** (`4.48 ms`) | `3.75–4.89 ms` | `4.74 ms` |
| `POST` `chico.pdf` nuevo, 1 chunk (`201`) | 3 | 5 | `0.009461` | `0.000381` | `0.009843` | `0.124532` | **82.93 ms** (`83.11 ms`) | `61.12–104.57 ms` | `83.22 ms` |
| `POST` `chico.pdf` duplicado, 1 chunk (`200`) | 3 | 3 | `0.000621` | `0.000355` | `0.000976` | `0.069750` | **14.29 ms** (`13.87 ms`) | `11.95–17.05 ms` | `15.19 ms` |
| `POST` `rag-docs-01-introduccion.md` nuevo, 5 chunks (`201`) | 3 | 5 | `0.044277` | `0.002099` | `0.046376` | `0.123861` | **375.58 ms** (`383.71 ms`) | `347.38–395.64 ms` | `376.51 ms` |
| `POST` `rag-docs-01-introduccion.md` duplicado, 5 chunks (`200`) | 3 | 3 | `0.000621` | `0.002072` | `0.002693` | `0.249736` | **11.04 ms** (`10.94 ms`) | `9.04–13.13 ms` | `11.63 ms` |
| `GET /api/documents` — 2 docs (`200`) | 3 | 2 | `0.000445` | `0.000332` | `0.000777` | `0.074941` | **11.03 ms** (`9.10 ms`) | `8.80–15.20 ms` | `11.52 ms` |
| `GET /api/documents` — 0 docs (`200`) | 2 | 2 | `0.000445` | `0.000038` | `0.000484` | `0.057610` | **8.71 ms** (`8.71 ms`) | `7.04–10.39 ms` | `9.34 ms` |
| `DELETE` `chico.pdf`, 1 chunk (`204`) | 3 | 4 | `0.000525` | `0.000072` | `0.000597` | `0.052613` | **11.52 ms** (`12.29 ms`) | `9.61–12.66 ms` | `12.59 ms` |
| `DELETE` `rag-docs-01-introduccion.md`, 5 chunks (`204`) | 3 | 4 | `0.000525` | `0.000072` | `0.000597` | `0.047704` | **13.13 ms** (`11.11 ms`) | `10.82–17.46 ms` | `14.20 ms` |
| `POST` sin token (`401`) | 2 | 0 | `0.000000` | `0.000000` | `0.000000` | `0.000000` | **2.73 ms** (`2.73 ms`) | `2.11–3.35 ms` | `4.10 ms` |
| `POST` cliente inexistente (`400`) | 2 | 1 | `0.000139` | `0.000000` | `0.000139` | `0.027022` | **5.28 ms** (`5.28 ms`) | `4.47–6.08 ms` | `6.58 ms` |

### Promedios comparativos (remota vs. local)

Resumen agrupado por tipo de operación (combinando todas las muestras de `GET /api/documents`, `n=5`, y `DELETE`, `n=6`):

| Tipo de operación | Consultas | MB totales prom. | Remota (Neon) `duracion_ms` prom. (med.) | Remota `MB/s` prom. | Local (Docker) `duracion_ms` prom. (med.) | Local `MB/s` prom. | Relación remota vs. local |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `GET /health` (`200`, `n=5`) | 1 | `0.000009` | `409.34 ms` (`308.37 ms`) | `0.000026` | `4.40 ms` (`4.48 ms`) | `0.001965` | ~93× prom. (~69× med.) |
| `POST` nuevo 1 chunk (`201`, `n=3`) | 5 | `0.009843` | `623.00 ms` (`429.60 ms`) | `0.018717` | `82.93 ms` (`83.11 ms`) | `0.124532` | ~7.5× prom. (~5.2× med.) |
| `POST` nuevo 5 chunks (`201`, `n=3`) | 5 | `0.046376` | `663.64 ms` (`667.58 ms`) | `0.069911` | `375.58 ms` (`383.71 ms`) | `0.123861` | ~1.8× prom. (`+288 ms` red) |
| `POST` duplicado 1 chunk (`200`, `n=3`) | 3 | `0.000976` | `247.19 ms` (`211.79 ms`) | `0.004115` | `14.29 ms` (`13.87 ms`) | `0.069750` | ~17× prom. (~15× med.) |
| `POST` duplicado 5 chunks (`200`, `n=3`) | 3 | `0.002693` | `216.27 ms` (`215.87 ms`) | `0.012453` | `11.04 ms` (`10.94 ms`) | `0.249736` | ~20× prom. (~20× med.) |
| `GET /api/documents` (`200`, `n=5`) | 2 | `0.000968` (rem.) / `0.000660` (loc.) | `184.12 ms` (`182.43 ms`) | `0.005256` | `10.11 ms` (`9.10 ms`) | `0.068008` | ~18× prom. (~20× med.) |
| `DELETE /api/documents/{id}` (`204`, `n=6`) | 4 | `0.000597` | `284.50 ms` (`252.56 ms`) | `0.002206` | `12.32 ms` (`11.70 ms`) | `0.050158` | ~23× prom. (~22× med.) |
| `POST` sin token (`401`, `n=2`) | 0 | `0.000000` | `1.59 ms` (`1.59 ms`) | `0.000000` | `2.73 ms` (`2.73 ms`) | `0.000000` | Sin DB (~2 ms en ambos) |
| `POST` cliente desconocido (`400`, `n=2`) | 1 | `0.000139` | `142.65 ms` (`142.65 ms`) | `0.000977` | `5.28 ms` (`5.28 ms`) | `0.027022` | ~27× prom. |

### Conclusiones y análisis de optimización de consultas

1. **El volumen de tráfico (`MB` / `MB/s`) es muy bajo y hoy no es un cuello de botella:**
   - Lecturas, borrados y duplicados chicos/medianos mueven **`< 0.003 MB`** (`< 3 KB`) por request.
   - En `POST` nuevo (`201`), el tráfico escala linealmente por los embeddings de 384 dimensiones (`~0.0071 MB/chunk` enviados en texto: `0.0098 MB` con 1 chunk, `0.0464 MB` con 5 chunks y `~0.40 MB` con 45 chunks). Las tasas `MB/s` son bajas (`0.002–0.25 MB/s`) porque se transfieren pocos kilobytes por request, no por saturación del enlace.
2. **Dónde está realmente el tiempo (CPU en ingestas grandes vs. RTT en base remota):**
   - **En local (Docker):** la base responde en **`4–14 ms`**. El cuello de botella en ingestas nuevas es el cálculo de **embeddings en CPU** (`~330–370 ms` con 5 chunks; `~11.1 s` en *cold start*), no el SQL.
   - **En remota (Neon AWS `sa-east-1`):** cada ida y vuelta de red suma **`~35–45 ms` de RTT**, multiplicando por **15×–27×** las operaciones livianas (`GET` `184 ms`, `DELETE` `285 ms`). En ingestas de 5 chunks la red agrega `~288 ms`; en manuales más grandes (45+ chunks) la inferencia CPU vuelve a dominar el tiempo total.
3. **¿Conviene optimizar consultas? Sí, pero solo con 3 ajustes puntuales y de bajo riesgo:**
   - **Lo que ya está bien y no conviene complicar:** el esquema tiene los índices clave (`clientes.id`, `uq_documents_client_hash`, `documents.client_id`, `chunks.document_id` y `HNSW` en `chunks.embedding`), los chunks se insertan en lote en **1 sola consulta** (`insertmanyvalues`) y `GET /api/documents` ya omite `content` y `embedding`. No hace falta agregar caché ni rediseñar el esquema.
   - **1. Eliminar la 5.ª consulta post-commit en `POST` nuevo (`app/services/ingestion.py`, prioridad alta):** hoy leer `doc.id` después de `db.commit()` con `expire_on_commit=True` dispara un `SELECT` extra de toda la fila `documents` (incluido `content`). Guardar `document_id = doc.id` antes del commit baja `POST 201` de **5 → 4 consultas**, elimina casi todo `mb_recibidos` (`0.0021 MB` en el `.md` y `0.0156 MB` en el manual de 45 chunks) y ahorra `~35–45 ms` en Neon.
   - **2. No traer `Document.content` al detectar duplicados (`app/services/ingestion.py`, prioridad alta):** hoy `select(Document).where(...)` trae el texto completo solo para leer `existing.id` y luego hace `COUNT(Chunk.id)`. Proyectar solo `Document.id` —o unificarlo en 1 consulta `SELECT d.id, count(c.id)` con `LEFT JOIN chunks`— evita transferir `content` (`~0.0156 MB` en un manual de 45 chunks, y más en PDFs largos) y baja `POST 200` de **3 → 2 consultas** (`~35–45 ms` menos en Neon).
   - **3. Compactar `DELETE /api/documents/{id}` (`app/services/documentos.py`, prioridad media):** hoy hace 4 consultas (`clientes`, `SELECT Document.id`, `DELETE chunks`, `DELETE documents`). Aprovechando `ON DELETE CASCADE` (verificado en las bases existentes) con `DELETE FROM documents WHERE id = :id AND client_id = :cid RETURNING id`, pasa de **4 → 2 consultas** (`~70–90 ms` menos en Neon, ~30%).
   - **Fuera del SQL:** conviene mantener `pool_pre_ping=True` por estabilidad con Neon (aunque sume un `SELECT 1` oculto por checkout), y para ingestas grandes el mayor ahorro seguirá estando en evitar *cold starts* y desacoplar embeddings en CPU.

## Errores

Todos los errores de la API (incluidos los 422 de validación y los 500) responden con el mismo formato:

```json
{
  "error": "CODIGO",
  "mensaje": "Texto para humanos."
}
```

Los 500 nunca exponen el detalle interno: devuelven un mensaje genérico y el error completo (con traceback) queda en el log del servidor. Los códigos están definidos en `app/errors.py`.

`POST /api/documents` y `PUT /api/documents/{id}` aceptan archivos **`.pdf` y `.md`**: el tipo se decide por la extensión (sin importar mayúsculas) y se confirma por el contenido; el `Content-Type` que manda el cliente no se usa. Los `.md` se leen en UTF-8 (`utf-8-sig`) y se dividen por secciones `##` (y luego por `CHUNK_SIZE` / `CHUNK_OVERLAP` si una sección supera el tamaño configurado).

| Código | Status | Cuándo pasa |
|---|---|---|
| `BAD_REQUEST` | 400 | Falta el archivo `file` en `POST /api/documents` o `PUT /api/documents/{id}`. |
| `EMPTY_FILE` | 400 | El archivo enviado está vacío (o el `.md` solo contiene espacios/saltos de línea). |
| `UNSUPPORTED_FILE_TYPE` | 400 | El archivo no es `.pdf` ni `.md`. |
| `INVALID_PDF` | 400 | El archivo `.pdf` no es un PDF válido o está corrupto. |
| `INVALID_MD` | 400 | El archivo `.md` no es texto UTF-8 válido (por ejemplo, es binario). |
| `PDF_WITHOUT_TEXT` | 400 | El PDF no tiene texto extraíble (por ejemplo, escaneado sin OCR). |
| `UNKNOWN_CLIENT` | 400 | El `clienteId` del token no existe en la tabla `clientes` o está inactivo. |
| `QUERY_TOO_LONG` | 400 | `POST /api/query`: la pregunta (tras `strip()`) supera `MAX_QUERY_CHARS` (`1000` por defecto). |
| `TOKEN_MISSING` | 401 | Falta el header `Authorization: Bearer <token>` o está vacío (incluye `WWW-Authenticate: Bearer`). |
| `TOKEN_INVALID` | 401 | Token mal formado, algoritmo distinto de `HS256` (incluido `alg: none`), firma inválida, falta `exp` o `clienteId` inválido (incluye `WWW-Authenticate: Bearer`). |
| `TOKEN_EXPIRED` | 401 | El token tiene firma válida pero está vencido según su claim `exp` (incluye `WWW-Authenticate: Bearer`). |
| `UNAUTHORIZED` | 401 | Error genérico de autenticación (`HTTPException` 401); los rechazos de token Bearer usan `TOKEN_MISSING`, `TOKEN_INVALID` o `TOKEN_EXPIRED`. |
| `FORBIDDEN` | 403 | Reservado para permisos sobre recursos. |
| `NOT_FOUND` | 404 | La ruta no existe. |
| `DOCUMENT_NOT_FOUND` | 404 | `PUT /api/documents/{id}` o `DELETE /api/documents/{id}`: el documento no existe o es de otro cliente. |
| `REPO_NOT_FOUND` | 404 | `POST /api/repos/sync`: el repositorio no está configurado o está inactivo para el cliente del token. |
| `METHOD_NOT_ALLOWED` | 405 | Método HTTP no soportado en esa ruta. |
| `DUPLICATE_DOCUMENT` | 409 | `PUT /api/documents/{id}`: el contenido enviado ya está indexado en otro upload del mismo cliente. |
| `SYNC_IN_PROGRESS` | 409 | `POST /api/repos/sync`: ya hay una sincronización en curso para ese cliente y repositorio. |
| `FILE_TOO_LARGE` | 413 | El archivo supera MAX_UPLOAD_MB (12 MB por defecto). |
| `VALIDATION_ERROR` | 422 | Los datos no pasan la validación de FastAPI; el mensaje indica qué campo falló. |
| `INTERNAL_ERROR` | 500 | Error inesperado del servidor (base de datos, embeddings, etc.). |
| `GITHUB_UNAVAILABLE` | 502 | `POST /api/repos/sync`: fallo al consultar la API de GitHub (timeout, red, límite de pedidos o error HTTP). |

## Postman

La colección del proyecto está en `postman/support-rag-api.postman_collection.json` (formato Collection v2.1) y cubre los casos de aceptación en siete carpetas: **Salud**, **Ingesta OK**, **Token**, **Errores**, **Listar y borrar**, **Consulta** y **Repos**. Cada pedido tiene tests en *Scripts > Post-response*.

- El pedido **Consulta / Pregunta demasiado larga (400 QUERY_TOO_LONG)** arma una pregunta de 1001 caracteres en su script *Pre-request* asumiendo el valor por defecto `MAX_QUERY_CHARS=1000`; si cambiás `MAX_QUERY_CHARS` en tu `.env` a un valor mayor, ese caso falla.

- La carpeta **Repos** incluye `GET /api/repos` (200 y 401) y `POST /api/repos/sync` (200, 404 `REPO_NOT_FOUND`, 401 `TOKEN_MISSING` y 422 `VALIDATION_ERROR`). El caso **Repos / Sync repo del cliente (200)** depende de tener un repositorio real configurado en `REPOS_POR_CLIENTE` en `.env` y el mismo valor en la variable `repoSync` del environment; si `repoSync` no está configurado, ese request falla y es esperable.

- Autenticación a nivel colección: **Bearer Token** con `{{token}}` (`/health`, 404 y 405 usan `No Auth`). Un script *Pre-request* a nivel colección firma con `CryptoJS` (HS256) los tokens necesarios (`token`, `tokenAlterado`, `tokenExpirado`, `tokenClienteDesconocido`) cuando `jwtSecret` está cargado en el environment local.
- Variables: `baseUrl` (`http://localhost:8000`), `clienteId` (`omint`), `jwtSecret`, `token` y `repoSync` (`owner/nombre` de ejemplo). En `postman/local.postman_environment.json` tanto `jwtSecret` como `token` están vacíos: nunca se versionan secretos ni tokens reales.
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

Todos los endpoints protegidos (`POST`, `PUT`, `GET`, `DELETE /api/documents`, `POST /api/query`, `GET /api/repos` y `POST /api/repos/sync`) validan que el `clienteId` del token exista en la tabla `clientes` (`id`, `nombre`, `activo`, `created_at`) y esté activo; si no, responden 400 `UNKNOWN_CLIENT` y no guardan ni modifican nada. `documents.client_id` tiene clave foránea a `clientes.id`.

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
