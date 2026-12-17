# Sincronización de repositorios de GitHub o GitLab

Configuración de repositorios por cliente, reglas de ingesta, soporte para GitHub y GitLab (incluidos subgrupos e instancias propias), formas de ejecutar la sincronización, extensión a nuevos proveedores y problemas conocidos.

## Índice

- [Repositorios por cliente (REPOS_POR_CLIENTE)](#repositorios-por-cliente-repos_por_cliente)
- [Qué archivos se procesan y cómo se ingestan](#qué-archivos-se-procesan-y-cómo-se-ingestan)
- [Modos de sincronización y concurrencia](#modos-de-sincronización-y-concurrencia)
- [Formas de ejecutar la sincronización](#formas-de-ejecutar-la-sincronización)
- [Cómo agregar un proveedor nuevo](#cómo-agregar-un-proveedor-nuevo)
- [Probar con un repo real](#probar-con-un-repo-real)
- [Problemas conocidos](#problemas-conocidos)

## Repositorios por cliente (`REPOS_POR_CLIENTE`)

No existe una tabla `repositorios`: la lista se declara por configuración en `REPOS_POR_CLIENTE` y el estado de cada repo (`documentsCount`, `lastCommitSha`, `lastSyncAt`) se calcula dinámicamente desde la tabla `documents` (`app/services/repositorios.py`).

En `.env` (una sola línea con comillas simples), podés mezclar repos de GitHub y GitLab en el mismo cliente:

```dotenv
REPOS_POR_CLIENTE='{"demo":[{"repo":"owner/nombre","rama":"main","carpeta":"docs"},{"repo":"grupo/subgrupo/manuales","proveedor":"gitlab","rama":"main","carpeta":"docs"},{"repo":"equipo/area/guia","proveedor":"gitlab","url":"https://gitlab.miempresa.com/api/v4"}]}'
```

- La clave de primer nivel es el `clienteId` (mismo `id` de la tabla `clientes` y del JWT).
- Campos por repositorio:
  - `repo` *(obligatorio)*:
    - En **GitHub**: formato `owner/nombre` (`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`).
    - En **GitLab**: acepta **2 o más segmentos** para soportar subgrupos (`grupo/proyecto` o `grupo/subgrupo/.../proyecto`), donde cada segmento cumple `[A-Za-z0-9_.-]+` y no se admiten segmentos vacíos, `.` ni `..`.
  - `proveedor` *(opcional, default `"github"`)*: valores soportados: `"github"` o `"gitlab"`. Un proveedor desconocido frena el arranque con un mensaje de error claro.
  - `url` *(opcional, default `null`)*: URL base de la API para instancias propias (por ejemplo `https://gitlab.miempresa.com/api/v4` o un GitHub Enterprise). Debe empezar con `https://`. Si es `null`, se usa la URL por defecto del proveedor (`GITHUB_API_URL` o `GITLAB_API_URL`).
  - `rama` *(opcional, default `"main"`)*: no puede estar vacía.
  - `carpeta` *(opcional, default `null` = todo el repo)*: se quitan `/` en los extremos; vacía equivale a `null`.
  - `activo` *(opcional, default `true`)*: un repo inactivo se sigue listando en `GET /api/repos`, pero queda excluido de sincronización y consultas.
- **Unicidad de nombre por cliente (incluso entre proveedores):** un mismo cliente **no puede** tener dos repositorios con el mismo nombre (comparación sin distinguir mayúsculas), aunque uno sea de GitHub y otro de GitLab. El índice único en `documents` es `(client_id, repo, path)` sin `source`, y tanto `POST /api/repos/sync` como el filtro `repos` de `POST /api/query` buscan los repositorios por nombre. El mismo repo en dos clientes distintos sí está permitido.
- **Validaciones al arrancar:** JSON mal formado, claves de cliente vacías o con espacios en los extremos, campos desconocidos, proveedor no soportado, `url` que no empiece con `https://`, formato de `repo` inválido según proveedor o repo repetido dentro del mismo cliente frenan el arranque.
- Si `REPOS_POR_CLIENTE` incluye un `clienteId` que no existe en `clientes` o está inactivo, la API registra un `WARNING` al iniciar y sigue levantando normalmente.
- Tras modificar `REPOS_POR_CLIENTE` en `.env`, recreá el contenedor con `docker compose up -d --force-recreate api`.

## Qué archivos se procesan y cómo se ingestan

- **Alcance:** el servicio `sincronizar_repo` (`app/services/github_sync.py`) procesa archivos terminados en `.md` y `.pdf` (sin distinguir mayúsculas) de forma idéntica para GitHub y GitLab. Si el repo tiene `carpeta` configurada, solo entran los `.md` y `.pdf` dentro de `carpeta/...` (por ejemplo, `docs` no incluye `docs2/a.md`, `docs2/manual.pdf` ni `README.md` en la raíz). El resto se ignora.
- **Identidad por ruta (`ingest_repo_document`, `app/services/ingestion.py`):** cada archivo se identifica por `(client_id, repo, path)` con `source` igual al nombre del proveedor (`"github"` o `"gitlab"`), no por hash. Esto permite que el mismo contenido coexista en distintos repos/paths o con uploads manuales. La ruta se normaliza (`\` → `/`, sin `./` ni `/` iniciales, sin `..`).
- **Extracción, limpieza y límite de tamaño:** el tipo se elige por extensión y se confirma por contenido (`app/services/tipos_archivo.py`: cabecera `%PDF-` para PDF; UTF-8 válido sin bytes nulos para Markdown). Cada archivo descargado se controla contra `MAX_UPLOAD_MB` antes de ingestar. Para `.md` se extraen secciones `##`; para `.pdf` se extrae texto por página aplicando la misma limpieza de encabezados, pies y números de página repetidos que en la subida manual (`PDF_LIMPIAR_REPETIDOS`, ver [arquitectura.md](arquitectura.md#ingesta-y-fragmentación)).
- **Acciones por archivo:**
  - `creado`: no existía `(client_id, repo, path)`; valida el contenido, extrae texto (secciones `##` en `.md` o páginas en `.pdf`), fragmenta, calcula embeddings y persiste.
  - `sin_cambios`: ya existía con el mismo `file_hash`; no reprocesa (si `commit_sha` cambió, actualiza solo `commit_sha`).
  - `actualizado`: existía con otro `file_hash`; calcula texto y embeddings antes de escribir y reemplaza chunks y metadatos en una transacción atómica manteniendo el mismo `documentId`.

## Modos de sincronización y concurrencia

Sin tabla adicional, el servicio consulta `SELECT DISTINCT commit_sha FROM documents WHERE client_id = :c AND source = :proveedor AND repo = :r` y lo compara contra el `head` de la rama en el proveedor:

| Modo | Cuándo se elige | Qué hace |
| --- | --- | --- |
| `sin_cambios` | Hay un único `commit_sha` guardado y coincide con `head`. | Termina con un solo pedido al proveedor sin descargar árbol, compare ni archivos. **Que `nuevos`, `actualizados`, `sinCambios` y `borrados` queden todos en `0` es el comportamiento esperado.** |
| `compare` | Hay un único `commit_sha` guardado distinto de `head`. | Consulta el endpoint `compare` del proveedor (GitHub: `GET /repos/{repo}/compare/{base}...{head}`; GitLab: `GET /projects/{id}/repository/compare?from={base}&to={head}`) y procesa solo archivos agregados, modificados, borrados y renombrados en alcance. Si el proveedor devuelve `404`, `compare_timeout: true`, una respuesta no interpretable, `status != "ahead"` o 300 o más archivos, cae automáticamente a `completo`. |
| `completo` | Primer sync (sin documentos), más de un `commit_sha` distinto o `NULL` (sync previo con errores), o fallback de `compare`. | Descarga el árbol recursivo (GitHub: `git/trees/{head}?recursive=1`; GitLab: `repository/tree?ref={head}&recursive=true&per_page=100` recorriendo todas las páginas por `X-Next-Page`), ingesta cada `.md` y `.pdf` en alcance y borra los documentos ausentes del árbol. |

- **Borrado seguro y aislamiento entre proveedores:** elimina explícitamente `chunks` y luego `documents` filtrando siempre por `client_id`, `source = proveedor` y `repo` (nunca toca uploads, repos de otro proveedor ni otros clientes). Si la descarga del árbol falla o en GitHub llega con `truncated: true`, propaga `ProveedorGitError` antes de borrar nada.
- **Errores por archivo:** si un archivo supera `MAX_UPLOAD_MB` o falla su descarga/ingesta (por ejemplo `.pdf` sin texto extraíble/escaneado, `.pdf` dañado sin cabecera `%PDF-` o corrupto, `.md` sin texto o binario), se hace `rollback`, se agrega a `errores` con su motivo y se continúa con los demás archivos del repositorio. Si no hubo errores, todos los documentos del repo quedan con `commit_sha = head`; si hubo al menos un error, `commit_sha` pasa a `NULL` en los documentos del repo para que el próximo sync sea `completo` y reintente (y `GET /api/repos` muestra `lastCommitSha: null`).
- **Tokens y permisos de solo lectura:**
  - **`GITHUB_TOKEN`:** opcional para repos públicos (60 pedidos/hora sin token; 5000 con token) y obligatorio para repos privados (recomendado un *fine-grained token* con *Contents: Read-only*).
  - **`GITLAB_TOKEN`:** opcional para repos públicos y obligatorio para repos privados (enviado en el header `PRIVATE-TOKEN`). Recomendado crear un *Personal*, *Project* o *Group Access Token* de **solo lectura** con el scope **`read_api`** únicamente.
  - Ninguno de los dos tokens se loguea ni aparece en mensajes de error.
- **Concurrencia (advisory lock):** funciona igual para ambos proveedores; toma `pg_try_advisory_lock(hashtext('github_sync:<client_id>:<repo_en_minusculas>'))` en una conexión dedicada abierta durante todo el sync y liberada en `finally`. Si ya hay un sync corriendo para ese cliente y repo, lanza `SyncEnCursoError` (`409 SYNC_IN_PROGRESS` en la API).

## Formas de ejecutar la sincronización

### 1. Endpoint manual (`POST /api/repos/sync`)

Corre dentro de la API reutilizando el modelo de embeddings precargado. Lee `proveedor`, `url`, `rama` y `carpeta` desde `REPOS_POR_CLIENTE`. Contrato completo, errores y log en [api.md](api.md#post-apirepossync).

### 2. CLI desde la terminal

Útil para pruebas puntuales sin pasar por JWT (no lee `REPOS_POR_CLIENTE`; recibe `cliente_id`, `repo`, `rama`, `carpeta` opcional y las opciones `--proveedor` y `--url`):

```powershell
# GitHub (proveedor por defecto)
docker compose exec api python -m app.services.github_sync demo owner/nombre main docs

# GitLab en gitlab.com con subgrupo
docker compose exec api python -m app.services.github_sync demo grupo/subgrupo/manuales main docs --proveedor gitlab

# GitLab propio (self-hosted)
docker compose exec api python -m app.services.github_sync demo grupo/subgrupo/manuales main docs --proveedor gitlab --url https://gitlab.miempresa.com/api/v4
```

Imprime el resumen en JSON legible y devuelve código de salida `1` si el cliente no existe/está inactivo, si el proveedor o la URL son inválidos, o ante `ProveedorGitError` / `SyncEnCursoError`.

### 3. Sync programado (hilo de fondo)

Opcional (`app/services/sync_programado.py`):

- **Cómo activarlo:** configurar `SYNC_INTERVALO_MINUTOS` entre `5` y `1440` en `.env` (`0` por defecto lo apaga; valores fuera de rango frenan el arranque). Si además ponés `SYNC_AL_ARRANCAR=true`, corre una ronda al iniciar la API sin bloquear el arranque. Si no hay repos activos configurados en `REPOS_POR_CLIENTE`, el hilo no se inicia.
- **Convivencia con sync manual y réplicas:** las rondas son secuenciales, sincronizan tanto repos de GitHub como de GitLab usando el registro de proveedores y comparten el mismo advisory lock de PostgreSQL; si un repo ya se está sincronizando por endpoint o en otra réplica, se saltea (`en_curso`) sin fallar.
- **Consumo de API:** cada repo sin cambios consume 1 pedido por ronda (en GitHub sin `GITHUB_TOKEN`, por ejemplo, 2 repos cada 5 minutos = 24 pedidos/hora sobre un límite de 60).
- **Log de ronda:** visible en `docker compose logs api`:

```text
Sync programado ronda terminada repos=2 ok=0 sin_cambios=2 en_curso=0 errores=0 archivos_con_error=0 clientes_salteados=0 interrumpida=false duracion_ms=412.5
```

## Cómo agregar un proveedor nuevo

El sincronizador trabaja contra la interfaz común `ProveedorGit` y el registro `PROVEEDORES_GIT`, por lo que `sincronizar_repo`, el endpoint manual y el sync programado nunca preguntan por un proveedor en particular. Para sumar un proveedor nuevo (por ejemplo Bitbucket, Azure DevOps o Gitea):

1. **Crear el cliente (`app/services/github_sync.py`):** escribí una clase (por ejemplo `ClienteBitbucket`) que cumpla el protocolo `ProveedorGit`:
   - Los 4 métodos de consulta con las mismas firmas y retornos:
     - `ultimo_commit(repo: str, rama: str) -> str`
     - `arbol(repo: str, sha: str) -> list[str]`
     - `comparar(repo: str, base: str, head: str) -> ResultadoCompare`
     - `contenido(repo: str, path: str, sha: str) -> bytes`
   - Gestión de ciclo de vida: `close()`, `__enter__()` y `__exit__()`.
   - Atributos de clase usados por la fábrica `crear_cliente_git`: `nombre_visible`, `_setting_token`, `_setting_api_url` y `_setting_timeout`, y constructor que acepte `token`, `api_url` y `timeout_segundos`.
   - Errores propios heredando de `ProveedorGitError` (lanzando `CompareNoDisponibleError` cuando la comparación no esté disponible para que el sync caiga automáticamente a modo `completo`) y sin exponer tokens en mensajes ni logs.
2. **Registrar el proveedor (`app/services/github_sync.py`):** agregá una línea al diccionario `PROVEEDORES_GIT`:

```python
PROVEEDORES_GIT: dict[str, type[ProveedorGit]] = {
    "github": ClienteGitHub,
    "gitlab": ClienteGitLab,
    "nuevo": ClienteNuevo,
}
```

3. **Declararlo en configuración (`app/config.py` y `.env.example`):**
   - Sumá `"nuevo"` al conjunto `PROVEEDORES_GIT_SOPORTADOS`.
   - Agregá las variables de entorno correspondientes en `Settings` (`<proveedor>_token`, `<proveedor>_api_url`, `<proveedor>_timeout_segundos`).
   - Ajustá la validación del formato de `repo` en `RepoConfig` si el proveedor usa una estructura de rutas distinta de `owner/nombre`.
4. **Agregar tests:**
   - Tests unitarios del cliente con `httpx.MockTransport` (los 4 métodos, paginación si aplica, errores HTTP y secreto del token).
   - Tests de sincronización (`completo` → `sin_cambios` → `compare`), verificación de `source = "<proveedor>"` y aislamiento contra otros proveedores.
   - Tests de configuración; el test que verifica `PROVEEDORES_GIT_SOPORTADOS == set(PROVEEDORES_GIT.keys())` garantiza que configuración y registro queden siempre sincronizados.

## Probar con un repo real

1. Creá un repo en GitHub (`owner/nombre`) o GitLab (`grupo/subgrupo/nombre`) con algunos `.md` y/o `.pdf` dentro de `docs/` (y un `README.md` en la raíz, que quedará fuera del sync si configurás `carpeta: "docs"`).
2. Agregalo en `REPOS_POR_CLIENTE` en `.env` (con `"proveedor": "gitlab"` y opcionalmente `"url"` si es GitLab propio), cargá `GITHUB_TOKEN` o `GITLAB_TOKEN` si es privado, y recreá la API: `docker compose up -d --force-recreate api`.
3. Ejecutá el primer sync (por `POST /api/repos/sync` o CLI) → `mode: "completo"` y `nuevos` igual a la cantidad de `.md` y `.pdf` en `docs/`.
4. Verificá con `GET /api/repos` (`documentsCount` y `lastCommitSha`) y con `POST /api/query` (los resultados traen `source: "github"` o `"gitlab"`, `repo`, `path` y `page` igual al número de página en `.pdf` o de sección `##` en `.md`).
5. Repetí el sync sin cambios → `mode: "sin_cambios"` con todos los contadores en `0`.
6. Editá un archivo, borrá otro y creá uno nuevo en el repositorio; repetí el sync → `mode: "compare"` con `actualizados: 1`, `borrados: 1` y `nuevos: 1`. El archivo editado conserva su `documentId`.
7. Limpieza en local: borrá los documentos con `DELETE FROM documents WHERE source IN ('github', 'gitlab') AND repo = '<repo>';` y quitá el repo de `REPOS_POR_CLIENTE`.

## Problemas conocidos

- **Pooler en modo transacción y falsos `409 SYNC_IN_PROGRESS`:** el lock de sincronización usa advisory locks de sesión de PostgreSQL (`pg_try_advisory_lock`). Si la base se usa a través de un pooler en modo transacción (por ejemplo PgBouncer), el `unlock` puede ejecutarse en otra conexión backend, dejar el lock tomado y provocar errores `409 SYNC_IN_PROGRESS` falsos. **Solución:** usar la conexión directa (sin pooler en modo transacción) en `DATABASE_URL`.
- **`lastSyncAt` en `GET /api/repos` no cambia al actualizar documentos:** ese valor se calcula con `MAX(documents.created_at)`, por lo que al actualizar un archivo existente (que conserva su fila y `created_at`), `lastSyncAt` permanece en la fecha de creación del documento más reciente.
- **Error `401` o `404` en `branches/<rama>` sin token:** el proyecto es privado, el nombre (o subgrupo) o la rama no coinciden, o la instancia requiere autenticación. En GitHub configurá `GITHUB_TOKEN`; en GitLab configurá `GITLAB_TOKEN` con permiso `read_api` (y verificá `url` si usás un servidor propio).
- **`GET /api/repos` devuelve `[]`:** `REPOS_POR_CLIENTE` no está cargado en `.env`, no se recreó el contenedor tras editar `.env` o el token pertenece a otro `clienteId`. Verificá lo que lee la API con `docker compose exec api python -c "from app.config import settings; print(settings.repos_por_cliente)"`.
- **Error `403` o `429` de límite de pedidos:** en GitHub sin `GITHUB_TOKEN` el límite es de 60 pedidos por hora (un sync completo usa 1 pedido por archivo más 2 de metadatos); configurá `GITHUB_TOKEN`. En GitLab ante `429`, aumentá `SYNC_INTERVALO_MINUTOS` o reintentá más tarde.
