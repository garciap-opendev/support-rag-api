# Guía de contribución

Reglas para personas y agentes que modifiquen este repositorio.

## Documentación

- El `README.md` se mantiene corto (~200 líneas). Solo se edita si cambia el inicio rápido, la tabla de variables esenciales, la tabla de endpoints o la estructura del repo.
- Un endpoint o una variable nueva se documentan en `docs/api.md` o `docs/configuracion.md`, y en el `README.md` solo se agrega una fila en su tabla.
- Cada tema vive en un único archivo dentro de `docs/`:
  - `docs/arquitectura.md`: flujo interno (ingesta, embeddings, búsqueda, evidencia, sync y agente).
  - `docs/configuracion.md`: todas las variables de entorno, defaults y rangos.
  - `docs/api.md`: endpoints, ejemplos, códigos de error, logs, autenticación y clientes.
  - `docs/agente.md`: servicio de respuesta con citas, MCP de solo lectura, configuración del LLM y limitaciones.
  - `docs/busqueda-y-evidencia.md`: búsqueda vectorial, evidencia suficiente, selección de evidencia y evaluación.
  - `docs/sync-repos.md`: `REPOS_POR_CLIENTE`, GitHub/GitLab, sync manual/CLI/programado y problemas conocidos.
  - `docs/base-de-datos.md`: esquema de tablas, índices, recreación y consultas útiles.
  - `docs/pruebas.md`: tests unitarios, integración, CI, Postman/newman y casos de oro.
  - `docs/metricas.md`: métricas DB por request, build de imagen y tiempos de ingesta.
  - `docs/dependencias.md`: stack, dependencias y enlaces oficiales.
  - `docs/evaluacion/`: casos de oro, comparativa de evaluadores y spike de Laya.

## Reglas de redacción y seguridad

- Describí cómo funciona el sistema hoy: sin códigos de tareas, referencias a hitos internos ni historia de cambios.
- Los nombres de etapa (MVP1, MVP2, MVP3) solo se usan en la sección 'Estado del proyecto' y en el diagrama del README. Cuando una etapa o un paso se implementa, actualizá su estado en esa tabla y quitá el borde punteado del diagrama.
- Sin contenido de manuales de clientes, sin rutas personales ni secretos (usá placeholders como `C:\ruta\manuales`, `owner/nombre`, `<token>`).
- Sin detalles específicos de proveedores de base de datos.
- Español rioplatense neutro (voseo) y comandos en PowerShell.

## Flujo de trabajo

- Rama base de trabajo y destino de PRs: `dev`.
- Antes de abrir un PR, corré los tests unitarios:

```powershell
docker compose run --rm --no-deps -e EMBEDDING_PROVIDER=fake api pytest -v
```
