# Dependencias y fuentes oficiales

Estado de mantenimiento y enlaces oficiales de las dependencias declaradas en `requirements.txt`, `Dockerfile`, `docker-compose.yml` y `postman/`.

## Plataforma, imágenes base y modelo

| Componente | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `python:3.12-slim` | Imagen base de la API (`Dockerfile`) | [Docker Hub](https://hub.docker.com/_/python) · [Ciclo de vida](https://devguide.python.org/versions/) | **Soporte de seguridad** — Python 3.12 tiene EOL en **octubre de 2028** (tag flotante). |
| `pgvector/pgvector:pg16` | PostgreSQL 16 + extensión `pgvector` (`docker-compose.yml`) | [Docker Hub](https://hub.docker.com/r/pgvector/pgvector) · [GitHub](https://github.com/pgvector/pgvector) · [Soporte PostgreSQL](https://www.postgresql.org/support/versioning/) | **Activo** — `pgvector` `v0.8.7` sobre PostgreSQL 16 (EOL **noviembre de 2028**; tag flotante). |
| `intfloat/multilingual-e5-small` | Modelo de embeddings de 384 dimensiones | [Hugging Face](https://huggingface.co/intfloat/multilingual-e5-small) · [Paper](https://arxiv.org/abs/2402.05672) | **Estático / maduro** — pesos publicados (Microsoft E5, licencia MIT); requiere prefijos `passage: ` y `query: `. |

## Dependencias de la API

| Dependencia | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `fastapi` | Framework web / API REST | [GitHub](https://github.com/fastapi/fastapi) · [Docs](https://fastapi.tiangolo.com/) · [PyPI](https://pypi.org/project/fastapi/) | **Activo** (`0.165.x`; compatible con Python 3.12). |
| `uvicorn[standard]` | Servidor ASGI (`app.main:app`) | [GitHub](https://github.com/Kludex/uvicorn) · [Docs](https://www.uvicorn.dev/) · [PyPI](https://pypi.org/project/uvicorn/) | **Activo** (`0.55.0`). |
| `sqlalchemy` | ORM, esquema y eventos de métricas DB | [GitHub](https://github.com/sqlalchemy/sqlalchemy) · [Docs](https://www.sqlalchemy.org/docs/) · [PyPI](https://pypi.org/project/SQLAlchemy/) | **Activo / maduro** (`2.0.x` en mantenimiento; `2.1.x` activa). |
| `psycopg[binary]` | Driver PostgreSQL (Psycopg 3) | [GitHub](https://github.com/psycopg/psycopg) · [Docs](https://www.psycopg.org/psycopg3/docs/) · [PyPI](https://pypi.org/project/psycopg/) | **Activo / maduro** (`3.3.x`; en producción estricta evaluar `psycopg[c]` con `libpq` del sistema). |
| `pgvector` | Tipo `Vector` para SQLAlchemy | [GitHub](https://github.com/pgvector/pgvector-python) · [PyPI](https://pypi.org/project/pgvector/) | **Activo** (`0.5.x`). |
| `sentence-transformers` | Carga de modelo y generación de embeddings | [GitHub](https://github.com/huggingface/sentence-transformers) · [Docs](https://sbert.net/) · [PyPI](https://pypi.org/project/sentence-transformers/) | **Activo** (Hugging Face; `6.3.x`; mantener actualizado por parches de seguridad). |
| `torch` *(CPU-only)* | Motor de inferencia CPU (`Dockerfile`) | [GitHub](https://github.com/pytorch/pytorch) · [Docs](https://pytorch.org/docs/) · [PyPI](https://pypi.org/project/torch/) · [Índice CPU](https://download.pytorch.org/whl/cpu) | **Activo / maduro** (PyTorch Foundation; ruedas CPU-only sin CUDA). |
| `pydantic-settings` | Configuración desde entorno y `.env` | [GitHub](https://github.com/pydantic/pydantic-settings) · [Docs](https://docs.pydantic.dev/latest/concepts/pydantic_settings/) · [PyPI](https://pypi.org/project/pydantic-settings/) | **Activo** (`2.16.x`). |
| `PyJWT` | Validación de tokens JWT (`HS256`) | [GitHub](https://github.com/jpadilla/pyjwt) · [Docs](https://pyjwt.readthedocs.io/en/stable/) · [PyPI](https://pypi.org/project/PyJWT/) | **Activo / maduro** (`2.15.x`). |
| `pypdf` | Validación y extracción de texto PDF | [GitHub](https://github.com/py-pdf/pypdf) · [Docs](https://pypdf.readthedocs.io/) · [PyPI](https://pypi.org/project/pypdf/) | **Activo** (`7.2.x`; PDFs cifrados con AES requieren `pypdf[crypto]`). |
| `python-multipart` | Parseo de `multipart/form-data` (`UploadFile`) | [GitHub](https://github.com/Kludex/python-multipart) · [Docs](https://multipart.fastapiexpert.com/) · [PyPI](https://pypi.org/project/python-multipart/) | **Activo** (`0.0.34`). |
| `httpx` | Cliente HTTP usado en runtime por `app/services/github_sync.py` y en tests por `TestClient` | [GitHub](https://github.com/encode/httpx) · [Docs](https://www.python-httpx.org/) · [PyPI](https://pypi.org/project/httpx/) | **Mantenimiento acotado** (`0.29.x`; issues/discusiones restringidas en upstream). |

## Testing y herramientas

| Herramienta | Rol | Enlaces oficiales | Estado |
| --- | --- | --- | --- |
| `pytest` | Suite de tests unitarios e integración | [GitHub](https://github.com/pytest-dev/pytest) · [Docs](https://docs.pytest.org/en/stable/) · [PyPI](https://pypi.org/project/pytest/) | **Activo / maduro** (`9.2.x`). |
| Docker / Docker Compose | Build de imágenes y entorno local | [Docs](https://docs.docker.com/compose/) · [GitHub](https://github.com/docker/compose) · [Docker Desktop](https://www.docker.com/products/docker-desktop/) | **Activo / maduro**. |
| Postman y Newman | Colección funcional v2.1 y ejecución CLI (`npx newman`) | [Postman](https://www.postman.com/) · [GitHub (`newman`)](https://github.com/postmanlabs/newman) · [npm](https://www.npmjs.com/package/newman) | **Activo** (Postman) / **Mantenimiento acotado** (Newman; Postman impulsa Postman CLI como sucesor). |

## Observaciones de soporte

- **Versiones y tags sin fijar:** `requirements.txt`, `torch` y los tags `python:3.12-slim` / `pgvector/pgvector:pg16` no fijan versión exacta ni *digest*; conviene fijarlos antes de pasar a producción para asegurar builds reproducibles.
- **Ventana de soporte:** Python 3.12 (octubre 2028) y PostgreSQL 16 (noviembre 2028) mantienen soporte oficial vigente.
- **Puntos a monitorear:** `httpx` (usado también en producción para sincronizar GitHub y GitLab, con actividad upstream acotada), `psycopg[binary]` (evaluar `psycopg[c]` en producción) y `newman` (mantenimiento acotado frente a Postman CLI).
