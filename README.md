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
