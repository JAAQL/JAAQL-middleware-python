"""
What the anonymous account may do: exactly what the application's public frames do, and nothing else.

The anonymous account is the log-in BATON's public frames send (PUBLIC_CREDENTIALS in BATON.jaaql.ts), and the container's nginx turns any
POST /api/oauth/cookie from outside the box into it, so whoever reaches the site holds a session of it. What its public frames run is written
by the BATON microcompiler into the application's compiled query cache, queries.json, beside the queries themselves:

    "public": {"files": [<the queries keys a public frame runs: its own file and the abstract frames it extends>],
               "procedures": [<the procedures and security events a public frame calls>]}

A queries.json without that key comes from a microcompiler that does not say, and the anonymous account is then refused everything.

JAAQL holds the anonymous account to it twice. Every route that runs SQL or a procedure for a session refuses it what is not a public frame's
(PublicFrames below, used by the model's routes). And in the application's database the account's own role has no role registered, which
every person's role has, but only SELECT on the relations its public frames' queries name and EXECUTE on the functions they call and the
procedures they call, never more than registered itself may (grant_public_frames below, applied at every boot and whenever queries.json is
loaded again).
"""
import re
import traceback

from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.exceptions.http_status_exception import client_fault
from jaaql.interpreter.interpret_jaaql import tokenize_statement, REGEX_query_argument, REGEX_enc_query_argument, _scan_encrypted_literals

KEY__public = "public"
KEY__public_files = "files"
KEY__public_procedures = "procedures"
KEY__queries = "queries"

ROLE__registered = "registered"

ERR__anonymous_query_refused = "The anonymous account may run only the queries of the application's public frames, not %s"
ERR__anonymous_sql_refused = "The anonymous account may send only the queries of the application's public frames"
ERR__anonymous_procedure_refused = "The anonymous account may call only the procedures the application's public frames call, not %s"
ERR__anonymous_route_refused = "The anonymous account may not %s"

# Serialises the application of the grants across workers and boots: every worker loads queries.json again on a cache flush
LOCK__public_frames = 4830201

SCHEMA__public = "public"


def same_sql(text: str) -> str:
    # The text a query is compared by: each line without the indentation around it, and without blank lines or a closing semicolon. The
    # browser of a development site sends a frame's query as the frame's script holds it, each line indented again, where queries.json holds
    # it trimmed. The lines stay lines: joining them would make a line comment swallow the line after it
    lines = [line.strip() for line in text.strip().splitlines()]
    joined = "\n".join(line for line in lines if line)
    while joined.endswith(";"):
        joined = joined[:-1].rstrip()
    return joined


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
        queries = query_caches.get(KEY__queries)
        queries = queries if isinstance(queries, dict) else {}
        self.queries = [query for key in sorted(self.files) for query in (queries.get(key) or []) if isinstance(query, str)]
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


QUERY__parameter_types = "SELECT parameter_types::text[] FROM pg_prepared_statements WHERE name = 'jaaql_public_frame_query'"

# What the temporary views depend on, read from pg_depend through their rewrite rules: the relations they name themselves, and the functions
# they call, also inside the views they read (a function a view calls is executed with the reader's rights, the relations it reads with the
# view owner's)
QUERY__dependencies = """
WITH RECURSIVE named AS (
	SELECT c.oid FROM pg_class c WHERE c.relnamespace = pg_my_temp_schema() AND c.relname LIKE 'jaaql\\_public\\_frame\\_%'
), reached(classid, objid, through_view, depth) AS (
	SELECT d.refclassid, d.refobjid, false, 0
	FROM pg_rewrite r JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid
	WHERE r.ev_class IN (SELECT oid FROM named) AND d.refobjid NOT IN (SELECT oid FROM named)
	UNION
	SELECT d.refclassid, d.refobjid, true, reached.depth + 1
	FROM reached
	JOIN pg_class v ON reached.classid = 'pg_class'::regclass AND v.oid = reached.objid AND v.relkind IN ('v', 'm')
	JOIN pg_rewrite r ON r.ev_class = v.oid
	JOIN pg_depend d ON d.classid = 'pg_rewrite'::regclass AND d.objid = r.oid AND d.refobjid <> v.oid
	WHERE reached.depth < 32
)
SELECT DISTINCT 'relation', c.oid::regclass::text, n.nspname
FROM reached JOIN pg_class c ON reached.classid = 'pg_class'::regclass AND c.oid = reached.objid JOIN pg_namespace n ON n.oid = c.relnamespace
WHERE NOT reached.through_view AND c.relkind IN ('r', 'v', 'm', 'f', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
	AND n.oid <> pg_my_temp_schema()
UNION
SELECT DISTINCT 'function', p.oid::regprocedure::text, n.nspname
FROM reached JOIN pg_proc p ON reached.classid = 'pg_proc'::regclass AND p.oid = reached.objid JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
"""

QUERY__procedures = """
SELECT p.oid::regprocedure::text, n.nspname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
WHERE p.proname = ANY(%s) AND n.nspname NOT IN ('pg_catalog', 'information_schema')
"""

