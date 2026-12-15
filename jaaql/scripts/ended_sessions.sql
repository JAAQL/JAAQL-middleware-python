-- Run as a superuser in database jaaql, in the transaction that secures it (JAAQLModel.secure_jaaql_database: after an install, at every
-- boot, after JAAQL's migrations and at each retry), and as often as wanted: it only adds what is missing, so a box where all is as it
-- should be takes no lock on the table here but the row locks of the expired rows it deletes (jaaql/mvc/ended_sessions.py). A right on the
-- table that any role but jaaql holds is taken away by securing itself, as the role that granted it and with the line every right it takes
-- gets (jaaql/scripts/secure_jaaql_rights.sql, (5)): a grant passed on with a grant option is taken with it, which a plain REVOKE here
-- could not do.
--
-- The sessions that were signed out: a session's id (the random uuid every token of one sign-in carries) and how long the row is kept, which
-- is as long as any token of that session could still be used or refreshed. No account, no address, nothing of the person. JAAQL writes and
-- reads it as the jaaql role, which owns it; no other role may read or write it (registered, every person's role, and the anonymous account
-- among them). Database jaaql carries no audit trail, so nothing of it is kept anywhere else. Rows past their time are deleted here too.
DO $jaaql_ended_sessions$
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
	DELETE FROM public.ended_session WHERE kept_until < current_timestamp;
END
$jaaql_ended_sessions$;
