"""
What the anonymous account may do: exactly what the application's public frames do, and nothing else.

The anonymous account is the log-in BATON's public frames send (PUBLIC_CREDENTIALS in BATON.jaaql.ts), and the container's nginx turns any
POST /api/oauth/cookie from outside the box into it, so whoever reaches the site holds a session of it. What its public frames run is written
by the BATON microcompiler into the application's compiled query cache, queries.json, beside the queries themselves:

    "public": {"files": [<the queries keys a public frame runs: its own file and the abstract frames it extends>],
               "procedures": [<the procedures a public frame calls through /call-proc>],
               "security_events": [{"name": <a security event a public frame starts>, "type": <its type, C>}, ...]}

A queries.json without that key comes from a microcompiler that does not say, and the anonymous account is then refused everything; one
without "security_events" (BATON 1.20.48 named the events among the procedures, without their type) starts no security event.

JAAQL holds the anonymous account to it twice. Every route that runs SQL or a procedure for a session refuses it what is not a public frame's
(PublicFrames below, used by the model's routes). And in the application's database the account's own role has no role registered, which
every person's role has, but only SELECT on the relations its public frames' queries name, EXECUTE on the functions they call and on the one
function /call-proc runs for each procedure they call, and what the templates it may e-mail and the sign-ups it may start read and run, never
more than registered itself may (grant_public_frames below, applied at every boot and whenever queries.json is loaded again). PostgreSQL
reads each query into a view built as registered, one statement only, so nothing in queries.json ever runs as the superuser that grants.
"""
import re
import traceback

from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.exceptions.http_status_exception import client_fault
from jaaql.interpreter.interpret_jaaql import tokenize_statement, REGEX_query_argument, REGEX_enc_query_argument, _scan_encrypted_literals

KEY__public = "public"
KEY__public_files = "files"
KEY__public_procedures = "procedures"
KEY__public_security_events = "security_events"
KEY__public_security_event_name = "name"
KEY__public_security_event_type = "type"
KEY__queries = "queries"
# The one type of security event the anonymous account may ever start: a create (C, a sign-up). Never a reset (R) or a delete (D)
SECURITY_EVENT__anonymous_type = "C"

ROLE__registered = "registered"

ERR__anonymous_query_refused = "The anonymous account may run only the queries of the application's public frames, not %s"
ERR__anonymous_sql_refused = "The anonymous account may send only the queries of the application's public frames"
ERR__anonymous_procedure_refused = "The anonymous account may call only the procedures the application's public frames call, not %s"
ERR__anonymous_route_refused = "The anonymous account may not %s"

# Serialises the application of the grants across workers and boots: every worker loads queries.json again on a cache flush
LOCK__public_frames = 4830201

SCHEMA__public = "public"


_LINE_BREAK = re.compile(r"\r\n|\r")
_AROUND_LINE_BREAKS = re.compile(r"[ \t]*\n[ \t]*")
_BLANK_LINES = re.compile(r"\n{2,}")
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z\u0080-\uffff_][A-Za-z\u0080-\uffff_0-9]*)?\$")


def _identifier_character(character: str) -> bool:
    return character.isalnum() or character in "_$" or ord(character) >= 0x80


def sql_segments(text: str) -> list:
    """
    The text cut, as PostgreSQL's lexer cuts it (standard_conforming_strings on), into its literals, where every character counts ('...' with
    '' inside, E'...' with backslash escapes too, "..." identifiers, $tag$...$tag$), and the code around them, comments included: a "--"
    comment ends only at a line feed or carriage return, a "/*" comment at its matching "*/", and no quote inside a comment starts a literal.
    Returns [(is_literal, text), ...] in order; an unterminated literal runs to the end
    """
    segments, code_start, i, n = [], 0, 0, len(text)
    while i < n:
        character = text[i]
        if text.startswith("--", i):
            while i < n and text[i] not in "\r\n":
                i += 1
            continue
        if text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            continue
        end = None
        if character in "'\"":
            escapes = character == "'" and i > 0 and text[i - 1] in "eE" and (i < 2 or not _identifier_character(text[i - 2]))
            j = i + 1
            while j < n:
                if escapes and text[j] == "\\":
                    j += 2
                elif text[j] == character:
                    if text.startswith(character * 2, j):
                        j += 2
                    else:
                        break
                else:
                    j += 1
            end = min(j + 1, n)
        elif character == "$" and not (i > 0 and _identifier_character(text[i - 1])):
            tag = _DOLLAR_QUOTE.match(text, i)
            if tag:
                closing = text.find(tag.group(0), tag.end())
                end = n if closing < 0 else closing + len(tag.group(0))
        if end is None:
            i += 1
            continue
        if code_start < i:
            segments.append((False, text[code_start:i]))
        segments.append((True, text[i:end]))
        code_start = i = end
    if code_start < n:
        segments.append((False, text[code_start:]))
    return segments


