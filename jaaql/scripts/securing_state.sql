-- Run as a superuser in database jaaql, in the transaction that secures it (JAAQLModel.secure_jaaql_database) and in the one that notes
-- that the box closed (JAAQLModel.keep_closed_since), as often as wanted: it only adds what is missing.
--
-- What securing keeps from one start of the box to the next: secured_by, the JAAQL version that last secured this database, so that the
-- rights the first start of a new version takes away (an install, an upgrade from before 5.3.38) are told as the one-time clean-up they
-- are; and closed_since, since when the box is closed, so that a box restarted, rebooted or rebuilt while closed still says once that it
-- is open again. One row, nothing of a person. jaaql owns the table and no other role may read or write it.
DO $jaaql_securing_state$
DECLARE
	r record;
BEGIN
	IF to_regclass('public.securing_state') IS NULL THEN
		CREATE TABLE public.securing_state (
			only_row boolean NOT NULL DEFAULT true CHECK (only_row),
			secured_by text,
			closed_since timestamptz,
			PRIMARY KEY (only_row)
		);
	END IF;
	IF (SELECT relowner FROM pg_class WHERE oid = 'public.securing_state'::regclass) <> 'jaaql'::regrole THEN
		ALTER TABLE public.securing_state OWNER TO jaaql;
	END IF;
	FOR r IN SELECT DISTINCT a.grantee FROM pg_class c, aclexplode(c.relacl) a
		WHERE c.oid = 'public.securing_state'::regclass AND a.grantee <> c.relowner LOOP
		IF r.grantee = 0 THEN
			REVOKE ALL ON public.securing_state FROM PUBLIC;
		ELSE
			EXECUTE 'REVOKE ALL ON public.securing_state FROM ' || r.grantee::regrole::text;
		END IF;
	END LOOP;
	IF NOT EXISTS (SELECT FROM public.securing_state) THEN
		INSERT INTO public.securing_state (only_row) VALUES (true);
	END IF;
END
$jaaql_securing_state$;
