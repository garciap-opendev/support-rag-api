# Configuración

Todas las variables de entorno soportadas por la API (`app/config.py`), `.env.example`, Docker Compose y las suites de pruebas/evaluación.

## Archivo `.env` y recarga en Docker Compose

1. Copiá el archivo de ejemplo en la raíz del repositorio:

```powershell
Copy-Item .env.example .env
```

2. Completá o revisá el bloque inicial de `.env.example` (*Completar o revisar antes de levantar*): `JWT_SECRET` (mínimo 32 caracteres), `MCP_LECTOR_CLAVE` (solo letras y números), `LLM_API_KEY` (si usás `LLM_PROVIDER=openai`; para pruebas sin proveedor externo podés usar `LLM_PROVIDER=fake`), `REPOS_POR_CLIENTE` (repositorios a sincronizar) y `UI_HABILITADA` (`true` en el ejemplo para pruebas/demo; poné `false` si la API queda expuesta). Nunca versiones `.env`.
3. Cada vez que modifiques una variable en `.env`, recreá el contenedor de la API para que tome el cambio (`docker compose restart` no relee `.env`):

```powershell
docker compose up -d --force-recreate api
```

## Variables de `.env.example`

### Base de datos y Docker Compose

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `POSTGRES_USER` | `postgres` | Texto no vacío | Usuario inicial del contenedor `db` (`docker-compose.yml`). |
| `POSTGRES_PASSWORD` | `postgres` | Texto no vacío | Contraseña inicial del contenedor `db`. |
| `POSTGRES_DB` | `rag_db` | Texto no vacío | Nombre de la base inicial del contenedor `db`. |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@db:5432/rag_db` | URL SQLAlchemy válida *(obligatoria en `Settings`)* | Cadena de conexión de la API a PostgreSQL + `pgvector`. |
| `CLIENTES` | `omint:OMINT` | Lista `id:Nombre` separada por comas (sin duplicados; `id` con formato válido de `clienteId` en JWT, sin espacios ni caracteres de control y `<= 100` caracteres; `Nombre` no vacío) | Clientes iniciales insertados activos al arrancar (`INSERT ... ON CONFLICT (id) DO NOTHING`). No borra ni desactiva clientes existentes que no figuren en la lista. Si es inválida, la API no arranca. |
| `METRICAS_DB` | `true` | `true` \| `false` | Habilita una línea de log `Metricas DB ...` por request HTTP (ver [metricas.md](metricas.md)). |

Ejemplo de `CLIENTES` con dos clientes iniciales (`omint` y `demo`):

```dotenv
CLIENTES=omint:OMINT,demo:Demo
```

### Embeddings y fragmentación

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `EMBEDDING_PROVIDER` | `sentence-transformers` | `sentence-transformers` (`sentence_transformers`) \| `fake` | Proveedor de embeddings; `fake` devuelve vectores deterministas para tests y desarrollo liviano. |
| `EMBEDDING_MODEL` | `intfloat/multilingual-e5-small` | Nombre de modelo no vacío | Modelo de `sentence-transformers`. También se pasa como build arg al `Dockerfile`; si lo cambiás, reconstruí la imagen (`docker compose build api`). |
| `EMBEDDING_DIMENSION` | `384` | Entero `> 0` | Dimensión de los vectores en `chunks.embedding` (debe coincidir con `EMBEDDING_MODEL`). |
| `CHUNK_SIZE` | `500` | Entero `> 0` | Tamaño máximo de cada fragmento en caracteres. |
| `CHUNK_OVERLAP` | `100` | `0 <= CHUNK_OVERLAP < CHUNK_SIZE` | Caracteres de solapamiento entre fragmentos consecutivos. |
| `PDF_LIMPIAR_REPETIDOS` | `true` | `true` \| `false` | Elimina encabezados, pies y números de página repetidos (en ≥ 70 % de las páginas) al ingerir PDFs de 3 o más páginas. Con `false` conserva el texto plano sin limpiar. |
| `PRECARGAR_MODELO` | `true` | `true` \| `false` | Precarga el modelo y corre un encode de prueba al iniciar la API; poner en `false` para arrancar más rápido desarrollando con `--reload`. |

### Límites de ingesta y consulta

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `MAX_UPLOAD_MB` | `12` | Entero `> 0` | Tamaño máximo por archivo en megabytes binarios (`1 MB = 1 048 576 bytes`); si se supera responde `413 FILE_TOO_LARGE` (también limita archivos sincronizados desde GitHub o GitLab). |
| `MAX_QUERY_CHARS` | `1000` | Entero `> 0` | Largo máximo de `question` (tras `strip()`) en `POST /api/query` y `POST /api/responder`; si se supera responde `400 QUERY_TOO_LONG`. |

### Evidencia suficiente y selección de evidencia

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `EVIDENCIA_BACKEND` | `umbral` | `umbral` \| `desactivado` | Estrategia para decidir `sufficientEvidence` (otro valor frena el arranque; ver [busqueda-y-evidencia.md](busqueda-y-evidencia.md)). |
| `UMBRAL_EVIDENCIA` | `0.865` | Decimal en `(0, 1]` | Score mínimo exigido al mejor fragmento cuando `EVIDENCIA_BACKEND=umbral`. |
| `FILTRO_SIN_SENTIDO` | `true` | `true` \| `false` | Rechaza preguntas sin texto reconocible o con exceso de tokens basura (`pregunta_sin_sentido`). Solo aplica con `EVIDENCIA_BACKEND=umbral`. |
| `FILTRO_LEXICO` | `true` | `true` \| `false` | Exige al menos una coincidencia léxica entre la pregunta y los fragmentos candidatos a evidencia (`score >= EVIDENCIA_SCORE_MINIMO`, o todos si es `0`), devolviendo `sin_coincidencia_lexica` si falla. Solo aplica con `EVIDENCIA_BACKEND=umbral`. |
| `EVIDENCIA_SCORE_MINIMO` | `0.84` | Decimal en `[0, 1]` | Score mínimo de cada fragmento para entrar a `evidence` (`0` = sin filtro por score). Si es mayor que `UMBRAL_EVIDENCIA`, la API emite un `WARNING` al arrancar. |
| `EVIDENCIA_MAX_FRAGMENTOS` | `20` | Entero `1..20` | Máximo de fragmentos devueltos en `evidence`. |
| `EVIDENCIA_MAX_CARACTERES` | `0` | `0` (sin tope) o entero `>= 500` | Tope máximo de caracteres acumulados en `evidence` (el primer fragmento entra siempre). |

### Autenticación

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `JWT_SECRET` | *(sin default, obligatoria)* | Mínimo 32 caracteres y 32 bytes UTF-8 | Clave secreta simétrica para firmar y validar tokens `HS256`. Si falta o es corta, la API no arranca. |
| `JWT_ALGORITHM` | `HS256` | `HS256` | Algoritmo simétrico permitido para JWT (cualquier otro valor frena el arranque). |
| `LOGIN_HORAS` | `8` | Entero `1..168` | Vigencia en horas del token JWT emitido por `POST /api/login` (`expiraEn` se devuelve en segundos). Fuera de rango frena el arranque. |

### Sincronización de repositorios y página de prueba

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `GITHUB_TOKEN` | *(vacío)* | Token de solo lectura (opcional) | Autenticación contra la API de GitHub. Sin token el límite es 60 pedidos/hora (con token, 5000); obligatorio para repos privados. |
| `GITLAB_TOKEN` | *(vacío)* | Token de solo lectura con scope `read_api` (opcional) | Autenticación contra la API v4 de GitLab (header `PRIVATE-TOKEN`). Opcional para repos públicos; obligatorio para repos privados. |
| `GITLAB_API_URL` | `https://gitlab.com/api/v4` | URL base de la API v4 | URL base por defecto para repos de GitLab (también se puede sobrescribir por repo con el campo `url` en `REPOS_POR_CLIENTE`). |
| `REPOS_POR_CLIENTE` | `{}` *(vacío)* | Objeto JSON válido en una sola línea | Mapea cada `clienteId` a su lista de repositorios (`repo`, `proveedor`, `url`, `rama`, `carpeta`, `activo`). Un JSON inválido, proveedor desconocido, `url` no `https://` o repo duplicado para el mismo cliente (incluso entre proveedores) frena el arranque (ver [sync-repos.md](sync-repos.md)). |
| `SYNC_INTERVALO_MINUTOS` | `0` *(código)* / `5` *(`.env.example`)* | `0` (apagado) o entero `5..1440` | Cada cuántos minutos corre una ronda automática de sync para los repos activos (otro valor frena el arranque). El default en `app/config.py` sigue siendo `0`; `.env.example` usa `5` (sin efecto si `REPOS_POR_CLIENTE` está vacío). Cada revisión sin cambios usa 1 o 2 pedidos a GitHub/GitLab. Con 5 minutos conviene configurar `GITHUB_TOKEN` (sin token GitHub permite 60 pedidos por hora en total). El mínimo permitido es 5. |
| `SYNC_AL_ARRANCAR` | `false` *(código)* / `true` *(`.env.example`)* | `true` \| `false` | Si `SYNC_INTERVALO_MINUTOS > 0` y hay repos en `REPOS_POR_CLIENTE`, ejecuta una ronda apenas arranca la API en segundo plano sin bloquear el arranque. El default en `app/config.py` sigue siendo `false`; `.env.example` usa `true`. |
| `UI_HABILITADA` | `false` *(código)* / `true` *(`.env.example`)* | `true` \| `false` | Habilita `GET /ui` para consultas desde el navegador. El default en `app/config.py` sigue siendo `false`; `.env.example` usa `true` para probar y para la demo (poné `false` si la API queda expuesta a otros usuarios). |
| `PLATAFORMA_HABILITADA` | `false` *(comentada en `.env.example`)* | `true` \| `false` | Habilita `GET /plataforma` (pantalla de login y chat a pantalla completa). Deshabilitada por defecto; descomentá `PLATAFORMA_HABILITADA=true` en `.env` solo para pruebas locales y dejala en `false` si la API queda expuesta. |

