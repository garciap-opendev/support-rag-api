# Métricas y rendimiento

Métricas de base de datos por request, comparativa medida entre base remota y base local, build de la imagen Docker y tiempos de ingesta.

## Métricas de base de datos por request

Con `METRICAS_DB=true` (por defecto), cada request HTTP emite una línea de log en `app.metricas_db` (nivel `INFO`) con la cantidad de consultas SQL, el tráfico estimado en megabytes binarios (**`1 MB = 1 048 576 bytes`**, mismo criterio que `MAX_UPLOAD_MB`), el rendimiento en `MB/s` y la duración (`app/metricas_db.py`).

```text
Metricas DB metodo=POST ruta=/api/documents status=201 consultas=5 mb_enviados=0.044277 mb_recibidos=0.002099 mb_totales=0.046376 mb_por_segundo=0.138693 duracion_ms=334.38 duracion_s=0.3344
```

- **`consultas`:** ejecuciones en el cursor de SQLAlchemy. Un `INSERT` de varios chunks en lote cuenta como `1`; `BEGIN`, `COMMIT`, `ROLLBACK` y las consultas del arranque (`init_db`) no se imputan a ningún request.
- **`mb_enviados`:** largo UTF-8 del SQL más parámetros estimados (los embeddings de 384 dims se miden como texto de `pgvector`: ~`0.007057 MB` por chunk).
- **`mb_recibidos`:** suma del largo de los valores devueltos por PostgreSQL (`cursor.pgresult` de `psycopg 3`; con otro driver como SQLite da `0.000000`).
- **`mb_totales` y `mb_por_segundo`:** `mb_enviados + mb_recibidos` y `mb_totales / duracion_s` (`0.000000` si el volumen es `0` o `duracion_s < 1e-6`).
- **`duracion_ms` / `duracion_s`:** duración total del request en milisegundos y segundos.
- **`ruta`:** plantilla de FastAPI (por ejemplo `/api/documents/{document_id}`), nunca la URL con IDs ni query string (`-` si la ruta no existe).
- **Privacidad y alcance:** se emite también en `/health`, errores `4xx`/`5xx` y requests con `consultas=0`. Nunca loguea SQL, parámetros, `clienteId`, archivos, embeddings ni `DATABASE_URL`. Se apaga con `METRICAS_DB=false`.

> Los valores en MB son una **estimación del contenido** (SQL, parámetros y filas), no el tráfico real de red: no incluyen overhead del protocolo de PostgreSQL ni TLS.

Para verlas en Docker:

```powershell
docker compose logs api | Select-String "Metricas DB"
```

## Comparativa medida (base remota vs. base local)

Batería HTTP ejecutada con `EMBEDDING_PROVIDER=sentence-transformers` (CPU, `intfloat/multilingual-e5-small`, 384 dims, `CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, `pool_pre_ping=True`, modelo ya cargado en memoria) usando `postman/archivos/chico.pdf` (1 chunk) y `postman/archivos/rag-docs-01-introduccion.md` (5 chunks), comparando una **base PostgreSQL remota** frente a la **base local de Docker** (`pgvector/pgvector:pg16`):

| Tipo de operación | Consultas | MB totales prom. | Base remota `duracion_ms` prom. (med.) | Base remota `MB/s` prom. | Base local `duracion_ms` prom. (med.) | Base local `MB/s` prom. | Relación remota vs. local |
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

## Build de la imagen Docker

El `Dockerfile` instala `torch` CPU-only, las dependencias de `requirements.txt` y descarga `EMBEDDING_MODEL` (`intfloat/multilingual-e5-small`) en `/opt/huggingface/hub`, activando luego `HF_HUB_OFFLINE=1`. Los builds posteriores reutilizan las capas cacheadas mientras no cambien `requirements.txt` ni `EMBEDDING_MODEL`.

| Métrica | Valor medido | Comando de referencia (PowerShell) |
| --- | --- | --- |
| Tiempo del primer build (`api`) | **~2 min 46 s** (`166 s`: `62.6 s` `pip install`, `36.2 s` precarga del modelo, `65.8 s` export/unpack de capas) | `Measure-Command { docker compose build --no-cache api }` |
| Tamaño de la imagen (`api`) | **2.92 GB** (`1.5 GB` `site-packages` con `torch` CPU-only + `471 MB` modelo + `python:3.12-slim`) | `docker images support-rag-api-api` |

Para verificar que el modelo carga desde la caché de la imagen sin acceso a internet:

```powershell
docker compose run --rm --no-deps -e HF_HUB_OFFLINE=1 api python -c "from app.services.embeddings import _load_sentence_transformer; m = _load_sentence_transformer('intfloat/multilingual-e5-small'); print('OK', m.get_embedding_dimension())"
```

## Tiempos de ingesta

Mediciones de ingestas nuevas (`201 Created`) en `POST http://localhost:8000/api/documents` contra Docker local (`pgvector/pgvector:pg16`, Windows 11, Intel Core i7-1255U, 12 vCPU / 7.62 GiB RAM asignados a Docker, `intfloat/multilingual-e5-small` en CPU, `CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, modelo ya precargado en memoria):

| Archivo / tipo | Tamaño (MB binarios) | Fragmentos | Tiempo total (HTTP / API) | Rendimiento (HTTP / API) | Tiempo por fragmento |
| --- | ---: | ---: | --- | --- | --- |
| Manual en Markdown (`.md`) | `0.017186 MB` | 47 | **1.41 s** (`1383.33 ms` en API) | **0.0122 MB/s** (`0.0124 MB/s` en API) | **30.0 ms** (`29.4 ms` en API) |
| Manual en PDF (`.pdf`) | `0.410454 MB` | 45 | **1.87 s** (`1846.13 ms` en API) | **0.2195 MB/s** (`0.2223 MB/s` en API) | **41.6 ms** (`41.0 ms` en API) |

- **Precarga al arrancar:** con `PRECARGAR_MODELO=true` (default) y `HF_HUB_OFFLINE=1`, el modelo se carga en el `lifespan` de arranque de la API (unos ~7–10 s una sola vez al levantar el contenedor), evitando demoras de carga en el primer request. Si ponés `PRECARGAR_MODELO=false`, el primer request absorbe ese tiempo de carga.
- **Ingesta síncrona en CPU:** el procesamiento corre dentro del request HTTP. Manuales de ~45 fragmentos tardan menos de 2 s, pero documentos muy extensos (del orden de 750–1000 fragmentos, aún debajo de `MAX_UPLOAD_MB=12`) o entornos con menos CPU pueden superar los 30 s y provocar timeouts en clientes o proxies.
