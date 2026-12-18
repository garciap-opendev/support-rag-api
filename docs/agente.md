# Agente de respuesta

Servicio HTTP independiente (`agente/`, puerto interno `8001`) que recibe una pregunta y la lista de `evidenceIds` devuelta por `POST /api/query`, recupera esos fragmentos a través del servidor MCP genérico de PostgreSQL en modo de solo lectura y redacta una respuesta formal con citas numeradas mediante una API compatible con OpenAI (`/chat/completions`).

La UI (`/ui`) y los clientes consumen el servicio a través de `POST /api/responder` en la API (`:8000`), que reenvía el pedido al agente por la red interna de Docker (`AGENTE_URL=http://agente:8001`). El puerto `8001` queda publicado en el host únicamente para pruebas directas (Postman o `curl`).

## Flujo de extremo a extremo

```mermaid
flowchart LR
    C["UI o cliente"] -->|"POST /api/query"| API["API (:8000)"]
    API -->|"evidenceIds"| C
    C -->|"POST /api/responder"| API
    API -->|"POST /responder (red interna)"| AG["Agente (:8001)"]
    AG -->|"SSE execute_sql (solo lectura)"| MCP["mcp-postgres (:8000 interno)"]
    MCP -->|"SELECT con mcp_lector"| DB[("PostgreSQL")]
    AG -->|"POST /chat/completions"| LLM["Proveedor LLM"]
    LLM -->|"Respuesta con citas [1], [2]"| AG
```

Decisiones de diseño y seguridad:

- **Un solo punto de entrada (sin CORS en el agente):** la UI y los clientes hablan solo con la API (`:8000`), que reenvía `POST /api/responder` a `{AGENTE_URL}/responder` por la red interna de Docker Compose con `AGENTE_TIMEOUT_SEGUNDOS` (`90` s por defecto; ver [api.md](api.md#post-apiresponder) y [configuracion.md](configuracion.md#agente-de-respuesta)). El puerto `8001` queda publicado solo para pruebas directas desde Postman o `curl`.
- **Sin SQL generado por el modelo:** el LLM no recibe herramientas ni escribe consultas SQL. El propio servicio `agente` invoca `execute_sql` en `crystaldba/postgres-mcp:0.3.0` (`--access-mode=restricted`) con una única consulta `SELECT` fija filtrada por `client_id` y por los UUID validados.
- **Mismo JWT que la API:** el `clienteId` se extrae exclusivamente del header `Authorization: Bearer <token>` firmado en `HS256` con `JWT_SECRET` (nunca del cuerpo de la solicitud).
- **Sin llamadas innecesarias al LLM:** si `evidenceIds` viene vacío o ningún ID pertenece al cliente autenticado, el agente responde de inmediato con `sufficientEvidence: false` sin consultar al proveedor de lenguaje.

## Creación automática del rol de solo lectura `mcp_lector`

El servidor `mcp-postgres` se conecta con el rol restringido `mcp_lector`, que solo tiene permiso `SELECT` sobre `public.documents` y `public.chunks` (sin acceso a `public.clientes`), transacciones en solo lectura (`default_transaction_read_only = on`) y `statement_timeout = '15s'`.

Al levantar con `docker compose up -d --build`, el servicio de una sola ejecución `mcp-init` (imagen `pgvector/pgvector:pg16`, montando `agente/sql` en solo lectura) espera a que `db` y `api` estén `healthy` y ejecuta automáticamente [crear_mcp_lector.sql](../agente/sql/crear_mcp_lector.sql) pasando `MCP_LECTOR_CLAVE` por variable de entorno a `psql` (`-v clave`), sin escribirla en archivos ni imprimirla en logs. El script es idempotente y si `MCP_LECTOR_CLAVE` está vacía, `mcp-init` falla con un mensaje claro.

Para bases externas fuera de Docker Compose también podés correr el script manualmente desde PowerShell:

```powershell
Get-Content agente/sql/crear_mcp_lector.sql |
  docker compose exec -T db psql -U postgres -d rag_db -v clave="<clave_mcp_lector>"
```

## Configuración y puesta en marcha

Los servicios `mcp-init`, `mcp-postgres` y `agente` se levantan por defecto junto con `db` y `api` mediante `docker compose up -d --build`. La `api` **no** depende de `mcp-init`, `mcp-postgres` ni `agente`: si el agente no arranca, la API, la búsqueda y `/ui` siguen funcionando y `POST /api/responder` responde `503 AGENT_UNAVAILABLE`.

Ninguno de estos contenedores carga `.env` completo con `env_file`: cada uno recibe únicamente las variables que necesita. En `mcp-postgres`, Docker Compose construye automáticamente `DATABASE_URI` como `postgresql://mcp_lector:${MCP_LECTOR_CLAVE}@db:5432/${POSTGRES_DB:-rag_db}`, de modo que la clave del rol y la de la conexión nunca quedan desfasadas.

### Variables de entorno

Completá en `.env` (ver la referencia completa de rangos y validaciones en [configuracion.md](configuracion.md#agente-de-respuesta)):

| Variable | Default | Para qué sirve |
| --- | --- | --- |
| `MCP_LECTOR_CLAVE` | *(obligatoria para MCP)* | Contraseña del rol `mcp_lector` (usá solo letras y números porque va dentro de la URI de conexión). |
| `JWT_SECRET` | *(obligatoria)* | Misma clave simétrica `HS256` (mínimo 32 caracteres/bytes) que usa la API. |
| `JWT_ALGORITHM` | `HS256` | Algoritmo permitido para validar el Bearer token. |
| `FRAGMENTOS_BACKEND` | `mcp` | `mcp` (consulta `mcp-postgres` por SSE) o `fake` (en memoria para tests). |
| `MCP_URL` | `http://mcp-postgres:8000/sse` | URL interna del endpoint SSE de `mcp-postgres`. |
| `MCP_TIMEOUT_SEGUNDOS` | `15` | Timeout total en segundos para leer fragmentos desde el MCP. |
| `AGENTE_MAX_IDS` | `20` | Cantidad máxima de UUID únicos aceptados en `evidenceIds`. |
| `LLM_PROVIDER` | `openai` | `openai` (cualquier API compatible con `/chat/completions`) o `fake`. |
| `LLM_BASE_URL` | `https://generativelanguage.googleapis.com/v1beta/openai/` *(en `.env.example`)* | URL base del proveedor sin `/chat/completions` (obligatoria con `openai`). |
| `LLM_MODEL` | `gemini-flash-lite-latest` *(en `.env.example`)* | Identificador del modelo a invocar (obligatoria con `openai`). |
| `LLM_API_KEY` | *(obligatoria con `openai`)* | Clave del proveedor (`SecretStr`; nunca se registra en logs). |
| `LLM_TIMEOUT_SEGUNDOS` | `60` | Timeout HTTP en segundos hacia el proveedor del LLM. |
| `LLM_TEMPERATURA` | `0.2` | Temperatura de muestreo enviada en `/chat/completions`. |
| `MAX_QUERY_CHARS` | `1000` | Largo máximo de `question` tras `strip()`. |

Con `LLM_PROVIDER=openai`, si falta `LLM_BASE_URL`, `LLM_MODEL` o `LLM_API_KEY`, el servicio no arranca e informa qué variable falta sin imprimir valores.

### Levantar y verificar el stack

```powershell
docker compose up -d --build
docker compose ps
curl.exe -s http://localhost:8001/health
```

Respuesta esperada de `GET /health` (público, sin consultar al MCP ni al LLM):

```json
{"status": "ok"}
```

Si modificás variables en `.env`, recreá los contenedores afectados:

```powershell
docker compose up -d --force-recreate mcp-init mcp-postgres agente
```

## Ejemplo de uso en PowerShell (prueba directa en `:8001`)

Para clientes normales (y desde `/ui`), enviá el pedido a `POST http://localhost:8000/api/responder` (ver [api.md](api.md#post-apiresponder)). Si querés probar el contenedor `agente` directamente contra el puerto `8001` publicado, con un `$TOKEN` válido generado como en el [inicio rápido](../README.md#generar-un-token-de-prueba) y documentos ya indexados:

1. **Consultar `POST /api/query` y obtener los `evidenceIds`:**

```powershell
$PREGUNTA = "¿Cómo reinicio el equipo?"
[IO.File]::WriteAllText("$PWD\consulta.json", (@{ question = $PREGUNTA } | ConvertTo-Json -Compress))
$CONSULTA = curl.exe -s -X POST `
  -H "Authorization: Bearer $TOKEN" `
  -H "Content-Type: application/json" `
  --data-binary "@consulta.json" `
  http://localhost:8000/api/query | ConvertFrom-Json
```

2. **Pedir la respuesta redactada a `POST /responder`:**

```powershell
$PEDIDO = @{
  question = $PREGUNTA
  evidenceIds = @($CONSULTA.evidenceIds)
} | ConvertTo-Json -Compress
[IO.File]::WriteAllText("$PWD\responder.json", $PEDIDO)

curl.exe -s -X POST `
  -H "Authorization: Bearer $TOKEN" `
  -H "Content-Type: application/json" `
  --data-binary "@responder.json" `
  http://localhost:8001/responder
```

## Contrato de endpoints

### `GET /health`

Endpoint público. Devuelve `200 OK` con `{"status": "ok"}` sin requerir token y sin abrir conexiones hacia `mcp-postgres` ni hacia el proveedor del LLM.

### `POST /responder`

Requiere `Authorization: Bearer <token>`.

#### Request

```json
{
  "question": "¿Cómo reinicio el equipo?",
  "evidenceIds": [
    "7f526df8-df1d-4c85-8a49-61f0aa287d63"
  ]
}
```

- `question` *(obligatoria, string)*: con `strip()` vacía responde `400 BAD_REQUEST`; si supera `MAX_QUERY_CHARS` responde `400 QUERY_TOO_LONG`.
- `evidenceIds` *(obligatoria, lista)*: puede ser `[]`. Cada elemento debe ser un UUID estándar; si alguno es inválido responde `400 INVALID_EVIDENCE_IDS` indicando únicamente la cantidad de IDs inválidos. Los IDs repetidos se deduplican conservando el orden de primera aparición y se cuentan una sola vez; si hay más de `AGENTE_MAX_IDS` únicos responde `400 TOO_MANY_EVIDENCE_IDS`.

#### Response `200 OK` (con evidencia)

```json
{
  "answer": "Para reiniciar el equipo, mantenga presionado el botón de encendido durante diez segundos [1]. Si el inconveniente continúa, comuníquese con la mesa de ayuda [1].",
  "sufficientEvidence": true,
  "citations": [
    {
      "n": 1,
      "chunkId": "7f526df8-df1d-4c85-8a49-61f0aa287d63",
      "filename": "chico.pdf",
      "source": "upload",
      "repo": null,
      "path": null,
      "page": 1
    }
  ],
  "inventedCitations": [],
  "fragmentsRequested": 1,
  "fragmentsRead": 1,
  "model": "gemini-flash-lite-latest",
  "durationMs": 1420
}
```

- `citations` incluye **únicamente** las referencias `[n]` que el modelo utilizó en `answer`, en orden de aparición y sin repetir.
- `inventedCitations` registra cualquier número citado fuera del rango `1..fragmentsRead` (por ejemplo `[7]` cuando se enviaron 5 fragmentos).
- Los fragmentos llegan al modelo en el mismo orden de `evidenceIds`. Los IDs inexistentes o pertenecientes a otro cliente se descartan silenciosamente.

#### Response `200 OK` (sin evidencia)

Cuando `evidenceIds` viene vacía o ningún ID existe para el `clienteId` del token, no se invoca al LLM:

```json
{
  "answer": "No encontramos información suficiente en la documentación para responder esta consulta.",
  "sufficientEvidence": false,
  "citations": [],
  "inventedCitations": [],
  "fragmentsRequested": 0,
  "fragmentsRead": 0,
  "model": null,
  "durationMs": 2
}
```

### Códigos de error

Todas las respuestas de error mantienen el formato `{"error": "CODIGO", "mensaje": "..."}`:

| Status | Código | Cuándo pasa |
| ---: | --- | --- |
| `400` | `BAD_REQUEST` | `question` vacía o compuesta solo por espacios. |
| `400` | `QUERY_TOO_LONG` | `question` (tras `strip()`) supera `MAX_QUERY_CHARS`. |
| `400` | `INVALID_EVIDENCE_IDS` | Uno o más elementos de `evidenceIds` no tienen formato UUID válido (informa cuántos son inválidos sin repetirlos). |
| `400` | `TOO_MANY_EVIDENCE_IDS` | La cantidad de UUID únicos en `evidenceIds` supera `AGENTE_MAX_IDS`. |
| `401` | `TOKEN_MISSING` | Falta el header `Authorization: Bearer <token>` o está vacío. |
| `401` | `TOKEN_INVALID` | Token mal formado, algoritmo distinto de `HS256` (incluido `alg: none`), firma inválida, falta `exp`, o `clienteId` vacío / con caracteres de control / mayor a 100 caracteres. |
| `401` | `TOKEN_EXPIRED` | Token con firma válida pero vencido según `exp`. |
| `404` | `NOT_FOUND` | La ruta solicitada no existe. |
| `405` | `METHOD_NOT_ALLOWED` | Método HTTP no permitido para la ruta. |
| `422` | `VALIDATION_ERROR` | JSON mal formado, falta `question` o `evidenceIds`, tipos incompatibles o campos extra. |
| `500` | `INTERNAL_ERROR` | Error interno inesperado (sin exponer detalles al cliente). |
| `502` | `FRAGMENTS_UNAVAILABLE` | `mcp-postgres` caído, timeout o respuesta ilegible. Nunca expone el error interno ni la cadena de conexión. |
| `502` | `LLM_UNAVAILABLE` | Error HTTP distinto de `429`, timeout o respuesta inválida del proveedor del LLM. Nunca expone la URL, la clave ni el cuerpo devuelto por el proveedor. |
| `503` | `LLM_RATE_LIMITED` | El proveedor del LLM respondió `429` (cuota o límite de tasa alcanzado). |

## Logs

El agente emite una única línea `INFO` por solicitud procesada, **sin registrar la pregunta, la respuesta ni el contenido de los fragmentos**:

```text
Agente responder cliente=omint ids_pedidos=2 fragmentos_leidos=2 citas=2 citas_inventadas=0 modelo=gemini-flash-lite-latest llamo_llm=true duracion_ms=1420
```

Cuando ocurre un fallo de proveedor (`502` o `503`), registra únicamente el cliente, el código de error y el tipo de excepción (`excepcion=HTTP429`, `excepcion=ReadTimeout`, etc.), nunca el mensaje crudo ni encabezados del proveedor.

## Cómo cambiar de modelo o proveedor

El backend `LLM_PROVIDER=openai` funciona con cualquier servicio que implemente `POST {LLM_BASE_URL}/chat/completions` con autenticación `Bearer`:

- **Google Gemini (endpoint compatible con OpenAI):**
  ```dotenv
  LLM_PROVIDER=openai
  LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
  LLM_MODEL=gemini-flash-lite-latest
  LLM_API_KEY=<clave>
  ```
- **OpenRouter:**
  ```dotenv
  LLM_PROVIDER=openai
  LLM_BASE_URL=https://openrouter.ai/api/v1
  LLM_MODEL=google/gemini-2.5-flash-lite
  LLM_API_KEY=<clave>
  ```
- **OpenAI:**
  ```dotenv
  LLM_PROVIDER=openai
  LLM_BASE_URL=https://api.openai.com/v1
  LLM_MODEL=gpt-4o-mini
  LLM_API_KEY=<clave>
  ```
- **Modo de pruebas sin red (`fake`):** `LLM_PROVIDER=fake` devuelve una respuesta fija en memoria sin enviar datos al exterior.

El prompt del sistema vive en [agente/prompts/agente_soporte.md](../agente/prompts/agente_soporte.md) y se carga al iniciar el contenedor.

## Pruebas del agente

Los tests corren dentro del contenedor `agente` con `FRAGMENTOS_BACKEND=fake` y `LLM_PROVIDER=fake`, sin red ni base de datos:

```powershell
docker compose run --rm --no-deps agente pytest -q
```

## Limitaciones conocidas

- **Cuotas y privacidad en planes gratuitos:** el cliente del LLM no hace reintentos automáticos ante `429` (`503 LLM_RATE_LIMITED`) para no agotar cuotas reducidas. Tené en cuenta que los niveles gratuitos de varios proveedores externos pueden utilizar los textos enviados para entrenar o mejorar sus modelos; para documentación confidencial usá cuentas con política de cero retención/entrenamiento o modelos locales.
- **Datos enviados al proveedor del LLM:** cuando `fragmentsRead > 0` y `LLM_PROVIDER=openai`, salen hacia `LLM_BASE_URL` la pregunta del usuario y el texto junto con el nombre de archivo o `repo · path` y página/sección de los fragmentos leídos. No se envían `JWT_SECRET`, `clienteId` ni otros documentos de la base.
- **No valida el estado del cliente en `clientes`:** como `mcp_lector` no tiene permiso `SELECT` sobre la tabla `clientes`, el agente no verifica si el `clienteId` existe o está activo. Si un token válido trae un `clienteId` inexistente, la consulta no devuelve fragmentos y `POST /responder` responde `200 OK` con `sufficientEvidence: false` sin llamar al LLM.
