# Arquitectura

Descripción conceptual de cómo funciona `support-rag-api` por dentro y dónde profundizar en cada componente.

## Panorama general

La aplicación es una API FastAPI (`app/main.py`) respaldada por PostgreSQL con la extensión `pgvector`. Todo el procesamiento de documentos y consultas está aislado por cliente (`clienteId`), que llega siempre en un token JWT validado contra la tabla `clientes`.

El sistema se divide en tres flujos desacoplados:

- **Ingesta:** incorpora documentación desde subidas directas o desde repositorios de GitHub o GitLab (`.pdf` y `.md`), extrae el texto, genera fragmentos y calcula embeddings vectoriales.
- **Consulta:** vectoriza una pregunta, recupera los fragmentos más cercanos del cliente, evalúa si la evidencia alcanza y entrega un subconjunto filtrado de evidencia junto con sus `evidenceIds`.
- **Respuesta final y chat conversacional:** la API expone `POST /api/responder` (proxy directo de un turno) y `POST /api/chat` (conversación con historial), comunicándose por la red interna de Docker con el servicio independiente `agente/` (`:8001`), que reescribe preguntas de seguimiento cuando hay historial, lee los fragmentos del cliente a través de `mcp-postgres` en modo restringido de solo lectura y solicita a un LLM compatible con OpenAI una respuesta formal con citas numeradas.

## Ingesta y fragmentación

Los archivos admitidos tanto en la subida manual (`POST /api/documents` y `PUT /api/documents/{id}`) como en la sincronización de repositorios de GitHub o GitLab son `.pdf` y `.md`. El tipo se determina por la extensión del archivo y se confirma por su contenido (cabecera `%PDF-` para PDF; UTF-8 válido sin bytes nulos para Markdown), sin confiar en el `Content-Type` (`app/services/tipos_archivo.py`).

1. **Extracción:**
   - **PDF (`app/services/pdf_extractor.py` y `app/services/limpieza_pdf.py`):** lee con `pypdf` y devuelve el texto no vacío por página (numeradas desde `1`). Con `PDF_LIMPIAR_REPETIDOS=true` y PDFs de 3 o más páginas (nunca en `.md`), inspecciona además las líneas reales en modo `layout` para detectar encabezados, pies cortos (≤ 120 caracteres, con letras) y números de página `<n> / <total>` que aparecen en al menos el 70 % de las páginas (por ejemplo, `"Empresa X · Confidencial · Página 3 de 12"` o `"Informe anual 2026"`), y los quita del texto plano como máximo una vez por página (`count=1`). Esto evita que el texto repetitivo contamine los fragmentos y distorsione las similitudes vectoriales. Si el modo `layout` falla en alguna página, continúa con el texto plano sin limpiar y registra un `WARNING` sin contenido; cuando limpia, emite un `INFO` (`Limpieza PDF paginas=... limpiadas=... lineas_repetidas=... numero_pagina=si|no`).
     - *Limitaciones conocidas:* (1) si una página contiene otra fracción con el mismo denominador que el número de página antes del pie en el texto plano, el borrado único (`count=1`) elimina la primera aparición; (2) si un PDF repite una frase real de contenido (≤ 120 caracteres) en ≥ 70 % de las páginas, también se elimina — el contador `lineas_repetidas=<L>` del log `INFO` permite detectarlo y `PDF_LIMPIAR_REPETIDOS=false` desactiva la limpieza por entorno.
   - **Markdown (`app/services/md_extractor.py`):** decodifica en `utf-8-sig` y divide por encabezados `##` (ignorando bloques de código fenced), numerando cada sección desde `1` en `page_number`.
2. **Fragmentación (`app/services/chunker.py`):** divide cada página o sección en fragmentos de hasta `CHUNK_SIZE` caracteres con solapamiento `CHUNK_OVERLAP`, respetando límites de palabra para no cortar palabras por la mitad (solo corta en seco si una única palabra supera `CHUNK_SIZE`).
3. **Persistencia (`app/services/ingestion.py`):**
   - Los uploads manuales son idempotentes por `(client_id, file_hash)` (`source = 'upload'`) y se pueden reemplazar manteniendo su `documentId` mediante `PUT /api/documents/{id}`.
   - Los documentos de GitHub o GitLab se identifican por `(client_id, repo, path)` (`source = 'github'` o `'gitlab'`), lo que permite compartir contenido entre repositorios o con uploads manuales.
   - Tanto la creación como el reemplazo de chunks se ejecutan dentro de una transacción atómica después de haber calculado texto y embeddings.

