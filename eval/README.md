# Set de preguntas y scripts de evaluación

> Para los casos de oro (técnicos y funcionales, que combinan este set con `eval/preguntas_extra.jsonl`), ver [`docs/evaluacion/casos-de-oro.md`](../docs/evaluacion/casos-de-oro.md).

`preguntas_omint.jsonl` es el set fijo de preguntas para evaluar la búsqueda (`eval.busqueda`) y la clasificación Nivel 1 / Nivel 2 (`eval.baseline_umbral` y `eval.spike_laya`). Las respuestas salen de los dos manuales de OMINT – Auditoría de Terreno, versión 3.0 del 17/11/2026: `Manual_OMINT_Auditor.pdf` (18 páginas) y `Manual_OMINT_Supervisor.pdf` (30 páginas).

- **Nivel 1:** la respuesta está en los manuales. Se indica dónde: documento, página, capítulo y una cita literal.
- **Nivel 2:** hay que abrir un ticket. Se indica el motivo.

Los PDF **no se versionan** (son documentos del cliente): el set solo los nombra.

> **Nota sobre `k`:** `POST /api/query` usa **`k=20`** por defecto, mientras que `eval.busqueda`, `eval.baseline_umbral`, `eval.casos_oro` y la comparativa usan **`k=5` fijo** por defecto. No compares métricas medidas con valores de `k` distintos.

## Formato

Una pregunta por línea, en JSON, UTF-8 sin BOM y con LF (`.gitattributes` fuerza el LF).

| Campo | Contenido |
|---|---|
| `id` | `"P001"`, `"P002"`… únicos y correlativos. |
| `pregunta` | Texto como lo escribiría un usuario (voseo, sin tildes, con errores de tipeo, etc.). |
| `nivel` | `1` (respuesta en los manuales) o `2` (ticket). |
| `rol` | `"auditor"`, `"supervisor"` o `"ambos"`. |
| `categoria` | Tema corto: `"debitos"`, `"dictamen"`, `"importar_censo"`, `"acceso"`… |
| `respuestas` | Nivel 1: una entrada por cada lugar donde está la respuesta. Nivel 2: `[]`. |
| `motivo` | Nivel 1: `null`. Nivel 2: `"pedido_accion"`, `"acceso"`, `"error_sistema"`, `"sin_informacion"` o `"fuera_de_tema"`. |
| `notas` | Opcional. Por qué la pregunta es difícil o ambigua. Los **casos trampa** empiezan con `"Trampa:"`. |

Cada entrada de `respuestas`:

| Campo | Contenido |
|---|---|
| `documento` | Nombre exacto del PDF: es el `filename` con el que `eval.busqueda` lo sube. |
| `paginas` | Páginas del PDF como las numera la extracción (`page_number` en `chunks`, desde 1). No es el número del índice ni el pie "3 / 17". |
| `seccion` | Capítulo tal como figura en el índice del manual. |
| `evidencia` | Cita literal de 8 a 25 palabras, tal como queda en `chunks.content`, entera dentro de una de las `paginas`. |

- Si la respuesta está en los dos manuales, o en dos capítulos del mismo manual (por ejemplo, un capítulo y su anexo), hay una entrada por cada lugar, aunque se repita el documento.
- `eval.busqueda` cuenta un acierto si un fragmento devuelto por la búsqueda contiene la `evidencia` de **cualquiera** de las entradas (comparando con los espacios normalizados). Así no depende del `CHUNK_SIZE`.
- Los casos trampa son pedidos de acción, problemas de acceso o errores que se parecen mucho a un texto del manual. Son los que un umbral por score puede clasificar mal.

## Validar el set

Desde la raíz del repo, en Docker (sin base ni API levantada):

```powershell
docker compose run --rm --no-deps api python -m eval.validar_preguntas
```

- Valida el formato de cada línea: campos y tipos, `id` únicos y correlativos, coherencia entre `nivel`, `motivo` y `respuestas`, documentos y capítulos existentes, evidencias de 8 a 25 palabras y que no haya preguntas repetidas.
- Imprime un resumen: total, por nivel, por motivo, por rol, por documento y por capítulo, y la cantidad de casos trampa.
- Sale con código 1 si hay errores. `tests/test_set_preguntas.py` corre la misma validación en pytest y en CI.

Para verificar además que cada `evidencia` esté en su página, con la misma extracción que la ingesta (`extract_text_from_pdf`), montá la carpeta de los manuales. Los PDF tienen que llamarse exactamente `Manual_OMINT_Auditor.pdf` y `Manual_OMINT_Supervisor.pdf`:

