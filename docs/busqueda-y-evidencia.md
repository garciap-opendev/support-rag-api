# Búsqueda vectorial y evidencia

Cómo funciona la recuperación semántica en `pgvector`, la decisión de evidencia suficiente, la selección del bloque `evidence` y la evaluación con `hit@k` / `MRR`.

## Orden de ejecución en `POST /api/query`

Cada consulta recorre cuatro pasos en secuencia:

1. **Búsqueda vectorial (`k`):** recupera los hasta `k` fragmentos más cercanos del cliente (`20` por defecto), opcionalmente filtrados por `repos`.
2. **Evidencia suficiente (umbral sobre el mejor score):** compara `max(score)` contra `UMBRAL_EVIDENCIA` (`0.865` por defecto). Si no hay resultados o queda por debajo del umbral, termina como insuficiente (`sin_resultados` o `score_bajo_umbral`) sin ejecutar filtros adicionales.
3. **Filtros deterministas (sentido y léxico):** solo corren si el paso anterior dio suficiente y `EVIDENCIA_BACKEND=umbral`. Primero valida el filtro de sentido (`pregunta_sin_sentido`) y luego la coincidencia léxica (`sin_coincidencia_lexica`).
4. **Selección de evidencia:** si `sufficientEvidence` quedó en `true`, construye `evidence` filtrando los candidatos en orden estricto: **duplicados → score mínimo → máximo de fragmentos → máximo de caracteres**. Si quedó en `false`, `evidence` es siempre `[]`.

## Búsqueda vectorial

El servicio `buscar_fragmentos` (`app/services/busqueda.py`) recupera los fragmentos más cercanos a una pregunta para un cliente ya validado:

1. **Embedding de consulta:** calcula el vector de la pregunta con `get_embedding_provider().embed_query(pregunta)`, que antepone el prefijo `"query: "` para `intfloat/multilingual-e5-small` (mientras los fragmentos indexados usan `"passage: "`).
2. **Consulta en `pgvector`:** hace `JOIN` entre `chunks` y `documents`, filtra por `documents.client_id = :cliente_id` y ordena por distancia coseno (`<=>`) hasta `k` resultados (`20` por defecto en `POST /api/query`; `5` por defecto en llamadas internas del servicio y scripts de evaluación).
3. **Cálculo de `score`:** `1.0 - distancia_coseno`. Con embeddings normalizados L2, valores más cercanos a `1.0` indican mayor similitud semántica (una coincidencia idéntica da `1.0`).
4. **Escaneo iterativo HNSW (`pgvector >= 0.8`):** un índice HNSW tradicional toma solo los ~`ef_search` (`40`) vecinos más cercanos globales antes de filtrar por cliente, lo que en una tabla multicliente puede devolver menos de `k` resultados aunque el cliente tenga fragmentos. Por eso el servicio ejecuta `SET LOCAL hnsw.iterative_scan = strict_order` y `SET LOCAL hnsw.ef_search = max(40, k)` antes de la consulta.
5. **Alcance y límite:** los `SET LOCAL` viven únicamente dentro de la transacción activa y no afectan otras sesiones del pool. El escaneo iterativo tiene un tope configurado en `hnsw.max_scan_tuples` (`20000` por defecto).

## Filtro por repositorios

`POST /api/query` acepta el campo opcional `repos` (`list[str] | null`, entre `1` y `10` elementos):

- Sin `repos` (o `null`), busca en toda la documentación del cliente (uploads y repositorios).
- Con una lista, valida que todos los repos estén configurados y activos para el cliente en `REPOS_POR_CLIENTE` (si no, responde `400 UNKNOWN_REPO` sin revelar nombres), agrega `documents.repo IN (...)` a la consulta y **excluye los uploads**. En la respuesta devuelve los nombres exactos configurados (normalizando espacios, mayúsculas y duplicados).

## Evidencia suficiente

El servicio `app/services/evidencia.py` (`get_evaluador_evidencia()`) evalúa si los fragmentos recuperados alcanzan para responder y devuelve una `DecisionEvidencia(suficiente, mejor_score, umbral, backend, motivo)`. La interfaz abstracta `EvaluadorEvidencia` desacopla la regla de decisión del resto de la API.

