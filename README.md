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
   - `EMBEDDING_PROVIDER` (`fake` por defecto)
   - `EMBEDDING_DIMENSION` (`1536` por defecto)
   - `CHUNK_SIZE` (`500` por defecto) y `CHUNK_OVERLAP` (`100` por defecto)

## Levantar el proyecto

Desde la raíz del proyecto, ejecutar:

```bash
docker compose up --build
```

Esto iniciará PostgreSQL con `pgvector` en el puerto `5432` y la API FastAPI en `http://localhost:8000`.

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
    "detail": "El archivo no es un PDF válido."
  }
  ```

## Correr los tests

```bash
docker compose run --rm api pytest -v
```

Los tests no necesitan la base de datos levantada: usan una sesión simulada en lugar de la real.

Sin Docker (Python 3.12): `pip install -r requirements.txt` y después `pytest -v`. Los mismos tests corren en GitHub Actions en cada PR hacia `dev`/`main` (ver `.github/workflows/tests.yml`).
