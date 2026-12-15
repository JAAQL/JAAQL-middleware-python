"""
Who may reach JAAQL's own database, and whether the box serves at all while its rights are not as securing leaves them.

Every boot secures database jaaql (JAAQLModel.secure_on_bootup, secure_jaaql_database): the anonymous account in no role, registered and
unconfirmed in no role that owns something there, and none of the three able to write JAAQL's tables, read the ones that hold credentials,
run a security definer function or create temporary objects, whoever granted it and through whichever role. jaaql/scripts/secure_jaaql_rights.sql
is that rule as one query, a row for every right that must go with the statement that removes it: securing runs each statement as its row's
grantor and then reads the same query back, so what is taken away and what is read back are one list. A right securing does not take away by
itself (an object one of the three owns, a superuser) stays in the query, so the box stays closed and the log names it.

Until securing has succeeded and been read back, the box is closed to everyone but its own tools (the requests from the box itself, as nginx
decides from the connection, jaaql/mvc/box_peer.py: the deploy, the monitor, the migrations manager, cron), each worker keeps trying, and the
box opens by itself within a minute of the cause being put right. While closed:
- an outsider gets 503, "being put right" for the first minutes, then that it stays closed until its administrator has put the rights right;
- the box's own tools are served, and every answer to them carries X-JAAQL-Closed: since when, the attempts, and what is wrong (devops'
  initialize_box.sh and reset_app.sh read it from is-alive and fail loudly);
- the log (gunicorn.log, and the container's own output, docker logs and the journal, which boxes keep where an operator looks first) gets
  a report naming every right left, its role, its grantor and the statement that removes it: when the box closes, when the reason changes,
  and again every hour while it stays closed; and one line when it opens again;
- Sentinel, where the box reports to one (SENTINEL_URL), gets a report when the box closes, a reminder every six hours, and one when it
  opens again.
The state, the attempts and what was last reported are one block of memory the gunicorn master shares with every worker it forks
(SecuringState), so what one worker puts right opens all of them, and the box reports once, not once per worker.

None of these lines or reports holds personal data: they name roles (an account's role is its id, a random UUID, as JAAQL's other lines do),
grantors, objects of database jaaql and PostgreSQL's own messages about them, never a username, an e-mail address or a row's values.

And whatever that state, /submit, /call-proc and /execute run nothing in database jaaql for a person or the anonymous account: only the jaaql
account, whichever role owns the database, a superuser or dba (the deploy) may (jaaql_database_guard). An application whose data is in
database jaaql is refused to its people too: database jaaql holds JAAQL's credentials, and no deploy puts an application there
(create_application_database.jqli makes each its own). Nothing of BATON's runtime sends a request there; the deploy's scripts that do run as dba or
jaaql, the monitor's as jaaql, dba or the superuser.
"""
import hashlib
import mmap
import multiprocessing
import os
import re
import select
import struct
import time
from collections import namedtuple
from datetime import datetime, timezone
from os.path import join

from jaaql.constants import DB__jaaql
from jaaql.db.db_utils import execute_supplied_statement_singleton
from jaaql.exceptions.http_status_exception import client_fault
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden

ERR__jaaql_database_refused = "Only jaaql, a superuser or dba may run queries and procedures in JAAQL's own database, not the account %s"
ERR__application_in_jaaql_database = ("The application %s keeps its data in JAAQL's own database, where only jaaql, a superuser or dba may run "
                                      "queries and procedures, not the account %s: the application needs a database of its own")
ERR__database_choice_refused = ("Only jaaql, a superuser or dba may name the database a query runs in, not the account %s; name the "
                                "application")
ERR__jaaql_database_unsecured = ("JAAQL is temporarily unavailable: the rights in its own database are being put right. Please try again in a "
                                 "minute")
ERR__jaaql_database_closed = ("JAAQL is unavailable: the rights in its own database could not be put right by themselves, and it stays closed "
                              "until its administrator has put them right")

