-- Run as a superuser in database jaaql, in the transaction that secures it (JAAQLModel.secure_jaaql_database: after an install, at every
-- boot, after JAAQL's migrations and at each retry), and as often as wanted: it only adds what is missing and takes away what is left, so a
-- box where all is as it should be takes no lock on the table here but the row locks of the expired rows it deletes
-- (jaaql/mvc/ended_sessions.py).
--
-- The sessions that were signed out: a session's id (the random uuid every token of one sign-in carries) and how long the row is kept, which
-- is as long as any token of that session could still be used or refreshed. No account, no address, nothing of the person. JAAQL writes and
-- reads it as the jaaql role, which owns it; no other role may read or write it (registered, every person's role, and the anonymous account
-- among them). Database jaaql carries no audit trail, so nothing of it is kept anywhere else. Rows past their time are deleted here too.
DO $jaaql_ended_sessions$
DECLARE
	r record;
BEGIN
	IF to_regclass('public.ended_session') IS NULL THEN
		CREATE TABLE public.ended_session (
			session uuid NOT NULL,
			kept_until timestamptz NOT NULL,
			PRIMARY KEY (session)
		);
		CREATE INDEX ended_session_kept_until ON public.ended_session (kept_until);
	END IF;
	IF (SELECT relowner FROM pg_class WHERE oid = 'public.ended_session'::regclass) <> 'jaaql'::regrole THEN
		ALTER TABLE public.ended_session OWNER TO jaaql;
	END IF;
	FOR r IN SELECT DISTINCT a.grantee FROM pg_class c, aclexplode(c.relacl) a
		WHERE c.oid = 'public.ended_session'::regclass AND a.grantee <> c.relowner LOOP
		IF r.grantee = 0 THEN
			REVOKE ALL ON public.ended_session FROM PUBLIC;
		ELSE
			EXECUTE 'REVOKE ALL ON public.ended_session FROM ' || r.grantee::regrole::text;
		END IF;
	END LOOP;
	DELETE FROM public.ended_session WHERE kept_until < current_timestamp;
END
$jaaql_ended_sessions$;
