-- Crea o actualiza el rol de solo lectura `mcp_lector` para el servidor MCP de PostgreSQL.
-- Uso (desde PowerShell, sin escribir la clave en el archivo):
--   Get-Content agente/sql/crear_mcp_lector.sql | docker compose exec -T db psql -U postgres -d rag_db -v clave="<clave_mcp_lector>"
-- Se puede ejecutar más de una vez sin error.

\set ON_ERROR_STOP on

BEGIN;

SELECT set_config('mcp.clave', :'clave', true) IS NOT NULL AS clave_cargada;

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'mcp_lector') THEN
        EXECUTE format('CREATE ROLE mcp_lector LOGIN PASSWORD %L', current_setting('mcp.clave'));
    ELSE
        EXECUTE format('ALTER ROLE mcp_lector LOGIN PASSWORD %L', current_setting('mcp.clave'));
    END IF;

    EXECUTE format('GRANT CONNECT ON DATABASE %I TO mcp_lector', current_database());
END
$$;

REVOKE ALL ON ALL TABLES IN SCHEMA public FROM mcp_lector;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM mcp_lector;
REVOKE CREATE ON SCHEMA public FROM mcp_lector;

GRANT USAGE ON SCHEMA public TO mcp_lector;
GRANT SELECT ON TABLE public.documents, public.chunks TO mcp_lector;

ALTER ROLE mcp_lector SET default_transaction_read_only = on;
ALTER ROLE mcp_lector SET statement_timeout = '15s';

COMMIT;