# Serialises the securing of database jaaql across the master's boot and the workers' attempts
LOCK__secure_jaaql_database = 4830202
# How long one GRANT or REVOKE may wait behind another session (one that has read the table in an open transaction, on PostgreSQL 18) before
# the attempt fails, is logged, and is tried again, rather than holding up the boot with nothing in the log
SECURE__lock_timeout = "10s"
# The waits between a worker's attempts, the last one repeated for as long as it takes. A worker skips its attempt when another process made
# one less than (nearly) that wait ago, so a closed box tries about once a minute, not once a minute per worker
SECURE__retry_seconds = (5, 10, 20, 40, 60)
SECURE__retry_after = "60"
# How often securing runs the statements of what is left, before it reads the list back for the last time: a membership taken away can take
# rights away with it, and a statement can fail once behind another
SECURE__passes = 3
# For how long a closed box tells outsiders that its rights are being put right, before it tells them that it stays closed
SECURE__opening_seconds = 300
# How often a closed box repeats its report in the logs and its reminder to Sentinel (Sentinel files a source at most once in six hours)
NOTICE__seconds = 3600
NOTICE__change_seconds = 600
REPORT__seconds = 6 * 3600
# The header every answer to the box's own tools carries while the box is closed
HEADER__closed = "X-JAAQL-Closed"
HEADER__closed_max_length = 600

FILE__secure_jaaql_rights = "secure_jaaql_rights.sql"
SQLSTATE__lock_not_available = "55P03"
# The container's own output (docker logs, and the journal on a box: the journald log driver): the entrypoint's, PID 1's
CONTAINER__output = "/proc/1/fd/1"
# How long a write there may wait for a pipe that is full before the rest is dropped (gunicorn.log has every line all the same)
CONTAINER__write_seconds = 2.0
ENVIRON__log_to_output = "LOG_TO_OUTPUT"

LINE__secured = ("Database jaaql is secured: the anonymous account is a member of no role, registered and unconfirmed are members of no role "
                 "that owns anything there, and none of them may write JAAQL's tables, read its credentials, run its security definer "
                 "functions or create temporary objects (%s)")
LINE__changed = "Database jaaql (%s): %s"
LINE__closed = ("JAAQL IS CLOSED to everyone but the box's own tools, since %s (%s, attempt %d): %s. Each worker tries again every minute, and "
                "the box opens by itself within a minute of this being put right; this report is repeated every hour while it stays closed")
LINE__closed_finding = "JAAQL IS CLOSED: %s. %s"
LINE__opened = "JAAQL IS OPEN again: database jaaql was secured (%s, attempt %d) after being closed since %s (%s)"
LINE__taken_first = ("Database jaaql (%s): the first start of JAAQL %s here took away %d %s (%s), the one-time clean-up expected after an "
                     "install or an upgrade from a JAAQL older than 5.3.38; %s")
LINE__taken_listed = {True: "each is listed above", False: "each is listed in gunicorn.log"}
LINE__closed_not_kept = "Could not note in database jaaql since when the box is closed, so a restart before it opens will not say it opened: %s"
ERR__still_open = "securing ran, but %d %s in database jaaql %s left that it does not take away by itself"
ERR__failed_while = "securing database jaaql failed while %s: %s"
FIX__run_as = "Run as a superuser in database jaaql: %s"
FIX__run_as_grantor = "To remove it by hand, run as a superuser in database jaaql: SET ROLE %s; %s; RESET ROLE;"
FIX__failed = " Securing ran this and PostgreSQL refused it: %s"

SENTINEL__closed_source = "jaaql-closed@"
SENTINEL__opened_source = "jaaql-opened@"

Finding = namedtuple("Finding", "kind who role via object privilege grantor statement automatic sort")

FILE__securing_state = "securing_state.sql"
QUERY__securing_state = "SELECT secured_by, extract(epoch FROM closed_since)::float8 FROM public.securing_state"
QUERY__securing_done = "UPDATE public.securing_state SET secured_by = %(version)s, closed_since = NULL"
QUERY__keep_closed_since = "UPDATE public.securing_state SET closed_since = to_timestamp(%(since)s) WHERE closed_since IS NULL"