def same_sql(text: str) -> str:
    """
    The text a query is compared by. The browser of a development site sends a frame's query as the frame's script holds it, each line indented
    again and with the script's line endings, where queries.json holds it trimmed. So outside its literals each line break is a line feed, the
    spaces and tabs around one go, and so do blank lines, the text's own leading and trailing white space and a closing semicolon. Only line
    feeds and carriage returns count as line breaks, as for PostgreSQL, which ends a "--" comment at them alone, and nothing inside a literal
    or a quoted identifier is touched: a text that compares equal is the same statement to PostgreSQL
    """
    segments = [(literal, part if literal else _BLANK_LINES.sub("\n", _AROUND_LINE_BREAKS.sub("\n", _LINE_BREAK.sub("\n", part))))
                for literal, part in sql_segments(text)]
    if segments and not segments[0][0]:
        segments[0] = (False, segments[0][1].lstrip(" \t\n"))
    while segments and not segments[-1][0]:
        trimmed = segments[-1][1].rstrip(" \t\n")
        while trimmed.endswith(";"):
            trimmed = trimmed[:-1].rstrip(" \t\n")
        if trimmed:
            segments[-1] = (False, trimmed)
            break
        segments.pop()
    return "".join(part for _, part in segments)


def anonymous_refused(message: str):
    # The client's: a request the anonymous account may not make, answered 403 and never reported as JAAQL's own error
    return client_fault(RequestForbidden(message))


class PublicFrames:
    def __init__(self, query_caches: dict | None):
        query_caches = query_caches if isinstance(query_caches, dict) else {}
        public = query_caches.get(KEY__public)
        self.written = isinstance(public, dict)
        public = public if self.written else {}
        files = public.get(KEY__public_files)
        procedures = public.get(KEY__public_procedures)
        self.files = frozenset(item for item in (files if isinstance(files, list) else []) if isinstance(item, str))
        self.procedures = frozenset(item for item in (procedures if isinstance(procedures, list) else []) if isinstance(item, str))
        # (name, type) of each security event a public frame starts, as BATON 1.20.50 and later write it; a manifest without the key (BATON
        # 1.20.48 named events among the procedures, without their type) starts none
        events = public.get(KEY__public_security_events)
        self.security_events = frozenset((event[KEY__public_security_event_name], event[KEY__public_security_event_type])
                                         for event in (events if isinstance(events, list) else []) if isinstance(event, dict)
                                         and isinstance(event.get(KEY__public_security_event_name), str)
                                         and isinstance(event.get(KEY__public_security_event_type), str))
        queries = query_caches.get(KEY__queries)
        queries = queries if isinstance(queries, dict) else {}
        # Each public query, and beside it its reference as /execute names it ("<file>:<index>"), which the log names it by
        public = [(key + ":" + str(index), query) for key in sorted(self.files) for index, query in enumerate(queries.get(key) or [])
                  if isinstance(query, str)]
        self.references = [reference for reference, _ in public]
        self.queries = [query for _, query in public]
        self.texts = frozenset(same_sql(query) for query in self.queries)

    def check_reference(self, reference: str):
        # A compiled query as /execute names it, "<file>:<index>"
        if reference.split(":")[0] not in self.files:
            raise anonymous_refused(ERR__anonymous_query_refused % reference)

    def check_sql(self, text):
        if not isinstance(text, str) or same_sql(text) not in self.texts:
            raise anonymous_refused(ERR__anonymous_sql_refused)

    def check_procedure(self, name):
        if not isinstance(name, str) or name not in self.procedures:
            raise anonymous_refused(ERR__anonymous_procedure_refused % name)