Para el detalle de endpoints y errores, ver [api.md](api.md).

## Embeddings y modelo precargado

El servicio `app/services/embeddings.py` abstrae el generador de vectores mediante `EmbeddingProvider`:

- **`sentence-transformers` (por defecto):** carga el modelo `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small`, 384 dimensiones), normaliza los vectores en norma L2 y antepone automáticamente los prefijos exigidos por E5 (`"passage: "` al indexar fragmentos y `"query: "` al vectorizar preguntas).
- **`fake`:** genera vectores unitarios deterministas a partir de un hash SHA-256; se usa en tests y desarrollo sin cargar el modelo real.

Comportamiento del modelo en Docker (`Dockerfile` y `app/main.py`):

- **Descarga en build:** el `Dockerfile` descarga `EMBEDDING_MODEL` durante el build en `/opt/huggingface/hub` (`HF_HOME=/opt/huggingface`, fuera de `/app` para no ser pisado por el volumen `.:/app`) y luego activa `HF_HUB_OFFLINE=1` para que en ejecución lea solo archivos locales sin consultar Hugging Face. Si cambiás `EMBEDDING_MODEL`, reconstruí la imagen con `docker compose build api`.
- **Precarga al arrancar (`PRECARGAR_MODELO=true`):** en el `lifespan` de FastAPI, la API carga el modelo en memoria y ejecuta un `embed_query("warmup")` antes de empezar a atender pedidos. Con `PRECARGAR_MODELO=false` (útil al desarrollar con `uvicorn --reload`), el modelo se carga de forma perezosa en el primer pedido.
- **Endpoint vs. CLI:** `POST /api/repos/sync` y el sync programado corren dentro del proceso de la API y reutilizan el modelo precargado en memoria; el comando CLI `python -m app.services.github_sync` corre en un proceso aparte y carga su propia instancia cuando necesita calcular embeddings.

## Búsqueda, evidencia suficiente y selección de evidencia

El flujo de `POST /api/query` (`app/api/consulta.py`) encadena tres servicios desacoplados de HTTP:

1. **Búsqueda vectorial (`app/services/busqueda.py`):** genera el embedding de la pregunta, consulta `chunks` en join con `documents` filtrando por `client_id` (y opcionalmente por `repos`), ordena por distancia coseno usando el índice HNSW con escaneo iterativo (`hnsw.iterative_scan = strict_order`) y devuelve hasta `k` fragmentos (`20` por defecto).
2. **Evaluación de evidencia suficiente (`app/services/evidencia.py` y `app/services/filtro_pregunta.py`):** compara el mayor `score` recuperado contra `UMBRAL_EVIDENCIA` (`0.865` por defecto), aplica filtros deterministas (sentido y coincidencia léxica) cuando el umbral se supera y devuelve una `DecisionEvidencia` (`sufficientEvidence`, `reason`, `threshold`). La interfaz abstracta `EvaluadorEvidencia` permite incorporar otros backends sin tocar el endpoint.
3. **Selección de evidencia (`app/services/seleccion_evidencia.py`):** cuando `sufficientEvidence` es `true`, filtra los candidatos para construir `evidence` eliminando duplicados por texto normalizado y aplicando score mínimo, tope de fragmentos y tope opcional de caracteres. Cuando falta evidencia, `evidence` queda vacía (`[]`) mientras `results` conserva igualmente las fuentes revisadas.

Detalle completo en [busqueda-y-evidencia.md](busqueda-y-evidencia.md).

## Generación de respuesta final con citas (`agente` + MCP)

El paso de redacción corre en un contenedor liviano aparte (`agente/`, sin dependencias de embeddings ni acceso directo con credenciales de escritura a PostgreSQL), levantado por defecto junto con `mcp-init` y `mcp-postgres` en `docker-compose.yml`:

```mermaid
flowchart LR
    C["UI o cliente"] -->|"POST /api/query"| API["API (:8000)"]
    API -->|"evidenceIds"| C
    C -->|"POST /api/responder"| API
    API -->|"POST /responder (red interna)"| AG["Agente (:8001)"]
    AG -->|"SSE execute_sql (solo lectura)"| MCP["mcp-postgres"]
    MCP -->|"SELECT (mcp_lector)"| DB[("PostgreSQL")]
    AG -->|"POST /chat/completions"| LLM["Proveedor LLM"]
```

1. **Proxy en la API (`app/api/respuesta.py`):** la UI y los clientes hablan con un único servidor (`:8000`). `POST /api/responder` valida el token JWT (y cliente activo) junto con la pregunta básica y reenvía el pedido por la red interna de Docker a `{AGENTE_URL}/responder` (`http://agente:8001` por defecto, con `AGENTE_TIMEOUT_SEGUNDOS=90` y sin reintentos). El puerto `8001` del agente queda publicado solo para pruebas directas con Postman o `curl`.
2. **Validación y aislamiento (`agente/auth.py` y `agente/main.py`):** `POST /responder` vuelve a validar el mismo JWT `HS256` que usa la API para extraer `clienteId`, verifica `question` y deduplica `evidenceIds` (hasta `AGENTE_MAX_IDS` UUID únicos).
3. **Lectura de fragmentos vía MCP (`agente/fragmentos.py`):** el servicio se conecta por SSE a `crystaldba/postgres-mcp:0.3.0` (`--access-mode=restricted`), autenticado en PostgreSQL con el rol de solo lectura `mcp_lector` (`SELECT` únicamente en `documents` y `chunks`, `statement_timeout = '15s'`). El LLM no recibe herramientas ni genera SQL: el agente ejecuta una consulta fija filtrada por `d.client_id` y `c.id IN (...)`, parsea la respuesta y reordena los fragmentos según `evidenceIds`. Si no hay fragmentos para ese cliente, devuelve `sufficientEvidence: false` sin llamar al LLM.
4. **Redacción y verificación de citas (`agente/llm.py` y `agente/citas.py`):** envía el prompt de soporte (`agente/prompts/agente_soporte.md`) y los fragmentos numerados (`[1]`, `[2]`, …) a un endpoint `/chat/completions` compatible con OpenAI, extrae en `citations` solo los fragmentos efectivamente citados en orden de aparición y reporta en `inventedCitations` cualquier número fuera de rango.

Detalle completo en [agente.md](agente.md).

## Flujo conversacional (`POST /api/chat`)

El endpoint `POST /api/chat` (`app/api/chat.py`) orquesta una conversación multiturno con citas en una sola llamada HTTP. Se implementa como endpoint síncrono (`def`) con `httpx.Client` síncrono porque la búsqueda vectorial y el cálculo de embeddings son operaciones bloqueantes. El `clienteId` sale siempre del JWT validado (`cliente_id_actual`) y el header `Authorization` se reenvía al servicio `agente`.

```mermaid
flowchart TD
    IN["Mensaje + historial opcional"] --> VAL{"¿Mensaje válido?"}
    VAL -- "No" --> ERR["400 BAD_REQUEST / QUERY_TOO_LONG"]
    VAL -- "Sí" --> COR{"¿Solo saludo, agradecimiento o despedida?"}
    COR -- "Sí" --> F1["Texto fijo cordial (searchQuestion: null, sin búsqueda ni LLM)"]
    COR -- "No" --> HIS{"¿Tiene historial?"}
    HIS -- "No" --> BUS["Búsqueda y selección de evidencia (k=20)"]
    HIS -- "Sí" --> REW["POST /reescribir en agente"]
    REW -- "OK válido" --> BUS
    REW -- "Error, vacío o largo" --> FB["Warning + usar mensaje original"] --> BUS
    BUS --> EV{"¿Evidencia suficiente y no vacía?"}
    EV -- "No" --> F2["Texto fijo sin evidencia (no llama a /responder)"]
    EV -- "Sí" --> RES["POST /responder con mensaje original, evidenceIds e historial"]
    RES --> OUT["Respuesta con citas + searchQuestion"]
```