| Backend (`EVIDENCIA_BACKEND`) | Regla | Motivos posibles |
| --- | --- | --- |
| `umbral` *(por defecto)* | Toma `max(r.score)` sin asumir orden. Si `mejor_score >= UMBRAL_EVIDENCIA` (`0.865`), es suficiente y luego pasan los filtros deterministas activos; si es menor, falta evidencia. | `score_suficiente`, `score_bajo_umbral`, `pregunta_sin_sentido`, `sin_coincidencia_lexica`, `sin_resultados` |
| `desactivado` | No aplica umbral (`umbral=None`) ni filtros deterministas. Considera suficiente cualquier resultado no vacío; si no hay fragmentos, sigue devolviendo `suficiente=False`. | `evaluacion_desactivada`, `sin_resultados` |

### Filtros deterministas sobre evidencia suficiente

Con `EVIDENCIA_BACKEND=umbral`, los filtros locales (`app/services/filtro_pregunta.py`) corren **únicamente si el evaluador por umbral dio suficiente** (`bestScore >= UMBRAL_EVIDENCIA`). Solo pueden bajar una decisión de `sufficientEvidence: true` a `false` (nunca convierten un `false` en `true`); si el mejor score ya quedó por debajo del umbral, prevalece `score_bajo_umbral`:

1. **Filtro de sentido (`FILTRO_SIN_SENTIDO=true`):** normaliza con `NFKC`, clasifica los tokens en palabras, códigos (`ZETA-42`, `M2`), siglas cortas sin vocales (`PDF`, `CSV`, `JWT`), neutros (números y letras sueltas) y basura. Si no hay texto reconocible o más del 50 % de los tokens evaluables son basura, marca `sufficientEvidence=false` con motivo `pregunta_sin_sentido`.
2. **Chequeo léxico (`FILTRO_LEXICO=true`):** extrae de la pregunta raíces de 5 caracteres (palabras de ≥ 4 letras fuera de stopwords), números de ≥ 2 dígitos (quitando separadores de miles como `2.000` → `2000`) y siglas (mayúsculas de 2–5 letras o 2–4 letras sin vocales). La pregunta tiene que compartir al menos un término con los fragmentos candidatos a evidencia (`score >= EVIDENCIA_SCORE_MINIMO`; si `EVIDENCIA_SCORE_MINIMO` es `0`, revisa todos los resultados). Si no hay coincidencia, marca `sufficientEvidence=false` con motivo `sin_coincidencia_lexica`.

En ambos casos se conservan `results`, `bestScore` y `threshold`, `evidence` queda vacía y el log registra el motivo sin exponer la pregunta ni los fragmentos.

- **Origen de `0.865`:** calibrado sobre las 116 preguntas del set de Omint con `intfloat/multilingual-e5-small` y chunking `500/100` (ver [evaluacion/spike-laya.md](evaluacion/spike-laya.md) y [evaluacion/comparativa-evidencia.md](evaluacion/comparativa-evidencia.md)). Si cambia el modelo de embeddings o el chunking, conviene recalibrarlo con `python -m eval.baseline_umbral`.
- **Proveedor `fake`:** con `EMBEDDING_PROVIDER=fake` los vectores son pseudoaleatorios y los scores no reflejan similitud semántica, por lo que el umbral `0.865` no aplica.

## Selección de evidencia

Además de los candidatos revisados (`results` / `resultsCount`), `POST /api/query` devuelve un subconjunto filtrado (`evidence` / `evidenceCount`) pensado como contexto listo para un futuro paso de generación de respuestas (`app/services/seleccion_evidencia.py`).

### Diferencia entre `results` y `evidence`

- **`results`:** siempre trae los hasta `k` fragmentos recuperados ordenados por `score` descendente, incluso cuando `sufficientEvidence` es `false` (son las fuentes revisadas).
- **`evidence`:** si `sufficientEvidence` es `false`, queda vacía (`[]`, `evidenceCount: 0`). Si `sufficientEvidence` es `true`, aplica el pipeline de filtrado sobre los candidatos.
- **`evidenceIds`:** lista de `chunkId` que sigue el mismo orden y los mismos filtros que `evidence` (`[]` cuando `sufficientEvidence` es `false`).

### Orden del filtro

Sobre los candidatos ordenados de forma estable por `score` descendente:

1. **Duplicados por texto normalizado:** pasa el texto a minúsculas y colapsa espacios/saltos de línea (`" ".join(texto.lower().split())`); conserva el fragmento de mayor score sin importar documento o repositorio (`desc_duplicado`).
2. **Score mínimo (`EVIDENCIA_SCORE_MINIMO`, default `0.84`):** descarta fragmentos con `score < EVIDENCIA_SCORE_MINIMO`; con `0` no filtra por score (`desc_score`).
3. **Tope de cantidad (`EVIDENCIA_MAX_FRAGMENTOS`, default `20`, rango `1..20`):** recorta al máximo configurado (`desc_tope`).
4. **Tope de caracteres (`EVIDENCIA_MAX_CARACTERES`, default `0` = sin tope, si no `>= 500`):** suma los largos de `content`; el primer fragmento entra siempre aunque supere el límite y los siguientes que excedan el remanente se saltean para probar con los posteriores (`desc_tope`).

