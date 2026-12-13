-- Run as a superuser in database jaaql at every boot, after an install and after JAAQL's own migrations, and as often as wanted: every
-- statement only takes away what is still there. 02.install_super_user.exceptions.sql runs just before it, so that create_account and
-- mark_account_registered never give the anonymous account the role registered again.
--
-- (1) The anonymous account, the log-in of BATON's public frames that anyone on the internet holds, is in neither registered (every
--     person's right to the application) nor unconfirmed. It gets what its public frames use in the application's database instead
--     (jaaql/mvc/public_frames.py). Role membership is per cluster, so this holds in every database of the box.
-- (2) registered is every account's role, so in JAAQL's own database it may not write anything: JAAQL writes its configuration as the jaaql
--     role, which owns every table and function here, and the deploy's own requests are checked by JAAQL itself before JAAQL writes them.
--     A row of remote_procedure is a shell command JAAQL runs (its cron, its webhooks, /remote_procedure), email_dispatcher holds the mail
--     server's credentials, account an account's identity-server subject and api key, user_registry and identity_provider_service where a
--     sign-in is sent, application the address every e-mail links to. So registered, and PUBLIC, which every role holds, lose INSERT, UPDATE
--     and DELETE on every table and view here, SELECT on the ones that hold credentials, documents or addresses, and EXECUTE on every
--     SECURITY DEFINER function registered could execute (the generated insert, update and delete of each of those tables, which /call-proc
--     reached in database jaaql), but for configure_database_for_use_with_jaaql, which checks that its caller owns the database itself and
--     which dba runs to set one up. JAAQLModel.secure_jaaql_database reads this back from the catalogs before it commits.
DO $jaaql_secure_rights$
DECLARE
	anonymous_role text;
	r record;
BEGIN
	SELECT A.id INTO anonymous_role FROM account A WHERE A.username = 'anonymous';
	IF anonymous_role IS NOT NULL THEN
		FOR r IN SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
			WHERE u.rolname = anonymous_role AND g.rolname IN ('registered', 'unconfirmed') LOOP
			EXECUTE 'REVOKE ' || quote_ident(r.rolname) || ' FROM ' || quote_ident(anonymous_role);
			RAISE NOTICE USING MESSAGE = 'The anonymous account is no longer a member of ' || r.rolname;
		END LOOP;
	END IF;

	IF to_regrole('registered') IS NULL THEN
		RETURN;
	END IF;

	FOR r IN SELECT c.oid::regclass AS relation FROM pg_class c
		WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v')
			AND EXISTS (SELECT 1 FROM aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
				WHERE a.grantee IN (0, 'registered'::regrole) AND a.privilege_type IN ('INSERT', 'UPDATE', 'DELETE')) LOOP
		EXECUTE 'REVOKE INSERT, UPDATE, DELETE ON ' || r.relation::text || ' FROM PUBLIC, registered';
	END LOOP;

	FOR r IN SELECT c.oid::regclass AS relation FROM pg_class c
		WHERE c.relnamespace = 'public'::regnamespace
			AND c.relname IN ('account', 'email_dispatcher', 'database_user_registry', 'user_registry', 'identity_provider_service',
				'document_request', 'validated_ip_address', 'remote_procedure', 'security_event', 'application')
			AND EXISTS (SELECT 1 FROM aclexplode(coalesce(c.relacl, acldefault('r', c.relowner))) a
				WHERE a.grantee IN (0, 'registered'::regrole) AND a.privilege_type = 'SELECT') LOOP
		EXECUTE 'REVOKE SELECT ON ' || r.relation::text || ' FROM PUBLIC, registered';
	END LOOP;

	-- No role but its owner (jaaql) and the superusers creates temporary objects here: pg_temp is searched first, and nothing of JAAQL's
	-- needs them in this database (application databases leave them to dba, configure_database_for_use_with_jaaql)
	IF EXISTS (SELECT 1 FROM pg_database d CROSS JOIN LATERAL aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) a
		WHERE d.datname = current_database() AND a.grantee = 0 AND a.privilege_type = 'TEMPORARY') THEN
		EXECUTE 'REVOKE TEMPORARY ON DATABASE ' || quote_ident(current_database()) || ' FROM PUBLIC';
	END IF;

	FOR r IN SELECT p.oid::regprocedure AS function FROM pg_proc p
		WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef AND p.proname <> 'configure_database_for_use_with_jaaql'
			AND EXISTS (SELECT 1 FROM aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
				WHERE a.grantee IN (0, 'registered'::regrole) AND a.privilege_type = 'EXECUTE') LOOP
		EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || r.function::text || ' FROM PUBLIC, registered';
	END LOOP;
END
$jaaql_secure_rights$;
