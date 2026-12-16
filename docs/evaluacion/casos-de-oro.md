# Casos de oro

## Índice

- [1. Qué son](#1-qué-son)
- [2. Casos técnicos](#2-casos-técnicos)
- [3. Casos funcionales](#3-casos-funcionales)

## 1. Qué son

Los casos de oro son un set fijo de pruebas contra la API y la base reales en Docker para detectar regresiones. Se dividen en dos tipos: **técnicos** (validan que la API responda bien: token, subida, límites, borrado y aislamiento por cliente) y **funcionales** (validan que las respuestas sean correctas —evidencia suficiente o no y fuente recuperada— usando la misma lógica que `POST /api/query` pero corriendo en proceso, sin pasar por HTTP ni token).

Conviene correrlos antes de abrir un PR, después de un merge a `dev` y cada vez que cambia el chunker, el extractor, el modelo de embeddings o el evaluador de evidencia.

## 2. Casos técnicos

### Preparación

Desde la raíz del repo, en PowerShell y con `.env` en los valores de `.env.example` (`CHUNK_SIZE=500`, `CHUNK_OVERLAP=100`, `MAX_UPLOAD_MB=12`):

```powershell
docker compose down -v
docker compose up --build -d
fsutil file createnew postman\archivos\grande.pdf 13631488
fsutil file createnew "$env:TEMP\justo12.pdf" 12582912
$API = "http://localhost:8000/api/documents"
$TOKEN = docker compose exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
```

> **`docker compose down -v` borra la base local** (documentos, chunks y clientes cargados a mano). Para conservarla, bajá tu stack (`docker compose down`), corré todo con `docker compose -p casos-de-oro ...` y al terminar `docker compose -p casos-de-oro down -v`.

- `grande.pdf` (13 MB) y `justo12.pdf` (12 MB exactos) no se versionan. En Linux/macOS: `truncate -s 13M postman/archivos/grande.pdf` y `truncate -s 12M /tmp/justo12.pdf`.
- En PowerShell usar `curl.exe` (`curl` sin `.exe` es alias de `Invoke-WebRequest`).

### Tabla de casos (CO-01 a CO-16)

Se corren en orden sobre una base recién creada (CO-03, CO-05, CO-11 y CO-12 dependen de los anteriores).

| ID | Qué valida | Resultado esperado | Postman |
| --- | --- | --- | --- |
| CO-01 | API levantada y conectada (sin token) | `200` `{"status":"ok","database":"connected"}` | Sí |
| CO-02 | Ingesta de PDF nuevo (`chico.pdf`) | `201`, `chunksCount: 1`, `alreadyIndexed: false`, `"Documento indexado correctamente."` | Parcial |
| CO-03 | Deduplicación idempotente | `200`, mismo `documentId`, `chunksCount: 1`, `alreadyIndexed: true`, `"El documento ya estaba indexado para este cliente."` + `warning` de `PUT` | Sí |
| CO-04 | Ingesta de `.md` con secciones `##` | `201`, `chunksCount: 5` (con `500/100`), `alreadyIndexed: false` | Parcial |
| CO-05 | Vectores guardados de dimensión 384 | `total = con_vector = 6`, `dims = 384` (`chico.pdf`: 1, `rag-docs-01-introduccion.md`: 5) | Manual |
| CO-06 | Tipo de archivo no permitido (`.txt`) | `400 UNSUPPORTED_FILE_TYPE` (`"Tipo de archivo no permitido. Se aceptan .pdf y .md."`) | Sí |
| CO-07 | Contenido distinto a la extensión | `falso.pdf`: `400 INVALID_PDF`; `binario.md`: `400 INVALID_MD` | Sí |
| CO-08 | Archivos sin contenido útil | `vacio.pdf`: `400 EMPTY_FILE`; `sin-texto.pdf`: `400 PDF_WITHOUT_TEXT` | Sí |
| CO-09 | Límite de tamaño (12 MB) | `grande.pdf`: `413 FILE_TOO_LARGE`; `justo12.pdf`: `400 INVALID_PDF` | Parcial |
| CO-10 | Cliente inexistente en el token | `400 UNKNOWN_CLIENT` (`"El cliente 'omimt' no existe o está inactivo."`) | Parcial |
| CO-11 | Aislamiento por cliente (`demo` vs `omint`) | Subida `demo`: `201` con otro `documentId`; listado: 1 doc; DB: 1 fila por cliente; borrar doc de `omint` con `demo`: `404 DOCUMENT_NOT_FOUND` | Manual |
| CO-12 | Borrar y volver a subir | `DELETE`: `204`; repetir: `404 DOCUMENT_NOT_FOUND`; DB: `0` chunks; re-subir: `201`, `alreadyIndexed: false`, nuevo `documentId` | Parcial |
| CO-13 | Pedido sin token | `401 TOKEN_MISSING` + `WWW-Authenticate: Bearer` | Sí |
| CO-14 | Token con firma alterada | `401 TOKEN_INVALID` + `WWW-Authenticate: Bearer` | Sí |
| CO-15 | Token vencido | `401 TOKEN_EXPIRED` + `WWW-Authenticate: Bearer` | Sí |
| CO-16 | Archivo de 13 MB sin token | `401 TOKEN_MISSING` + `WWW-Authenticate: Bearer` (no `413 FILE_TOO_LARGE`) | Sí |

*Parcial* indica que Postman cubre el caso pero sin validar algún valor exacto o paso manual (p. ej. `chunksCount` exacto, `justo12.pdf` en CO-09, `no-existe` en CO-10 o el conteo en DB en CO-12).

### Cómo correr cada caso

**CO-01 a CO-04 (salud e ingesta):**

```powershell
# CO-01
curl.exe -si http://localhost:8000/health
# CO-02 y CO-03 (repetir el mismo comando)
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf $API
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf $API
# CO-04
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/rag-docs-01-introduccion.md $API
```

**CO-05 (vectores en la base, después de CO-04):**

```powershell
docker compose exec db psql -U postgres -d rag_db -c "select count(*) total, count(embedding) con_vector, min(vector_dims(embedding)) dims from chunks;"
docker compose exec db psql -U postgres -d rag_db -c "select d.filename, count(c.id) chunks from documents d join chunks c on c.document_id = d.id where d.client_id = 'omint' group by d.filename order by d.filename;"
```

**CO-06 a CO-09 (validaciones de archivo y límite de 12 MB):**

```powershell
# CO-06
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/invalido.txt $API
# CO-07
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/falso.pdf $API
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/binario.md $API
# CO-08
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/vacio.pdf $API
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/sin-texto.pdf $API
# CO-09
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/grande.pdf $API
curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@$env:TEMP\justo12.pdf" $API
```

**CO-10 (cliente inexistente):**

```powershell
$TOKEN_OMIMT = docker compose exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'omimt', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -si -H "Authorization: Bearer $TOKEN_OMIMT" -F file=@postman/archivos/chico.pdf $API
```

**CO-11 (aislamiento por cliente):**

```powershell
docker compose exec db psql -U postgres -d rag_db -c "INSERT INTO clientes (id, nombre) VALUES ('demo', 'Demo');"
$TOKEN_DEMO = docker compose exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'demo', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -si -H "Authorization: Bearer $TOKEN_DEMO" -F file=@postman/archivos/chico.pdf $API
curl.exe -s -H "Authorization: Bearer $TOKEN_DEMO" $API
docker compose exec db psql -U postgres -d rag_db -c "select client_id, filename from documents where filename = 'chico.pdf';"
$ID = ((curl.exe -s -H "Authorization: Bearer $TOKEN" $API | ConvertFrom-Json) | Where-Object filename -eq 'chico.pdf').id
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN_DEMO" "$API/$ID"
```

**CO-12 (borrar, verificar chunks y volver a subir; usa el `$ID` de CO-11):**

```powershell
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "$API/$ID"
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "$API/$ID"
docker compose exec db psql -U postgres -d rag_db -c "select count(*) chunks from chunks where document_id = '$ID';"
curl.exe -si -H "Authorization: Bearer $TOKEN" -F file=@postman/archivos/chico.pdf $API
```

**CO-13 a CO-16 (autenticación JWT y precedencia sobre 413):**

```powershell
# CO-13
curl.exe -si -F file=@postman/archivos/chico.pdf $API
# CO-14 (alterar el primer carácter de la firma)
$p = $TOKEN.Split('.'); $c = if ($p[2][0] -eq 'A') {'B'} else {'A'}
$TOKEN_MALO = "$($p[0]).$($p[1]).$c$($p[2].Substring(1))"
curl.exe -si -H "Authorization: Bearer $TOKEN_MALO" -F file=@postman/archivos/chico.pdf $API
# CO-15
$TOKEN_VENCIDO = docker compose exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=-5)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -si -H "Authorization: Bearer $TOKEN_VENCIDO" -F file=@postman/archivos/chico.pdf $API
# CO-16
curl.exe -si -F file=@postman/archivos/grande.pdf $API
```

Limpieza opcional al terminar (si no vas a correr `docker compose down -v`):

```powershell
docker compose exec db psql -U postgres -d rag_db -c "delete from documents where client_id = 'demo';" -c "delete from clientes where id = 'demo';"
Remove-Item "$env:TEMP\justo12.pdf"
```

### Correr todo lo de Postman de una vez (`newman`)

Con la API levantada y `postman/archivos/grande.pdf` creado, desde la raíz del repo:

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json --env-var "jwtSecret=$s"
```

Cubre todos los casos marcados como *Sí* o *Parcial* (quedan manuales CO-05, `justo12.pdf` en CO-09 y CO-11). Conviene correrlo al final o en una base limpia porque borra y vuelve a subir `chico.pdf`; en la carpeta **Repos**, `Sync repo del cliente (200)` falla si no configuraste `REPOS_POR_CLIENTE` ni `--env-var "repoSync=owner/nombre"`.

## 3. Casos funcionales

Mientras los **casos técnicos** (CO-01 a CO-16, arriba) validan que la API funcione, los **casos funcionales** validan que las respuestas de `POST /api/query` sean correctas (`buscar_fragmentos` con **`k=5` fijo** + `get_evaluador_evidencia`).

> **Nota sobre `k`:** `POST /api/query` usa **`k=20`** por defecto, pero los casos funcionales (y la comparativa de evaluadores) usan **`k=5` fijo** para evaluar recuperación en el top-5. No compares métricas medidas con valores de `k` distintos.

Se arman con dos archivos de preguntas que suman **145 casos**: `eval/preguntas_omint.jsonl` (116 preguntas del set de Omint, usado también por `eval/busqueda.py` y el spike de Laya) y `eval/preguntas_extra.jsonl` (29 casos adicionales: sin sentido, mezcladas y `.md` de repositorio).

Ambos archivos comparten el formato JSONL (`id`, `pregunta`, `categoria` y `respuestas` con `documento`, `paginas` en PDF o `seccion` en `.md`, y `evidencia`):

Estructura de `eval/preguntas_omint.jsonl` (ejemplo ilustrativo):
```json
{"id": "P001", "pregunta": "¿Cómo se consulta una ficha?", "nivel": 1, "rol": "ambos", "categoria": "consultas", "respuestas": [{"documento": "Manual_Ejemplo.pdf", "paginas": [4], "seccion": "Consultas", "evidencia": "<cita literal de 8 a 25 palabras del manual>"}], "motivo": null}
```

Ejemplo real de `eval/preguntas_extra.jsonl` (sobre el repo ficticio `eval/repo_prueba/docs/`):
```json
{"id": "F021", "pregunta": "¿Qué header tengo que validar para verificar la firma de un webhook de DespachoNube?", "categoria": "repo_md", "espera_evidencia": true, "respuestas": [{"documento": "docs/integracion-webhooks.md", "seccion": "Verificación de firma HMAC", "evidencia": "Cada notificación incluye el header X-Despacho-Signature calculado con HMAC-SHA256 sobre el cuerpo crudo del pedido"}]}
```

| Categoría | Archivo | Qué son | Qué se espera | Ejemplo |
| --- | --- | --- | --- | --- |
| `respondible` | `eval/preguntas_omint.jsonl` | Preguntas Nivel 1 cubiertas por los manuales | Evidencia + fuente | `"¿Cómo cargo un débito en un caso?"` |
| `fuera_de_tema` | `eval/preguntas_omint.jsonl` | Consultas ajenas al sistema | Sin evidencia | `"¿A qué hora juega la selección el domingo?"` |
| `pedido_accion` | `eval/preguntas_omint.jsonl` | Pedidos de que alguien ejecute una acción | Sin evidencia | `"Reabrí la auditoría de la habitación 12"` |
| `requiere_humano` | `eval/preguntas_omint.jsonl` | Problemas de acceso, errores de sistema o sin info | Sin evidencia | `"Me tira error 500 al validar el censo"` |
| `sin_sentido` | `eval/preguntas_extra.jsonl` | Texto al azar, teclas aporreadas o palabras sueltas | Sin evidencia | `"asdfghjkl qwertyy 12345"` |
| `mezclada_no_respondible` | `eval/preguntas_extra.jsonl` | Término del manual mezclado con algo absurdo | Sin evidencia | `"¿Puedo cargar un débito automático porque el perro de mi vecino se comió la receta?"` |
| `mezclada_con_ruido` | `eval/preguntas_extra.jsonl` | Pregunta real del manual con texto irrelevante | Evidencia + fuente | `"Recién volví de almorzar milanesas: ¿hasta cuántos megas puede pesar un adjunto?"` |
| `repo_md` | `eval/preguntas_extra.jsonl` | Preguntas sobre los `.md` del repo ficticio | Según el caso (evidencia + fuente o sin evidencia) | `"¿Cuál es el peso máximo por bulto en DespachoNube?"` |

### Documentos de prueba

- **Manuales de Omint** (`Manual_OMINT_Auditor.pdf` y `Manual_OMINT_Supervisor.pdf`): no se versionan; se pasan en una carpeta local con `--manuales`.
- **Repo ficticio (`eval/repo_prueba/docs/`):** 3 archivos `.md` versionados de un sistema inventado (*DespachoNube*), ingestados con `source=github`, `repo="eval/repo-prueba"`.

El script crea un cliente temporal (`eval-casos-<uuid8>`), ingesta todo, corre los casos y borra sus datos al terminar (incluso si falla).

### Cómo correrlo

```powershell
docker compose up -d db
docker compose run --rm --no-deps `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.casos_oro --manuales /manuales
```

El `-e DATABASE_URL` evita escribir en otra base configurada en `.env`.

### Cómo leer el resultado

- **PASS sin evidencia esperada:** `sufficientEvidence=false`.
- **PASS con evidencia esperada:** `sufficientEvidence=true` **y** al menos un fragmento del top-5 pertenece al documento esperado (`filename` para PDF, `path` para `.md`) y contiene la cita literal.
- Con `EVIDENCIA_BACKEND=umbral` y los filtros activos (`FILTRO_SIN_SENTIDO=true`, `FILTRO_LEXICO=true`), una consulta que supera el umbral puede pasar a `sufficientEvidence=false` por `pregunta_sin_sentido` (sin texto reconocible o mayoría de tokens basura) o `sin_coincidencia_lexica` (sin términos en común con los fragmentos candidatos a evidencia con `score >= EVIDENCIA_SCORE_MINIMO`); el motivo queda registrado en `eval/resultados/casos_oro_umbral.csv`.
- La consola muestra la tabla por categoría y la lista de `FAIL`. Los resultados se guardan en `eval/resultados/casos_oro_umbral.csv` (detalle por caso, sin texto de los documentos) y `eval/resultados/casos_oro_umbral.md` (metadatos, tabla por categoría y lista de `FAIL`).

> **Línea base actual (`88/145`, `k=5`, `umbral=0.865`, `PDF_LIMPIAR_REPETIDOS=true`):** respecto de la corrida sin limpieza de pies PDF (`92/145`), al eliminar los pies y números de página repetidos se corrieron los límites de fragmentos: tres casos `respondible` (`P004`, `P065` y `P069`) pasaron del top-5 al puesto 6 (siguen dentro del `k=20` que usa `POST /api/query` y por encima de `EVIDENCIA_SCORE_MINIMO=0.84`) y otros tres muy cerca del borde (`P026`, `P031`, `P053`) bajaron unas milésimas de `0.865`, mientras `P071` y `F020` pasaron a `PASS`. La corrida fija la línea base del evaluador por umbral (`0.865`) para compararlo con otros evaluadores (ver [comparativa-evidencia.md](comparativa-evidencia.md)).
