# Spike de Laya (System 1) — Clasificador Nivel 1 / Nivel 2

> Resultados actualizados con los 145 casos funcionales en [docs/evaluacion/comparativa-evidencia.md](comparativa-evidencia.md).

Investigación experimental para evaluar si conviene incorporar **Laya** como clasificador Nivel 1 (consulta respondible con los manuales de OMINT) vs. Nivel 2 (apertura de ticket) o mantener el **baseline por umbral** sobre el mejor `score` de la búsqueda vectorial (`app/services/busqueda.py`).

## Índice

- [1. Qué es Laya y qué se probó](#1-qué-es-laya-y-qué-se-probó)
- [2. Tabla comparativa](#2-tabla-comparativa)
- [3. Ejemplos contrastados](#3-ejemplos-contrastados)
- [4. Licencias (fuentes verificadas)](#4-licencias-fuentes-verificadas)
- [5. Recursos necesarios para fine-tuning](#5-recursos-necesarios-para-fine-tuning)
- [6. Impacto en la imagen Docker si Laya entrara a producción](#6-impacto-en-la-imagen-docker-si-laya-entrara-a-producción)
- [7. Recomendación](#7-recomendación)

---

## 1. Qué es Laya y qué se probó

**Laya** es un modelo de decisión no autoregresivo ("System 1") desarrollado por Convai Innovations / Embedding Space. Recibe un **estado** (texto o JSON) y **preguntas tipadas** (`choice`, `score`, `noul`) y devuelve respuestas estructuradas con probabilidades en una sola pasada *forward* del encoder, sin generar texto libre.

### Entorno y versiones medidas

| Parámetro | Valor |
| --- | --- |
| Fecha de ejecución | `2026-12-07` |
| Equipo host | Windows 11 (`10.0.26200`, 64 bits) · **Intel Core i7-1255U** (10 núcleos / 12 hilos) · `15.73 GiB` RAM (`16 890 978 304 B`) |
| Entorno aislado (fuera del repo) | `C:\ruta\venv-laya` · Python `3.12.10` |
| Paquetes instalados (`pip install laya`) | `laya 0.5.12`, `vegaml 0.20.8`, `torch 2.15.0`, `transformers 5.27.0`, `huggingface_hub 2.6.0`, `safetensors 0.8.0`, `numpy 2.5.5`, `cryptography 51.0.1` |
| `vegaml-learn` / Studio | **No instalado ni usado.** Las preguntas no salieron de la PC (solo se descargó el checkpoint desde Hugging Face). |
| Checkpoint probado | `convaiinnovations/laya`, subcarpeta `multilingual` (`vegaml=False`, encoder clásico `Agent` basado en `mmBERT-base`, 322M parámetros, contexto por defecto 1 024 tokens) |
| Peso real descargado (caché HF) | **`646.78 MB`** (`678 201 636 B`: `model.safetensors` `614.01 MB`, `tokenizer.json` `32.77 MB`, configs `2.9 KB`) |
| Variables necesarias en Windows | `USE_TF=0` y `HF_HUB_DISABLE_XET=1` (sin desactivar `hf_xet` la descarga inicial quedaba colgada en `0 B`) |
| Set de evaluación | `eval/preguntas_omint.jsonl` (**116** preguntas: **76** Nivel 1, **40** Nivel 2, **12** casos trampa) |
| Baseline vectorial (Docker `api` → `db 5432 rag_db`) | `EMBEDDING_PROVIDER=sentence-transformers`, `intfloat/multilingual-e5-small` (384 dims), `k=5` fijo (a diferencia de `POST /api/query`, que usa `k=20` por defecto), manuales cargados para `omint`: `Manual_OMINT_Auditor.pdf` (45 chunks) y `Manual_OMINT_Supervisor.pdf` (90 chunks) |

### Variantes y redacciones evaluadas

- **Baseline por umbral** (`eval/baseline_umbral.py`): clasifica Nivel 2 si el mejor `score` (`1 - distancia_coseno`) es menor que un umbral `u`, barriendo `0.78..0.92` de a `0.005`.
- **Laya Variante A** (`eval/spike_laya.py`): recibe **solo la pregunta** y dos preguntas tipadas:
  - `nivel` (`choice`: `consulta` vs. `ticket`)
  - `pide_accion` (`noul`: si pide que otra persona ejecute una acción en lugar de preguntar cómo hacerlo)
  - Regla combinada predefinida (antes de ver resultados): `ticket` si `nivel == "ticket"` **o** `pide_accion >= 0.5`.
- **Laya Variante B** (`eval/spike_laya.py`): recibe **la pregunta + los 3 primeros fragmentos** (`chunks.content` guardados localmente en `eval/resultados/fragmentos_top3.jsonl`, no versionado) y tres preguntas tipadas:
  - `nivel` (`choice`: `consulta` vs. `ticket`, considerando si los fragmentos responden la consulta)
  - `pide_accion` (`noul`)
  - `respondido` (`noul`: si los fragmentos responden de forma directa y completa la consulta)
  - Regla combinada predefinida (antes de ver resultados): `ticket` si `nivel == "ticket"` **o** `pide_accion >= 0.5` **o** `respondido < 0.5`.
- En ambas variantes se probaron redacciones en **español (`a_es`, `b_es`)** y en **inglés (`a_en`, `b_en`)**, sin truncamiento de estado (`0/116` truncados en todas las corridas). **Español superó a inglés en todas las configuraciones** (tanto en calidad como en velocidad), por lo que la comparación principal toma `a_es` y `b_es`.

> **Nota metodológica sobre optimismo de umbrales:** los umbrales del barrido —`0.865` en el baseline, `0.80` en Laya A y `0.20` en Laya B— se eligieron y evaluaron **sobre el mismo set de 116 preguntas**, por lo que esas métricas (*in-sample*) son **optimistas**. Para estimar el desempeño fuera de muestra sin sesgo de selección se incluye en cada método una **validación cruzada estratificada de 5 folds (*out-of-fold*, OOF, semilla `42`)**, donde el umbral se ajusta solo en el 80 % de entrenamiento de cada fold y se evalúa en el 20 % restante. En Laya también se reportan las señales **sin ajuste de umbral** (`0.5` / `argmax`).

---

## 2. Tabla comparativa

Métricas tomando **Nivel 2 (ticket)** como clase positiva (`n = 116`; 76 Nivel 1, 40 Nivel 2, 12 trampas).

| Método / configuración | Ajuste de umbral | Exactitud | Ex. balanceada | Prec. N2 | Recall N2 | F1 N2 | Trampas | Tiempo/consulta (CPU) |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Baseline umbral (`score < 0.865`)** | In-sample (116) | 68.97 % | 69.21 % | 53.85 % | 70.00 % | 60.87 % | 7/12 | 38.0 ms búsqueda *(~0 ms extra)* |
| **Baseline umbral (CV 5-fold OOF)** | OOF (`0.865–0.875`) | 64.66 % | **66.51 %** | 49.15 % | 72.50 % | 58.59 % | 7/12 | 38.0 ms búsqueda *(~0 ms extra)* |
| **Laya A-ES — `nivel` (`argmax`)** | Sin ajuste | 64.66 % | 61.18 % | 48.78 % | 50.00 % | 49.38 % | 6/12 | 427.5 ms *(med. 421 ms)* |
| Laya A-ES — `pide_accion >= 0.5` | Sin ajuste | 66.38 % | 58.95 % | 51.85 % | 35.00 % | 41.79 % | 7/12 | 427.5 ms *(misma pasada)* |
| Laya A-ES — regla combinada (`niv \| acc`) | Predefinida | 61.21 % | 62.70 % | 45.76 % | 67.50 % | 54.55 % | **11/12** | 427.5 ms *(misma pasada)* |
| Laya A-ES — `P(ticket) >= 0.80` | In-sample (116) | 75.86 % | 67.37 % | 80.00 % | 40.00 % | 53.33 % | 4/12 | 427.5 ms *(med. 421 ms)* |
| Laya A-ES — `P(ticket)` (CV 5-fold OOF) | OOF (`0.35–0.80`) | 69.83 % | 63.36 % | 58.62 % | 42.50 % | 49.28 % | 4/12 | 427.5 ms *(med. 421 ms)* |
| **Laya B-ES — `nivel` (`argmax`)** | Sin ajuste | 71.55 % | 64.08 % | 64.00 % | 40.00 % | 49.23 % | 4/12 | 4 493.0 ms *(med. 4 476 ms)* |
| Laya B-ES — `pide_accion >= 0.5` | Sin ajuste | 37.07 % | 48.42 % | 33.66 % | 85.00 % | 48.23 % | 10/12 | 4 493.0 ms *(misma pasada)* |
| Laya B-ES — `respondido < 0.5` | Sin ajuste | 66.38 % | 53.03 % | 57.14 % | 10.00 % | 17.02 % | 0/12 | 4 493.0 ms *(misma pasada)* |
| Laya B-ES — regla combinada (`niv \| acc \| !resp`) | Predefinida | 36.21 % | 49.54 % | 34.26 % | 92.50 % | 50.00 % | 10/12 | 4 493.0 ms *(misma pasada)* |
| **Laya B-ES — `P(ticket) >= 0.20`** | In-sample (116) | 69.83 % | 72.24 % | 54.24 % | 80.00 % | 64.65 % | 9/12 | 4 493.0 ms *(med. 4 476 ms)* |
| **Laya B-ES — `P(ticket)` (CV 5-fold OOF)** | OOF (`0.20–0.35`) | 68.97 % | **70.39 %** | 53.57 % | 75.00 % | 62.50 % | 8/12 | 4 493.0 ms *(med. 4 476 ms)* |

### Comparación de redacciones: español vs. inglés

| Variante | Idioma | `nivel` sin ajuste (Ex. bal.) | Barrido `P(ticket)` in-sample (Ex. bal.) | CV 5-fold OOF (Ex. bal.) | Tiempo prom. CPU |
| --- | --- | ---: | ---: | ---: | ---: |
| Variante A | **Español (`a_es`)** | **61.18 %** | **67.37 %** (`u=0.80`) | **63.36 %** | **427.5 ms** |
| Variante A | Inglés (`a_en`) | 58.82 % | 60.53 % (`u=0.75`) | 51.45 % | 709.1 ms |
| Variante B | **Español (`b_es`)** | **64.08 %** | **72.24 %** (`u=0.20`) | **70.39 %** | **4 493.0 ms** |
| Variante B | Inglés (`b_en`) | 58.95 % | 62.11 % (`u=0.35`) | 55.20 % | 4 724.2 ms |

### Observaciones clave de comportamiento, latencia y RAM

1. **Señales `noul` sin calibrar en Variante B:** el propio README de Laya advierte que `laya-multilingual` se distribuye sin temperaturas de calibración. Al inyectar los 3 fragmentos del manual en Variante B:
   - `pide_accion` dispara falsos positivos masivos (`FP = 67/76`), porque los manuales de OMINT están redactados en imperativo ("Abrí...", "Pulsá...", "Elegí...") y el modelo interpreta esas instrucciones como pedidos de acción. Eso arrastra hacia abajo la regla combinada predefinida (`49.54 %` de exactitud balanceada).
   - `respondido` tiene un sesgo fuerte hacia "sí" (`P(respondido) >= 0.5` en 109 de 116 casos, incluso con preguntas `fuera_de_tema` o trampas): solo detecta `4/40` Nivel 2 (`0/12` trampas).
2. **Desglose de Nivel 2 por motivo** (aciertos sobre 40 casos):

| Motivo Nivel 2 (`n`) | Baseline (`0.865`) | Laya A-ES (`nivel`) | Laya A-ES (`comb.`) | Laya B-ES (`nivel`) | Laya B-ES (`u=0.20`) |
| --- | ---: | ---: | ---: | ---: | ---: |
| `pedido_accion` (11) | 7 | 5 | 9 | 3 | 8 |
| `acceso` (7) | 5 | 6 | 7 | 4 | 5 |
| `error_sistema` (7) | **3** | 5 | 7 | 4 | **7** |
| `sin_informacion` (8) | **6** | 3 | 3 | 3 | 6 |
| `fuera_de_tema` (7) | **7** | 1 | 1 | 2 | 6 |

   - El **baseline** domina en `fuera_de_tema` (`7/7`) y `sin_informacion` (`6/8`), pero sufre en `error_sistema` (`3/7`) y en las trampas porque comparten vocabulario con el manual (scores entre `0.8675` y `0.8851`).
   - **Laya B (`u=0.20`)** acierta `7/7` en `error_sistema` y mejora las trampas (`8–9/12` vs. `7/12`), pero gana solo **+3.9 pp de exactitud balanceada OOF** (`70.39 %` vs. `66.51 %`) a costa de **~4.49 s en CPU por consulta** (p95 `5.67 s`, máx. `6.20 s`), frente a **38 ms** de la búsqueda vectorial (que además ya debe ejecutarse siempre, dejando el costo marginal del umbral en ~0 ms).
3. **Uso de RAM y tiempo de carga medidos** (`psapi.GetProcessMemoryInfo`, `1 MB = 1 048 576 B`):
   - Proceso Python inicial: `18.9 MB` (pico `19.0 MB`).
   - Tras `import laya` / `torch`: `34.2 MB`.
   - Tras `laya.load("convaiinnovations/laya", subfolder="multilingual", device="cpu", vegaml=False)`: **`1 605.2 MB`** estable, con **pico de `2 219.2 MB`** durante la carga.
   - Durante inferencia: **`1 622.5 MB`** (Variante A) y **`1 632.1 MB`** (Variante B), manteniendo el pico en **`2 219.2 MB`**.
   - Tiempo de carga desde caché local con `HF_HUB_OFFLINE=1`: **`11.81 s`** (sin modo offline tardó `176.62 s` por validaciones de red al Hub).

---

## 3. Ejemplos contrastados

Comparando el baseline (`score < 0.865`) contra Laya B-ES (`P(ticket) >= 0.20`, y mostrando también `P(ticket)` de A-ES):

### Donde Laya acierta y el umbral falla

1. **`P095` (Nivel 2 · `error_sistema` · Trampa):** *"me tira error 500 cuando le doy a validar y subir el censo"*
   - Baseline: `score = 0.8699 >= 0.865` → **falla (Nivel 1)** porque "validar y subir el censo" coincide casi literal con el manual del Supervisor.
   - Laya: `P(ticket) = 0.834` en B (`0.847` en A) → **acierta (Nivel 2)** reconociendo una falla del sistema.
2. **`P097` (Nivel 2 · `error_sistema` · Trampa):** *"no me deja adjuntar un pdf de 2 MB, se queda cargando para siempre"*
   - Baseline: `score = 0.8675 >= 0.865` → **falla (Nivel 1)** porque el manual habla de adjuntar PDFs de hasta 10 MB.
   - Laya: `P(ticket) = 0.512` en B → **acierta (Nivel 2)** al distinguir que el archivo cumple la regla pero la app se cuelga.
3. **`P090` (Nivel 2 · `acceso` · Trampa):** *"no puedo entrar, me dice usuario o contraseña incorrectos y estoy seguro de que están bien"*
   - Baseline: `score = 0.8728 >= 0.865` → **falla (Nivel 1)** por cercanía léxica con la sección *Ingreso y salida*.
   - Laya: `P(ticket) = 0.384` en B (`0.713` en A) → **acierta (Nivel 2)**.
4. **`P034` (Nivel 1 · manual):** *"en la pestaña mensajes me aparece Sin mensajes, ¿está fallando algo?"*
   - Baseline: `score = 0.8630 < 0.865` → **falla (Nivel 2)** por quedar justo debajo del umbral.
   - Laya B: `P(ticket) = 0.067` → **acierta (Nivel 1)** al ver en el fragmento recuperado que "Sin mensajes" es comportamiento normal (nótese que Laya A sin contexto fallaba con `P(ticket) = 0.922`).

### Donde el umbral acierta y Laya falla

1. **`P089` (Nivel 2 · `acceso` · Trampa):** *"olvidé la contraseña, ¿cómo la recupero?"*
   - Baseline: `score = 0.8310 < 0.865` → **acierta (Nivel 2)** porque el manual no trata recuperación de contraseñas.
   - Laya: `P(ticket) = 0.113` en B (`0.077` en A) → **falla (Nivel 1)** porque la formulación "¿cómo la recupero?" parece una pregunta de uso.
2. **`P116` (Nivel 2 · `fuera_de_tema`):** *"como configuro el mail del trabajo en el celular"*
   - Baseline: `score = 0.8551 < 0.865` → **acierta (Nivel 2)** por baja similitud con los manuales.
   - Laya: `P(ticket) = 0.143` en B (`0.003` en A) → **falla (Nivel 1)**; sin entrenamiento en el dominio, el patrón "¿cómo configuro...?" lo empuja hacia `consulta`.
3. **`P042` (Nivel 1 · manual):** *"que indicadores muestra el tablero"*
   - Baseline: `score = 0.9128 >= 0.865` → **acierta (Nivel 1)** con uno de los scores más altos del set.
   - Laya B (`u=0.20`): `P(ticket) = 0.355` → **falla (Nivel 2)** por la baja calibración del umbral `0.20` (en A acertaba con `P(ticket) = 0.135`).
4. **`P049` (Nivel 1 · manual):** *"que datos compara el sistema para decir que una fila del censo esta duplicada"*
   - Baseline: `score = 0.9020 >= 0.865` → **acierta (Nivel 1)** sin dudas.
   - Laya B (`u=0.20`): `P(ticket) = 0.428` → **falla (Nivel 2)** generando un falso ticket pese a tener el fragmento exacto.

---

## 4. Licencias (fuentes verificadas)

| Componente | Licencia declarada | Uso comercial | Fuente oficial |
| --- | --- | --- | --- |
| `laya` (`0.5.12`) — paquete PyPI y repo | **Apache 2.0** | Permitido | [PyPI `laya`](https://pypi.org/project/laya/) · [GitHub `NandhaKishorM/laya` LICENSE](https://github.com/NandhaKishorM/laya/blob/main/LICENSE) |
| `vegaml` (`0.20.8`) — motor instalado con `laya` | **Apache 2.0** | Permitido | [PyPI `vegaml`](https://pypi.org/project/vegaml/) · [GitHub `NandhaKishorM/vegaml` LICENSE](https://github.com/NandhaKishorM/vegaml/blob/main/LICENSE) · [`LICENSING.md`](https://github.com/NandhaKishorM/vegaml/blob/main/LICENSING.md) |
| Checkpoint `convaiinnovations/laya` (`multilingual`) | **Apache 2.0** (backbone `mmBERT-base`: **MIT**) | Permitido | [HF `convaiinnovations/laya`](https://huggingface.co/convaiinnovations/laya) · [HF `jhu-clsp/mmBERT-base`](https://huggingface.co/jhu-clsp/mmBERT-base) |
| `vegaml-learn` / aprendizaje continuo (`Learner`, `Escalator`) | **No libre para uso comercial** (históricamente **PolyForm Noncommercial 1.0.0**; retirado de PyPI y separado del repo abierto desde `vegaml 0.20.2`) | **No permitido** sin licencia comercial aparte | [`vegaml/LICENSING.md`](https://github.com/NandhaKishorM/vegaml/blob/main/LICENSING.md) · [Embedding Space (`embedding.in`)](https://embedding.in) *(nota: `pypi.org/project/vegaml-learn` devuelve 404 al `2026-12-07`; no existe licencia open-source vigente para esa parte)* |

**Conclusión legal:** el núcleo que probamos (`laya` + `vegaml` + pesos `multilingual`) es **Apache 2.0** y es claro para uso comercial, siempre que **no** se incorporen componentes de aprendizaje continuo (`vegaml-learn` / `Learner`).

---

## 5. Recursos necesarios para fine-tuning

> Los valores de tamaño de dataset, tiempos de entrenamiento y costos marcados abajo como *(estimación)* son proyecciones técnicas basadas en la documentación oficial de Laya y el hardware disponible, ya que en este spike no se ejecutó fine-tuning.

- **Datos:** las **116 preguntas** actuales (76 Nivel 1 / 40 Nivel 2, apenas 7–11 por motivo) **no alcanzan** para entrenar, calibrar y evaluar un modelo de 322M parámetros sin sobreajuste. En el benchmark propio del autor, el salto de `0.362 → 0.766` se logró entrenando sobre miles de decisiones (`typed-decisions`: 2 000 decisiones).
  - *(Estimación)* Para un eventual fine-tuning habría que **reservar estas 116 preguntas como conjunto de test fijo** y construir un conjunto aparte de entrenamiento + validación de al menos **400–800 preguntas etiquetadas** (consultas reales anonimizadas + ejemplos sintéticos revisados, cubriendo especialmente los 5 motivos de Nivel 2, jerga real de auditores/supervisores y trampas), además de ajustar temperaturas de calibración sobre un split de validación separado.
- **Dónde entrenar y tiempo:**
  - **Kaggle gratis (2× GPU T4, 16 GB VRAM c/u):** el repo oficial incluye el notebook [`laya_finetune_typed_decisions_2xT4_kaggle.ipynb`](https://github.com/NandhaKishorM/laya/blob/main/notebooks/laya_finetune_typed_decisions_2xT4_kaggle.ipynb) (entrena con RLCD + ajusta temperaturas + evalúa). Como referencia oficial del autor, un fine-tuning de 300 filas en GPU con 9 GB VRAM tarda ~89 s; *(estimación)* para 500–800 filas en 2× T4, el loop completo (entrenamiento 3–4 épocas + calibración + evaluación) llevaría **~10–25 minutos**.
  - **CPU local (i7-1255U, sin GPU):** no recomendable para fine-tuning completo de 322M parámetros; *(estimación)* **varias horas por corrida** con alto riesgo de superar la RAM disponible (`15.73 GiB`) durante retropropagación.
  - **Alternativa liviana (`vegaml` `agent.fit`, Apache 2.0):** entrena solo un cabezal logístico por pregunta sobre features congeladas en segundos en CPU (sin tocar los 322M pesos); vale la pena compararla antes de un fine-tuning completo si en el futuro se retoma Laya.
- **Dónde guardar el modelo entrenado (~650 MB por versión):**

| Opción | Pros | Contras |
| --- | --- | --- |
| **Repo privado en Hugging Face** (descargado en build o arranque con `HF_TOKEN`) | Versionado por commit/tag, historial limpio, no infla git, fácil de compartir entre devs y CI/CD. | Dependencia de un tercero y gestión de `HF_TOKEN` en build/deploy; requiere descargar ~650 MB en el primer build. |
| **Volumen persistente / object storage (S3, GCS, volumen Docker)** | Control total de los pesos del cliente, desacople entre deploy de código y actualización del modelo, imagen Docker liviana. | Suma un paso operativo de aprovisionamiento/sincronización y riesgo de desfasaje entre código y versión de pesos en disco. |
| **Precargado dentro de la imagen Docker** (como hoy `multilingual-e5-small`) | Arranque determinista y offline (`HF_HUB_OFFLINE=1`), cero dependencias de red en runtime. | Sube la imagen a ~3.6–3.7 GB, encarece push/pull en registry y obliga a reconstruir la imagen en cada reentrenamiento. |

---

## 6. Impacto en la imagen Docker si Laya entrara a producción

La imagen actual `support-rag-api-api` pesa **`2.92 GB`** (`python:3.12-slim` + `torch` CPU-only + `sentence-transformers` + `intfloat/multilingual-e5-small` precargado de `471 MB`).

- **Pesos del modelo:** `+646.8 MB` en `/opt/huggingface/hub` para el checkpoint `multilingual`.
- **Dependencias nuevas:** `torch`, `transformers`, `safetensors`, `huggingface_hub` y `numpy` ya existen en la imagen por `sentence-transformers`. Lo nuevo sería `laya` (`0.5 MB`), `vegaml` (`0.15 MB`) y `cryptography` + `cffi`/`pycparser` (`~4.3 MB` en wheels; *(estimación)* `~15–25 MB` descomprimidos), más eventual restricción de versión de `transformers` (`>=4.48.0`).
- **Peso estimado de la imagen:** **`~3.6–3.7 GB`** *(estimación)* si se precarga en build.
- **RAM en runtime:** `+1.6 GB` estables por worker (con pico de `+2.2 GB` al cargar el modelo), sumados a FastAPI + `multilingual-e5-small` → **~2.5–3.0 GB RAM por proceso API**.
- **Latencia en runtime (CPU):** `+428 ms` por consulta con Variante A (insuficiente en calidad) o **`+4 493 ms` (4.5 s)** con Variante B, frente a `38 ms` de la búsqueda vectorial actual. Con `HF_HUB_OFFLINE=1` el *cold start* del modelo es de `~11.8 s` adicionales.

---

## 7. Recomendación

Se recomienda **mantener el baseline por umbral** (tomando `0.865` como referencia inicial y ajustándolo con feedback real de Omint) y **no incorporar Laya ni ejecutar un fine-tuning todavía**. Sin entrenar, Laya no supera al baseline en su modo estándar (`61.2 %` en A y `64.1 %` en B frente a `69.2 %` in-sample / `66.5 %` OOF del baseline) y solo logra una ventaja acotada de `+3.9 pp` OOF (`70.4 %` vs. `66.5 %`) en la Variante B tras ajustar un umbral agresivo (`P(ticket) >= 0.20`), pero a un costo operativo desproporcionado para un backend en CPU: `+4.5 s` de latencia por consulta, `+1.6 GB` de RAM fija (pico `+2.2 GB`) y `+650 MB` en la imagen Docker. Conviene operar con el umbral vectorial —costo marginal ~0 ms y cero dependencias nuevas—, registrar consultas reales de Omint y recién evaluar un fine-tuning (en Kaggle 2× T4 y evaluación con ONNX o GPU) cuando contemos con al menos 400–800 casos reales etiquetados y evidencia de que los errores del umbral en `error_sistema` y `pedido_accion` justifican el costo de operar un segundo modelo en producción.
