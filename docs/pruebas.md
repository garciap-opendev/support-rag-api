# Pruebas y validación

Guía para correr tests unitarios, tests de integración contra PostgreSQL + `pgvector`, CI local con `act`, colección Postman/`newman` y casos de oro.

## Índice

- [Tests unitarios](#tests-unitarios)
- [Tests de integración](#tests-de-integración)
- [CI y prueba local con act](#ci-y-prueba-local-con-act)
- [Postman y newman](#postman-y-newman)
- [Casos de oro y evaluación](#casos-de-oro-y-evaluación)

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

La colección está en `postman/support-rag-api.postman_collection.json` (Collection v2.1) junto al environment `postman/local.postman_environment.json`. Cubre siete carpetas con tests en *Scripts > Post-response*: **Salud**, **Ingesta OK**, **Token**, **Errores**, **Listar y borrar**, **Consulta** y **Repos**.

- **Autenticación automática:** un script *Pre-request* a nivel colección firma con `CryptoJS` (`HS256`) los tokens `token`, `tokenAlterado`, `tokenExpirado` y `tokenClienteDesconocido` cuando `jwtSecret` está cargado. `/health`, `404` y `405` usan `No Auth`.
- **Variables del environment:** `baseUrl` (`http://localhost:8000`), `clienteId` (`omint`), `jwtSecret` (vacío en el repo), `token` (vacío en el repo) y `repoSync` (`owner/nombre` de ejemplo). Nunca versiones secretos ni tokens.
- **Archivos de prueba (`postman/archivos/`):** incluye 8 archivos versionados (`chico.pdf`, `chico.md`, `rag-docs-01-introduccion.md`, `vacio.pdf`, `sin-texto.pdf`, `falso.pdf`, `binario.md`, `invalido.txt`).
- **Archivo de 13 MB (`grande.pdf`, no versionado):** necesario para los casos `413 FILE_TOO_LARGE` y `13 MB sin token`. Generarlo desde la raíz del repo antes de correr la colección:

```powershell
fsutil file createnew postman\archivos\grande.pdf 13631488
```

En Linux/macOS:

```bash
truncate -s 13M postman/archivos/grande.pdf
```

- **Dependencias de configuración:**
  - **Consulta / Pregunta demasiado larga (`400 QUERY_TOO_LONG`):** genera 1001 caracteres asumiendo `MAX_QUERY_CHARS=1000`.
  - **Consulta / Consulta filtrada por repo (`200`)** y **Repos / Sync repo del cliente (`200`):** requieren tener un repositorio configurado en `REPOS_POR_CLIENTE` en `.env` y el mismo `owner/nombre` en la variable `repoSync` del environment; sin eso fallan y es esperable.

### Importar y correr en Postman

1. Levantá la API con `docker compose up --build -d`.
2. En Postman: **Import** y seleccioná `postman/support-rag-api.postman_collection.json` y `postman/local.postman_environment.json`.
3. En el environment **support-rag-api local**, pegá el `JWT_SECRET` de tu `.env` **solo en *Current Value*** de `jwtSecret` (nunca en *Initial Value*). Si preferís usar un token manual en un pedido suelto, dejá `jwtSecret` vacío y pegá el JWT en *Current Value* de `token`.
4. En **Settings > General > Working directory**, configurá la carpeta raíz del repo para que resuelva `postman/archivos/`.
5. Seleccioná el environment **support-rag-api local** y corré la colección en orden con **Run collection** ("PDF repetido" y "Listar y borrar" usan el `documentIdPdf` guardado por "PDF válido").

### Correr con `newman`

Con la API levantada y `postman/archivos/grande.pdf` generado, desde la raíz del repo:

```powershell
$s = (Select-String '^JWT_SECRET=' .env).Line.Split('=',2)[1]
npx newman run postman/support-rag-api.postman_collection.json -e postman/local.postman_environment.json --env-var "jwtSecret=$s"
```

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
