"""
Who may reach JAAQL's own database, and whether the box serves at all while its rights are not as jaaql/scripts/secure_jaaql_rights.sql leaves
them.

Every boot secures database jaaql (JAAQLModel.secure_on_bootup): the anonymous account in no role of a person's, registered unable to write
JAAQL's tables or to run their security definer functions. Until that has succeeded, and been read back from PostgreSQL's catalogs, the box is
closed to everyone but its own tools (the requests from the box itself, as nginx decides from the connection, jaaql/mvc/box_peer.py: the
deploy, the monitor, the migrations manager, cron), each worker keeps trying, and every attempt is logged. The state is one byte every
gunicorn worker shares with the master that forked it (SharedFlag), so what one worker puts right opens all of them.

And whatever that state, /submit, /call-proc and /execute run nothing in database jaaql for a person or the anonymous account: only jaaql, a
superuser or dba (the deploy) may (jaaql_database_guard). Nothing of BATON's runtime sends a request there; the deploy's scripts that do run
as dba or jaaql, the monitor's as jaaql, dba or the superuser.
"""
import mmap

from jaaql.constants import DB__jaaql
from jaaql.db.db_utils import execute_supplied_statement_singleton
from jaaql.exceptions.http_status_exception import client_fault
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden

ERR__jaaql_database_refused = "Only jaaql, a superuser or dba may run queries and procedures in JAAQL's own database"
ERR__database_choice_refused = "Only jaaql, a superuser or dba may name the database a query runs in; name the application"
ERR__jaaql_database_unsecured = ("JAAQL is temporarily unavailable: the rights in its own database are being put right. Please try again in a "
                                 "minute")

# Serialises the securing of database jaaql across the master's boot and the workers' attempts
LOCK__secure_jaaql_database = 4830202
# How long one GRANT or REVOKE may wait behind another session (one that has read the table in an open transaction, on PostgreSQL 18) before
# the attempt fails, is logged, and is tried again, rather than holding up the boot with nothing in the log
SECURE__lock_timeout = "10s"
# The waits between a worker's attempts, the last one repeated for as long as it takes
SECURE__retry_seconds = (5, 10, 20, 40, 60)
SECURE__retry_after = "60"

# Read back after securing, in the same transaction: what secure_jaaql_rights.sql takes away, counted as PostgreSQL's catalogs hold it now
QUERY__jaaql_database_state = """SELECT
    (SELECT count(*) FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles u ON u.oid = m.member
        WHERE g.rolname IN ('registered', 'unconfirmed') AND u.rolname IN (SELECT A.id FROM account A WHERE A.username = 'anonymous')) AS anonymous_roles,
    (SELECT count(*) FROM pg_class c CROSS JOIN unnest(ARRAY['INSERT', 'UPDATE', 'DELETE']) AS p(privilege)
        WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p', 'v') AND to_regrole('registered') IS NOT NULL
            AND has_table_privilege('registered', c.oid, p.privilege)) AS registered_writes,
    (SELECT count(*) FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef
        AND p.proname <> 'configure_database_for_use_with_jaaql' AND to_regrole('registered') IS NOT NULL
        AND has_function_privilege('registered', p.oid, 'EXECUTE')) AS registered_definers,
    (SELECT count(*) FROM pg_database d WHERE d.datname = current_database() AND has_database_privilege('public', d.oid, 'TEMPORARY'))
        AS public_temporary"""

LINE__secured = ("Database jaaql is secured: the anonymous account is a member of neither registered nor unconfirmed, registered may write "
                 "none of JAAQL's tables and run none of its security definer functions, and PUBLIC may create no temporary objects (%s)")
ERR__still_open = ("securing ran, but PostgreSQL's catalogs still show the anonymous account in %d of registered and unconfirmed, %d writes of "
                   "registered on JAAQL's tables, %d security definer functions registered may run and %d database where PUBLIC may create "
                   "temporary objects")
LINE__unsecured = ("JAAQL IS CLOSED to everyone but the box's own tools: securing database jaaql failed (%s, attempt %d): %s. %s")

# Whether a role may run queries and procedures in database jaaql: jaaql (a member of the database's owner), a superuser, or a member of dba,
# the role every application's deploy runs as (the dba account is that role itself)
QUERY__may_use_jaaql_database = """SELECT EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = :role AND (r.rolsuper
    OR pg_has_role(r.oid, (SELECT d.datdba FROM pg_database d WHERE d.datname = 'jaaql'), 'MEMBER')
    OR (to_regrole('dba') IS NOT NULL AND pg_has_role(r.oid, 'dba', 'MEMBER')))) AS may_use"""


class SharedFlag:
    """
    One byte that every process forked from this one reads and writes: made in the gunicorn master (preload_app builds the model there) before
    any worker forks, so a worker that changes it changes it for the master and for every other worker, also those forked later
    """

    def __init__(self, value: bool):
        self._memory = mmap.mmap(-1, 1)
        self.set(value)

    def set(self, value: bool):
        self._memory[0] = 1 if value else 0

    def get(self) -> bool:
        return self._memory[0] == 1


def jaaql_database_guard(jaaql_connection, account_id: str, named_database=None):
    """
    For the database a request of /submit, /call-proc or /execute resolves to (db_utils_no_circ.get_required_db): database jaaql is refused,
    403, to every account but jaaql, a superuser and dba, and so is a request that names a database itself (named_database, its "database"),
    which only the box's tools send: BATON's runtime always names the application, whose databases a person's request runs in. Asked of the
    jaaql role's own connection, and only for such a request
    """
    def guard(database: str):
        if database != DB__jaaql and named_database is None:
            return
        if not execute_supplied_statement_singleton(jaaql_connection, QUERY__may_use_jaaql_database, {"role": account_id},
                                                    as_objects=True)["may_use"]:
            raise client_fault(RequestForbidden(ERR__jaaql_database_refused if database == DB__jaaql else ERR__database_choice_refused))
    return guard