def view_sql(query: str) -> str:
    # The query with each argument (:name, the encrypted #name) and each encrypted literal (#'...') replaced by NULL, found by the scan that
    # finds them when the query runs, so that PostgreSQL can parse it into a view whose dependencies name what the query reads
    literals, _ = tokenize_statement(query, REGEX_query_argument)
    query = "NULL".join(literals)
    literals, _ = tokenize_statement(query, REGEX_enc_query_argument)
    query = "NULL".join(literals)
    literals, _ = _scan_encrypted_literals(query)
    return _without_closing_semicolon("NULL".join(literals))


def prepared_sql(query: str) -> tuple:
    # The query with its arguments as $1, $2... (one number per name) for PREPARE, which infers their types, and its parts around them
    numbers = {}
    parts = []
    for sigil, regex in ((":", REGEX_query_argument), ("#", REGEX_enc_query_argument)):
        literals, names = tokenize_statement(query, regex)
        rebuilt = literals[0]
        for name, literal in zip(names, literals[1:]):
            key = sigil + name
            numbers.setdefault(key, len(numbers) + 1)
            rebuilt += "$" + str(numbers[key]) + literal
        query = rebuilt
    literals, _ = _scan_encrypted_literals(query)
    return _without_closing_semicolon("NULL".join(literals)), len(numbers)


def _without_closing_semicolon(query: str) -> str:
    query = query.strip()
    while query.endswith(";"):
        query = query[:-1].rstrip()
    return query


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


PREPARED__prefix = "jaaql_public_frame_query_"
QUERY__parameter_types = "SELECT parameter_types::text[] FROM pg_prepared_statements WHERE name = %s"
# Those an earlier run left on this pooled connection (before this version every query's had the one name jaaql_public_frame_query)
QUERY__left_prepared = "SELECT name FROM pg_prepared_statements WHERE name LIKE 'jaaql\\_public\\_frame\\_query%'"