class Secured(list):
    """
    What a securing that succeeded returns: the lines of what it changed, and what it read of securing_state (jaaql/scripts/securing_state.sql)
    before it wrote its own: whether this database was last secured by another JAAQL version, or never (first), how many rights it took from
    whom (taken_from), and since when the box had been closed, when a start before this one noted it (closed_since, epoch seconds)
    """

    def __init__(self, lines, first: bool = False, taken_from: dict = None, closed_since: float = None):
        super().__init__(lines)
        self.first = first
        self.taken_from = taken_from or {}
        self.closed_since = closed_since


def taken_from(taken: list) -> dict:
    counts = {}
    for finding in taken:
        counts[finding.who] = counts.get(finding.who, 0) + 1
    return counts


def taken_summary(when: str, version: str, counts: dict, listed_above: bool) -> str:
    total = sum(counts.values())
    return LINE__taken_first % (when, version, total, "right" if total == 1 else "rights",
                                ", ".join("%s %d" % (who, count) for who, count in counts.items()), LINE__taken_listed[listed_above])

# The functions the securing's scripts create or replace in database jaaql, with the shape they give each (pg_get_function_arguments and
# pg_get_function_result as PostgreSQL prints them; test_jaaql_database_securing_postgres checks these against what the scripts create).
# CREATE OR REPLACE cannot change a function's parameter names, its defaults or its result, nor make a procedure a function, so one of these
# found in another shape is first dropped, or renamed aside when something depends on it (prepare_functions)
FUNCTIONS__created = (
    ("create_account(text, text, text, text, text, text, public.postgres_role, boolean, boolean)",
     "username text, sub text, provider text DEFAULT NULL::text, tenant text DEFAULT NULL::text, email text DEFAULT NULL::text, api_key text "
     "DEFAULT NULL::text, attach_as postgres_role DEFAULT NULL::character varying, already_exists boolean DEFAULT false, "
     "allow_already_exists boolean DEFAULT false", "postgres_role"),
    ("mark_account_registered(public.postgres_role)", "id postgres_role", "void"),
    ("does_user_own_this_database(name, public.object_name)", "_user name, database object_name", "boolean"),
    ("configure_database_for_use_with_jaaql(public.object_name)", "database object_name", "void"),
)
QUERY__function_shape = """SELECT p.oid::regprocedure::text AS signature, p.proname, p.prokind, pg_get_function_arguments(p.oid) AS arguments,
    pg_get_function_result(p.oid) AS result,
    (SELECT string_agg(pg_describe_object(d.classid, d.objid, d.objsubid), ', ' ORDER BY 1) FROM pg_depend d
        WHERE d.refclassid = 'pg_proc'::regclass AND d.refobjid = p.oid AND d.deptype IN ('n', 'a')) AS dependents,
    (SELECT e.extname FROM pg_depend d JOIN pg_extension e ON e.oid = d.refobjid
        WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype = 'e' LIMIT 1) AS extension
FROM pg_proc p WHERE p.oid = to_regprocedure('public.' || %(signature)s)"""
QUERY__free_function_name = "SELECT to_regproc('public.' || quote_ident(%(name)s)) IS NULL"