Ejemplo de `REPOS_POR_CLIENTE` combinando un repositorio de GitHub y uno de GitLab en subgrupo:

```dotenv
REPOS_POR_CLIENTE='{"demo":[{"repo":"owner/nombre","rama":"main","carpeta":"docs"},{"repo":"grupo/subgrupo/manuales","proveedor":"gitlab","rama":"main","carpeta":"docs"}]}'
```

### Agente de respuesta

Variables usadas por la API para reenviar `POST /api/responder` al servicio agente (`AGENTE_URL` y `AGENTE_TIMEOUT_SEGUNDOS`, definidas en `app/config.py`) y por los servicios `mcp-init`, `mcp-postgres` y `agente` (levantados por defecto con `docker compose up -d --build`, definidas en `agente/config.py` y `docker-compose.yml`). El agente también reutiliza `JWT_SECRET`, `JWT_ALGORITHM` y `MAX_QUERY_CHARS` con las mismas reglas que la API. Para más detalles operativos, ver [agente.md](agente.md).

| Variable | Default | Rango / valores válidos | Para qué sirve |
| --- | --- | --- | --- |
| `AGENTE_URL` | `http://agente:8001` | URL con `http://` o `https://` y host válido *(se quita la barra final)* | URL base del servicio `agente` a la que la API reenvía `POST /api/responder` (`app/config.py`). No usar `localhost` dentro de Docker Compose: dentro del contenedor `api`, `localhost` es la propia API. |
| `AGENTE_TIMEOUT_SEGUNDOS` | `90` | Decimal `> 0` | Timeout HTTP de la API al llamar al agente (`app/config.py`). Tiene que ser mayor que `LLM_TIMEOUT_SEGUNDOS` (`60` s por defecto) para contemplar lectura de fragmentos vía MCP y generación del LLM; si se agota, responde `504 AGENT_TIMEOUT`. |
| `MCP_LECTOR_CLAVE` | *(obligatoria para `mcp-init` y `mcp-postgres`)* | Solo letras y números (sin espacios ni símbolos reservados de URI) | Contraseña del rol de solo lectura `mcp_lector`. El servicio `mcp-init` la pasa a `psql` por variable de entorno y `docker-compose.yml` arma automáticamente la `DATABASE_URI` de `mcp-postgres` (`postgresql://mcp_lector:${MCP_LECTOR_CLAVE}@db:5432/${POSTGRES_DB:-rag_db}`). Si está vacía, `mcp-init` falla con error claro (sin afectar a `api`). |
| `FRAGMENTOS_BACKEND` | `mcp` | `mcp` \| `fake` | Origen de fragmentos en el agente: servidor MCP por SSE o almacén en memoria para tests. |
| `MCP_URL` | `http://mcp-postgres:8000/sse` | URL HTTP/HTTPS no vacía (con `FRAGMENTOS_BACKEND=mcp`) | Endpoint SSE del contenedor `mcp-postgres` dentro de la red de Compose. |
| `MCP_TIMEOUT_SEGUNDOS` | `15` | Decimal `> 0` | Timeout máximo en segundos para abrir sesión SSE y ejecutar `execute_sql` en el MCP. |
| `AGENTE_MAX_IDS` | `20` | Entero `>= 1` | Máximo de UUID únicos aceptados en `evidenceIds` de `POST /responder` (más que esto devuelve `400 TOO_MANY_EVIDENCE_IDS`). |
| `LLM_PROVIDER` | `openai` | `openai` \| `fake` | Proveedor de generación: API HTTP compatible con OpenAI (`/chat/completions`) o respuesta fija en memoria (`fake`). |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` *(en `.env.example`)* | Obligatoria no vacía si `LLM_PROVIDER=openai` | URL base del proveedor compatible con OpenAI. Si falta con `openai`, el agente no arranca. |
| `LLM_MODEL` | `gemini-flash-lite-latest` *(en `.env.example`)* | Obligatoria no vacía si `LLM_PROVIDER=openai` | Nombre del modelo enviado en `/chat/completions`. Si falta con `openai`, el agente no arranca. |
| `LLM_API_KEY` | *(vacío)* | `SecretStr`; obligatoria no vacía si `LLM_PROVIDER=openai` | Clave Bearer del proveedor de LLM. Nunca se muestra en logs ni en mensajes de error. |
| `LLM_TIMEOUT_SEGUNDOS` | `60` | Decimal `> 0` | Timeout HTTP en segundos al llamar a `/chat/completions`. |
| `LLM_TEMPERATURA` | `0.2` | Decimal en `[0.0, 2.0]` | Temperatura enviada al modelo en `/chat/completions`. |

Cada vez que modifiques variables del agente o `MCP_LECTOR_CLAVE` en `.env`, recreá los contenedores afectados (y `api` si cambiaste `AGENTE_URL` o `AGENTE_TIMEOUT_SEGUNDOS`):

```powershell
docker compose up -d --force-recreate api mcp-init mcp-postgres agente
```

## Variables opcionales adicionales (no incluidas en `.env.example`)

| Variable | Default | Dónde se usa | Para qué sirve |
| --- | --- | --- | --- |
| `GITHUB_API_URL` | `https://api.github.com` | `app/config.py`, `app/services/github_sync.py` | URL base de la API de GitHub (útil para GitHub Enterprise o pruebas). |
| `GITHUB_TIMEOUT_SEGUNDOS` | `15` | `app/config.py`, `app/services/github_sync.py` | Timeout en segundos para cada pedido HTTP a GitHub. |
| `GITLAB_TIMEOUT_SEGUNDOS` | `15` | `app/config.py`, `app/services/github_sync.py` | Timeout en segundos para cada pedido HTTP a GitLab. |
| `TEST_DATABASE_URL` | `DATABASE_URL` | `tests/conftest.py` | Base PostgreSQL dedicada para tests de integración (`-m integracion`). Ver [pruebas.md](pruebas.md). |
| `EVAL_DATABASE_URL` | `DATABASE_URL` | `eval/busqueda.py`, `eval/casos_oro.py` | Base PostgreSQL alternativa para scripts de evaluación. |
| `HF_HUB_OFFLINE` | `1` *(fijada en `Dockerfile`)* | `Dockerfile` | Evita consultas a Hugging Face en tiempo de ejecución usando solo el modelo precargado en la imagen. |