# What the temporary views depend on, read from pg_depend: the relations they name themselves and the functions they call (how 'named', depth
# 0, for which the anonymous account also needs USAGE on their schema); what the views they read call ('view': a function a view calls is
# executed with the reader's rights, the relations it reads with the view owner's, so only the functions); and what a SECURITY INVOKER function
# they reach uses ('function': its relations are read and its functions run with the reader's rights). PostgreSQL records what a function
# uses only for a body written with BEGIN ATOMIC (LANGUAGE sql, prosqlbody). A LANGUAGE sql body kept as text (AS $$...$$) JAAQL has
# PostgreSQL read as the body of a temporary function written with BEGIN ATOMIC (_read_sql_bodies), whose uses count as the function's; any
# other body (PL/pgSQL or any other language, dynamic SQL) nothing reads, and QUERY__unreadable_functions names it. origin: the temporary
# view, jaaql_public_frame_<index of the query>
QUERY__reached = """
WITH RECURSIVE named AS (
	SELECT c.oid FROM pg_class c WHERE c.relnamespace = pg_my_temp_schema() AND c.relname LIKE 'jaaql\\_public\\_frame\\_%'
), uses(classid, objid, refclassid, refobjid, how) AS (
	SELECT 'pg_class'::regclass::oid, v.oid, d.refclassid, d.refobjid, 'view'
	FROM pg_class v JOIN pg_rewrite r ON r.ev_class = v.oid
	JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid AND d.refobjid <> v.oid
	WHERE v.relkind IN ('v', 'm')
	UNION ALL
	SELECT 'pg_proc'::regclass::oid, f.oid, d.refclassid, d.refobjid, 'function'
	FROM pg_proc f JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = f.oid AND d.refobjid <> f.oid
		AND d.refclassid IN ('pg_class'::regclass, 'pg_proc'::regclass)
	WHERE NOT f.prosecdef
	UNION ALL
	SELECT 'pg_proc'::regclass::oid, f.oid, d.refclassid, d.refobjid, 'function'
	FROM pg_proc f JOIN pg_proc t ON t.pronamespace = pg_my_temp_schema() AND t.proname = 'jaaql_public_frame_body_' || f.oid::text
	JOIN pg_depend d ON d.classid = 'pg_proc'::regclass AND d.objid = t.oid AND d.refobjid <> t.oid AND d.refobjid <> f.oid
		AND d.refclassid IN ('pg_class'::regclass, 'pg_proc'::regclass)
	WHERE NOT f.prosecdef
), reached(classid, objid, how, depth, origin) AS (
	SELECT d.refclassid, d.refobjid, 'named'::text, 0, r.ev_class
	FROM pg_rewrite r JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid
	WHERE r.ev_class IN (SELECT oid FROM named) AND d.refobjid NOT IN (SELECT oid FROM named)
	UNION
	SELECT u.refclassid, u.refobjid, u.how, reached.depth + 1, reached.origin
	FROM reached JOIN uses u ON u.classid = reached.classid AND u.objid = reached.objid
	WHERE reached.depth < 32
)
"""
QUERY__dependencies = QUERY__reached + """
SELECT DISTINCT 'relation', c.oid::regclass::text, n.nspname, bool_or(reached.how = 'named') OVER (PARTITION BY c.oid)
FROM reached JOIN pg_class c ON reached.classid = 'pg_class'::regclass AND c.oid = reached.objid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE reached.how IN ('named', 'function') AND c.relkind IN ('r', 'v', 'm', 'f', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
	AND n.oid <> pg_my_temp_schema()
UNION
SELECT DISTINCT 'function', p.oid::regprocedure::text, n.nspname, bool_or(reached.how = 'named') OVER (PARTITION BY p.oid)
FROM reached JOIN pg_proc p ON reached.classid = 'pg_proc'::regclass AND p.oid = reached.objid JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.oid <> pg_my_temp_schema()
"""
# The SECURITY INVOKER LANGUAGE sql functions a query reaches whose body is kept as text and has not been read yet (_read_sql_bodies): the
# function, its arguments and result as CREATE FUNCTION takes them, its body, and whether it sets its own search_path, which the body is then
# read with when it runs
QUERY__text_bodies = QUERY__reached + """
SELECT DISTINCT p.oid, pg_get_function_arguments(p.oid), pg_get_function_result(p.oid), p.prosrc,
	EXISTS (SELECT 1 FROM unnest(p.proconfig) c WHERE c LIKE 'search\\_path=%')
FROM reached JOIN pg_proc p ON reached.classid = 'pg_proc'::regclass AND p.oid = reached.objid JOIN pg_namespace n ON n.oid = p.pronamespace
JOIN pg_language l ON l.oid = p.prolang
WHERE NOT p.prosecdef AND p.prosqlbody IS NULL AND l.lanname = 'sql' AND p.prokind = 'f'
	AND n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.oid <> pg_my_temp_schema()
	AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass AND e.objid = p.oid AND e.deptype = 'e')
	AND NOT EXISTS (SELECT 1 FROM pg_proc t WHERE t.pronamespace = pg_my_temp_schema() AND t.proname = 'jaaql_public_frame_body_' || p.oid::text)
"""
# The SECURITY INVOKER functions a query reaches whose body PostgreSQL keeps as text, so that what they read is not known: neither PostgreSQL's
# own (pg_catalog, information_schema), an extension's, nor one written in C or built in (internal), which reads no table of the application.
# The query's temporary view, the function and its language
QUERY__unreadable_functions = QUERY__reached + """
SELECT DISTINCT o.relname::text, p.oid::regprocedure::text, l.lanname::text
FROM reached JOIN pg_proc p ON reached.classid = 'pg_proc'::regclass AND p.oid = reached.objid JOIN pg_namespace n ON n.oid = p.pronamespace
JOIN pg_language l ON l.oid = p.prolang JOIN pg_class o ON o.oid = reached.origin
WHERE NOT p.prosecdef AND p.prosqlbody IS NULL AND l.lanname NOT IN ('c', 'internal') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
	AND n.oid <> pg_my_temp_schema()
	AND NOT EXISTS (SELECT 1 FROM pg_depend e WHERE e.classid = 'pg_proc'::regclass AND e.objid = p.oid AND e.deptype = 'e')
	AND NOT EXISTS (SELECT 1 FROM pg_proc t WHERE t.pronamespace = pg_my_temp_schema() AND t.proname = 'jaaql_public_frame_body_' || p.oid::text)
ORDER BY 1, 2
"""
LINE__unreadable = ("Public frames: public query %s calls %s, whose body (LANGUAGE %s) JAAQL cannot read, so it cannot tell which "
                    "tables and views it reads and gives the anonymous account none of them: if it reads one, a visitor of that public page is "
                    "refused with \"permission denied\". Write it with BEGIN ATOMIC (LANGUAGE sql), so that JAAQL gives what it reads, or "
                    "make it SECURITY DEFINER, so that it reads with its owner's rights")

