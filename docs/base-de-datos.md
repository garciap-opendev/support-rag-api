# Base de datos

Esquema relacional y vectorial en PostgreSQL 16 + `pgvector`, inicialización automática, recreación y consultas útiles.

## Esquema de tablas

Definido en `app/models.py`:

### `clientes`

Catálogo de clientes habilitados (`id` corresponde al claim `clienteId` del JWT).

| Columna | Tipo | Detalle |
| --- | --- | --- |
| `id` | `VARCHAR` (PK) | Identificador único del cliente (por ejemplo `omint`). |
| `nombre` | `VARCHAR` | Nombre descriptivo (`NOT NULL`). |
| `activo` | `BOOLEAN` | Default `true`. Un cliente inactivo recibe `400 UNKNOWN_CLIENT`. |
| `created_at` | `TIMESTAMPTZ` | Fecha de alta (`now()`). |

### `usuarios`

Usuarios con credenciales para iniciar sesión en `POST /api/login`, asociados a un cliente de `clientes`.

| Columna | Tipo | Detalle |
| --- | --- | --- |
| `id` | `INTEGER` (PK) | Identificador autoincremental. |
| `usuario` | `VARCHAR` (`UNIQUE`) | Nombre de usuario único (`NOT NULL`), guardado en minúsculas y sin espacios. |
| `password_hash` | `VARCHAR` | Hash `PBKDF2-SHA256` con sal aleatoria de 16 bytes (`pbkdf2_sha256$<iteraciones>$<sal_b64>$<hash_b64>`, `NOT NULL`). |
| `cliente_id` | `VARCHAR` (FK → `clientes.id`) | Indexado (`NOT NULL`). Cliente al que pertenece el usuario. |
| `activo` | `BOOLEAN` | Default `true`. Un usuario inactivo recibe `401 LOGIN_INVALID`. |
| `created_at` | `TIMESTAMPTZ` | Fecha de alta (`now()`). |

### `documents`

Metadatos y texto completo de cada documento indexado.

| Columna | Tipo | Detalle |
| --- | --- | --- |
| `id` | `UUID` (PK) | Identificador del documento. |
| `client_id` | `VARCHAR` (FK → `clientes.id`) | Indexado (`NOT NULL`). Aísla todos los documentos por cliente. |
| `filename` | `VARCHAR` | Nombre del archivo. |
| `file_hash` | `VARCHAR(64)` | SHA-256 hexadecimal del archivo original. |
| `content` | `TEXT` | Texto completo extraído del documento. |
| `source` | `VARCHAR` | `"upload"` (default), `"github"` o `"gitlab"`. |
| `repo` | `VARCHAR` *(nullable)* | `owner/nombre` (GitHub) o `grupo/.../proyecto` (GitLab) en documentos sincronizados desde repositorios. |
| `path` | `VARCHAR` *(nullable)* | Ruta normalizada dentro del repo en documentos de GitHub o GitLab. |
| `commit_sha` | `VARCHAR` *(nullable)* | Último commit sincronizado del repo (`NULL` si el último sync tuvo errores). |
| `created_at` | `TIMESTAMPTZ` | Fecha de indexación (`now()`). |

Índices únicos parciales de `documents`:

- **`uq_documents_client_hash`:** único sobre `(client_id, file_hash) WHERE source = 'upload'`. Garantiza idempotencia en subidas manuales sin impedir que documentos de repositorios (GitHub o GitLab) compartan contenido entre repos, rutas o uploads.
- **`uq_documents_client_repo_path`:** único sobre `(client_id, repo, path) WHERE repo IS NOT NULL AND path IS NOT NULL`. Identifica cada documento de repositorio y permite múltiples uploads con `repo`/`path` en `NULL`.

### `chunks`

Fragmentos de texto y sus embeddings vectoriales.