# Whether a role may run queries and procedures in database jaaql: the jaaql account, whichever role owns the database, a superuser, or a
# member of dba, the role every application's deploy runs as (the dba account is that role itself)
QUERY__may_use_jaaql_database = """SELECT EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname = :role AND (r.rolname = 'jaaql' OR r.rolsuper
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


class SecuringState:
    """
    Whether database jaaql is secured, and what a closed box has told whom and when, in one block of memory every process forked from this one
    shares (made in the gunicorn master before any worker forks, as SharedFlag): secured, the attempts since it closed, when it closed, when
    the logs and Sentinel were last told, when anyone last tried, a fingerprint of the reason, the attempts' sequence and the last one whose
    outcome was applied, and a short text of the reason for X-JAAQL-Closed. An attempt takes its sequence number once it holds securing's
    advisory lock in PostgreSQL, so the numbers follow the order in which the attempts really ran, and an outcome older than one applied is
    left out: an attempt that finishes late never overrules a later one. A lock made with it keeps one process's read and write of it whole;
    it is held for a few bytes' work only, and a process that cannot have it soon goes on without it (at worst a report is made twice)
    """
    _HEADER = struct.Struct("<B3xIdddd16sQQ")
    _SUMMARY_BYTES = 1024
    _LOCK_WAIT = 0.2

    def __init__(self, secured: bool):
        self._memory = mmap.mmap(-1, self._HEADER.size + self._SUMMARY_BYTES)
        try:
            self._lock = multiprocessing.Lock()
        except Exception:
            self._lock = None
        self._write([secured, 0, 0.0, 0.0, 0.0, 0.0, b"", 0, 0, ""])

    # Fields: 0 secured, 1 attempts, 2 closed since, 3 noticed at, 4 reported at, 5 attempted at, 6 reason, 7 sequence taken, 8 sequence
    # applied, 9 summary
    def _read(self) -> list:
        fields = list(self._HEADER.unpack_from(self._memory, 0))
        fields[0] = fields[0] == 1
        summary = bytes(self._memory[self._HEADER.size:self._HEADER.size + self._SUMMARY_BYTES]).split(b"\0", 1)[0].decode("ascii", "replace")
        return fields + [summary]

    def _write(self, fields: list):
        self._HEADER.pack_into(self._memory, 0, 1 if fields[0] else 0, *fields[1:9])
        encoded = fields[9].encode("ascii", "replace")[:self._SUMMARY_BYTES - 1]
        self._memory[self._HEADER.size:self._HEADER.size + self._SUMMARY_BYTES] = encoded + b"\0" * (self._SUMMARY_BYTES - len(encoded))

    def _locked(self):
        lock = self._lock
        if lock is not None and lock.acquire(timeout=self._LOCK_WAIT):
            return lock
        return None

    def _change(self, change):
        lock = self._locked()
        try:
            fields = self._read()
            result = change(fields)
            self._write(fields)
            return result
        finally:
            if lock is not None:
                lock.release()

    def get(self) -> bool:
        # Asked by every request (the gate): the one byte, unlocked, as SharedFlag
        return self._memory[0] == 1

    def set(self, value: bool):
        def change(fields):
            fields[0] = value
        self._change(change)

    def claim_attempt(self, now: float, gap: float = 0.0):
        """
        The number of this attempt since the box last opened, and the attempt marked as made now; None when another process made one less
        than gap seconds ago (a worker's retry, which then waits for its next turn)
        """
        def change(fields):
            if gap and fields[5] and now - fields[5] < gap:
                return None
            fields[1] += 1
            fields[5] = now
            return fields[1]
        return self._change(change)

    def next_sequence(self) -> int:
        """
        The sequence number of an attempt, taken while it holds securing's advisory lock (or when it failed before it could take it)
        """
        def change(fields):
            fields[7] += 1
            return fields[7]
        return self._change(change)

    def closed(self, sequence: int, now: float, reason: bytes, summary: str):
        """
        The box closed or stays closed: (closed since, notice the logs, report to Sentinel), or None when a later attempt's outcome was applied
        already. The logs are told when it closes, every NOTICE__seconds while it stays closed, and when the reason changes, a change at most
        every NOTICE__change_seconds (two reasons that take turns, a lock timeout and a right left, do not make a report a minute);
        Sentinel when it closes and every REPORT__seconds
        """
        def change(fields):
            if sequence < fields[8]:
                return None
            fields[8] = sequence
            first = fields[2] == 0.0
            fields[2] = now if first else fields[2]
            notice = first or now - fields[3] >= NOTICE__seconds or (fields[6] != reason and now - fields[3] >= NOTICE__change_seconds)
            report = first or now - fields[4] >= REPORT__seconds
            fields[0] = False
            fields[3] = now if notice else fields[3]
            fields[4] = now if report else fields[4]
            if notice:
                fields[6] = reason
            fields[9] = summary
            return fields[2], notice, report
        return self._change(change)

    def opened(self, sequence: int):
        """
        The box is secured: (closed since, attempts) of the closure this ends, closed since 0 when it was not closed (the logs and Sentinel
        were never told it was); None when a later attempt's outcome was applied already
        """
        def change(fields):
            if sequence < fields[8]:
                return None
            result = fields[2], fields[1]
            fields[0:7] = [True, 0, 0.0, 0.0, 0.0, 0.0, b""]
            fields[8] = sequence
            fields[9] = ""
            return result
        return self._change(change)

    def closed_since(self) -> float:
        return self._read()[2]

    def closed_header(self) -> str:
        """
        X-JAAQL-Closed for an answer to the box's own tools: empty while the box is open
        """
        fields = self._read()
        if fields[0]:
            return ""
        if fields[2] == 0.0:
            return "not yet secured: securing database jaaql has not finished its first attempt"
        return ("since %s, attempt %d: %s" % (moment(fields[2]), fields[1], fields[9]))[:HEADER__closed_max_length]


def now() -> float:
    # The clock of securing's state and reports (a test moves it)
    return time.time()


def moment(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def duration(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    if seconds < 120:
        return "%d seconds" % seconds
    if seconds < 7200:
        return "%d minutes" % (seconds // 60)
    return "%d hours %d minutes" % (seconds // 3600, seconds % 3600 // 60)


def ascii_line(text: str) -> str:
    return "".join(ch if " " <= ch <= "~" else "?" for ch in " ".join(str(text).split()))


def read_rule(scripts_dir: str) -> str:
    with open(join(scripts_dir, FILE__secure_jaaql_rights), encoding="utf-8") as file:
        return file.read()


def findings(cursor, rule: str) -> list:
    cursor.execute(rule)
    return [Finding(*row) for row in cursor.fetchall()]


def describe(finding: Finding) -> str:
    who = finding.who
    if finding.kind == "membership":
        return "%s is a member of %s (granted by %s), and so has that role's rights" % (who, finding.object, finding.grantor)
    if finding.kind == "owner":
        if finding.privilege == "SUPERUSER":
            return "%s is a superuser" % who
        return "%s owns %s, and so has every right on it" % (who, finding.object.lower().split(" ", 1)[0] + " " +
                                                               finding.object.split(" ", 1)[1])
    on = "%s on %s" % (finding.privilege, finding.object)
    if finding.statement is None:
        return "%s may %s, which no grant this check knows of explains" % (who, on)
    through = {"public": " through PUBLIC, which every role holds", "itself": ""}.get(
        finding.via, " through %s, a role it is a member of" % finding.role)
    return "%s may %s%s (granted by %s)" % (who, on, through, finding.grantor)


def taken_text(finding: Finding) -> str:
    return "took away: %s [%s, as %s]" % (describe(finding), finding.statement, quoted(finding.grantor))


IDENTIFIERS__reserved = {
    "all", "analyse", "analyze", "and", "any", "array", "as", "asc", "asymmetric", "both", "case", "cast", "check", "collate", "column",
    "constraint", "create", "current_catalog", "current_date", "current_role", "current_time", "current_timestamp", "current_user", "default",
    "deferrable", "desc", "distinct", "do", "else", "end", "except", "false", "fetch", "for", "foreign", "from", "grant", "group", "having",
    "in", "initially", "intersect", "into", "lateral", "leading", "limit", "localtime", "localtimestamp", "none", "not", "null", "offset",
    "on", "only", "or", "order", "placing", "primary", "public", "references", "returning", "select", "session_user", "some", "symmetric",
    "system_user", "table", "then", "to", "trailing", "true", "union", "unique", "user", "using", "variadic", "when", "where", "window", "with"}


def quoted(name: str) -> str:
    # A role's name as SQL text an operator can paste, as quote_ident gives it
    if re.fullmatch(r"[a-z_][a-z0-9_]*", name) and name not in IDENTIFIERS__reserved:
        return name
    return '"' + name.replace('"', '""') + '"'


def fix_of(finding: Finding, failure: str = None) -> str:
    if finding.statement is None:
        text = "Find what gives it this right and take it away; securing then opens the box by itself"
    elif finding.automatic:
        text = FIX__run_as_grantor % (quoted(finding.grantor), finding.statement)
    else:
        text = FIX__run_as % (finding.statement + ";")
    if failure:
        text += FIX__failed % failure
    return text


def pg_message(ex) -> str:
    # PostgreSQL's own message with the place it names (the function, the line), on one line; never DETAIL, which can hold a row's values
    diag = getattr(ex, "diag", None)
    primary = getattr(diag, "message_primary", None) if diag is not None else None
    if not primary:
        text = str(ex).strip()
        return text.splitlines()[0] if text else type(ex).__name__
    context = getattr(diag, "context", None)
    if context:
        primary += " (" + " ".join(context.split())[:300] + ")"
    return primary


class JaaqlDatabaseUnsecured(Exception):
    """
    Securing ran and read back rights it did not take away: each finding left, with the error PostgreSQL gave its statement, if any
    """

    def __init__(self, left: list, failures: dict):
        self.left = left
        self.failures = failures
        count = len(left)
        super().__init__(ERR__still_open % (count, "right" if count == 1 else "rights", "is" if count == 1 else "are"))

    def lines(self) -> list:
        return [LINE__closed_finding % (describe(finding), fix_of(finding, self.failures.get(finding.statement))) for finding in self.left]

    def summary(self) -> str:
        first = self.left[0]
        return "%s; the first: %s. %s" % (str(self), describe(first), fix_of(first, self.failures.get(first.statement)))


class SecuringFailed(Exception):
    """
    Securing stopped before its read-back: a script or a query failed (what it was doing, PostgreSQL's message)
    """

    def __init__(self, doing: str, ex):
        self.cause = ex
        super().__init__(ERR__failed_while % (doing, pg_message(ex)))


class AttemptOverlapped(Exception):
    """
    Another attempt held securing's advisory lock for longer than the lock timeout: that attempt's outcome is the box's, this one changes
    nothing
    """


class FunctionInTheWay(Exception):
    """
    One of JAAQL's own functions exists in another shape and belongs to an extension, so securing can neither drop nor rename it
    """


def prepare_functions(cursor) -> list:
    """
    Before the scripts create JAAQL's own functions with CREATE OR REPLACE: one found in another shape than the scripts give it (other
    parameter names, other defaults, another result, or a procedure), which CREATE OR REPLACE refuses, is dropped, or renamed aside when
    anything depends on it (a view, a default, a trigger: the plain DROP would refuse, and CASCADE would drop them), so the script creates it
    as JAAQL's. What is changed is returned as lines for the log
    """
    lines = []
    for signature, arguments, result in FUNCTIONS__created:
        cursor.execute(QUERY__function_shape, {"signature": signature})
        row = cursor.fetchone()
        if row is None:
            continue
        found, name, kind, found_arguments, found_result, dependents, extension = row
        differences = []
        if kind != "f":
            differences.append({"p": "it is a procedure", "a": "it is an aggregate", "w": "it is a window function"}.get(kind, "it is not a "
                                                                                                                         "plain function"))
        if found_arguments != arguments:
            differences.append("its parameters are (%s) where JAAQL's are (%s)" % (found_arguments, arguments))
        if found_result != result and kind == "f":
            differences.append("it returns %s where JAAQL's returns %s" % (found_result, result))
        if not differences:
            continue
        routine = {"p": "PROCEDURE", "a": "AGGREGATE"}.get(kind, "FUNCTION")
        if extension is not None:
            raise FunctionInTheWay("%s is not JAAQL's own (%s) and belongs to extension %s, so it cannot be replaced: run as a superuser in "
                                   "database jaaql: ALTER EXTENSION %s DROP %s %s; DROP %s %s;" % (found, "; ".join(differences), extension,
                                                                                                   extension, routine, found, routine, found))
        if dependents:
            aside, number = name + "_replaced_by_jaaql", 1
            while True:
                cursor.execute(QUERY__free_function_name, {"name": aside})
                if cursor.fetchone()[0]:
                    break
                number += 1
                aside = "%s_replaced_by_jaaql_%d" % (name, number)
            cursor.execute("ALTER %s %s RENAME TO %s" % (routine, found, '"' + aside.replace('"', '""') + '"'))
            lines.append("JAAQL's own %s could not be replaced in place (%s), and %s depends on it: renamed to %s, which that keeps using, "
                         "and created again as JAAQL's" % (found, "; ".join(differences), dependents, aside))
        else:
            cursor.execute("DROP %s %s" % (routine, found))
            lines.append("JAAQL's own %s could not be replaced in place (%s): dropped, and created again as JAAQL's" %
                         (found, "; ".join(differences)))
    return lines


def take_away(cursor, rule: str, passes: int = SECURE__passes) -> (list, list, dict):
    """
    Runs the statement of every row of the rule that securing runs by itself, each as its grantor in a savepoint of its own (a statement
    PostgreSQL refuses is noted with its message and the others are still run), until none is left or a pass takes nothing away, and reads
    the rule back: (what was taken away, what is left, the message of each statement that failed)
    """
    taken, failures = [], {}
    for _ in range(passes):
        automatic = [finding for finding in findings(cursor, rule) if finding.automatic]
        if not automatic:
            break
        # The memberships first, on their own: one taken away takes away every right that came through it, so what is read again after it
        # takes from the other roles only what is still a person's (a membership that failed waits for the next pass, with the rest)
        todo = [finding for finding in automatic if finding.kind == "membership" and finding.statement not in failures] or automatic
        progress = False
        for finding in todo:
            cursor.execute("SAVEPOINT jaaql_secure_step")
            try:
                cursor.execute("SELECT set_config('role', %s, true)", (finding.grantor,))
                cursor.execute(finding.statement)
                cursor.execute("RESET ROLE")
                cursor.execute("RELEASE SAVEPOINT jaaql_secure_step")
            except Exception as ex:
                if getattr(ex, "sqlstate", None) == SQLSTATE__lock_not_available:
                    # Waiting behind another session's open transaction: the whole attempt ends here and is tried again, rather than each
                    # statement waiting out the lock timeout in turn
                    raise SecuringFailed("taking away %s (%s, as %s)" % (describe(finding), finding.statement, finding.grantor), ex) from ex
                cursor.execute("ROLLBACK TO SAVEPOINT jaaql_secure_step")
                cursor.execute("RELEASE SAVEPOINT jaaql_secure_step")
                failures[finding.statement] = pg_message(ex)
                continue
            taken.append(finding)
            failures.pop(finding.statement, None)
            progress = True
        if not progress:
            break
    return taken, findings(cursor, rule), failures


def report_to_sentinel(source: str, condensed: str, lines: list):
    """
    One report to Sentinel, where the box reports to one (SENTINEL_URL), through the sender every other report of JAAQL's goes through:
    source is jaaql-closed@ or jaaql-opened@ and the box's host, so Sentinel files a closure, its reminders and its end each under one name.
    The lines are the ones the box prints, which name roles, rights and statements, never a value; anything in them shaped like an e-mail
    address (a role an account was made with, attach_as) and the query string of a URL are left out (slow_queries.report_text)
    """
    from jaaql.constants import VERSION
    from jaaql.utilities import sentinel, slow_queries, server_errors
    if not sentinel.is_configured():
        return
    lines = list(lines) + ["At: %s | JAAQL %s | %s | worker pid %d" % (moment(now()), VERSION, slow_queries._public_url or
                                                                        slow_queries._host, os.getpid())]
    sentinel.send({
        "location": (slow_queries._public_url or slow_queries._host)[:server_errors.LOCATION__max_length],
        "source_file": (source + slow_queries._host[:slow_queries.SOURCE_FILE__max_host_length])[:server_errors.SOURCE_FILE__max_length],
        "error_condensed": slow_queries.report_text(ascii_line(condensed))[:server_errors.ERROR_CONDENSED__max_length],
        "file_line_number": None,
        "file_col_number": None,
        "version": ("JAAQL " + VERSION)[:server_errors.VERSION__max_length],
        "source_system": slow_queries.source_system_of(server_errors._box_application()),
        "stacktrace": slow_queries.report_text("\n".join(lines))[:server_errors.STACKTRACE__max_length],
        "user_agent": "JAAQL/" + VERSION,
    })


def reason_of(ex) -> (bytes, str, list):
    """
    The fingerprint of why securing failed (what changes it is a new reason, which is reported at once), its summary for X-JAAQL-Closed, and
    the lines of the report
    """
    if isinstance(ex, JaaqlDatabaseUnsecured):
        key = "\n".join(sorted(finding.statement or describe(finding) for finding in ex.left))
        return hashlib.sha1(key.encode("utf-8")).digest()[:16], ascii_line(ex.summary()), ex.lines()
    text = str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__
    return hashlib.sha1(text.encode("utf-8")).digest()[:16], ascii_line(text), []


def to_container_output(lines: list):
    """
    The lines also into the container's own output, which the box keeps in docker logs and the journal (the journald log driver), where an
    operator looks first: gunicorn's own output goes to log/gunicorn.log. Not with LOG_TO_OUTPUT, where gunicorn's output is the container's
    already. Never raises
    """
    if not lines or os.environ.get(ENVIRON__log_to_output) == "TRUE":
        return
    try:
        fd = os.open(CONTAINER__output, os.O_WRONLY | os.O_APPEND | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return
    data = memoryview(("\n".join(lines) + "\n").encode("utf-8", "replace"))
    deadline = time.monotonic() + CONTAINER__write_seconds
    try:
        while data:
            try:
                data = data[os.write(fd, data):]
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    return
                select.select([], [fd], [], CONTAINER__write_seconds)
    except OSError:
        pass
    finally:
        os.close(fd)


def keeps_every_right(jaaql_connection, account_id: str) -> bool:
    # Whether the account is jaaql, a superuser or a member of dba, as which the deploy and the box's own tools act: these alone may run
    # anything in database jaaql, name the database a request runs in, and call any function through /call-proc
    # (jaaql/mvc/application_functions.py). Asked of the jaaql role's own connection
    return execute_supplied_statement_singleton(jaaql_connection, QUERY__may_use_jaaql_database, {"role": account_id},
                                                as_objects=True)["may_use"]


def jaaql_database_guard(jaaql_connection, account_id: str, named_database=None, application=None):
    """
    For the database a request of /submit, /call-proc or /execute resolves to (db_utils_no_circ.get_required_db): database jaaql is refused,
    403, to every account but jaaql, a superuser and dba, and so is a request that names a database itself (named_database, its "database"),
    which only the box's tools send: BATON's runtime always names the application, whose databases a person's request runs in. The refusal
    names the account, and the application whose data is in database jaaql when the request named one. Asked of the jaaql role's own
    connection, and only for such a request
    """
    def guard(database: str):
        if database != DB__jaaql and named_database is None:
            return
        if not keeps_every_right(jaaql_connection, account_id):
            if database != DB__jaaql:
                message = ERR__database_choice_refused % account_id
            elif application is not None and named_database is None:
                message = ERR__application_in_jaaql_database % (application, account_id)
            else:
                message = ERR__jaaql_database_refused % account_id
            raise client_fault(RequestForbidden(message))
    return guard