# The functions /call-proc would run for these names: SELECT * FROM "<name>"(...) resolves an unqualified name through the search path, so
# only the functions (prokind f: a PROCEDURE cannot be called by SELECT) of that name in the schemas on it, read as registered sees them
QUERY__procedures = """
SELECT p.proname::text, p.oid::regprocedure::text, n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.proname = ANY(%s) AND p.prokind = 'f' AND n.nspname = ANY(%s)
"""
LINE__overloaded = ("Public frames: %s has %d functions of that name on the search path (%s), so none is granted and the anonymous account may "
                    "not call it: a public procedure must have one")

# Every right given to the role directly in this database, with who gave it: tables, views and sequences (with their columns), functions and
# procedures, schemas, types, large objects and the database itself, in every schema, also those the role cannot use
QUERY__direct_rights = """
SELECT 'TABLE', c.oid::regclass::text, a.grantor::regrole::text FROM pg_class c
	CROSS JOIN LATERAL aclexplode(c.relacl) a WHERE c.relkind <> 'S' AND a.grantee = %(role)s::regrole
UNION SELECT 'TABLE', c.oid::regclass::text, a.grantor::regrole::text FROM pg_attribute t JOIN pg_class c ON c.oid = t.attrelid
	CROSS JOIN LATERAL aclexplode(t.attacl) a WHERE a.grantee = %(role)s::regrole
UNION SELECT 'SEQUENCE', c.oid::regclass::text, a.grantor::regrole::text FROM pg_class c
	CROSS JOIN LATERAL aclexplode(c.relacl) a WHERE c.relkind = 'S' AND a.grantee = %(role)s::regrole
UNION SELECT 'ROUTINE', p.oid::regprocedure::text, a.grantor::regrole::text FROM pg_proc p
	CROSS JOIN LATERAL aclexplode(p.proacl) a WHERE a.grantee = %(role)s::regrole
UNION SELECT 'SCHEMA', quote_ident(n.nspname), a.grantor::regrole::text FROM pg_namespace n
	CROSS JOIN LATERAL aclexplode(n.nspacl) a WHERE a.grantee = %(role)s::regrole
UNION SELECT CASE WHEN t.typtype = 'd' THEN 'DOMAIN' ELSE 'TYPE' END, t.oid::regtype::text, a.grantor::regrole::text FROM pg_type t
	CROSS JOIN LATERAL aclexplode(t.typacl) a WHERE a.grantee = %(role)s::regrole
UNION SELECT 'LARGE OBJECT', l.oid::text, a.grantor::regrole::text FROM pg_largeobject_metadata l
	CROSS JOIN LATERAL aclexplode(l.lomacl) a WHERE a.grantee = %(role)s::regrole
UNION SELECT 'DATABASE', quote_ident(d.datname), a.grantor::regrole::text FROM pg_database d
	CROSS JOIN LATERAL aclexplode(d.datacl) a WHERE d.datname = current_database() AND a.grantee = %(role)s::regrole
ORDER BY 1, 2, 3
"""

GRANT__lock_timeout = "10s"


def _one_statement(cursor, sql: str):
    # Through the extended query protocol, which runs one statement and refuses a text holding more ("cannot insert multiple commands into a
    # prepared statement"): psycopg sends a text with no parameters by the simple protocol, which runs every statement in it, unless the
    # result is asked for in binary
    cursor.execute(sql, binary=True)