| Columna | Tipo | Detalle |
| --- | --- | --- |
| `id` | `UUID` (PK) | Identificador del fragmento. |
| `document_id` | `UUID` (FK → `documents.id ON DELETE CASCADE`) | Indexado (`NOT NULL`). |
| `chunk_index` | `INTEGER` | Orden secuencial del fragmento dentro del documento (desde `0`). |
| `page_number` | `INTEGER` *(nullable)* | Número de página en PDF o número de sección `##` en `.md` (desde `1`). |
| `content` | `TEXT` | Texto del fragmento. |
| `embedding` | `VECTOR(384)` | Vector de dimensión `EMBEDDING_DIMENSION` (`384` por defecto). |

Índice vectorial de `chunks`:

- **`ix_chunks_embedding_hnsw`:** índice `HNSW` sobre `embedding` con clase de operador `vector_cosine_ops` (`m = 16`, `ef_construction = 64`).

## Inicialización automática

Al iniciar la API (`init_db()` en `app/database.py`), el proceso ejecuta:

1. `CREATE EXTENSION IF NOT EXISTS vector;`
2. `Base.metadata.create_all(bind=engine)` (crea tablas e índices faltantes sin alterar tablas existentes).
3. `cargar_clientes_iniciales`: inserta los clientes declarados en `CLIENTES` (`omint:OMINT` por defecto, activos) con `ON CONFLICT (id) DO NOTHING`, sin borrar ni desactivar otros clientes existentes.

## Verificar y recrear el esquema

Como `Base.metadata.create_all` no modifica tablas, restricciones ni dimensiones de vectores ya creadas, si cambiás `EMBEDDING_DIMENSION` o una base tiene un esquema viejo (por ejemplo, una restricción única global sobre `(client_id, file_hash)` sin filtro `WHERE source = 'upload'`), hay que recrearla.

### Cómo verificar el índice `uq_documents_client_hash`

```sql
SELECT indexdef FROM pg_indexes WHERE indexname = 'uq_documents_client_hash';
```

Si la definición termina en `WHERE (source = 'upload'::text)`, la base está al día. Si no aparece el `WHERE`, podés recrear la base o ajustar el índice a mano sin borrar los datos existentes:

```sql
ALTER TABLE documents DROP CONSTRAINT IF EXISTS uq_documents_client_hash;
DROP INDEX IF EXISTS uq_documents_client_hash;
CREATE UNIQUE INDEX uq_documents_client_hash
    ON documents (client_id, file_hash)
    WHERE source = 'upload';
```

### Cómo recrear la base

> **Atención:** recrear el esquema borra todos los documentos, fragmentos, usuarios y clientes cargados a mano.

- **En local (Docker Compose):**

```powershell
docker compose down -v
docker compose up --build -d
```

- **En una base remota:** ejecutá el siguiente SQL con un cliente PostgreSQL y luego reiniciá la API para que `init_db()` recree tablas, índices y los clientes de `CLIENTES`:

```sql
DROP TABLE IF EXISTS chunks, documents, usuarios, clientes CASCADE;
```

## Consultas útiles (local)

```powershell
# Ver clientes cargados
docker compose exec db psql -U postgres -d rag_db -c "SELECT id, nombre, activo, created_at FROM clientes ORDER BY id;"

# Listar usuarios sin mostrar el hash de contraseña
docker compose exec db psql -U postgres -d rag_db -c "SELECT id, usuario, cliente_id, activo, created_at FROM usuarios ORDER BY id;"

# Verificar total de chunks y dimensión de embeddings
docker compose exec db psql -U postgres -d rag_db -c "SELECT count(*) AS total, count(embedding) AS con_vector, min(vector_dims(embedding)) AS dims FROM chunks;"

# Contar chunks por documento de un cliente
docker compose exec db psql -U postgres -d rag_db -c "SELECT d.filename, d.source, count(c.id) AS chunks FROM documents d LEFT JOIN chunks c ON c.document_id = d.id WHERE d.client_id = 'omint' GROUP BY d.id ORDER BY d.created_at DESC;"

# Revisar documentos sincronizados desde GitHub o GitLab
docker compose exec db psql -U postgres -d rag_db -c "SELECT source, repo, filename, path, left(commit_sha, 7) AS commit FROM documents WHERE source IN ('github', 'gitlab') ORDER BY source, repo, path;"
```