```powershell
docker compose run --rm --no-deps `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.validar_preguntas --manuales /manuales
```

## Muestra para revisión

Tabla Markdown con N preguntas al azar, con Nivel 1 y Nivel 2 en la misma proporción que el set. Con la misma semilla sale siempre la misma muestra:

```powershell
docker compose run --rm --no-deps api python -m eval.validar_preguntas --muestra 20 --semilla 7
```

## Agregar o corregir preguntas

1. Leé el texto del manual con la extracción de la ingesta, para usar el mismo texto y las mismas páginas que quedan en `chunks`:
   ```powershell
   docker compose run --rm --no-deps `
     -v "C:\ruta\manuales:/manuales:ro" `
     api python -c "from pathlib import Path; from app.services.pdf_extractor import extract_text_from_pdf; [print(f'--- pagina {p.page_number}\n{p.text}\n') for p in extract_text_from_pdf(Path('/manuales/Manual_OMINT_Auditor.pdf').read_bytes())]"
   ```
2. Agregá la línea al final, con el `id` siguiente.
3. Antes de etiquetar una pregunta como Nivel 2 (`acceso` o `sin_informacion`), buscá sus palabras clave en el texto: si el manual la responde, es Nivel 1. Si se parece al manual pero no la responde, explicalo en `notas`.
4. No uses datos personales reales: si hace falta un dato, que sea claramente ficticio ("la habitación 12", "credencial 0000").
5. Corré la validación con `--manuales`.

## Evaluación de búsqueda (`hit@k` y `MRR`)

`python -m eval.busqueda` evalúa la búsqueda vectorial real (`buscar_fragmentos`, `k=5` por defecto) sobre las **76 preguntas de Nivel 1** del set, reportando `hit@1`, `hit@3`, `hit@5`, `MRR`, distribución de scores y fallos (distinguiendo si la evidencia quedó cortada por chunking o fuera del top-k).

- **Con `--manuales`:** ingesta los PDF en un cliente temporal aislado (`eval-busqueda-<id>`) que se borra al finalizar, sin modificar `omint`. Permite variar `CHUNK_SIZE` y `CHUNK_OVERLAP` por variables de entorno, `--chunk-size`/`--chunk-overlap` o `--config SIZE:OVERLAP` repetible para comparar configuraciones en una sola corrida:
  ```powershell
  docker compose run --rm --no-deps `
    -e HF_HUB_OFFLINE=1 `
    -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
    -v "C:\ruta\manuales:/manuales:ro" `
    api python -m eval.busqueda --manuales /manuales --config 500:100 --config 800:150 --evaluar-umbral
  ```
- **Sin `--manuales` (solo lectura):** evalúa los manuales ya indexados para `--cliente` (por defecto `omint`):
  ```powershell
  docker compose exec api python -m eval.busqueda --cliente omint
  ```
- Con `--salida-csv <ruta>` guarda el detalle por pregunta sin incluir texto de los manuales. Los tests unitarios puros están en `tests/test_eval_busqueda.py`.

## Spike de Laya y baseline por umbral

El informe del spike está en [`docs/evaluacion/spike-laya.md`](../docs/evaluacion/spike-laya.md) y la comparativa actualizada sobre los 145 casos en [`docs/evaluacion/comparativa-evidencia.md`](../docs/evaluacion/comparativa-evidencia.md). Las métricas puras (`eval/metricas.py`) no requieren Laya ni base de datos.

1. **Baseline por umbral** (corre dentro del contenedor `api`, solo lectura contra `rag_db` con los manuales de `omint` ya indexados, `k=5` por defecto):
   ```powershell
   docker compose exec api python -m eval.baseline_umbral
   ```
   Genera `eval/resultados/baseline_umbral.csv` (sin texto de los manuales) y `eval/resultados/fragmentos_top3.jsonl` (ignorado en `.gitignore` por contener fragmentos de los manuales del cliente).

2. **Laya sin entrenar en CPU** (corre fuera de Docker, en el entorno aislado `C:\ruta\venv-laya`, sin enviar datos a servicios externos):
   ```powershell
   C:\ruta\venv-laya\Scripts\python -m eval.spike_laya
   ```
   Evalúa las variantes A (solo pregunta) y B (pregunta + top 3 fragmentos de `fragmentos_top3.jsonl`) en español e inglés, y guarda las predicciones con probabilidades en `eval/resultados/laya_*.csv`. Para la comparativa sobre los 145 casos, ver [`docs/evaluacion/comparativa-evidencia.md`](../docs/evaluacion/comparativa-evidencia.md).
