-- Run as a superuser in database jaaql, in the transaction that secures it (JAAQLModel.secure_jaaql_database: after an install, at every
-- boot, after JAAQL's migrations and at each retry), and as often as wanted: it only adds what is missing, so a box where all is as it
-- should be takes no lock on the table here.
--
-- Whose a rendered document is: document_request.requested_by, the account that asked for it (POST /documents). Only that account may poll
-- for it (GET /documents) and fetch it (GET /rendered_documents); to every other session, and to a request without one, it is answered
-- as an id that does not exist. A row without one was asked for before JAAQL 5.3.40 and is nobody's: no route gives it to anyone, and the
-- email service's purge deletes it on its first pass. The column may be empty so that JAAQL 5.3.39, should a box go back to it, still
-- renders (it writes no requested_by). document_request is one of the tables registered, unconfirmed and the anonymous account may not even
-- read (jaaql/scripts/secure_jaaql_rights.sql), so the column is theirs to read or write no more than the rest of the row.
DO $jaaql_document_requests$
BEGIN
	IF to_regclass('public.document_request') IS NULL THEN
		RETURN;
	END IF;
	IF NOT EXISTS (SELECT FROM pg_attribute WHERE attrelid = to_regclass('public.document_request') AND attname = 'requested_by'
			AND NOT attisdropped) THEN
		ALTER TABLE public.document_request ADD COLUMN requested_by postgres_role;
	END IF;
END
$jaaql_document_requests$;
