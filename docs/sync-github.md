# Sincronización de repositorios de GitHub

Configuración de repositorios por cliente, reglas de ingesta y sincronización (manual por API, CLI y programada) y problemas conocidos.

## Índice

- [Repositorios por cliente (REPOS_POR_CLIENTE)](#repositorios-por-cliente-repos_por_cliente)
- [Qué archivos se procesan y cómo se ingestan](#qué-archivos-se-procesan-y-cómo-se-ingestan)
- [Modos de sincronización y concurrencia](#modos-de-sincronización-y-concurrencia)
- [Formas de ejecutar la sincronización](#formas-de-ejecutar-la-sincronización)
- [Probar con un repo real](#probar-con-un-repo-real)
- [Problemas conocidos](#problemas-conocidos)

## Repositorios por cliente (`REPOS_POR_CLIENTE`)

No existe una tabla `repositorios`: la lista se declara por configuración en `REPOS_POR_CLIENTE` y el estado de cada repo (`documentsCount`, `lastCommitSha`, `lastSyncAt`) se calcula dinámicamente desde la tabla `documents` (`app/services/repositorios.py`).

En `.env` (una sola línea con comillas simples):

```dotenv
REPOS_POR_CLIENTE='{"omint":[{"repo":"owner/nombre","rama":"main","carpeta":"docs"},{"repo":"owner/otro"}]}'
```

- La clave de primer nivel es el `clienteId` (mismo `id` de la tabla `clientes` y del JWT).
- Campos por repositorio:
  - `repo` *(obligatorio)*: formato `owner/nombre` (`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`).
  - `rama` *(opcional, default `"main"`)*: no puede estar vacía.
  - `carpeta` *(opcional, default `null` = todo el repo)*: se quitan `/` en los extremos; vacía equivale a `null`.
  - `activo` *(opcional, default `true`)*: un repo inactivo se sigue listando en `GET /api/repos`, pero queda excluido de sincronización y consultas.
- **Validaciones al arrancar:** JSON mal formado, claves de cliente vacías o con espacios en los extremos, campos desconocidos, formato de `repo` inválido o un mismo repo repetido dentro del mismo cliente (sin distinguir mayúsculas) frenan el arranque. El mismo repo en dos clientes distintos sí está permitido.
- Si `REPOS_POR_CLIENTE` incluye un `clienteId` que no existe en `clientes` o está inactivo, la API registra un `WARNING` al iniciar y sigue levantando normalmente.
- Tras modificar `REPOS_POR_CLIENTE` en `.env`, recreá el contenedor con `docker compose up -d --force-recreate api`.

## Qué archivos se procesan y cómo se ingestan

- **Alcance:** el servicio `sincronizar_repo` (`app/services/github_sync.py`) procesa archivos terminados en `.md` y `.pdf` (sin distinguir mayúsculas). Si el repo tiene `carpeta` configurada, solo entran los `.md` y `.pdf` dentro de `carpeta/...` (por ejemplo, `docs` no incluye `docs2/a.md`, `docs2/manual.pdf` ni `README.md` en la raíz). El resto se ignora.
- **Identidad por ruta (`ingest_repo_document`, `app/services/ingestion.py`):** cada archivo se identifica por `(client_id, repo, path)` con `source = 'github'` (no por hash), lo que permite que el mismo contenido coexista en distintos repos/paths o con uploads manuales. La ruta se normaliza (`\` → `/`, sin `./` ni `/` iniciales, sin `..`).
- **Extracción, limpieza y límite de tamaño:** el tipo se elige por extensión y se confirma por contenido (`app/services/tipos_archivo.py`: cabecera `%PDF-` para PDF; UTF-8 válido sin bytes nulos para Markdown). Cada archivo descargado se controla contra `MAX_UPLOAD_MB` antes de ingestar. Para `.md` se extraen secciones `##`; para `.pdf` se extrae texto por página aplicando la misma limpieza de encabezados, pies y números de página repetidos que en la subida manual (`PDF_LIMPIAR_REPETIDOS`, ver [arquitectura.md](arquitectura.md#ingesta-y-fragmentación)).
- **Acciones por archivo:**
  - `creado`: no existía `(client_id, repo, path)`; valida el contenido, extrae texto (secciones `##` en `.md` o páginas en `.pdf`), fragmenta, calcula embeddings y persiste.
  - `sin_cambios`: ya existía con el mismo `file_hash`; no reprocesa (si `commit_sha` cambió, actualiza solo `commit_sha`).
  - `actualizado`: existía con otro `file_hash`; calcula texto y embeddings antes de escribir y reemplaza chunks y metadatos en una transacción atómica manteniendo el mismo `documentId`.

## Modos de sincronización y concurrencia

Sin tabla adicional, el servicio consulta `SELECT DISTINCT commit_sha FROM documents WHERE client_id = :c AND source = 'github' AND repo = :r` y lo compara contra el `head` de la rama en GitHub:

| Modo | Cuándo se elige | Qué hace |
| --- | --- | --- |
| `sin_cambios` | Hay un único `commit_sha` guardado y coincide con `head`. | Termina con un solo pedido a GitHub sin descargar árbol, compare ni archivos. **Que `nuevos`, `actualizados`, `sinCambios` y `borrados` queden todos en `0` es el comportamiento esperado.** |
| `compare` | Hay un único `commit_sha` guardado distinto de `head`. | Llama a `GET /repos/{repo}/compare/{base}...{head}` y procesa solo archivos `added`, `modified`, `changed`, `copied`, `removed` y `renamed` en alcance. Si GitHub responde `404`, `status != "ahead"` o la lista alcanza 300 archivos, cae automáticamente a `completo`. |
| `completo` | Primer sync (sin documentos), más de un `commit_sha` distinto o `NULL` (sync previo con errores), o fallback de `compare`. | Descarga el árbol recursivo (`git/trees/{head}?recursive=1`), ingesta cada `.md` y `.pdf` en alcance y borra los documentos ausentes del árbol. |

- **Borrado seguro:** elimina explícitamente `chunks` y luego `documents` filtrando por `client_id`, `source = 'github'` y `repo` (nunca toca uploads ni otros repos/clientes). Si `git/trees` falla o llega con `truncated: true`, lanza `GitHubError` antes de borrar nada.
- **Errores por archivo:** si un archivo supera `MAX_UPLOAD_MB` o falla su descarga/ingesta (por ejemplo `.pdf` sin texto extraíble/escaneado, `.pdf` dañado sin cabecera `%PDF-` o corrupto, `.md` sin texto o binario), se hace `rollback`, se agrega a `errores` con su motivo y se continúa con los demás archivos del repositorio. Si no hubo errores, todos los documentos del repo quedan con `commit_sha = head`; si hubo al menos un error, `commit_sha` pasa a `NULL` en los documentos del repo para que el próximo sync sea `completo` y reintente (y `GET /api/repos` muestra `lastCommitSha: null`).
- **Rate limit y token (`GITHUB_TOKEN`):** opcional para repos públicos (60 pedidos/hora sin token; 5000 con token) y obligatorio para repos privados (recomendado un *fine-grained token* con *Contents: Read-only*). Nunca se loguea ni aparece en mensajes de error.
- **Concurrencia (advisory lock):** toma `pg_try_advisory_lock(hashtext('github_sync:<client_id>:<repo_en_minusculas>'))` en una conexión dedicada abierta durante todo el sync y liberada en `finally`. Si ya hay un sync corriendo para ese cliente y repo, lanza `SyncEnCursoError` (`409 SYNC_IN_PROGRESS` en la API).

## Formas de ejecutar la sincronización

### 1. Endpoint manual (`POST /api/repos/sync`)

Corre dentro de la API reutilizando el modelo de embeddings precargado. Lee rama y carpeta desde `REPOS_POR_CLIENTE`. Contrato completo, errores y log en [api.md](api.md#post-apirepossync).

### 2. CLI desde la terminal

Útil para pruebas puntuales sin pasar por JWT (no lee `REPOS_POR_CLIENTE`, recibe `cliente_id`, `repo`, `rama` y `carpeta` opcional por argumentos):

```powershell
docker compose exec api python -m app.services.github_sync omint owner/nombre main docs
```

Imprime el resumen en JSON legible y devuelve código de salida `1` si el cliente no existe/está inactivo o ante `GitHubError` / `SyncEnCursoError`.

### 3. Sync programado (hilo de fondo)

Opcional (`app/services/sync_programado.py`):

- **Cómo activarlo:** configurar `SYNC_INTERVALO_MINUTOS` entre `5` y `1440` en `.env` (`0` por defecto lo apaga; valores fuera de rango frenan el arranque). Si además ponés `SYNC_AL_ARRANCAR=true`, corre una ronda al iniciar la API sin bloquear el arranque. Si no hay repos activos configurados en `REPOS_POR_CLIENTE`, el hilo no se inicia.
- **Convivencia con sync manual y réplicas:** las rondas son secuenciales y usan el mismo advisory lock de PostgreSQL; si un repo ya se está sincronizando por endpoint o en otra réplica, se saltea (`en_curso`) sin fallar.
- **Consumo de API de GitHub:** cada repo sin cambios consume 1 pedido por ronda (sin `GITHUB_TOKEN`, por ejemplo, 2 repos cada 5 minutos = 24 pedidos/hora sobre un límite de 60).
- **Log de ronda:** visible en `docker compose logs api`:

```text
Sync programado ronda terminada repos=2 ok=0 sin_cambios=2 en_curso=0 errores=0 archivos_con_error=0 clientes_salteados=0 interrumpida=false duracion_ms=412.5
```

## Probar con un repo real

1. Creá un repo en GitHub con algunos `.md` y/o `.pdf` dentro de `docs/` (y un `README.md` en la raíz, que quedará fuera del sync si configurás `carpeta: "docs"`).
2. Agregalo en `REPOS_POR_CLIENTE` en `.env` (y `GITHUB_TOKEN` si es privado) y recreá la API: `docker compose up -d --force-recreate api`.
3. Ejecutá el primer sync (por `POST /api/repos/sync` o CLI) → `mode: "completo"` y `nuevos` igual a la cantidad de `.md` y `.pdf` en `docs/`.
4. Verificá con `GET /api/repos` (`documentsCount` y `lastCommitSha`) y con `POST /api/query` (los resultados de GitHub traen `source: "github"`, `repo`, `path` y `page` igual al número de página en `.pdf` o de sección `##` en `.md`).
5. Repetí el sync sin cambios → `mode: "sin_cambios"` con todos los contadores en `0`.
6. Editá un archivo, borrá otro y creá uno nuevo en GitHub; repetí el sync → `mode: "compare"` con `actualizados: 1`, `borrados: 1` y `nuevos: 1`. El archivo editado conserva su `documentId`.
7. Limpieza en local: borrá los documentos con `DELETE FROM documents WHERE source = 'github' AND repo = 'owner/nombre';` y quitá el repo de `REPOS_POR_CLIENTE`.

## Problemas conocidos

- **Pooler en modo transacción y falsos `409 SYNC_IN_PROGRESS`:** el lock de sincronización usa advisory locks de sesión de PostgreSQL (`pg_try_advisory_lock`). Si la base se usa a través de un pooler en modo transacción (por ejemplo PgBouncer), el `unlock` puede ejecutarse en otra conexión backend, dejar el lock tomado y provocar errores `409 SYNC_IN_PROGRESS` falsos. **Solución:** usar la conexión directa (sin pooler en modo transacción) en `DATABASE_URL`.
- **`lastSyncAt` en `GET /api/repos` no cambia al actualizar documentos:** ese valor se calcula con `MAX(documents.created_at)`, por lo que al actualizar un archivo existente (que conserva su fila y `created_at`), `lastSyncAt` permanece en la fecha de creación del documento más reciente.
- **`GitHub respondió 404` en `branches/<rama>` sin token:** el repo es privado, el nombre o la rama no coinciden, o la cuenta tiene restricciones de visibilidad. Comprobá `https://api.github.com/repos/owner/nombre` en una ventana de incógnito; si da 404, configurá `GITHUB_TOKEN`.
- **`GET /api/repos` devuelve `[]`:** `REPOS_POR_CLIENTE` no está cargado en `.env`, no se recreó el contenedor tras editar `.env` o el token pertenece a otro `clienteId`. Verificá lo que lee la API con `docker compose exec api python -c "from app.config import settings; print(settings.repos_por_cliente)"`.
- **`GitHub respondió 403: límite de pedidos alcanzado`:** sin `GITHUB_TOKEN` el límite es de 60 pedidos por hora (un sync completo usa 1 pedido por archivo más 2 de metadatos). Configurá `GITHUB_TOKEN`.
