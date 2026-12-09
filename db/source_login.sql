-- REQ-2387: the login the demo's and the tests' PostgreSQL sources connect as, on the database
-- db/init.sql makes. A source never signs in to this database as the control plane's own login
-- (provisa): it is provisa_source, with rights on the schemas the sources read and write, and on
-- the tables the control-plane login creates in them later. Its password is the launcher's,
-- generated per deployment like the control plane's: PROVISA_SOURCE_PG_PASSWORD in psql's
-- environment. The schemas the sources are given are the caller's: the psql variable
-- source_schemas, a comma-separated list (psql -v source_schemas=public,analytics). Each must
-- exist; a missing one fails the run (ON_ERROR_STOP), none is skipped.
--
-- Applied after db/init.sql on first init and again at every start (docker-compose.core.yml's
-- postgres-source-login, provisa/core/control_plane_pg.py start, and the Helm chart's provisa
-- deployment, whose init container applies helm/provisa/files/source_login.sql, a byte-for-byte
-- copy), so a database made before this login existed gains it on its next start, and a changed
-- password is set again. Every statement is idempotent: a rerun on a database that has the login
-- changes nothing.
\getenv provisa_source_password PROVISA_SOURCE_PG_PASSWORD
\if :{?provisa_source_password}
\else
DO $$ BEGIN RAISE EXCEPTION 'PROVISA_SOURCE_PG_PASSWORD is not set: the source login''s password, which the launcher generates (REQ-2387)'; END $$;
\endif
\if :{?source_schemas}
\else
DO $$ BEGIN RAISE EXCEPTION 'source_schemas is not set: the schemas the source login is given, a psql variable its caller passes (REQ-2387)'; END $$;
\endif
SELECT 'CREATE ROLE provisa_source LOGIN'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'provisa_source') \gexec
ALTER ROLE provisa_source LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS
    PASSWORD :'provisa_source_password';
SELECT format('GRANT CONNECT ON DATABASE %I TO provisa_source', current_database()) \gexec
GRANT USAGE, CREATE ON SCHEMA :source_schemas TO provisa_source;
GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER
    ON ALL TABLES IN SCHEMA :source_schemas TO provisa_source;
GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA :source_schemas TO provisa_source;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA :source_schemas TO provisa_source;
-- The Iceberg JDBC catalog's metadata is the control plane's, not a source's.
REVOKE ALL ON iceberg_tables, iceberg_namespace_properties FROM provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA :source_schemas
    GRANT SELECT, INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER ON TABLES TO provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA :source_schemas
    GRANT USAGE, SELECT, UPDATE ON SEQUENCES TO provisa_source;
ALTER DEFAULT PRIVILEGES FOR ROLE provisa IN SCHEMA :source_schemas
    GRANT EXECUTE ON FUNCTIONS TO provisa_source;