def revoke_public_frames(cursor, anonymous_role: str, log=print) -> int:
    """
    Takes from the anonymous account's role every right given to it directly in this database, whoever gave it, as a superuser: what is left
    is what PUBLIC holds. Only where it holds one, so no other ACL is rewritten. A right is revoked as the role that gave it, as only the
    giver's own grant goes (REVOKE's GRANTED BY takes only the current role); one that cannot be is logged. Returns how many were taken.
    Names and grantors come quoted from the catalogs (regclass, regprocedure, regtype, regrole, quote_ident)
    """
    cursor.execute(QUERY__direct_rights, {"role": _quote_ident(anonymous_role)})
    rights = cursor.fetchall()
    role = _quote_ident(anonymous_role)
    revoked = 0
    for kind, name, grantor in rights:
        cursor.execute("SAVEPOINT jaaql_public_frame_revoke")
        try:
            cursor.execute("SET ROLE " + grantor)
            cursor.execute("REVOKE ALL ON " + kind + " " + name + " FROM " + role + " CASCADE")
            cursor.execute("RESET ROLE")
            cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_revoke")
            revoked += 1
        except Exception as ex:
            cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_revoke")
            log("Public frames: what %s gave the anonymous account on %s %s could not be taken back (%s)" % (grantor, kind.lower(), name,
                                                                                                             _first_line(ex)))
    return revoked


def revoke_only(cursor, anonymous_role: str) -> dict:
    # In a database of no loaded application, or where the grants failed: the role is left with nothing of its own
    cursor.execute("SET LOCAL lock_timeout = '" + GRANT__lock_timeout + "'")
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK__public_frames,))
    cursor.execute("SELECT to_regrole(%s) IS NOT NULL", (_quote_ident(anonymous_role),))
    if not cursor.fetchone()[0]:
        return {"relations": 0, "functions": 0, "failed": 0, "skipped": True, "revoked": 0}
    return {"relations": 0, "functions": 0, "failed": 0, "skipped": False, "revoked": revoke_public_frames(cursor, anonymous_role)}


