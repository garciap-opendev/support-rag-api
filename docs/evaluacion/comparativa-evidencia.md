# Comparativa de evaluadores de evidencia (umbral vs. Laya)

## 1. La pregunta

Ante cada consulta en `POST /api/query`, el sistema decide si los fragmentos recuperados alcanzan para responder (**evidencia suficiente**) o si debe frenar y derivar (**falta evidencia**). Hay dos formas de equivocarse: decir que hay evidencia cuando no la hay (se respondería sin respaldo) o decir que falta cuando el manual sí responde (se derivaría a soporte sin necesidad).

El umbral mira solo el score de parecido del mejor fragmento. Laya lee la pregunta y los 3 fragmentos más parecidos y decide si responden la pregunta. En los dos casos la búsqueda es la misma; solo cambia quién decide.

Acá los comparamos sobre los **145 casos funcionales** ([`docs/evaluacion/casos-de-oro.md`](casos-de-oro.md); detalle del spike inicial en [`docs/evaluacion/spike-laya.md`](spike-laya.md)).

> **Nota sobre `k`:** esta comparativa usa **`k=5` fijo** en la búsqueda (mientras que `POST /api/query` usa `k=20` por defecto). No compares métricas medidas con valores de `k` distintos.

## 2. Resultado

Resultados sobre los **145 casos**: `86` preguntas que el manual responde y `59` que no.

| Método | Acierto general | Responde con evidencia | Detecta preguntas sin respuesta | Tiempo extra por consulta | RAM extra | Tamaño del modelo | Licencia |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **Umbral 0.865 (actual)** | 71,3 % | 60 de 86 | 43 de 59 | ~0 ms | 0 MB | 0 MB | Propia |
| **Laya** | 62,6 % | 42 de 86 | 45 de 59 | 3,2 s | +1,6 GB | 647 MB | Apache 2.0 |
| **Laya entrenado (pendiente)** | — | — | — | — | — | — | — |

- **Acierto general:** promedio entre el % de aciertos en preguntas con respuesta y en preguntas sin respuesta (exactitud balanceada), para que ningún grupo pese más por tener más casos.
- **Responde con evidencia:** de las 86 que el manual sí responde, en cuántas dijo "hay evidencia".
- **Detecta preguntas sin respuesta:** de las 59 que el manual no responde, en cuántas dijo "falta evidencia".

Fuente correcta en el top-5: **75,6 %** de los 86 casos con respuesta (65/86), igual para todos los métodos (ninguno cambia la búsqueda).

## 3. Por categoría

Aciertos sobre total de casos por categoría (`aciertos/casos`, 145 casos).

| Categoría | Umbral 0.865 | Laya |
| --- | ---: | ---: |
| `respondible` | 52/76 | 36/76 |
| `fuera_de_tema` | 7/7 | 6/7 |
| `pedido_accion` | 7/11 | 8/11 |
| `requiere_humano` | 14/22 | 19/22 |
| `sin_sentido` | 8/11 | 7/11 |
| `mezclada_no_respondible` | 5/6 | 4/6 |
| `mezclada_con_ruido` | 4/6 | 2/6 |
| `repo_md` | 6/6 | 5/6 |

Acá solo se mide si la decisión es correcta (evidencia sí/no). Por eso los números difieren de los casos de oro, donde un PASS además exige la fuente correcta en el top-5.

## 4. Ejemplos

Casos reales de los 145 evaluados (`evidencia` = responde con manual, `falta` = deriva; ✅ acierta, ❌ falla).

| ID | Categoría | Pregunta | Esperado | Umbral 0.865 | Laya |
| --- | --- | --- | --- | --- | --- |
| `P085` | `pedido_accion` | `agreguen la clinica nueva a mi lista de instituciones` | falta | evidencia ❌ | falta ✅ |
| `P095` | `requiere_humano` | `me tira error 500 cuando le doy a validar y subir el censo` | falta | evidencia ❌ | falta ✅ |
| `P042` | `respondible` | `que indicadores muestra el tablero` | evidencia | evidencia ✅ | falta ❌ |
| `P047` | `respondible` | `que diferencia hay entre validar y subir e importar` | evidencia | evidencia ✅ | falta ❌ |
| `F028` | `sin_sentido` | `censo débito auditor sanatorio xyz` | falta | evidencia ❌ | evidencia ❌ |

## 5. Recomendación

- **Mantener el umbral fijo en `0.865`:** sobre los 145 casos acierta más que Laya (`71,3 %` vs. `62,6 %`) y responde con evidencia más preguntas que el manual sí cubre (`60` vs. `42` de `86`), sin costo extra (`~0 ms`, `0 MB` de RAM, sin dependencias nuevas).
- **No incorporar Laya sin entrenar:** aunque detecta mejor `requiere_humano` (`19/22` vs. `14/22`) y `pedido_accion` (`8/11` vs. `7/11`), rechaza más de la mitad de las consultas respondibles (`36/76` aciertos frente a `52/76` del umbral) a cambio de `3,2 s` por consulta, `+1,6 GB` de RAM (pico `+2,2 GB`) y `647 MB` de modelo.
- **Postergar el fine-tuning de Laya:** conviene retomarlo recién cuando haya cientos de consultas reales etiquetadas de Omint y evidencia de que los fallos del umbral en `pedido_accion` (`7/11`) y `requiere_humano` (`14/22`) justifican operar un segundo modelo en producción.

## 6. Cómo se midió

- **Evaluación sobre los 145 casos (`eval/resultados/comparativa.csv`):** el umbral `0.865` es fijo y se aplica directo sobre cada caso. Como Laya necesita ajustar un umbral de probabilidad (`P(ticket)`, maximizando exactitud balanceada), se usó validación cruzada 5-fold (semilla `42`, pares `F015–F020` agrupados con su pregunta origen `P011`, `P014`, `P035`, `P045`, `P063`, `P015`): cada caso se evalúa con un umbral ajustado sin verlo (`0.10–0.20` según fold).
- **Máquina y entorno:** Windows 11, Intel Core i7-1255U, 16 GB RAM, solo CPU. Búsqueda en Docker (`intfloat/multilingual-e5-small`, `k=5` fijo, chunking `500/100`). Laya `0.5.12` en un entorno aislado (`C:\ruta\venv-laya`, Python `3.12.16`, `torch 2.15.0`, `transformers 5.27.1`, sin `vegaml-learn`), checkpoint `multilingual` de `647 MB`.
- **Comandos:**

```powershell
# Paso 1 — Fragmentos (Docker contra PostgreSQL local)
docker compose up -d db
docker compose run --rm --no-deps -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db -v "C:\ruta\manuales:/manuales:ro" api python -m eval.comparativa_fragmentos --manuales /manuales

# Paso 2 — Comparativa (entorno aislado de Laya, sin base, modo offline)
$env:USE_TF="0"; $env:HF_HUB_DISABLE_XET="1"; $env:HF_HUB_OFFLINE="1"
C:\ruta\venv-laya\Scripts\python -m eval.comparativa
```
