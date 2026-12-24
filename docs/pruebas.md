# Pruebas y validación

Guía para correr tests unitarios, tests de integración contra PostgreSQL + `pgvector`, CI local con `act`, colección Postman/`newman` y casos de oro.

## Índice

- [Tests unitarios](#tests-unitarios)
- [Tests de integración](#tests-de-integración)
- [CI y prueba local con act](#ci-y-prueba-local-con-act)
- [Postman y newman](#postman-y-newman)
- [Casos de oro y evaluación](#casos-de-oro-y-evaluación)
- [Prueba de punta a punta desde cero](#prueba-de-punta-a-punta-desde-cero)
- [Guion de demo](#guion-de-demo)

## Tests unitarios

`pytest.ini` excluye por defecto la marca `integracion` (`addopts = -m "not integracion"`). Los tests unitarios no necesitan PostgreSQL levantado ni cargar el modelo real: usan una sesión simulada (`db_falsa`) y `EMBEDDING_PROVIDER=fake` o mocks.

Con Docker Compose (recomendado):

```powershell
docker compose run --rm --no-deps -e EMBEDDING_PROVIDER=fake api pytest -v
```

Sin Docker (Python 3.12 con `pip install -r requirements.txt`):

```powershell
pytest -v
```

## Tests de integración

Están en `tests/integracion/` con la marca `@pytest.mark.integracion`. Corren contra un PostgreSQL real con `pgvector`, crean el esquema con `create_all` y vacían las tablas (`TRUNCATE TABLE chunks, documents, clientes CASCADE`, restaurando el cliente inicial `omint`) antes y después de cada test. Usan `EMBEDDING_PROVIDER=fake` para validar vectores reales de dimensión 384 de forma rápida y determinista.

> **Cuidado:** nunca apuntes `TEST_DATABASE_URL` (ni `DATABASE_URL`) a tu base de desarrollo (`rag_db`) ni a una base remota al correr `-m integracion`, porque el fixture vacía `chunks`, `documents` y `clientes` entre tests.

Con Docker Compose, usando una base dedicada `rag_test` dentro del servicio `db`:

```powershell
docker compose up -d db
docker compose exec db psql -U postgres -c "CREATE DATABASE rag_test;"
docker compose run --rm -e TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_test api pytest -m integracion -v
```

(`CREATE DATABASE rag_test;` solo hace falta la primera vez.)

Para correr **unitarios e integración juntos** contra `rag_test`:

```powershell
docker compose run --rm -e EMBEDDING_PROVIDER=fake -e TEST_DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_test api pytest -m "integracion or not integracion" -v
```

Sin Docker (con PostgreSQL + `pgvector` accesible en `localhost:5432` y la base `rag_test` creada):

```powershell
$env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:postgres@localhost:5432/rag_test"
pytest -m integracion -v
```

## CI y prueba local con `act`

En cada PR o push hacia `dev`/`main`, `.github/workflows/tests.yml` levanta un servicio `pgvector/pgvector:pg16` con healthcheck y ejecuta:

1. `pytest -m "not integracion" -v` (unitarios sin Postgres).
2. `pytest -m integracion -v` (integración contra `rag_test`).

Si tenés [`act`](https://github.com/nektos/act) instalado junto a Docker, podés reproducir el workflow de PR localmente desde la raíz del repo:

```powershell
act pull_request
```

## Postman y `newman`

La colección está en `postman/support-rag-api.postman_collection.json` (Collection v2.1) junto al environment `postman/local.postman_environment.json`. Cubre **9 carpetas** y **53 requests** con tests en *Scripts > Post-response*:

- **Salud** (1): `GET /health`.
- **Ingesta OK** (4): subida de PDF, PDF repetido, `.md` y `.md` multipárrafo (guarda `documentIdPdf` y `documentIdMd`).
- **Token** (5): sin token, firma alterada, vencido, cliente inexistente y 13 MB sin token.
- **Errores** (10): sin archivo, vacío, `.txt`, falso PDF, `.md` binario, PDF sin texto, 413, 422, 405 y 404.
- **Actualizar** (6): `PUT /api/documents/{id}` con mismo archivo (`updated: false`), archivo distinto (`updated: true`), restauración del `.md` original (para dejar la base igual que al empezar), 404, 401 y sin archivo (`400 BAD_REQUEST`).
- **Listar y borrar** (7): `GET /api/documents`, `DELETE` (404, 422, 204, repetición 404), listado posterior y re-subida del PDF.
- **Consulta** (13): contrato completo de `POST /api/query` (campos de respuesta, campos de cada fragmento, `evidence` como subconjunto sin duplicados y con `score >= evidenciaScoreMinimo`), default `k=20`, fuera de tema, errores 401/400/422/405, filtro por `repos`, pregunta sin sentido y sin coincidencia léxica.
- **Repos** (6): `GET /api/repos` (200 y 401) y `POST /api/repos/sync` (200, 404, 401 y 422).
- **UI** (1): `GET /ui` (200 `text/html` si `uiHabilitada=true`, o 404 `NOT_FOUND` si está en `false`).

- **Autenticación automática:** un script *Pre-request* a nivel colección firma con `CryptoJS` (`HS256`) los tokens `token`, `tokenAlterado`, `tokenExpirado` y `tokenClienteDesconocido` cuando `jwtSecret` está cargado. `/health`, `/ui`, `404` y `405` usan `No Auth`.
- **Variables del environment:** `baseUrl` (`http://localhost:8000`), `clienteId` (`omint`), `jwtSecret` (vacío en el repo), `token` (vacío en el repo), `repoSync` (`owner/nombre` de ejemplo) y `uiHabilitada` (`true` o `false`). En la colección también está `evidenciaScoreMinimo` (`0.84` por defecto). Nunca versiones secretos ni tokens.
- **Archivos de prueba (`postman/archivos/`):** incluye 9 archivos versionados (`chico.pdf`, `chico.md`, `chico-actualizado.md`, `rag-docs-01-introduccion.md`, `vacio.pdf`, `sin-texto.pdf`, `falso.pdf`, `binario.md`, `invalido.txt`).
- **Archivo de 13 MB (`grande.pdf`, no versionado):** necesario para los casos `413 FILE_TOO_LARGE` y `13 MB sin token`. Generarlo desde la raíz del repo antes de correr la colección:

```powershell
fsutil file createnew postman\archivos\grande.pdf 13631488
```

En Linux/macOS:

```bash
truncate -s 13M postman/archivos/grande.pdf
```

- **Dependencias de configuración:**
  - **UI / `GET /ui`:** la variable `uiHabilitada` del environment **tiene que coincidir con `UI_HABILITADA` del `.env`** (si difieren, el request de `/ui` falla).
  - **Consulta / Consulta OK** y **Consulta sin k:** comparan cada `score` de `evidence` contra la variable de colección `evidenciaScoreMinimo` (`0.84` por defecto); si cambiás `EVIDENCIA_SCORE_MINIMO` en `.env`, ajustala también.
  - **Consulta / Pregunta demasiado larga (`400 QUERY_TOO_LONG`):** genera 1001 caracteres asumiendo `MAX_QUERY_CHARS=1000`.
  - **Consulta / Consulta filtrada por repo (`200`)** y **Repos / Sync repo del cliente (`200`):** requieren tener un repositorio configurado en `REPOS_POR_CLIENTE` en `.env` y el mismo `owner/nombre` en la variable `repoSync` del environment; sin eso fallan y es esperable.

### Importar y correr en Postman

1. Levantá la API con `docker compose up --build -d`.
2. En Postman: **Import** y seleccioná `postman/support-rag-api.postman_collection.json` y `postman/local.postman_environment.json`.
3. En el environment **support-rag-api local**, pegá el `JWT_SECRET` de tu `.env` **solo en *Current Value*** de `jwtSecret` (nunca en *Initial Value*), y verificá que `uiHabilitada` coincida con `UI_HABILITADA` de tu `.env`. Si preferís usar un token manual en un pedido suelto, dejá `jwtSecret` vacío y pegá el JWT en *Current Value* de `token`.
4. En **Settings > General > Working directory**, configurá la carpeta raíz del repo para que resuelva `postman/archivos/`.
5. Seleccioná el environment **support-rag-api local** y corré la colección en orden con **Run collection** ("PDF repetido" y "Listar y borrar" usan `documentIdPdf`; "Actualizar" usa `documentIdMd` y restaura `chico.md` al terminar para dejar la base igual).

### Correr con `newman`

Con la API levantada y `postman/archivos/grande.pdf` generado, desde la raíz del repo:

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json `
  -e postman/local.postman_environment.json `
  --env-var "jwtSecret=$s" `
  --env-var "repoSync=owner/nombre" `
  --env-var "uiHabilitada=false"
```

Reemplazá `owner/nombre` por un repo configurado en tu `REPOS_POR_CLIENTE` y ajustá `uiHabilitada` para que coincida con `UI_HABILITADA` en tu `.env`. La colección es idempotente: se puede correr varias veces seguidas sobre la misma base y todas las corridas deben dar en verde.

## Casos de oro y evaluación

Los casos de oro forman un set fijo de pruebas contra la API y la base reales en Docker:

- **Técnicos (CO-01 a CO-16):** validan salud, ingesta, deduplicación, dimensiones en `pgvector`, errores de archivo, límites, aislamiento por cliente y JWT.
- **Funcionales (145 casos en 8 categorías):** evalúan decisión de evidencia suficiente y recuperación de la fuente esperada con ingesta temporal aislada (manuales locales + `eval/repo_prueba/docs/`).

> **Aclaración importante sobre `k`:** `POST /api/query` usa **`k=20`** por defecto, pero los casos de oro funcionales, la evaluación `hit@k`/`MRR` y la comparativa de evaluadores usan **`k=5` fijo**. No compares métricas medidas con valores de `k` distintos.

```powershell
docker compose up -d db
docker compose run --rm --no-deps `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.casos_oro --manuales /manuales
```

El parámetro `-e DATABASE_URL` asegura que la corrida use la base local de Docker sin escribir en otra base que tengas configurada en `.env`.

- Guía completa de casos de oro (preparación, CO-01 a CO-16 y casos funcionales): [evaluacion/casos-de-oro.md](evaluacion/casos-de-oro.md).
- Comparativa de evaluadores de evidencia (umbral vs. Laya): [evaluacion/comparativa-evidencia.md](evaluacion/comparativa-evidencia.md).
- Detalle de scripts y validación de preguntas: [eval/README.md](../eval/README.md).

## Prueba de punta a punta desde cero

Guion reproducible para validar el flujo completo sobre una base vacía sin tocar los datos del stack principal. Todos los comandos corren en PowerShell desde la raíz del repositorio.

Antes de empezar, confirmá que `DATABASE_URL` en `.env` apunte a la base local de Docker (`@db:5432/...`) y no a un servicio externo:

```powershell
$dbUrl = (Select-String '^DATABASE_URL=' .env).Line.Split('=',2)[1]
[Uri]$u = $dbUrl -replace '^postgresql\+psycopg://', 'http://'
"$($u.Host):$($u.Port)$($u.AbsolutePath)"
```

Esperado: `db:5432/rag_db`.

### 1. Levantar un proyecto aparte con base nueva

Pará primero el stack principal con `docker compose stop` (**nunca** uses `down -v` sobre el stack principal, porque comparten los puertos `5432` y `8000` pero querés conservar sus datos):

```powershell
docker compose stop
docker compose -p mvp2 up -d --build
curl.exe -s http://localhost:8000/health
```

Esperado: `{"status":"ok","database":"connected"}`. Al terminar toda la prueba (paso 9) vas a borrar únicamente el volumen de `mvp2` con `docker compose -p mvp2 down -v` y volver al stack principal con `docker compose start`.

### 2. Generar el token del cliente de prueba

```powershell
$TOKEN = docker compose -p mvp2 exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
```

### 3. Ingesta, actualización, borrado y carga de documentos de prueba

1. **Subir un PDF de varias páginas** (por ejemplo un manual del cliente) y verificar en el log la limpieza de encabezados/pies repetidos (`Limpieza PDF ...`):

```powershell
curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@C:\ruta\manuales\manual.pdf" http://localhost:8000/api/documents
docker compose -p mvp2 logs api | Select-String "Limpieza PDF"
```

2. **Subir un `.md`** (guardando su `documentId` para probar `PUT` y `DELETE`):

```powershell
$MD_RESP = curl.exe -s -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/chico.md" http://localhost:8000/api/documents | ConvertFrom-Json
$ID_MD = $MD_RESP.documentId
```

3. **Cargar los `.md` de `eval/repo_prueba/docs/`** en el cliente `omint` para poder probar las consultas `F021`/`F022` en el paso 5:

```powershell
Get-ChildItem eval\repo_prueba\docs\*.md | ForEach-Object {
  curl.exe -s -H "Authorization: Bearer $TOKEN" -F "file=@$($_.FullName)" http://localhost:8000/api/documents
}
```

*(Si además querés que queden marcados con `source="github"` y `repo="eval/repo-prueba"`, igual que en `eval/casos_oro.py`, podés cargarlos desde el contenedor con `ingest_repo_document`.)*

4. **Repetir el PDF** (esperado: `200 OK`, `alreadyIndexed: true` y `warning` sugiriendo `PUT`):

```powershell
curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@C:\ruta\manuales\manual.pdf" http://localhost:8000/api/documents
```

5. **Actualizar con `PUT /api/documents/{id}`** (mismo archivo → `200`, `updated: false`; archivo distinto → `200`, `updated: true`):

```powershell
curl.exe -si -X PUT -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/chico.md" "http://localhost:8000/api/documents/$ID_MD"
curl.exe -si -X PUT -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/chico-actualizado.md" "http://localhost:8000/api/documents/$ID_MD"
```

6. **Borrar con `DELETE /api/documents/{id}`** (esperado: `204 No Content`):

```powershell
curl.exe -si -X DELETE -H "Authorization: Bearer $TOKEN" "http://localhost:8000/api/documents/$ID_MD"
```

### 4. Repositorios: listado, sync manual y sync programado

1. **Listar repos configurados** (`REPOS_POR_CLIENTE` en `.env`):

```powershell
curl.exe -s -H "Authorization: Bearer $TOKEN" http://localhost:8000/api/repos
```

2. **Sync manual** (primera vez: `mode: "completo"`; segunda vez consecutiva: `mode: "sin_cambios"`):

```powershell
[IO.File]::WriteAllText("$PWD\sync.json", '{"repo": "owner/nombre"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@sync.json" http://localhost:8000/api/repos/sync
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@sync.json" http://localhost:8000/api/repos/sync
```

*(Si `SYNC_AL_ARRANCAR=true` ya estaba activo al levantar `mvp2`, el primer sync ocurrió al arrancar y el primer pedido manual devolverá `sin_cambios`; para probar también `completo` vía endpoint manual, borrá antes los documentos de ese repo con `docker compose -p mvp2 exec -T db psql -U postgres -d rag_db -c "DELETE FROM documents WHERE source = 'github' AND repo = 'owner/nombre';"` y ejecutá los dos pedidos.)*

3. **Sync programado** (para no esperar 5 minutos, activar `SYNC_INTERVALO_MINUTOS=5` y `SYNC_AL_ARRANCAR=true` en `.env`, recrear `api` y verificar la primera ronda en el log al arrancar):

```powershell
docker compose -p mvp2 up -d --force-recreate api
docker compose -p mvp2 logs api | Select-String "Sync programado"
```

Verificá la línea `Sync programado ronda terminada ...`. Después volvé `SYNC_INTERVALO_MINUTOS` y `SYNC_AL_ARRANCAR` en `.env` a sus valores anteriores y recreá el contenedor con `docker compose -p mvp2 up -d --force-recreate api`.

### 5. Consultas (`POST /api/query`)

Guardá cada JSON en UTF-8 sin BOM para preservar tildes y probá los cinco escenarios (reemplazá `<pregunta_...>` tomando el texto del ID correspondiente en `eval/preguntas_omint.jsonl` o `eval/preguntas_extra.jsonl`):

```powershell
# 1. Respondible de manuales (ej. ID P001 o P002) → sufficientEvidence: true, evidence con fuentes
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_P001>"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 2. Respondible de repo_prueba (ej. ID F021 o F022) → sufficientEvidence: true, evidence con fuentes
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_F021>"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 3. Fuera de tema (ej. ID P110) → sufficientEvidence: false, evidence: []
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_P110>"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 4. Con filtro repos (usar un repo sincronizado en el paso 4 y una pregunta cubierta por él, ej. P002) → solo resultados de ese repo
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_P002>", "repos": ["owner/nombre"]}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 5. Pregunta basura (ej. ID F027) → sufficientEvidence: false (pregunta_sin_sentido o score_bajo_umbral), evidence: []
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_F027>"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 6. Pregunta mezclada (ej. ID F009 no respondible / ID F018 con ruido)
[IO.File]::WriteAllText("$PWD\q.json", '{"question": "<pregunta_F009>"}')
curl.exe -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query
```

### 6. Errores (`401`, `400`, `413` y `422`)

```powershell
# 401 TOKEN_MISSING (sin token)
curl.exe -si -X POST -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 401 TOKEN_EXPIRED (token vencido)
$TOKEN_VENCIDO = docker compose -p mvp2 exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'omint', 'exp': int((datetime.now(UTC) + timedelta(minutes=-5)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN_VENCIDO" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 401 TOKEN_INVALID (firma alterada)
$p = $TOKEN.Split('.'); $c = if ($p[2][0] -eq 'A') {'B'} else {'A'}
$TOKEN_MALO = "$($p[0]).$($p[1]).$c$($p[2].Substring(1))"
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN_MALO" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 400 UNKNOWN_CLIENT
$TOKEN_DESC = docker compose -p mvp2 exec -T api python -c "import os, jwt; from datetime import UTC, datetime, timedelta; print(jwt.encode({'clienteId': 'no-existe', 'exp': int((datetime.now(UTC) + timedelta(minutes=30)).timestamp())}, os.environ['JWT_SECRET'], algorithm='HS256'))"
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN_DESC" -H "Content-Type: application/json" --data-binary "@q.json" http://localhost:8000/api/query

# 400 QUERY_TOO_LONG (> 1000 caracteres)
[IO.File]::WriteAllText("$PWD\q-larga.json", "{`"question`": `"$('a' * 1001)`"}")
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q-larga.json" http://localhost:8000/api/query

# 400 UNKNOWN_REPO
[IO.File]::WriteAllText("$PWD\q-repo.json", '{"question": "consulta de prueba", "repos": ["no-existe/no-existe"]}')
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q-repo.json" http://localhost:8000/api/query

# 413 FILE_TOO_LARGE (generar grande.pdf si no existe)
if (-not (Test-Path postman\archivos\grande.pdf)) { fsutil file createnew postman\archivos\grande.pdf 13631488 }
curl.exe -si -H "Authorization: Bearer $TOKEN" -F "file=@postman/archivos/grande.pdf" http://localhost:8000/api/documents

# 422 VALIDATION_ERROR (pregunta vacía / k fuera de rango)
[IO.File]::WriteAllText("$PWD\q-422.json", '{"question": "   ", "k": 21}')
curl.exe -si -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" --data-binary "@q-422.json" http://localhost:8000/api/query
```

### 7. Página de prueba `/ui`

Con `UI_HABILITADA=true` en `.env` (si estaba en `false`, cambialo y recreá con `docker compose -p mvp2 up -d --force-recreate api`):

1. Abrí `http://localhost:8000/ui` en el navegador.
2. Pegá `$TOKEN`, ingresá una pregunta respondible (ej. `P001`) y ejecutá la consulta.
3. Verificá el aviso de **Evidencia suficiente** con el motivo legible, la sección **Evidencia seleccionada (lo que recibe el LLM)** (con cantidad de fragmentos y total de caracteres) y el listado de fuentes revisadas (`results`), donde los fragmentos incluidos llevan la etiqueta **En evidencia**.
4. Repetí con una pregunta sin evidencia (ej. `F027` o `P110`) y verificá el aviso **Falta evidencia** junto al mensaje **No se envía evidencia al LLM porque la evidencia no alcanza.** en la sección de evidencia.

### 8. `newman` completo y casos de oro funcionales

1. Corré la colección completa de Postman (ajustando `repoSync` y `uiHabilitada` a tu `.env`):

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json `
  -e postman/local.postman_environment.json `
  --env-var "jwtSecret=$s" `
  --env-var "repoSync=owner/nombre" `
  --env-var "uiHabilitada=true"
```

2. Corré los **casos de oro funcionales** contra la base del proyecto `mvp2` y compará los porcentajes por categoría y el total contra la línea base registrada en [evaluacion/casos-de-oro.md](evaluacion/casos-de-oro.md):

```powershell
docker compose -p mvp2 run --rm --no-deps `
  -e DATABASE_URL=postgresql+psycopg://postgres:postgres@db:5432/rag_db `
  -v "C:\ruta\manuales:/manuales:ro" `
  api python -m eval.casos_oro --manuales /manuales
```

### 9. Limpieza del proyecto `mvp2`

Borrá los archivos temporales JSON, bajá y eliminá únicamente el proyecto `mvp2` con su volumen, y volvé a levantar el stack principal:

```powershell
Remove-Item -ErrorAction SilentlyContinue sync.json, q.json, q-larga.json, q-repo.json, q-422.json
docker compose -p mvp2 down -v
docker compose start
# Esperá ~10 s si PRECARGAR_MODELO=true antes de consultar /health
curl.exe -s http://localhost:8000/health
```

Si cambiaste temporalmente `SYNC_INTERVALO_MINUTOS`, `SYNC_AL_ARRANCAR` o `UI_HABILITADA` en `.env`, restauralos y recreá la API principal (`docker compose up -d --force-recreate api`).

## Guion de demo

Demostración guiada de ~5 minutos sobre el entorno local.

**Preparación previa:** API levantada con `UI_HABILITADA=true`, manuales del cliente cargados, `.md` de `eval/repo_prueba/docs/` (o un repositorio de GitHub sincronizado) indexados en el mismo cliente y token de prueba de 30 minutos listo para pegar.

Las preguntas se referencian por **ID** de `eval/preguntas_omint.jsonl` y `eval/preguntas_extra.jsonl` (sin copiar texto de los manuales).

### 1. Pregunta respondible de los manuales

- **Qué mostrar:** enviar por `POST /api/query` (o desde `/ui`) la pregunta **`P001`** (alternativa: **`P002`**) de `eval/preguntas_omint.jsonl`.
- **Qué se espera ver:** `200 OK`, `sufficientEvidence: true`, `reason: "score_suficiente"`, `bestScore >= 0.865`, y el bloque `evidence` poblado con fragmentos del manual (`source: "upload"`, `page` del PDF) ordenados por `score` descendente.

### 2. Pregunta respondible de un repositorio

- **Qué mostrar:** enviar la pregunta **`F021`** (alternativa: **`F022`**) de `eval/preguntas_extra.jsonl` sobre la documentación Markdown de `eval/repo_prueba/docs/` (o una pregunta con filtro `"repos": ["owner/nombre"]` sobre un repo sincronizado).
- **Qué se espera ver:** `200 OK`, `sufficientEvidence: true`, `reason: "score_suficiente"`, y fragmentos en `evidence` provenientes de los `.md` del repositorio (con `source: "github"`, `repo`, `path` y número de sección en `page` cuando fueron cargados como repo).

### 3. Pregunta fuera de tema

- **Qué mostrar:** enviar la pregunta **`P110`** de `eval/preguntas_omint.jsonl`.
- **Qué se espera ver:** `200 OK`, `sufficientEvidence: false`, `reason: "score_bajo_umbral"`, `bestScore < 0.865`, `evidence: []` (`evidenceCount: 0`) y `results` conservando las fuentes revisadas para trazabilidad.

### 4. Pregunta mezclada

- **Qué mostrar:** enviar **`F009`** (término del dominio mezclado con algo absurdo) y **`F018`** (pregunta real con ruido conversacional) de `eval/preguntas_extra.jsonl`.
- **Qué se espera ver:** en **`F009`**, `sufficientEvidence: false` con `evidence: []`; en **`F018`**, `sufficientEvidence: true` y `evidence` apuntando al fragmento que responde la duda real a pesar del ruido.

### 5. Pregunta basura

- **Qué mostrar:** enviar **`F027`** (teclas aporreadas; alternativa: **`F001`**) de `eval/preguntas_extra.jsonl`.
- **Qué se espera ver:** `200 OK`, `sufficientEvidence: false`, `reason` igual a `"pregunta_sin_sentido"` (si superó el umbral y la frenó el filtro de sentido) o `"score_bajo_umbral"`, y `evidence: []` (`evidenceCount: 0`).

### 6. `evidence` visible en `/ui`

- **Qué mostrar:** abrir `http://localhost:8000/ui` con `UI_HABILITADA=true`, pegar el token, consultar **`P001`** y luego **`F027`** (o **`P110`**).
- **Qué se espera ver:** en **`P001`**, banner verde de **Evidencia suficiente** con el motivo legible, la sección **Evidencia seleccionada (lo que recibe el LLM)** mostrando cantidad de fragmentos y total de caracteres, y el listado de fuentes revisadas (`results`) marcando con **En evidencia** las que entraron a `evidence`; en **`F027`** / **`P110`**, banner de **Falta evidencia**, el mensaje **No se envía evidencia al LLM porque la evidencia no alcanza.** en la sección de evidencia y las fuentes revisadas debajo sin etiqueta.

### Limitaciones conocidas

- **Exactitud actual en casos de oro:** la línea base con la limpieza de encabezados y pies de PDF activada es de **88/145 (60.7 %) en total** y **38/76 (50.0 %) en `respondible`** (`k=5`, umbral `0.865`), según [evaluacion/casos-de-oro.md](evaluacion/casos-de-oro.md).
- **Fragilidad del umbral `0.865`:** los puntajes de `intfloat/multilingual-e5-small` quedan muy juntos en una franja angosta, por lo que variaciones pequeñas en el texto o en los cortes de fragmentos pueden mover casos cerca del borde.
- **Un único token por proveedor (`GITHUB_TOKEN` / `GITLAB_TOKEN`):** se comparte el mismo token de GitHub para todos los repos de GitHub y el mismo token de GitLab para todos los repos de GitLab configurados en `REPOS_POR_CLIENTE`.
- **Proveedores soportados actualmente:** GitHub y GitLab (incluyendo subgrupos e instancias propias vía `url`); otros proveedores Git (Bitbucket, Azure DevOps, Gitea) requieren agregar su cliente al registro (ver [sync-repos.md](sync-repos.md#cómo-agregar-un-proveedor-nuevo)).
- **Sin webhook:** todavía no existe un endpoint webhook para sincronizar ante cada `push`; la actualización se hace por sync manual (`POST /api/repos/sync`), CLI o sync programado por intervalo.
- **Reprocesado manual de PDFs ya cargados:** reenviar el mismo PDF por `POST` o `PUT` no lo reprocesa por coincidencia de SHA-256; para re-extraerlo hay que borrarlo y volver a subirlo (ver [api.md](api.md#re-procesar-un-pdf-ya-cargado)).
- **Índice parcial de `documents` en bases viejas:** en bases creadas antes del índice parcial único `uq_documents_client_hash` (`WHERE source = 'upload'`), hay que verificar y ajustar el índice a mano (ver [base-de-datos.md](base-de-datos.md#cómo-verificar-el-índice-uq_documents_client_hash)).
