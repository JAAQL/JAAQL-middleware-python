-- What securing database jaaql takes away, as one query: every row is one right that must go, held by one of the roles of the people who
-- reach JAAQL (registered, every account's role; unconfirmed; the anonymous account, the log-in of BATON's public frames that anyone on the
-- internet holds), with the statement that removes it. JAAQLModel.secure_jaaql_database runs each row's statement as the row's grantor
-- (SET ROLE, as PostgreSQL removes a grant only for the role that made it), and then runs this same query again as its read-back: the box
-- opens only when it returns no row, so what is taken away and what is read back are one list. Run as a superuser in database jaaql.
--
-- (1) The anonymous account is a member of no role at all: registered is every person's right to the application, and the account gets
--     what its public frames use in the application's database instead (jaaql/mvc/public_frames.py). Role membership is per cluster, so
--     this holds in every database of the box.
-- (2) registered and unconfirmed are members of none of jaaql, dba, the database's owner, a superuser or one of PostgreSQL's predefined roles
--     (pg_write_all_data and the like): a member has that role's rights, which cannot be revoked from it.
--     A role they are members of that owns something here (an application's group role) keeps its members, as membership is per cluster and
--     cutting it would take the role's rights from every person in every database of the box: what it owns here is handed to jaaql instead,
--     and its rights here are then taken as (3) takes any role's, in this database only. A view, a materialized view, a table with a rule
--     and a SECURITY DEFINER function or procedure run with their owner's rights, so handing one to jaaql would let it act as jaaql: such an
--     object is not handed over by itself and keeps the box closed, named with the statement, until its administrator has looked at it.
-- (3) None of the three holds, by a grant to itself, to PUBLIC, which every role holds, or to any other role it is a member of, whoever
--     granted it and also column by column: INSERT, UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER or MAINTAIN on any table or view in any
--     schema of this database but PostgreSQL's own; USAGE or UPDATE on any sequence; SELECT on the tables that hold credentials, documents
--     or addresses; EXECUTE on any SECURITY DEFINER function or procedure (configure_database_for_use_with_jaaql included: dba has its own
--     grant, which this leaves); TEMPORARY on this database. JAAQL writes its configuration as the jaaql role, which owns every table and
--     function here, and the deploy's own requests are checked by JAAQL itself before JAAQL writes them. A row of remote_procedure is a
--     shell command JAAQL runs, email_dispatcher holds the mail server's credentials, account an account's identity-server subject and api
--     key, user_registry and identity_provider_service where a sign-in is sent, application the address every e-mail links to; pg_temp is
--     searched first, so a temporary object could stand in for one a security definer function reads.
--     ended_session (the signed-out sessions) and securing_state are JAAQL's alone: every right on them that any role but their owner holds
--     by a grant is taken, from whomever it was granted to, so that a sign-out cannot be undone and nobody may read which sessions ended.
-- (4) What one of the three holds that no grant explains: it owns the object or is a superuser (the statement is given, not run: changing
--     an owner or a role's attributes is left to the administrator), or a cause this query does not know. Such a row keeps the box closed.
--
-- Columns: kind (membership, handover: an object a group role owns here handed to jaaql, right, owner), who (registered, unconfirmed or
-- the anonymous account; for a right on ended_session or securing_state, the role that holds it), role (the role the statement takes
-- something from), via (itself, public: through PUBLIC, member: through another role it is a member of), object, privilege, grantor (the
-- role the statement runs as; null when it is not run), statement, automatic (whether securing runs it), sort (the order to list them in:
-- memberships and handovers first, as they take many rights away at once; securing runs memberships, then handovers, then the rest).
WITH
anonymous AS (
    SELECT r.oid FROM pg_roles r WHERE r.rolname IN (SELECT A.id FROM account A WHERE A.username = 'anonymous')
),
subject AS (
    SELECT r.oid, r.rolname, r.rolsuper,
        CASE WHEN r.oid IN (SELECT oid FROM anonymous) THEN 'the anonymous account' ELSE r.rolname::text END AS who,
        CASE WHEN r.rolname = 'registered' THEN 1 WHEN r.rolname = 'unconfirmed' THEN 2 ELSE 3 END AS preference
    FROM pg_roles r
    WHERE r.rolname IN ('registered', 'unconfirmed') OR r.oid IN (SELECT oid FROM anonymous)
),
scope_namespace AS (
    SELECT n.oid FROM pg_namespace n
    WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname !~ '^pg_(toast|temp_|toast_temp_)'
),
-- The roles registered and unconfirmed may not be members of (2)
barred AS (
    SELECT r.oid FROM pg_roles r
    WHERE r.rolname IN ('jaaql', 'dba') OR r.rolsuper OR r.oid < 16384
        OR r.oid = (SELECT d.datdba FROM pg_database d WHERE d.datname = current_database())
),
-- Those, and every role that owns something here: a right held through one of them is not taken from it
protected AS (
    SELECT r.oid FROM pg_roles r
    WHERE r.oid IN (SELECT oid FROM barred)
        OR r.oid IN (SELECT c.relowner FROM pg_class c WHERE c.relnamespace IN (SELECT oid FROM scope_namespace))
        OR r.oid IN (SELECT p.proowner FROM pg_proc p WHERE p.pronamespace IN (SELECT oid FROM scope_namespace))
        OR r.oid IN (SELECT n.nspowner FROM pg_namespace n WHERE n.oid IN (SELECT oid FROM scope_namespace))
),
holder AS (
    SELECT s.oid AS subject, r.oid AS holder FROM subject s JOIN pg_roles r ON pg_has_role(s.oid, r.oid, 'MEMBER')
    UNION ALL
    SELECT s.oid, 0::oid FROM subject s
),
relation_right AS (
    SELECT c.oid, c.relkind, c.relowner, p.privilege, c.relacl
    FROM pg_class c CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER'] ||
        CASE WHEN current_setting('server_version_num')::int >= 170000 THEN ARRAY['MAINTAIN'] ELSE ARRAY[]::text[] END) AS p(privilege)
    WHERE c.relnamespace IN (SELECT oid FROM scope_namespace) AND c.relkind IN ('r', 'p', 'v', 'm', 'f')
    UNION ALL
    SELECT c.oid, c.relkind, c.relowner, 'SELECT', c.relacl FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v', 'm', 'f') AND c.relname IN ('account', 'email_dispatcher',
        'database_user_registry', 'user_registry', 'identity_provider_service', 'document_request', 'validated_ip_address', 'remote_procedure',
        'security_event', 'application', 'ended_session', 'securing_state')
    UNION ALL
    SELECT c.oid, c.relkind, c.relowner, p.privilege, c.relacl
    FROM pg_class c CROSS JOIN unnest(ARRAY['USAGE', 'UPDATE']) AS p(privilege)
    WHERE c.relnamespace IN (SELECT oid FROM scope_namespace) AND c.relkind = 'S'
),
-- Every right one of the three holds, as PostgreSQL itself answers whether it holds it: what the rest explains, and what is read back
held AS (
    SELECT s.oid AS subject, 'relation'::text AS kind, rr.oid AS object_id, rr.privilege, rr.relowner AS owner, rr.relkind AS object_kind,
        rr.relacl AS acl
    FROM subject s JOIN relation_right rr ON CASE
        WHEN rr.relkind = 'S' THEN has_sequence_privilege(s.oid, rr.oid, rr.privilege)
        WHEN rr.privilege IN ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES') THEN has_any_column_privilege(s.oid, rr.oid, rr.privilege)
        ELSE has_table_privilege(s.oid, rr.oid, rr.privilege) END
    UNION ALL
    SELECT s.oid, 'routine', p.oid, 'EXECUTE', p.proowner, p.prokind, p.proacl
    FROM subject s JOIN pg_proc p ON p.pronamespace IN (SELECT oid FROM scope_namespace) AND p.prosecdef AND p.prokind IN ('f', 'p')
        AND has_function_privilege(s.oid, p.oid, 'EXECUTE')
    UNION ALL
    SELECT s.oid, 'database', d.oid, 'TEMPORARY', d.datdba, 'd'::"char", d.datacl
    FROM subject s JOIN pg_database d ON d.datname = current_database() AND has_database_privilege(s.oid, d.oid, 'TEMPORARY')
),
-- The grants that give it: on the object, or on one of its columns, to the role itself, to PUBLIC or to another role it is a member of,
-- but for the object's owner's own (an owner keeps every right of its object, so (4)) and a protected role's (a membership, (2))
acl_entry AS (
    SELECT h.subject, h.kind, h.object_id, h.privilege, NULL::name AS column_name, a.grantee, a.grantor,
        CASE WHEN h.kind = 'routine' THEN h.object_id::regprocedure::text WHEN h.kind = 'database' THEN quote_ident(current_database())
            ELSE h.object_id::regclass::text END AS object,
        CASE h.kind WHEN 'routine' THEN CASE WHEN h.object_kind = 'p' THEN 'PROCEDURE ' ELSE 'FUNCTION ' END || h.object_id::regprocedure::text
            WHEN 'database' THEN 'DATABASE ' || quote_ident(current_database())
            ELSE CASE WHEN h.object_kind = 'S' THEN 'SEQUENCE ' ELSE 'TABLE ' END || h.object_id::regclass::text END AS target
    FROM held h CROSS JOIN LATERAL aclexplode(coalesce(h.acl, acldefault(CASE h.kind WHEN 'routine' THEN 'f' WHEN 'database' THEN 'd'
        ELSE CASE WHEN h.object_kind = 'S' THEN 's' ELSE 'r' END END::"char", h.owner))) a
    WHERE a.privilege_type = h.privilege AND a.grantee <> h.owner
    UNION ALL
    SELECT h.subject, h.kind, h.object_id, h.privilege, att.attname, a.grantee, a.grantor, h.object_id::regclass::text,
        'TABLE ' || h.object_id::regclass::text
    FROM held h JOIN pg_attribute att ON att.attrelid = h.object_id AND att.attnum > 0 AND NOT att.attisdropped AND att.attacl IS NOT NULL
        CROSS JOIN LATERAL aclexplode(att.attacl) a
    WHERE h.kind = 'relation' AND h.object_kind <> 'S' AND a.privilege_type = h.privilege AND a.grantee <> h.owner
),
explained AS (
    SELECT e.* FROM acl_entry e JOIN holder r ON r.subject = e.subject AND r.holder = e.grantee
    WHERE e.grantee = 0 OR e.grantee = e.subject OR e.grantee NOT IN (SELECT oid FROM protected)
),
-- The memberships to take away: every one of the anonymous account's (1), and each of registered's and unconfirmed's that makes it a
-- member of a barred role (2), directly or through other roles
membership AS (
    SELECT s.oid AS subject, m.roleid, m.member, m.grantor
    FROM subject s JOIN pg_auth_members m ON m.member = s.oid
    WHERE s.oid IN (SELECT oid FROM anonymous)
        OR EXISTS (SELECT 1 FROM barred p WHERE p.oid <> s.oid AND (m.roleid = p.oid OR pg_has_role(m.roleid, p.oid, 'MEMBER')))
),
-- The group roles (2): a role registered or unconfirmed is a member of, directly or through other roles, that is none of the three nor a
-- member of a barred role (that membership is cut instead), and each object it owns here, with whether securing hands it to jaaql by itself
group_role AS (
    SELECT DISTINCT s.oid AS subject, r.oid AS role
    FROM subject s JOIN pg_roles r ON r.oid <> s.oid AND pg_has_role(s.oid, r.oid, 'MEMBER')
    WHERE s.oid NOT IN (SELECT oid FROM anonymous) AND r.oid NOT IN (SELECT oid FROM subject) AND r.oid NOT IN (SELECT oid FROM barred)
        AND NOT EXISTS (SELECT 1 FROM barred b WHERE pg_has_role(r.oid, b.oid, 'MEMBER'))
),
handover AS (
    SELECT g.subject, g.role, o.target, o.automatic
    FROM group_role g CROSS JOIN LATERAL (
        SELECT CASE c.relkind WHEN 'S' THEN 'SEQUENCE ' WHEN 'v' THEN 'VIEW ' WHEN 'm' THEN 'MATERIALIZED VIEW ' WHEN 'f' THEN 'FOREIGN TABLE '
                WHEN 'c' THEN 'TYPE ' ELSE 'TABLE ' END || c.oid::regclass::text AS target,
            c.relkind IN ('r', 'p', 'f', 'S', 'c') AND NOT EXISTS (SELECT 1 FROM pg_rewrite w WHERE w.ev_class = c.oid AND w.rulename <> '_RETURN')
                AS automatic
        FROM pg_class c
        WHERE c.relowner = g.role AND c.relnamespace IN (SELECT oid FROM scope_namespace) AND c.relkind NOT IN ('i', 'I', 't')
            AND NOT (c.relkind = 'S' AND EXISTS (SELECT 1 FROM pg_depend d WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                AND d.refclassid = 'pg_class'::regclass AND d.deptype IN ('a', 'i')))
        UNION ALL
        SELECT CASE p.prokind WHEN 'p' THEN 'PROCEDURE ' WHEN 'a' THEN 'AGGREGATE ' ELSE 'FUNCTION ' END || p.oid::regprocedure::text,
            NOT p.prosecdef
        FROM pg_proc p WHERE p.proowner = g.role AND p.pronamespace IN (SELECT oid FROM scope_namespace)
        UNION ALL
        SELECT 'SCHEMA ' || quote_ident(n.nspname), true
        FROM pg_namespace n WHERE n.nspowner = g.role AND n.oid IN (SELECT oid FROM scope_namespace)
    ) o
),
-- (5) Every grant on ended_session and securing_state, to any role but the table's owner, also column by column
jaaql_only AS (
    SELECT c.oid, NULL::name AS column_name, a.grantee, a.grantor, a.privilege_type
    FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
    WHERE c.relnamespace = 'public'::regnamespace AND c.relname IN ('ended_session', 'securing_state') AND c.relkind = 'r'
        AND a.grantee <> c.relowner
    UNION ALL
    SELECT c.oid, att.attname, a.grantee, a.grantor, a.privilege_type
    FROM pg_class c JOIN pg_attribute att ON att.attrelid = c.oid AND att.attnum > 0 AND NOT att.attisdropped AND att.attacl IS NOT NULL
        CROSS JOIN LATERAL aclexplode(att.attacl) a
    WHERE c.relnamespace = 'public'::regnamespace AND c.relname IN ('ended_session', 'securing_state') AND c.relkind = 'r'
        AND a.grantee <> c.relowner
),
owned AS (
    SELECT s.oid AS subject, 'TABLE ' || c.oid::regclass::text AS target, c.oid::regclass::text AS object
    FROM subject s JOIN pg_class c ON c.relowner = s.oid AND c.relnamespace IN (SELECT oid FROM scope_namespace)
        AND c.relkind IN ('r', 'p', 'v', 'm', 'f', 'S')
    UNION ALL
    SELECT s.oid, CASE WHEN p.prokind = 'p' THEN 'PROCEDURE ' ELSE 'FUNCTION ' END || p.oid::regprocedure::text, p.oid::regprocedure::text
    FROM subject s JOIN pg_proc p ON p.proowner = s.oid AND p.pronamespace IN (SELECT oid FROM scope_namespace)
    UNION ALL
    SELECT s.oid, 'SCHEMA ' || quote_ident(n.nspname), quote_ident(n.nspname)
    FROM subject s JOIN pg_namespace n ON n.nspowner = s.oid AND n.oid IN (SELECT oid FROM scope_namespace)
    UNION ALL
    SELECT s.oid, 'DATABASE ' || quote_ident(d.datname), quote_ident(d.datname)
    FROM subject s JOIN pg_database d ON d.datdba = s.oid AND d.datname = current_database()
),
finding AS (
    SELECT 'membership' AS kind, s.who, s.preference, quote_ident(pg_get_userbyid(m.member)) AS role, quote_ident(pg_get_userbyid(m.roleid))
        AS object, 'itself' AS via, 'MEMBER' AS privilege, pg_get_userbyid(m.grantor)::text AS grantor,
        'REVOKE ' || quote_ident(pg_get_userbyid(m.roleid)) || ' FROM ' || quote_ident(pg_get_userbyid(m.member)) || ' CASCADE' AS statement,
        true AS automatic, 1 AS sort
    FROM membership m JOIN subject s ON s.oid = m.subject
    UNION ALL
    -- (2) an object a group role owns here, handed to jaaql (as the superuser securing runs as), the membership kept
    SELECT 'handover', s.who, s.preference, quote_ident(pg_get_userbyid(h.role)), h.target, 'member', 'OWNER',
        CASE WHEN h.automatic THEN current_user::text END, 'ALTER ' || h.target || ' OWNER TO jaaql', h.automatic,
        CASE WHEN h.automatic THEN 1 ELSE 3 END
    FROM handover h JOIN subject s ON s.oid = h.subject
    UNION ALL
    SELECT 'right', s.who, s.preference, CASE WHEN e.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(e.grantee)) END,
        e.object || coalesce('.' || quote_ident(e.column_name), ''),
        CASE WHEN e.grantee = 0 THEN 'public' WHEN e.grantee = e.subject THEN 'itself' ELSE 'member' END, e.privilege,
        pg_get_userbyid(e.grantor)::text,
        'REVOKE ' || e.privilege || coalesce(' (' || quote_ident(e.column_name) || ')', '') || ' ON ' || e.target || ' FROM ' ||
            CASE WHEN e.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(e.grantee)) END || ' CASCADE',
        true, 2
    FROM explained e JOIN subject s ON s.oid = e.subject
    UNION ALL
    -- (5) whoever holds it
    SELECT 'right', CASE WHEN j.grantee = 0 THEN 'PUBLIC (every role)' WHEN j.grantee IN (SELECT oid FROM anonymous) THEN 'the anonymous account'
            ELSE pg_get_userbyid(j.grantee)::text END, 4,
        CASE WHEN j.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(j.grantee)) END,
        j.oid::regclass::text || coalesce('.' || quote_ident(j.column_name), ''), 'itself', j.privilege_type, pg_get_userbyid(j.grantor)::text,
        'REVOKE ' || j.privilege_type || coalesce(' (' || quote_ident(j.column_name) || ')', '') || ' ON TABLE ' || j.oid::regclass::text ||
            ' FROM ' || CASE WHEN j.grantee = 0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(j.grantee)) END || ' CASCADE',
        true, 2
    FROM jaaql_only j
    UNION ALL
    SELECT 'owner', s.who, s.preference, quote_ident(s.rolname), o.target, 'itself', 'OWNER', NULL,
        'ALTER ' || o.target || ' OWNER TO jaaql', false, 3
    FROM owned o JOIN subject s ON s.oid = o.subject
    UNION ALL
    SELECT 'owner', s.who, s.preference, quote_ident(s.rolname), quote_ident(s.rolname), 'itself', 'SUPERUSER', NULL,
        'ALTER ROLE ' || quote_ident(s.rolname) || ' NOSUPERUSER', false, 3
    FROM subject s WHERE s.rolsuper
    UNION ALL
    -- A right held that nothing above explains: read back all the same, so the box stays closed and the log names it
    SELECT 'right', s.who, s.preference, quote_ident(s.rolname),
        CASE WHEN h.kind = 'routine' THEN h.object_id::regprocedure::text WHEN h.kind = 'database' THEN quote_ident(current_database())
            ELSE h.object_id::regclass::text END, NULL, h.privilege, NULL, NULL, false, 4
    FROM held h JOIN subject s ON s.oid = h.subject
    WHERE NOT s.rolsuper AND h.owner <> s.oid
        AND NOT EXISTS (SELECT 1 FROM explained e WHERE e.subject = h.subject AND e.kind = h.kind AND e.object_id = h.object_id
            AND e.privilege = h.privilege)
        AND NOT EXISTS (SELECT 1 FROM membership m WHERE m.subject = h.subject)
        AND NOT EXISTS (SELECT 1 FROM handover x WHERE x.subject = h.subject)
)
SELECT DISTINCT ON (sort, statement, grantor, object, privilege) kind, who, role, via, object, privilege, grantor, statement, automatic, sort
FROM finding
ORDER BY sort, statement, grantor, object, privilege, preference
