# Comparativa de evaluadores de evidencia (umbral vs. Laya)

## 1. La pregunta

Ante cada consulta en `POST /api/query`, el sistema decide si los fragmentos recuperados alcanzan para responder (**evidencia suficiente**) o si debe frenar y derivar (**falta evidencia**). Equivocarse de más habilita respuestas sin respaldo o deriva a soporte preguntas que el manual sí responde.

El umbral mira solo el score de parecido del mejor fragmento. Laya lee la pregunta y los 3 fragmentos más parecidos y decide si responden la pregunta. En los dos casos la búsqueda es la misma; solo cambia quién decide.

Acá los comparamos sobre los **145 casos funcionales** ([`docs/casos-de-oro.md`](casos-de-oro.md); detalle histórico del spike inicial en [`docs/spike-laya.md`](spike-laya.md)).

## 2. Resultado

Métricas sobre el conjunto de **test** (`56` casos: `33` con evidencia, `23` sin evidencia), tomando **"falta evidencia"** como clase positiva.

| Método | Acierta (exactitud balanceada) | Detecta 'falta evidencia' (recall) | Cuando dice 'falta evidencia', acierta (precisión) | Tiempo extra por consulta | RAM extra | Tamaño del modelo | Licencia |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Umbral 0.865 (actual)** | 64,4 % | 65,2 % | 55,6 % | ~0 ms | 0 MB | 0 MB | Propia (sin modelo extra) |
| **Laya** | 65,5 % | 82,6 % | 52,8 % | 3,2 s | +1,6 GB | 647 MB | Apache 2.0 (sin `vegaml-learn`) |
| **Laya afinado (pendiente M2-12)** | — | — | — | — | — | — | — |

Fuente correcta en el top-5: **78,8 %** de los casos con respuesta en test (26/33; **75,6 %** sobre los 86 casos totales), igual para todos los métodos (ninguno cambia la búsqueda).

Con validación cruzada sobre los 145 casos (más estable que el test de 56): Umbral 0.865 **71,3 %**, Laya **62,6 %**.

## 3. Por categoría

Aciertos sobre total de casos en **test** por categoría (`aciertos/casos`).

| Categoría | Umbral 0.865 | Laya |
| --- | ---: | ---: |
| `respondible` | 20/30 | 14/30 |
| `fuera_de_tema` | 3/3 | 3/3 |
| `pedido_accion` | 3/4 | 4/4 |
| `requiere_humano` | 4/9 | 7/9 |
| `sin_sentido` | 2/4 | 2/4 |
| `mezclada_no_respondible` | 2/2 | 2/2 |
| `mezclada_con_ruido` | 0/2 | 1/2 |
| `repo_md` | 2/2 | 2/2 |

## 4. Ejemplos

Casos reales del conjunto de test (`evidencia` = responde con manual, `falta` = deriva; ✅ acierta, ❌ falla).

| ID | Categoría | Pregunta | Esperado | Umbral 0.865 | Laya |
| --- | --- | --- | --- | --- | --- |
| `P085` | `pedido_accion` | `agreguen la clinica nueva a mi lista de instituciones` | falta | evidencia ❌ | falta ✅ |
| `P095` | `requiere_humano` | `me tira error 500 cuando le doy a validar y subir el censo` | falta | evidencia ❌ | falta ✅ |
| `P042` | `respondible` | `que indicadores muestra el tablero` | evidencia | evidencia ✅ | falta ❌ |
| `P047` | `respondible` | `que diferencia hay entre validar y subir e importar` | evidencia | evidencia ✅ | falta ❌ |
| `F028` | `sin_sentido` | `censo débito auditor sanatorio xyz` | falta | evidencia ❌ | evidencia ❌ |

## 5. Recomendación

- **Para MVP2, mantener el umbral fijo en `0.865`:** en test empata en la práctica con Laya (`64,4 %` vs. `65,5 %`) y en validación cruzada sobre los 145 casos lo supera (`71,3 %` vs. `62,6 %`), con costo extra nulo (`~0 ms`, `0 MB` RAM y sin nuevas dependencias).
- **No incorporar Laya sin entrenar:** rechaza más de la mitad de las consultas respondibles (`14/30` aciertos frente a `20/30` del umbral) a cambio de `3,2 s` por consulta, `+1,6 GB` de RAM (pico `+2,2 GB`) y `647 MB` de modelo.
- **Postergar M2-12 (fine-tuning de Laya):** conviene retomarlo recién cuando haya cientos de consultas reales etiquetadas de Omint y evidencia de que los fallos del umbral en `pedido_accion`, `requiere_humano` y `sin_sentido` justifican operar un segundo modelo en producción.

## 6. Cómo se midió

- **Split fijo (`eval/resultados/comparativa_split.csv`):** estratificado por categoría `60/40`, semilla `42` → **89 casos en train** (`53` con evidencia, `36` sin evidencia) y **56 en test** (`33` con evidencia, `23` sin evidencia). Los 6 pares `mezclada_con_ruido` (`F015–F020`) se mantuvieron del mismo lado que su pregunta origen de M2-07 (`P011`, `P014`, `P035`, `P045`, `P063`, `P015`). `Umbral 0.865` se evaluó fijo; el umbral de `Laya` (`P(ticket) >= 0.15`) se ajustó solo en train maximizando exactitud balanceada. Las decisiones en test quedaron en `eval/resultados/comparativa.csv`.
- **Referencia por validación cruzada 5-fold (semilla `42`, pares agrupados, sobre los 145 casos):** Umbral `0.865` fijo **71,3 %** ex. bal. (recall `72,9 %`, prec. `62,3 %`); Laya OOF (`0.10–0.20`) **62,6 %** (recall `76,3 %`, prec. `50,6 %`).
- **Máquina y entorno:** Windows 11 Pro (`10.0.26200`), Intel Core i7-1255U (10 núcleos / 12 hilos), `15,73 GiB` RAM, CPU. Búsqueda en Docker (`intfloat/multilingual-e5-small`, `k=5`, chunking `500/100`). Laya en `C:\dev\venv-laya` (Python `3.12.16` [spike: `3.12.10`], `laya 0.5.12`, `vegaml 0.20.8`, `torch 2.15.0`, `transformers 5.27.1` [spike: `5.27.0`], `huggingface_hub 2.7.0` [spike: `2.6.0`], `safetensors 0.8.0`, `numpy 2.5.5`, `cryptography 51.0.1`, sin `vegaml-learn`; checkpoint `convaiinnovations/laya/multilingual` `646,78 MB`, `0/145` truncados, carga `13,7 s` offline; RAM extra `+1 630 MB`, pico `+2 200 MB`).
- **Comandos:**

```powershell
# Paso 1 — Fragmentos (Docker contra PostgreSQL local)
docker compose up -d db
docker compose run --rm --no-deps -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db -v "C:\Users\poliszuk_f\Desktop\Manuales Omint:/manuales:ro" api python -m eval.comparativa_fragmentos --manuales /manuales

# Paso 2 — Comparativa (entorno aislado de Laya, sin base, modo offline)
$env:USE_TF="0"; $env:HF_HUB_DISABLE_XET="1"; $env:HF_HUB_OFFLINE="1"
C:\dev\venv-laya\Scripts\python -m eval.comparativa
```
