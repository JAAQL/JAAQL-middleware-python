-- Run as a superuser in database jaaql at the install, after 03.install_super_user.handwritten.sql, and at every boot before
-- secure_jaaql_rights.sql, so that a box installed before has these functions as they are here.
--
-- configure_database_for_use_with_jaaql runs as its owner, a superuser (SECURITY DEFINER): the deploy's dba has a database it owns set up
-- for JAAQL (create_application_database.jqli, as @dba). Only dba may execute it (and a superuser, who needs no right): create_account gives
-- it to the dba account when it is made, this script to an existing one; PUBLIC had it. Its search path is its own, pg_catalog first and
-- pg_temp last, and every function and relation it names is schema-qualified, so nothing a caller makes in its temporary schema or puts on
-- its own search path changes what it runs or whom it takes for the database's owner; the owner check it calls runs with that path too.
-- For a database its caller does not own it raises insufficient_privilege (it raised "column sqlerrm does not exist"). It names the
-- database to dblink in one connection string, made once, the name quoted as libpq reads a value (it was 'dbname=' || database).
create or replace function does_user_own_this_database(_user name, database object_name) returns boolean as
$$
DECLARE
    owner boolean;
BEGIN
    SELECT (d.datdba::regrole)::text = _user::text into owner FROM pg_catalog.pg_database d WHERE d.datname = does_user_own_this_database.database;
    return coalesce(owner, false);
END;
$$ language plpgsql SET search_path = pg_catalog, public, pg_temp;

create or replace function configure_database_for_use_with_jaaql(database object_name) returns void as
$$
DECLARE
    -- dblink's connection string for the database: its name single-quoted, a backslash or a single quote in it escaped by a backslash,
    -- as libpq reads a value, so that whatever the name holds it is only ever the name of the database
    connection_string text := 'dbname=''' || pg_catalog.replace(pg_catalog.replace(database, E'\\', E'\\\\'), E'\'', E'\\\'') || '''';
BEGIN
    if public.does_user_own_this_database(session_user, database) then
        PERFORM public.dblink_exec(connection_string, 'CREATE EXTENSION IF NOT EXISTS pgcrypto;');
        PERFORM public.dblink_exec(connection_string, 'CREATE EXTENSION IF NOT EXISTS plpgsql_check;');
        PERFORM public.dblink_exec(connection_string, 'CREATE SCHEMA IF NOT EXISTS jaaql_extension;');
        PERFORM public.dblink_exec(connection_string, 'GRANT USAGE ON SCHEMA jaaql_extension TO PUBLIC;');
        PERFORM public.dblink_exec(connection_string, 'CREATE EXTENSION IF NOT EXISTS jaaql;');

        -- Only dba may create temporary objects. pg_temp is searched before every other schema, so a login could
        -- otherwise create a temp view named like an application view and have the SECURITY DEFINER functions read
        -- it instead (search_path cannot stop this: a login may set its own). dba keeps the right for /prepare and
        -- for the procedures, which run as dba
        PERFORM public.dblink_exec(connection_string, 'REVOKE TEMPORARY ON DATABASE ' || pg_catalog.quote_ident(database) || ' FROM PUBLIC;');
        PERFORM public.dblink_exec(connection_string, 'GRANT TEMPORARY ON DATABASE ' || pg_catalog.quote_ident(database) || ' TO dba;');

        -- Federation schema: stores OIDC identity linkage for federated/invited users
        PERFORM public.dblink_exec(connection_string, 'CREATE SCHEMA IF NOT EXISTS federation;');
        -- The public-schema copies are kept for backwards compatibility with code that
        -- references the domains unqualified. The federation-schema copies are what the
        -- federation tables themselves type against, so they survive a `DROP SCHEMA public
        -- CASCADE` (e.g. from JAAQL's own folder-migration step in migrations_manager_service.py).
        PERFORM public.dblink_exec(connection_string, '
            DO $d$ BEGIN CREATE DOMAIN postgres_user_id AS character varying(63); EXCEPTION WHEN duplicate_object THEN NULL; END $d$;
        ');
        PERFORM public.dblink_exec(connection_string, '
            DO $d$ BEGIN CREATE DOMAIN oidc_subject_id AS character varying(255); EXCEPTION WHEN duplicate_object THEN NULL; END $d$;
        ');
        PERFORM public.dblink_exec(connection_string, '
            DO $d$ BEGIN CREATE DOMAIN federation.postgres_user_id AS character varying(63); EXCEPTION WHEN duplicate_object THEN NULL; END $d$;
        ');
        PERFORM public.dblink_exec(connection_string, '
            DO $d$ BEGIN CREATE DOMAIN federation.oidc_subject_id AS character varying(255); EXCEPTION WHEN duplicate_object THEN NULL; END $d$;
        ');
        PERFORM public.dblink_exec(connection_string, '
            CREATE TABLE IF NOT EXISTS federation.account (
                account_id      federation.postgres_user_id       NOT NULL,
                PRIMARY KEY (account_id)
            );
        ');
        PERFORM public.dblink_exec(connection_string, '
            CREATE TABLE IF NOT EXISTS federation.federated_user (
                account_id      federation.postgres_user_id       NOT NULL,
                sub             federation.oidc_subject_id        NOT NULL,
                registered_at   timestamptz                       NOT NULL DEFAULT NOW(),
                tenant          character varying(256)            NOT NULL,
                provider        character varying(256)            NOT NULL,
                is_active       boolean                           NOT NULL DEFAULT TRUE,
                encrypted_email character varying(512),
                PRIMARY KEY (tenant, provider, sub),
                FOREIGN KEY (account_id) REFERENCES federation.account (account_id)
            );
        ');
        PERFORM public.dblink_exec(connection_string, '
            CREATE INDEX IF NOT EXISTS idx_federated_user_account_id ON federation.federated_user (account_id);
        ');
        PERFORM public.dblink_exec(connection_string, '
            CREATE INDEX IF NOT EXISTS idx_federated_user_encrypted_email ON federation.federated_user (encrypted_email);
        ');
        PERFORM public.dblink_exec(connection_string, 'ALTER SCHEMA federation OWNER TO dba;');
        PERFORM public.dblink_exec(connection_string, 'ALTER TABLE federation.account OWNER TO dba;');
        PERFORM public.dblink_exec(connection_string, 'ALTER TABLE federation.federated_user OWNER TO dba;');
        PERFORM public.dblink_exec(connection_string, 'GRANT USAGE ON SCHEMA federation TO jaaql;');
        PERFORM public.dblink_exec(connection_string, 'GRANT SELECT, INSERT, UPDATE ON federation.account TO jaaql;');
        PERFORM public.dblink_exec(connection_string, 'GRANT SELECT, INSERT, UPDATE ON federation.federated_user TO jaaql;');

        -- Audit trail of record changes (scripts/audit_trail.sql): schema audit, outside public, with an event trigger that
        -- attaches it to every table created from here on. The container entrypoint brings existing databases up to date at boot
        PERFORM public.dblink_exec(connection_string, public.audit_trail_install_script());
    else
        raise exception 'You do not own the database %, so you cannot set it up for JAAQL', database
            using errcode = 'insufficient_privilege';
    end if;
END
$$ language plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp;
REVOKE EXECUTE ON FUNCTION configure_database_for_use_with_jaaql(object_name) FROM PUBLIC;
DO $jaaql_configure_rights$
BEGIN
    IF to_regrole('dba') IS NOT NULL THEN
        GRANT EXECUTE ON FUNCTION configure_database_for_use_with_jaaql(object_name) TO dba;
    END IF;
END
$jaaql_configure_rights$;
