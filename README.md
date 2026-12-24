# support-rag-api

![Tests](https://github.com/garciap-opendev/support-rag-api/actions/workflows/tests.yml/badge.svg)

`support-rag-api` es una API de recuperación documental multicliente para equipos de soporte. Para cada cliente indexa su documentación —archivos `.pdf` y `.md` subidos manualmente o sincronizados desde repositorios de GitHub o GitLab— y la deja lista para búsquedas semánticas aisladas por cliente.

Ante una pregunta, la API devuelve los fragmentos más relevantes de esa documentación, evalúa si hay evidencia suficiente para responder o si conviene derivar la consulta a una persona (`sufficientEvidence`), y entrega un subconjunto filtrado de evidencia (`evidenceIds`).

Con esa evidencia, un agente lee los fragmentos por un MCP de PostgreSQL de solo lectura y un LLM redacta la respuesta con citas (`POST /api/responder`).

## Estado del proyecto

El proyecto se organiza en tres etapas; el flujo completo (ingesta, consulta con selección de evidencia, respuesta con citas y plataforma con login y chat con historial) ya está implementado.

| Etapa | Qué agrega | Estado |
| --- | --- | --- |
| MVP1: ingesta | Subir PDF/MD, fragmentar, vectorizar, guardar | ✅ Hecho |
| MVP2: consulta y evidencia | Búsqueda, sync de repos, evidencia suficiente, selección de evidencia | ✅ Hecho |
| MVP3: respuesta final | Respuesta con citas (agente vía MCP y LLM) y plataforma con login y chat con historial | ✅ Hecho |

## Cómo funciona

```mermaid
flowchart LR
    subgraph ING["Ingesta (MVP1)"]
        A["Archivo (.pdf / .md) o repo GitHub / GitLab"] --> B["Extracción de texto"]
        B --> C["Fragmentos (chunks)"]
        C --> D["Embeddings (384 dims)"]
        D --> E[("PostgreSQL + pgvector")]
    end

    subgraph CON["Consulta (MVP2)"]
        Q["Pregunta"] --> QE["Embedding"]
        QE --> S["Búsqueda vectorial"]
        E --> S
        S --> EV{"¿Evidencia suficiente?<br/>(umbral 0.865)"}
        EV -- "No" --> N["Derivar a una persona"]
        EV -- "Sí" --> F["Selección de evidencia"]
        F --> IDS["evidenceIds"]
    end

    subgraph RES["Respuesta final (MVP3)"]
        IDS --> AG["Agente"]
        AG --> MCP["MCP (solo lectura)"]
        MCP --> LLM["LLM"]
        LLM --> R["Respuesta con citas"]
    end
```

- **Ingesta:** extrae el texto de cada PDF (por página) o Markdown (por sección `##`), lo divide en fragmentos con solapamiento sin cortar palabras, calcula un vector por fragmento y guarda todo en PostgreSQL con `pgvector`.
- **Consulta:** vectoriza la pregunta, busca los fragmentos más parecidos del cliente, compara el mejor puntaje contra el umbral (`0.865` por defecto) para decidir si alcanza y filtra la evidencia (sin duplicados, por score mínimo y topes configurables).
- **Respuesta final:** el agente recibe la pregunta y los `evidenceIds`, lee esos fragmentos vía MCP de PostgreSQL en modo solo lectura y un LLM redacta la respuesta con citas numeradas.
- **Plataforma:** el usuario inicia sesión con su cuenta de cliente y conversa en el chat; cada pregunta usa el historial para buscar evidencia y responder con citas.

## Tecnologías

- **Python 3.12**: lenguaje del backend y los scripts de evaluación.
- **FastAPI + Uvicorn**: API HTTP, validación de esquemas y servidor ASGI.
- **PostgreSQL 16 + pgvector**: almacenamiento relacional y búsqueda vectorial con índice HNSW.
- **sentence-transformers (`intfloat/multilingual-e5-small`)**: embeddings multilingües de 384 dimensiones en CPU, precargados en la imagen.
- **MCP de PostgreSQL (`crystaldba/postgres-mcp`)**: acceso de solo lectura para que el agente consulte fragmentos.
- **LLM compatible con OpenAI**: redacción de respuestas con citas desde el agente (Gemini Flash-Lite por defecto).
- **Docker Compose**: entorno local reproducible que levanta base, API, MCP y agente.

## Inicio rápido

Requisitos: [Docker Desktop](https://www.docker.com/products/docker-desktop/) instalado y en ejecución. Todos los comandos son para PowerShell.

1. **Clonar el repositorio:**

```powershell
git clone https://github.com/garciap-opendev/support-rag-api.git
cd support-rag-api
```

2. **Copiar `.env.example` a `.env` y completar/revisar el bloque inicial:** completá `JWT_SECRET`, `MCP_LECTOR_CLAVE` y `LLM_API_KEY` (o `LLM_PROVIDER=fake` para probar sin proveedor externo), y conviene configurar `REPOS_POR_CLIENTE` para indexar documentación desde GitHub o GitLab (nunca commitees `.env`):

```powershell
Copy-Item .env.example .env
# Opcional: generar un JWT_SECRET aleatorio de al menos 32 caracteres
$b = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($b)
[Convert]::ToBase64String($b) -replace '\+','-' -replace '/','_' -replace '=',''
```

- `MCP_LECTOR_CLAVE` es una contraseña que inventás (solo letras y números) para el usuario de solo lectura con el que el agente lee la base.
- Si los repos de `REPOS_POR_CLIENTE` son privados, completá `GITHUB_TOKEN` o `GITLAB_TOKEN`.

3. **Levantar todo el stack** (`db`, `api`, `mcp-init`, `mcp-postgres` y `agente`):

```powershell
docker compose up -d --build
```

Al arrancar, la API crea tablas y carga los clientes de `CLIENTES` (`omint` por defecto), y `mcp-init` configura automáticamente el rol de solo lectura `mcp_lector`.

4. **Verificar que todos los servicios estén arriba:**

```powershell
docker compose ps -a
```

Esperado: `db`, `api`, `mcp-postgres` y `agente` en estado `Up` (`healthy`), y `mcp-init` en `Exited (0)` (es normal: configura el rol y termina).

Si `agente` no está `healthy`, revisá `LLM_API_KEY` (o usá `LLM_PROVIDER=fake`) y mirá `docker compose logs agente`. La API, la búsqueda y la UI funcionan igual sin el agente.

5. **Generar un token de prueba** para un cliente activo (`--horas` opcional: default `8`, máximo `168`):

```powershell
$env:RAG_TOKEN = docker compose exec -T api python -m app.scripts.generar_token --cliente omint
```

6. **Cargar documentos:** con `REPOS_POR_CLIENTE` configurado en `.env`, la API sincroniza los repos automáticamente al arrancar (`SYNC_AL_ARRANCAR=true` y `SYNC_INTERVALO_MINUTOS=5` en `.env.example`; ver [docs/sync-repos.md](docs/sync-repos.md)). También podés disparar un sync manual con `POST /api/repos/sync`:

```powershell
[IO.File]::WriteAllText("$PWD\sync.json", '{"repo": "owner/nombre"}')
curl.exe -s -X POST -H "Authorization: Bearer $env:RAG_TOKEN" -H "Content-Type: application/json" --data-binary "@sync.json" http://localhost:8000/api/repos/sync
```

Como alternativa, podés subir un archivo `.pdf` o `.md` puntual con `POST /api/documents`:

```powershell
curl.exe -s -H "Authorization: Bearer $env:RAG_TOKEN" -F "file=@postman/archivos/chico.pdf" http://localhost:8000/api/documents
```

7. **Consultar:** abrí directamente `http://localhost:8000/ui` (`UI_HABILITADA=true` ya viene activada en `.env.example`) y compará `/api/query` y `/api/responder` lado a lado.

Copiá el token con `$env:RAG_TOKEN | Set-Clipboard` y pegalo en el campo Token de la UI; o consultá desde PowerShell:

```powershell
[IO.File]::WriteAllText("$PWD\consulta.json", '{"question": "¿Cómo reinicio el equipo?"}')
$q = curl.exe -s -X POST -H "Authorization: Bearer $env:RAG_TOKEN" -H "Content-Type: application/json" --data-binary "@consulta.json" http://localhost:8000/api/query | ConvertFrom-Json
[IO.File]::WriteAllText("$PWD\responder.json", (@{ question = "¿Cómo reinicio el equipo?"; evidenceIds = @($q.evidenceIds) } | ConvertTo-Json -Compress))
curl.exe -s -X POST -H "Authorization: Bearer $env:RAG_TOKEN" -H "Content-Type: application/json" --data-binary "@responder.json" http://localhost:8000/api/responder
```

8. **Usar la plataforma:** poné `PLATAFORMA_HABILITADA=true` en `.env` (descomentando la línea), recreá la API y creá un usuario para un cliente activo (pide la contraseña dos veces sin mostrarla):

```powershell
docker compose up -d --force-recreate api
docker compose exec api python -m app.scripts.crear_usuario --usuario ana --cliente omint
```

Después abrí `http://localhost:8000/plataforma` e ingresá con ese usuario. Para el detalle de login, administración de usuarios, `/plataforma` y `/api/chat`, ver [docs/api.md](docs/api.md).

## Configuración

Variables principales para arrancar. La lista completa con defaults y rangos está en [docs/configuracion.md](docs/configuracion.md).

| Variable | Default | Para qué sirve |
| --- | --- | --- |
| `DATABASE_URL` | `postgresql+psycopg://postgres:postgres@db:5432/rag_db` | Conexión a PostgreSQL + `pgvector`. |
| `CLIENTES` | `omint:OMINT` | Lista `id:Nombre` separada por comas de clientes iniciales creados al arrancar. |
| `JWT_SECRET` | *(obligatoria)* | Clave simétrica `HS256` (mínimo 32 caracteres/bytes). |
| `LOGIN_HORAS` | `8` | Vigencia en horas del token JWT emitido por `POST /api/login` (`1..168`). |
| `GITHUB_TOKEN` | *(vacío)* | Token de solo lectura de GitHub (obligatorio para repos privados; sube el límite de 60 a 5000 pedidos/h). |
| `GITLAB_TOKEN` | *(vacío)* | Token de solo lectura (`read_api`) de GitLab (obligatorio para repos privados). |
| `REPOS_POR_CLIENTE` | `{}` | JSON en una línea que mapea cada `clienteId` a sus repos de GitHub o GitLab. |
| `SYNC_INTERVALO_MINUTOS` | `0` *(`5` en `.env.example`)* | Minutos entre rondas de sync automático (`0` lo apaga; mínimo `5`). |
| `SYNC_AL_ARRANCAR` | `false` *(`true` en `.env.example`)* | Corre una ronda de sync en segundo plano al iniciar la API (si el intervalo es `> 0`). |
| `PRECARGAR_MODELO` | `true` | Carga el modelo al arrancar; poner en `false` para iterar más rápido con `--reload`. |
| `UI_HABILITADA` | `false` *(`true` en `.env.example`)* | Habilita la página de prueba `GET /ui` (poné `false` si queda expuesta). |
| `PLATAFORMA_HABILITADA` | `false` | Habilita la pantalla de login y chat `GET /plataforma` (poné `false` si queda expuesta). |
| `MCP_LECTOR_CLAVE` | *(obligatoria para MCP)* | Contraseña del rol de solo lectura `mcp_lector` (solo letras y números); `mcp-init` y `mcp-postgres` la comparten. |
| `LLM_PROVIDER` | `openai` | Proveedor del agente (`openai` compatible con `/chat/completions` o `fake`). |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | Gemini Flash-Lite / *(vacío)* | Endpoint, modelo y clave del LLM cuando `LLM_PROVIDER=openai` (ver [docs/agente.md](docs/agente.md)). |

## Endpoints

Detalle de requests, respuestas, errores y logs en [docs/api.md](docs/api.md).

| Método | Ruta | Qué hace |
| --- | --- | --- |
| `GET` | `/health` | Verifica disponibilidad de la API y conexión a la base (público). |
| `GET` | `/ui` | Sirve la página HTML de prueba lado a lado (`/api/query` y `/api/responder`) si `UI_HABILITADA=true`. |
| `GET` | `/plataforma` | Sirve la pantalla HTML de login y chat a pantalla completa si `PLATAFORMA_HABILITADA=true`. |
| `POST` | `/api/login` | Autentica usuario y contraseña y emite un JWT `Bearer` para su cliente (público). |
| `POST` | `/api/documents` | Sube e indexa un `.pdf` o `.md` de forma idempotente por hash. |
| `GET` | `/api/documents` | Lista los documentos del cliente autenticado. |
| `PUT` | `/api/documents/{id}` | Reemplaza contenido, fragmentos y embeddings de un documento existente. |
| `DELETE` | `/api/documents/{id}` | Elimina un documento del cliente y sus fragmentos. |
| `POST` | `/api/query` | Busca fragmentos similares, evalúa evidencia suficiente y devuelve `results` y `evidence`. |
| `POST` | `/api/responder` | Reenvía la pregunta y `evidenceIds` al servicio agente por red interna y devuelve la respuesta con citas. |
| `POST` | `/api/chat` | Conversación con historial: reescribe la pregunta para buscar evidencia y devuelve la respuesta del agente con citas. |
| `GET` | `/api/repos` | Lista los repositorios de GitHub o GitLab configurados para el cliente y su estado. |
| `POST` | `/api/repos/sync` | Dispara la sincronización manual de un repositorio configurado del cliente. |
| `POST` | `/responder` *(puerto `8001`, pruebas directas)* | Servicio agente directo: lee `evidenceIds` vía MCP de solo lectura y redacta la respuesta con citas (ver [docs/agente.md](docs/agente.md)). |

## Autenticación

Todos los endpoints `/api/*`, salvo `POST /api/login`, requieren `Authorization: Bearer <token>` con un JWT firmado en `HS256` usando `JWT_SECRET` (se rechaza `alg: none` y cualquier otro algoritmo). El payload debe incluir `clienteId` y `exp`. La API toma el `clienteId` únicamente del token, verifica que exista y esté activo en la tabla `clientes`, y aísla todos los datos por cliente. `GET /health` y `POST /api/login` son públicos; el login entrega un token para el cliente del usuario.

## Tests

```powershell
# Unitarios (sin Postgres ni modelo real)
docker compose run --rm --no-deps -e EMBEDDING_PROVIDER=fake api pytest -v
docker compose run --rm --no-deps agente pytest -q

# Integración (PostgreSQL + pgvector en base dedicada rag_test)
docker compose up -d db
docker compose exec db psql -U postgres -c "CREATE DATABASE rag_test;"
docker compose run --rm -e TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_test api pytest -m integracion -v
```

Más detalles (CI, `act`, Postman, `newman` y casos de oro) en [docs/pruebas.md](docs/pruebas.md).

## Estructura del repo

```text
agente/   Servicio de respuesta con citas vía MCP de PostgreSQL y LLM compatible con OpenAI
app/      API FastAPI, modelos SQLAlchemy, servicios (ingesta, búsqueda, evidencia, sync) y pantallas /ui y /plataforma
eval/     Scripts y sets de preguntas para evaluar recuperación, umbral y casos de oro
docs/     Documentación técnica ordenada por tema y reportes de evaluación
postman/  Colección v2.1, environment local y archivos de prueba
tests/    Tests unitarios y suite de integración con PostgreSQL + pgvector
```

## Documentación

| Archivo | Contenido |
| --- | --- |
| [docs/arquitectura.md](docs/arquitectura.md) | Flujo interno: ingesta, chunking, embeddings, búsqueda, evidencia, sync y agente. |
| [docs/configuracion.md](docs/configuracion.md) | Todas las variables de entorno, defaults, rangos y recarga en Docker. |
| [docs/api.md](docs/api.md) | Contrato de endpoints, ejemplos, códigos de error, logs, JWT y clientes. |
| [docs/agente.md](docs/agente.md) | Servicio de respuesta (`POST /responder` y `POST /reescribir`), rol `mcp_lector`, MCP de PostgreSQL y configuración del LLM. |
| [docs/busqueda-y-evidencia.md](docs/busqueda-y-evidencia.md) | Búsqueda vectorial, umbral de evidencia, selección de `evidence` y métricas `hit@k`/MRR. |
| [docs/sync-repos.md](docs/sync-repos.md) | `REPOS_POR_CLIENTE`, GitHub y GitLab, modos de sync, CLI, sync programado y extensión a nuevos proveedores. |
| [docs/base-de-datos.md](docs/base-de-datos.md) | Esquema de tablas e índices, recreación y consultas SQL útiles. |
| [docs/pruebas.md](docs/pruebas.md) | Tests unitarios e integración, CI, `act`, Postman/newman y casos de oro. |
| [docs/metricas.md](docs/metricas.md) | Métricas DB por request, comparativa remota vs. local, build Docker e ingesta. |
| [docs/dependencias.md](docs/dependencias.md) | Stack, dependencias del runtime/testing y enlaces oficiales. |
| [docs/evaluacion/casos-de-oro.md](docs/evaluacion/casos-de-oro.md) | Guía de casos de oro técnicos (CO-01 a CO-16) y funcionales (145 casos). |
| [docs/evaluacion/comparativa-evidencia.md](docs/evaluacion/comparativa-evidencia.md) | Comparativa de evaluadores de evidencia (umbral vs. Laya). |
| [docs/evaluacion/spike-laya.md](docs/evaluacion/spike-laya.md) | Spike experimental de Laya como clasificador Nivel 1 / Nivel 2. |

Para reglas de contribución y mantenimiento de la documentación, ver [AGENTS.md](AGENTS.md).