QUERY__anonymous_schemas = """
SELECT n.nspname FROM pg_namespace n
WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg\\_%%'
	AND has_schema_privilege(%s, n.oid, 'USAGE')
"""


def grant_public_frames(cursor, anonymous_role: str, public_frames: PublicFrames, log=print) -> dict:
    """
    In the application database cursor is connected to, as a superuser and in a transaction the caller commits: takes from the anonymous
    account's role every right given to it directly, then gives it SELECT on each relation a public frame's query names and EXECUTE on each
    function such a query calls (also inside the views it reads) and on each procedure a public frame calls, each only where registered
    holds that right itself. Rights PUBLIC holds stay PUBLIC's. A query PostgreSQL cannot read into a view is left out and named in the log
    """
    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK__public_frames,))
    cursor.execute("SELECT to_regrole(%s) IS NOT NULL, to_regrole(%s) IS NOT NULL", (_quote_ident(anonymous_role), ROLE__registered))
    anonymous_exists, registered_exists = cursor.fetchone()
    if not anonymous_exists or not registered_exists:
        return {"relations": 0, "functions": 0, "failed": 0, "skipped": True}
    role = _quote_ident(anonymous_role)

    cursor.execute(QUERY__anonymous_schemas, (anonymous_role,))
    for (schema,) in cursor.fetchall():
        quoted = _quote_ident(schema)
        cursor.execute("REVOKE ALL ON ALL TABLES IN SCHEMA " + quoted + " FROM " + role)
        cursor.execute("REVOKE ALL ON ALL SEQUENCES IN SCHEMA " + quoted + " FROM " + role)
        cursor.execute("REVOKE ALL ON ALL FUNCTIONS IN SCHEMA " + quoted + " FROM " + role)
        if schema != SCHEMA__public:
            cursor.execute("REVOKE ALL ON SCHEMA " + quoted + " FROM " + role)

    failed = 0
    for index, query in enumerate(public_frames.queries):
        view = "pg_temp." + _quote_ident("jaaql_public_frame_%d" % index)
        cursor.execute("SAVEPOINT jaaql_public_frame_query")
        try:
            cursor.execute("CREATE TEMP VIEW " + view + " AS " + view_sql(query))
            cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_query")
            continue
        except Exception:
            cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_query")
        try:
            # Typed NULLs where a bare NULL leaves PostgreSQL without a type to choose (an overloaded function, an array): the types
            # PREPARE infers for the arguments, as it does when the query runs
            text, count = prepared_sql(query)
            cursor.execute("PREPARE jaaql_public_frame_query AS " + text)
            cursor.execute(QUERY__parameter_types)
            types = (cursor.fetchone() or [[]])[0] or []
            cursor.execute("DEALLOCATE jaaql_public_frame_query")
            typed = re.sub(r"\$(\d+)\b", lambda match: "NULL::" + types[int(match.group(1)) - 1] if int(match.group(1)) <= len(types)
                           else match.group(0), text) if count else text
            cursor.execute("CREATE TEMP VIEW " + view + " AS " + typed)
            cursor.execute("RELEASE SAVEPOINT jaaql_public_frame_query")
        except Exception as ex:
            cursor.execute("ROLLBACK TO SAVEPOINT jaaql_public_frame_query")
            failed += 1
            log("Public frames: query %d of the public frames could not be read for its rights and is left out (%s)" %
                (index, str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__))

    granted_relations, granted_functions, schemas = 0, 0, set()
    cursor.execute(QUERY__dependencies)
    dependencies = cursor.fetchall()
    cursor.execute(QUERY__procedures, (sorted(public_frames.procedures),))
    dependencies += [("function", signature, schema) for signature, schema in cursor.fetchall()]
    for kind, name, schema in sorted(set(dependencies)):
        if kind == "relation":
            cursor.execute("SELECT has_table_privilege(%s, %s::regclass, 'SELECT')", (ROLE__registered, name))
            if cursor.fetchone()[0]:
                cursor.execute("GRANT SELECT ON " + name + " TO " + role)
                granted_relations += 1
                schemas.add(schema)
        else:
            cursor.execute("SELECT has_function_privilege(%s, %s::regprocedure, 'EXECUTE')", (ROLE__registered, name))
            if cursor.fetchone()[0]:
                cursor.execute("GRANT EXECUTE ON FUNCTION " + name + " TO " + role)
                granted_functions += 1
                schemas.add(schema)
    for schema in sorted(schemas - {SCHEMA__public}):
        cursor.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", (ROLE__registered, schema))
        if cursor.fetchone()[0]:
            cursor.execute("GRANT USAGE ON SCHEMA " + _quote_ident(schema) + " TO " + role)
    cursor.execute("DISCARD TEMP")
    return {"relations": granted_relations, "functions": granted_functions, "failed": failed, "skipped": False}


def report_grant_failure(ex: Exception):
    # The grants are never in the way of serving: a failure leaves the account with what it had, which is never more than its public frames'
    traceback.print_exc()
    print("Public frames: the anonymous account's rights were not brought up to date (%s)" % ex)