1. **Validación inicial:** recorta `message` con `strip()` (si está vacío responde `400 BAD_REQUEST`; si supera `MAX_QUERY_CHARS`, `400 QUERY_TOO_LONG`). El campo opcional `history` admite hasta `200` mensajes (`role` `"user"` o `"assistant"`) de hasta `8000` caracteres cada uno.
2. **Atajo de cortesía:** si el mensaje completo es solo un saludo, agradecimiento o despedida (normalizado sin tildes, mayúsculas ni signos), responde un texto fijo y cordial de usted con `citations: []`, `sufficientEvidence: false` y `searchQuestion: null`, sin buscar en la base ni llamar al agente. Un mensaje que combina saludo y pregunta continúa el flujo normal.
3. **Reescritura para búsqueda (solo con historial):**
   - **Sin historial:** no llama a `POST /reescribir`; busca directamente con el mensaje original (`searchQuestion`).
   - **Con historial:** llama a `POST {AGENTE_URL}/reescribir` para obtener una pregunta autocontenida que se usa únicamente para buscar (`searchQuestion`).
   - **Fallo de reescritura:** ante timeout, error HTTP, status distinto de `200`, JSON inválido, respuesta vacía o mayor a `MAX_QUERY_CHARS`, registra un `WARNING` (sin datos sensibles) y continúa la búsqueda con el mensaje original.
4. **Búsqueda y selección de evidencia:** reutiliza `buscar_y_seleccionar_evidencia` (`app/api/consulta.py`) con `k=20`, aplicando exactamente la misma búsqueda vectorial, evaluación de umbral/filtros y selección de evidencia que `POST /api/query`.
5. **Sin evidencia suficiente:** si la evaluación determina que la evidencia no alcanza o no queda ningún fragmento seleccionado, devuelve un texto fijo de información insuficiente (`citations: []`, `sufficientEvidence: false`, `searchQuestion` con la pregunta buscada) sin invocar a `POST /responder`.
6. **Generación con historial y citas:** si hay evidencia, llama a `POST {AGENTE_URL}/responder` enviando el mensaje **original**, los `evidenceIds` y el `history`. El agente limpia el historial (últimos `20` mensajes, sin citas viejas en `"assistant"`, sin empezar en `"assistant"`), lee los fragmentos por MCP y redacta la respuesta con citas. Los errores del agente o de transporte se devuelven con el mismo formato `{error, mensaje}` y los mismos códigos HTTP que `POST /api/responder`.

Detalle de contrato y logs en [api.md](api.md#post-apichat) y [agente.md](agente.md).

## Sincronización con GitHub o GitLab

Los repositorios asociados a cada cliente se declaran en la variable `REPOS_POR_CLIENTE` (no hay tabla `repositorios`; el estado de cada repo se calcula dinámicamente sobre `documents`).

El servicio `app/services/github_sync.py` abstrae el acceso al proveedor mediante el protocolo `ProveedorGit` y el registro `PROVEEDORES_GIT` (`ClienteGitHub` y `ClienteGitLab`), compara el `commit_sha` guardado contra el último commit de la rama en GitHub o GitLab y elige automáticamente entre tres modos (`sin_cambios`, `compare` o `completo`), usando un advisory lock de PostgreSQL por `(client_id, repo)` para evitar ejecuciones simultáneas. Puede dispararse por endpoint (`POST /api/repos/sync`), por CLI o de forma periódica mediante el hilo de fondo (`app/services/sync_programado.py`).

Detalle completo en [sync-repos.md](sync-repos.md).

## Persistencia y observabilidad

La base de datos tiene tres tablas principales (`app/models.py`):

- **`clientes`:** catálogo de clientes habilitados (`id`, `nombre`, `activo`, `created_at`).
- **`documents`:** metadatos, origen (`upload`, `github` o `gitlab`), hash y texto completo de cada documento.
- **`chunks`:** fragmentos de texto y su vector `VECTOR(384)` con índice HNSW (`vector_cosine_ops`).

Cada request HTTP puede emitir además una línea estructurada de métricas de base de datos (`app/metricas_db.py`, controlada por `METRICAS_DB`) con cantidad de consultas, volumen estimado en MB, tasa MB/s y duración.

Ver esquema completo en [base-de-datos.md](base-de-datos.md) y mediciones en [metricas.md](metricas.md).