### Qué recibe la generación de respuestas

La etapa siguiente de generación de respuestas (redacción final con LLM y citas) consume **únicamente el bloque `evidence`**:

- No recibe `results` completo (que se conserva en la respuesta de la API solo para auditoría, depuración y visualización de todas las fuentes revisadas).
- No recibe el texto completo de los documentos ni fragmentos descartados por duplicación, score bajo o topes de tamaño.
- Cuando `sufficientEvidence` es `false`, `evidence` llega vacía (`[]`) y la consulta se deriva a una persona sin pasar por generación.

Con los valores por defecto (`k=20`, `EVIDENCIA_SCORE_MINIMO=0.84`, `EVIDENCIA_MAX_FRAGMENTOS=20`, `EVIDENCIA_MAX_CARACTERES=0`), `k` actúa como techo de candidatos y el score mínimo decide cuántos fragmentos entran a `evidence`. Los descartes de cada etapa se registran en el log de `POST /api/query` (`evidencia`, `desc_duplicado`, `desc_score`, `desc_tope`; ver [api.md](api.md#log-de-consulta)).

## Evaluación de búsqueda (`hit@k` y `MRR`)

El módulo `python -m eval.busqueda` (`eval/busqueda.py`) evalúa la recuperación sobre las **76 preguntas de Nivel 1** de `eval/preguntas_omint.jsonl` usando la ingesta y búsqueda reales. Cuenta un acierto si algún fragmento recuperado contiene la cita literal esperada (con espacios normalizados). Con `--manuales`, ingesta los PDF en un cliente temporal aislado (`eval-busqueda-<id>`) que se borra al terminar.

> **Importante sobre `k`:** `POST /api/query` usa **`k=20`** por defecto, pero `eval.busqueda`, los casos de oro y la comparativa usan **`k=5` fijo** por defecto. No compares directamente métricas medidas con valores de `k` distintos.

```powershell
# Evaluación con chunking base (500/100) contra la base local de Docker
docker compose run --rm --no-deps `
  -e HF_HUB_OFFLINE=1 `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.busqueda --manuales /manuales

# Comparación de varias configuraciones de chunking + referencia de umbral
docker compose run --rm --no-deps `
  -e HF_HUB_OFFLINE=1 `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.busqueda --manuales /manuales --config 300:60 --config 500:100 --config 500:150 --config 800:150 --config 1000:200 --evaluar-umbral
```

**Resultados medidos** — PostgreSQL 16 + `pgvector` local, `intfloat/multilingual-e5-small` (384 dims), 76 preguntas Nivel 1 (`k = 5`):

| `CHUNK_SIZE / OVERLAP` | Chunks | `hit@1` | `hit@3` | `hit@5` | `MRR` |
| --- | ---: | ---: | ---: | ---: | ---: |
| `300 / 60` | 215 | 36.8 % (28/76) | 55.3 % (42/76) | 65.8 % (50/76) | `0.477` |
| **`500 / 100` (default)** | **135** | **42.1 % (32/76)** | **64.5 % (49/76)** | **76.3 % (58/76)** | **`0.544`** |
| `500 / 150` | 144 | 39.5 % (30/76) | 65.8 % (50/76) | 69.7 % (53/76) | `0.523` |
| **`800 / 150`** | **90** | **44.7 % (34/76)** | **67.1 % (51/76)** | **82.9 % (63/76)** | **`0.586`** |
| `1000 / 200` | 73 | 47.4 % (36/76) | 68.4 % (52/76) | 75.0 % (57/76) | `0.586` |

## Informes de evaluación

- [evaluacion/casos-de-oro.md](evaluacion/casos-de-oro.md): casos técnicos y funcionales (145 casos, `k=5`).
- [evaluacion/comparativa-evidencia.md](evaluacion/comparativa-evidencia.md): comparativa umbral `0.865` vs. Laya sobre los 145 casos (`k=5`).
- [evaluacion/spike-laya.md](evaluacion/spike-laya.md): spike experimental de Laya como clasificador Nivel 1 / Nivel 2 (`k=5`).
- [eval/README.md](../eval/README.md): formato de preguntas y uso detallado de los scripts de `eval/`.
