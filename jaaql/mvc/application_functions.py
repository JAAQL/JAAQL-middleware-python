"""
Which functions /call-proc calls, for whom.

/call-proc runs SELECT * FROM "<name>"(<argument> => :<argument>, ...) in the database the request resolves to, as the caller's role. Named
so, PostgreSQL looks the name up on the search path, its own catalog (pg_catalog) first, and takes any function the role may execute whose
arguments have names, or that has none. Up to JAAQL 5.3.39 that was any such function, for every account. A signed-in person with no special
role could, in an application's database:
- run any SQL text as themselves through pg_catalog's query_to_xml, query_to_xmlschema and ts_stat, past PREVENT_ARBITRARY_QUERIES, and so
  call set_config, pg_sleep for as long as they liked on a pooled connection, pg_notify, lo_from_bytea (a large object owned by their role)
  and pg_advisory_lock, whose session lock outlives the request on the pooled connection and blocks JAAQL's own lock of the same number;
- read every row of every table and view their role may read, whole, through database_to_xml, schema_to_xml and table_to_xml;
- write to the write-ahead log (pg_logical_emit_message), export snapshots and read the server's settings, control data, loaded modules,
  activity and locks;
- call the functions of the extensions in schema public: pgcrypto and plpgsql_check (configure_database_for_use_with_jaaql), unaccent and
  pg_trgm (every generated site's create_application_database.jqli), plpgsql_check's profiler and tracer switches among them.
(set_config and pg_sleep themselves have no argument names in PostgreSQL 18, so they were reached only through query_to_xml.)

Every procedure a site's pages call is the application's own: each name BATON sends (BS.callProcedure, and the _dbms.<table>.<verb>()
wrappers the DBMS package generates), on every site, is a function the site's generated SQL creates, unqualified, so in schema public of the
application's database. So jaaql, a superuser and dba call any function as before (jaaql_database_rights.keeps_every_right), and every other
account, a signed-in person and the anonymous account alike, calls only a function of schema public that no extension brings:
- the call names the schema, SELECT * FROM public."<name>"(...), so that PostgreSQL searches nowhere else (called_name);
- before anything runs, in the database the call resolves to, the name must be that of at least one such function and of none that an
  extension brings, which PostgreSQL could otherwise pick by the arguments (application_function_guard);
- every other name is answered as a procedure that does not exist (unknown_procedure), the same whether the name is unknown, PostgreSQL's own,
  an extension's or another schema's: the answer says nothing of which functions exist, and BATON's pages show it as they show an unknown
  procedure. So is a call PostgreSQL refuses itself, before the function runs (refused_at_the_call): one with arguments no such function
  takes (42883, which names the function and the arguments tried) or of a function the role may not execute (42501), on a box that keeps
  its queries to itself (PREVENT_ARBITRARY_QUERIES): a local build still shows PostgreSQL's own message to the developer, as it does to
  jaaql, a superuser and dba everywhere. A function's own refusal (its RAISE, or what it ran raising) has the function's context and is
  answered as before.
The anonymous account is held to the procedures its public frames call besides (jaaql/mvc/public_frames.py), and is refused such a name that
has more than one function, as PostgreSQL would pick among them by the arguments it sends.

The functions of schema public are the application's to guard: the generated ones check their control views themselves, whichever arguments
they are called with.
"""
from jaaql.db.db_utils import execute_supplied_statement_singleton
from jaaql.exceptions.http_status_exception import client_fault
from jaaql.exceptions.jaaql_interpretable_handled_errors import UnhandledProcedureError
from jaaql.mvc.public_frames import anonymous_refused, ERR__anonymous_procedure_refused

SCHEMA__application = "public"

ERR__procedure_unknown = "The application has no procedure %s"
SQLSTATE__undefined_function = "42883"
SQLSTATE__insufficient_privilege = "42501"
LINE__anonymous_overloaded = ("Public frames: the anonymous account may not call %s, which has %d functions of that name in database %s: a "
                              "public procedure must have one")

# The functions SELECT * FROM public."<name>"(...) can run (prokind f: an aggregate or window function cannot stand in FROM, a PROCEDURE
# needs CALL), and how many of them an extension brings
QUERY__application_functions = """SELECT count(*) FILTER (WHERE NOT f.from_extension) AS own,
    count(*) FILTER (WHERE f.from_extension) AS from_extensions
FROM (SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_depend d WHERE d.classid = 'pg_catalog.pg_proc'::pg_catalog.regclass AND d.objid = p.oid
            AND d.refclassid = 'pg_catalog.pg_extension'::pg_catalog.regclass AND d.deptype = 'e') AS from_extension
    FROM pg_catalog.pg_proc p
    WHERE p.proname = :name AND p.prokind = 'f' AND p.pronamespace = 'public'::pg_catalog.regnamespace) f"""


def called_name(name: str, keeps_every_right: bool) -> str:
    # The name as the call's SQL names it: on the search path for jaaql, a superuser and dba, as before; in schema public for everyone else.
    # The name has passed REGEX__dmbs_procedure_name, which admits no double quote
    return ('"%s"' if keeps_every_right else SCHEMA__application + '."%s"') % name


def unknown_procedure(name: str, described: str):
    # What a call of a name with no function it may call answers: an unknown procedure's error, as PostgreSQL's undefined_function, the
    # client's (422), never JAAQL's server error. described is the name as the request's errors quote it
    message = ERR__procedure_unknown % described
    return client_fault(UnhandledProcedureError(message=message, descriptor={
        "class": SQLSTATE__undefined_function[0:2], "constraint_name": None, "context": None, "datatype_name": None, "message_detail": None,
        "message_primary": message, "message_hint": None, "schema_name": None, "severity": "ERROR", "sqlstate": SQLSTATE__undefined_function
    }))


def refused_at_the_call(ex) -> bool:
    """
    Whether PostgreSQL refused a /call-proc's call itself: no function of the name takes the arguments sent (42883), or the role may not
    execute it (42501), raised where the call is made and so with no context of a function that ran, which a function's own refusal has
    """
    descriptor = getattr(ex, "descriptor", None)
    return isinstance(descriptor, dict) and descriptor.get("context") is None and \
        descriptor.get("sqlstate") in (SQLSTATE__undefined_function, SQLSTATE__insufficient_privilege)


def application_function_guard(guard, super_interface, name: str, described: str, anonymous: bool):
    """
    The database guard of a /call-proc by an account that does not keep every right (db_utils_no_circ.get_required_db calls it with the
    database the call resolves to): guard first (database jaaql, a database the request names), then the name, read from the catalog of that
    database as a superuser (super_interface(database)), must be that of a function of schema public and of none an extension brings, and,
    for the anonymous account, of exactly one
    """
    def application_function(database: str):
        guard(database)
        found = execute_supplied_statement_singleton(super_interface(database), QUERY__application_functions, {"name": name},
                                                     as_objects=True)
        if found["own"] == 0 or found["from_extensions"] != 0:
            raise unknown_procedure(name, described)
        if anonymous and found["own"] > 1:
            print(LINE__anonymous_overloaded % (name, found["own"], database))
            raise anonymous_refused(ERR__anonymous_procedure_refused % name)
    return application_function