def grant_public_frames(cursor, anonymous_role: str, public_frames: PublicFrames, log=print, extra_queries: list = (),
                        procedures: list = (), still_current=None) -> dict:
    """
    In the application database cursor is connected to, as a superuser and in a transaction the caller commits: takes from the anonymous
    account's role every right given to it directly (revoke_public_frames), then gives it SELECT on each relation a public frame's query (or
    one of extra_queries, the data views of the templates that may be e-mailed anonymously) names and EXECUTE on each function such a query
    calls (also inside the views it reads), and EXECUTE on each function /call-proc would run for a procedure a public frame calls (or one of
    procedures, the database procedures of the security events they start), each only where registered holds that right itself, and USAGE on
    the schemas a query names or such a function lives in where registered has it and the role has not. Rights PUBLIC holds stay PUBLIC's.

    Each query is read by PostgreSQL into a temporary view built as registered, one statement only: a query that cannot be, or holds more
    than one statement, is left out and named in the log, and so is a grant that fails. still_current, when given, is asked once the lock is
    held: False leaves everything to the load of queries.json that made it so
    """
    cursor.execute("SET LOCAL lock_timeout = '" + GRANT__lock_timeout + "'")
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK__public_frames,))
    if still_current is not None and not still_current():
        return {"relations": 0, "functions": 0, "failed": 0, "skipped": True, "revoked": 0}
    cursor.execute("SELECT to_regrole(%s) IS NOT NULL, to_regrole(%s) IS NOT NULL", (_quote_ident(anonymous_role), ROLE__registered))
    anonymous_exists, registered_exists = cursor.fetchone()
    if not anonymous_exists:
        return {"relations": 0, "functions": 0, "failed": 0, "skipped": True, "revoked": 0}
    revoked = revoke_public_frames(cursor, anonymous_role, log)
    if not registered_exists:
        return {"relations": 0, "functions": 0, "failed": 0, "skipped": False, "revoked": revoked}
    role = _quote_ident(anonymous_role)

    cursor.execute(QUERY__left_prepared)
    for (name,) in cursor.fetchall():
        cursor.execute("DEALLOCATE " + _quote_ident(name))

    # The views are built as registered, so that a query can do no more than registered may while it is read, and registered may need to
    # create temporary objects for that here, which configure_database_for_use_with_jaaql gives only dba: given and taken back within this
    # transaction, which no other session sees
    cursor.execute("SELECT has_database_privilege(%s, current_database(), 'TEMPORARY'), quote_ident(current_database())", (ROLE__registered,))
    registered_has_temporary, database = cursor.fetchone()
    if not registered_has_temporary:
        cursor.execute("GRANT TEMPORARY ON DATABASE " + database + " TO " + ROLE__registered)
    cursor.execute("SET ROLE " + ROLE__registered)
    failed = 0
    queries = list(public_frames.queries) + list(extra_queries)
    try:
        cursor.execute("SELECT current_schemas(false)")
        search_path = cursor.fetchone()[0]
        for index, query in enumerate(queries):
            failed += 0 if _read_into_a_view(cursor, index, query, log) else 1
        _read_sql_bodies(cursor)
    finally:
        cursor.execute("RESET ROLE")

    # The functions whose body PostgreSQL does not read for what it uses, by the query that reaches them, in an operator's words
    cursor.execute(QUERY__unreadable_functions)
    unreadable = []
    for view, function, language in cursor.fetchall():
        index = int(view.rsplit("_", 1)[1])
        query = public_frames.references[index] if index < len(public_frames.references) else \
            "%s (the data view of an e-mail template the anonymous account may send)" % _first_line_of(queries[index])
        unreadable.append(LINE__unreadable % (query, function, language))
    for line in unreadable:
        log(line)

    granted_relations, granted_functions, schemas = 0, 0, set()
    cursor.execute(QUERY__dependencies)
    rows = cursor.fetchall()
    names = sorted(set(public_frames.procedures) | set(procedures))
    cursor.execute(QUERY__procedures, (names, search_path))
    found = {}
    for name, signature, schema in cursor.fetchall():
        found.setdefault(name, []).append((signature, schema))
    for name, functions in sorted(found.items()):
        # /call-proc picks among several functions of one name by the arguments the caller sends, so a name with more than one would let
        # the anonymous account run one no public frame calls: none of them is granted (and the route refuses the name, JAAQLModel.call_proc)
        if len(functions) > 1:
            log(LINE__overloaded % (name, len(functions), ", ".join(sorted(signature for signature, _ in functions))))
            continue
        rows += [("function", signature, schema, True) for signature, schema in functions]
    dependencies = {}
    for kind, name, schema, named in rows:
        dependencies[(kind, name)] = (schema, named or dependencies.get((kind, name), (schema, False))[1])
    for (kind, name), (schema, named) in sorted(dependencies.items()):
        if kind == "relation":
            cursor.execute("SELECT has_table_privilege(%s, %s::regclass, 'SELECT')", (ROLE__registered, name))
            grant = "GRANT SELECT ON " + name + " TO " + role
        else:
            cursor.execute("SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (ROLE__registered, name))
            grant = "GRANT EXECUTE ON FUNCTION " + name + " TO " + role
        if not cursor.fetchone()[0]:
            continue
        if not _granted(cursor, grant, log):
            failed += 1
            continue
        if kind == "relation":
            granted_relations += 1
        else:
            granted_functions += 1
        if named:
            schemas.add(schema)
    for schema in sorted(schemas):
        cursor.execute("SELECT has_schema_privilege(%s, %s, 'USAGE'), has_schema_privilege(%s, %s, 'USAGE')",
                       (ROLE__registered, schema, anonymous_role, schema))
        registered_may, anonymous_may = cursor.fetchone()
        if registered_may and not anonymous_may and not _granted(cursor, "GRANT USAGE ON SCHEMA " + _quote_ident(schema) + " TO " + role, log):
            failed += 1
    cursor.execute("DISCARD TEMP")
    if not registered_has_temporary:
        cursor.execute("REVOKE TEMPORARY ON DATABASE " + database + " FROM " + ROLE__registered)
    return {"relations": granted_relations, "functions": granted_functions, "failed": failed, "skipped": False, "revoked": revoked,
            "unreadable": len(unreadable)}


def _read_sql_bodies(cursor):
    """
    Each LANGUAGE sql function a query reaches whose body is kept as text, read by PostgreSQL as the body of a temporary function of the same
    arguments and result written with BEGIN ATOMIC (pg_temp.jaaql_public_frame_body_<its oid>), built as registered: PostgreSQL then records
    what the body uses, which QUERY__reached counts as the function's own, and the functions found in it are read the same way in turn. A
    body that cannot be read so (a statement BEGIN ATOMIC does not take, a name that cannot be resolved), or one read with a search_path of its
    own, is left: QUERY__unreadable_functions names it
    """
    tried = set()
    for _ in range(32):
        cursor.execute(QUERY__text_bodies)
        found = [row for row in cursor.fetchall() if row[0] not in tried]
        if not found:
            return
        for oid, arguments, result, body, own_search_path in found:
            tried.add(oid)
            body = _without_closing_semicolon(body or "")
            if own_search_path or not body:
                continue
            cursor.execute("SAVEPOINT jaaql_public_frame_body")
            try:
                _one_statement(cursor, "CREATE FUNCTION pg_temp.%s(%s) RETURNS %s LANGUAGE sql BEGIN ATOMIC %s; END" %
                               (_quote_ident("jaaql_public_frame_body_%d" % oid), arguments, result, body))
                cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_body")
            except Exception:
                cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_body")


def _first_line_of(query: str) -> str:
    return query.strip().splitlines()[0][:120] if query.strip() else query


def _read_into_a_view(cursor, index: int, query: str, log) -> bool:
    view = "pg_temp." + _quote_ident("jaaql_public_frame_%d" % index)
    cursor.execute("SAVEPOINT jaaql_public_frame_query")
    try:
        _one_statement(cursor, "CREATE TEMP VIEW " + view + " AS " + view_sql(query))
        cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_query")
        return True
    except Exception:
        cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_query")
    # Typed NULLs where a bare NULL leaves PostgreSQL without a type to choose (an overloaded function, an array): the types PREPARE infers
    # for the arguments, as it does when the query runs. PREPARE outlives a rollback, so the statement, named for this query alone, is
    # deallocated whatever happens
    name = PREPARED__prefix + str(index)
    prepared = False
    try:
        text, count = prepared_sql(query)
        _one_statement(cursor, "PREPARE " + _quote_ident(name) + " AS " + text)
        prepared = True
        cursor.execute(QUERY__parameter_types, (name,))
        types = (cursor.fetchone() or [[]])[0] or []
        typed = re.sub(r"\$(\d+)\b", lambda match: "NULL::" + types[int(match.group(1)) - 1] if int(match.group(1)) <= len(types)
                       else match.group(0), text) if count else text
        _one_statement(cursor, "CREATE TEMP VIEW " + view + " AS " + typed)
        cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_query")
        return True
    except Exception as ex:
        cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_query")
        log("Public frames: query %d of the public frames could not be read for its rights and is left out (%s)" % (index, _first_line(ex)))
        return False
    finally:
        if prepared:
            cursor.execute("DEALLOCATE " + _quote_ident(name))


def _granted(cursor, grant: str, log) -> bool:
    # One grant that fails (an object dropped meanwhile, a name PostgreSQL refuses) is logged and skipped, never the others' undoing
    cursor.execute("SAVEPOINT jaaql_public_frame_grant")
    try:
        cursor.execute(grant)
        cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_grant")
        return True
    except Exception as ex:
        cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_grant")
        log("Public frames: %s failed and is skipped (%s)" % (grant, _first_line(ex)))
        return False


def _first_line(ex: Exception) -> str:
    return str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__


def report_grant_failure(ex: Exception, database: str = None):
    # The grants are never in the way of serving: a database whose grants fail is left with nothing of the role's own (JAAQLModel), and the
    # routes hold the anonymous account to the public frames whatever the database grants
    traceback.print_exc()
    print("Public frames: the anonymous account's rights %swere not brought up to date (%s)" %
          ("in database %s " % database if database else "", _first_line(ex)))
