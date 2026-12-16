-- Run using psql as a PostgreSQL administrator, connected to database postgres.
\set ON_ERROR_STOP on

SELECT NOT EXISTS (
    SELECT 1 FROM pg_roles WHERE rolname = 'support_app'
) AS create_app_role \gset

\if :create_app_role
CREATE ROLE support_app LOGIN;
\endif

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_roles WHERE rolname = 'support_app'
            AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb)
    ) THEN
        RAISE EXCEPTION 'support_app must be a non-administrative login role';
    END IF;
END
$$;

SELECT rolpassword IS NULL AS set_app_password
FROM pg_authid WHERE rolname = 'support_app' \gset

\if :set_app_password
\password support_app
\endif

SELECT NOT EXISTS (
    SELECT 1 FROM pg_database WHERE datname = 'support_classifier'
) AS create_app_database \gset

\if :create_app_database
CREATE DATABASE support_classifier OWNER support_app ENCODING 'UTF8' TEMPLATE template0;
\endif

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_database WHERE datname = 'support_classifier'
            AND pg_get_userbyid(datdba) = 'support_app'
            AND pg_encoding_to_char(encoding) = 'UTF8'
    ) THEN
        RAISE EXCEPTION 'support_classifier must be owned by support_app and use UTF8';
    END IF;
END
$$;
