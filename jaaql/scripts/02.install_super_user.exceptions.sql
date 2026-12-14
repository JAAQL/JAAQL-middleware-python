create or replace function create_account(
    username text, sub text, provider text = NULL, tenant text = NULL,
    email text = NULL, api_key text = NULL, attach_as postgres_role = NULL,
    already_exists boolean = false, allow_already_exists boolean = false
) returns postgres_role as
$$
DECLARE
    requires_email_verification boolean = false;
    account_id postgres_role;
BEGIN
    if create_account.provider is not null then
        SELECT X.requires_email_verification INTO requires_email_verification
        FROM identity_provider_service X
        WHERE name = create_account.provider;
    end if;

    if attach_as is not null then
        if not already_exists then
            BEGIN
                EXECUTE 'CREATE ROLE ' || quote_ident(attach_as);
            EXCEPTION WHEN duplicate_object THEN
                IF NOT allow_already_exists THEN
                    RAISE;
                END IF;
                return 'account_already_existed';
            END;
        end if;
        INSERT INTO account
        (id, username, sub, provider, tenant, email, email_verified, api_key)
        VALUES (attach_as, create_account.username, create_account.sub, create_account.provider, create_account.tenant, create_account.email, not requires_email_verification, create_account.api_key)
        RETURNING id INTO account_id;
    else
        INSERT INTO account
        (id, username, sub, provider, tenant, email, email_verified, api_key)
        VALUES (gen_random_uuid(), create_account.username, create_account.sub, create_account.provider, create_account.tenant, create_account.email, not requires_email_verification, create_account.api_key)
        RETURNING id INTO account_id;

        EXECUTE 'CREATE ROLE ' || quote_ident(account_id);
    end if;

    -- Always grant registered so users have DB access during confirmation grace period.
    -- The Python layer enforces the grace period check at token issue/refresh time.
    -- Never to the anonymous account, the log-in of BATON's public frames that anyone on the internet holds: registered is every person's
    -- right to the application, and the account gets only what its public frames use (jaaql/mvc/public_frames.py)
    IF create_account.username IS DISTINCT FROM 'anonymous' THEN
        EXECUTE 'GRANT registered TO ' || quote_ident(account_id);
    END IF;

    -- The dba account, the deploy's, sets up the application's databases with configure_database_for_use_with_jaaql, which only it may
    -- execute (configure_database_for_use_with_jaaql.sql, which every boot runs, gives it to a dba that exists already)
    IF account_id = 'dba' AND to_regprocedure('configure_database_for_use_with_jaaql(object_name)') IS NOT NULL THEN
        EXECUTE 'GRANT EXECUTE ON FUNCTION configure_database_for_use_with_jaaql(object_name) TO dba';
    END IF;

    return account_id;
END
$$ language plpgsql SECURITY DEFINER;

create or replace function mark_account_registered(id postgres_role) returns void as
$$
DECLARE
    has_unconfirmed BOOLEAN;
    lacks_registered BOOLEAN;
BEGIN
    SELECT EXISTS (
        SELECT 1
        FROM pg_auth_members
        JOIN pg_roles ON pg_roles.oid = pg_auth_members.roleid
        WHERE pg_roles.rolname = 'unconfirmed'
        AND member = (SELECT oid FROM pg_roles WHERE rolname = mark_account_registered.id)
    ) INTO has_unconfirmed;
    IF has_unconfirmed THEN
        EXECUTE 'REVOKE unconfirmed FROM ' || quote_ident(mark_account_registered.id);
    END IF;

    SELECT NOT EXISTS (
        SELECT 1
        FROM pg_auth_members
        JOIN pg_roles ON pg_roles.oid = pg_auth_members.roleid
        WHERE pg_roles.rolname = 'registered'
        AND member = (SELECT oid FROM pg_roles WHERE rolname = mark_account_registered.id)
    ) INTO lacks_registered;
    
    IF lacks_registered AND NOT EXISTS (SELECT 1 FROM account A WHERE A.id = mark_account_registered.id AND A.username = 'anonymous') THEN
        EXECUTE 'GRANT registered TO ' || quote_ident(mark_account_registered.id);
    END IF;

    UPDATE account A SET email_verified = true WHERE A.id = mark_account_registered.id;
END
$$ language plpgsql SECURITY DEFINER;

-- jaaql creates the accounts and marks them registered (setup_jaaql_role_with_password gave it these at the install). Given again here, so
-- that a function securing has dropped and this script created again (another shape before, JAAQLModel.secure_jaaql_database) keeps it
DO $jaaql_account_functions_rights$
BEGIN
    IF to_regrole('jaaql') IS NOT NULL THEN
        GRANT EXECUTE ON FUNCTION create_account(text, text, text, text, text, text, postgres_role, boolean, boolean) TO jaaql;
        GRANT EXECUTE ON FUNCTION mark_account_registered(postgres_role) TO jaaql;
    END IF;
END
$jaaql_account_functions_rights$;
