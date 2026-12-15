"""
Slow-query reports: a JAAQL query request (one InterpretJAAQL.transform: its statements and its COMMIT) whose database time exceeds
SENTINEL_SLOW_QUERY_SECONDS (default 3) is printed as one line and reported to Sentinel through jaaql.utilities.sentinel.

What is timed: each statement from the moment the parallel verifier's verdict is in until its rows are fetched (DBPGInterface.execute_query),
plus the end of the transaction. Not timed: the wait for that verdict, connection checkout, and work in Python. The time is wall clock in the
worker: under gunicorn's gevent worker a statement whose answer arrives while other requests of the worker hold the CPU is only taken up
once they yield, so an overloaded worker can report a fast statement as slow.

Only a query run inside a scope is reported: a request scope, which routed_function opens for every route but the ones in
SLOW_QUERY__unreported_routes (Sentinel's ingest route, deploy and development tooling), or a background scope a long-running job opens on
purpose (the auth verifier). A request that names no application is not reported when it is on a route of
SLOW_QUERY__unreported_without_application (jaaql-monitor's /submit, however it logged in: deploy scripts, migrations, procedure test runs)
or authenticated with a bypass key. Install, migrations and anything else outside a scope never are.

The report is built in the request that ran the query and queued without waiting. It says no more than JAAQL's own log does: which query
(the compiled query of a frame, the procedure, or the statement as written), how long each statement took, the application, the account by
its id (an id that is an e-mail address is not shown), and each parameter by its name, kind and size, never its value (parameter_kinds). A
failure is named as the log names it (jaaql/utilities/logged_errors.py: PostgreSQL's first line, its SQLSTATE and where, never its DETAIL,
HINT, QUERY or CONTEXT), and every text of the report is shown without the values of the request's parameters, the values of the person the
request handles (note_personal: a sign-in's claims), the query string of a URL or anything shaped like an e-mail address (report_text). Each
process reports one query (Sentinel's source_file) at most once an hour, counting its slow runs in between into its next report, and makes
at most SLOW_QUERY__max_reports_per_hour reports an hour, at most SLOW_QUERY__max_reports_per_account_per_hour of them for the queries of
one account
"""
import contextvars
import hashlib
import json
import math
import os
import re
import socket
import sys
import threading
import time
from collections import deque, OrderedDict
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import islice
from urllib.parse import urlsplit

from jaaql.constants import ENVIRON__sentinel_slow_query_seconds, SLOW_QUERY__default_seconds, SLOW_QUERY__repeat_seconds, \
    SLOW_QUERY__max_reports_per_hour, SLOW_QUERY__max_reports_per_account_per_hour, SLOW_QUERY__max_tracked_queries, \
    SLOW_QUERY__redacted_key, SLOW_QUERY__unreported_without_application, REGEX__dmbs_procedure_name, KEY__application, VERSION
from jaaql.utilities import logged_errors, sentinel

WARN__threshold = "WARNING: %s=%r is not a number of seconds, using %s"
ERR__report_failed = "Slow query report failed: %s: %s"
LINE__slow_query = "SLOW QUERY %.2f s %s (%s, %s)"

SOURCE_FILE__prefix = "slow-query:"
SOURCE_FILE__max_length = 255
SOURCE_FILE__max_host_length = 60
LABEL__max_length = 200
LABEL__cut_length = 180
LOCATION__max_length = 512
ERROR_CONDENSED__max_length = 200
VERSION__max_length = 40
SOURCE_SYSTEM__max_length = 63
SOURCE_SYSTEM__fallback = "jaaql"
USER_AGENT__max_length = 512
STATEMENT__max_length = 8000
VALUE__max_length = 500
PARAMETERS__max_length = 4000
STATEMENTS__max_listed = 20
STACKTRACE__max_length = 16000
SQL_PREVIEW__length = 60
VALUE__max_depth = 32
# A personal value shorter than this is not kept: masking it would replace parts of every number and word
PERSONAL__min_length = 3
HOUR = 3600
# A query not slow for this long is forgotten, with the slow runs not yet counted into a report
FORGET__seconds = 24 * HOUR

VALUE__redacted = "<redacted>"
VALUE__encrypted = "<encrypted>"
LITERAL__encrypted = "#'<encrypted>'"
EMAIL__shown = "<e-mail address>"
ACCOUNT__email_id = "an account whose id is an e-mail address (not shown)"
# A value of the request's parameters shorter than this is not looked for in a report's text: it would replace parts of every word
VALUE__min_hidden_length = 3
# Nor a number shorter than this, which a line number of a procedure or a count in a message could be
NUMBER__min_hidden_length = 6
PARAMETER_KINDS__max_length = 4000
# A failure's line in a report: PostgreSQL's first line with its SQLSTATE, the names and the procedure frames it was raised in
OUTCOME__max_length = 600

REGEX__procedure_call = re.compile(r'\s*SELECT\s+\*\s+FROM\s+"([^"]+)"\s*\(', re.IGNORECASE)
REGEX__procedure_name = re.compile(REGEX__dmbs_procedure_name)
REGEX__source_system_unsafe = re.compile(r"[^a-z0-9-]+")
# An encrypted literal, #'...' with '' for a quote, read from a #' in free text, where there is no SQL around it to tell which #' opens one
REGEX__encrypted_literal = re.compile(r"#'(?:[^']|'')*'")
# The query string of a URL in a message (Keycloak's and requests' errors put the email there): a URL, or what requests writes after "url: "
REGEX__url_query = re.compile(r"((?:https?://|\burl: )[^\s?#'\"]*)\?[^\s'\")]*")
# Anything shaped like an e-mail address
REGEX__email = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")


def parse_threshold(raw) -> float:
    if raw is None or raw.strip() == "":
        return float(SLOW_QUERY__default_seconds)
    try:
        value = float(raw)
        if math.isnan(value):
            raise ValueError(raw)
        return value
    except ValueError:
        print(WARN__threshold % (ENVIRON__sentinel_slow_query_seconds, raw, SLOW_QUERY__default_seconds))
        return float(SLOW_QUERY__default_seconds)


THRESHOLD_SECONDS = parse_threshold(os.environ.get(ENVIRON__sentinel_slow_query_seconds))

_public_url = None
_api_prefix = ""
_host = socket.gethostname()


def enabled() -> bool:
    return THRESHOLD_SECONDS > 0


def configure(public_url: str = None, is_container: bool = False):
    """
    Where the reports say they come from: the public URL of this JAAQL (config [SWAGGER] url, https://<SERVER_ADDRESS> in the container),
    behind which the container serves its routes under /api, and its host name, which keeps the same query on two boxes two queries
    """
    global _public_url, _api_prefix, _host
    _public_url = public_url.rstrip("/") if public_url else None
    _api_prefix = "/api" if is_container else ""
    host = urlsplit(_public_url).hostname if _public_url else None
    _host = host if host and host != "_" else socket.gethostname()


class Scope:
    """
    One request, or one background job: who asked and on which route. Shared with the server-error reports (jaaql/utilities/server_errors.py),
    which keep in it the request's inputs and the server faults noted while it runs; slow is whether its queries are timed for slow-query
    reports; personal holds the values of a person the request handles that nothing JAAQL prints or reports shows (note_personal)
    """
    __slots__ = ("route", "method", "path", "user_agent", "account_id", "application", "bypass", "background", "started", "slow", "faults",
                 "inputs", "personal")

    def __init__(self, route: str = None, method: str = None, path: str = None, user_agent: str = None, background: str = None,
                 slow: bool = True):
        self.route = route
        self.method = method
        self.path = path
        self.user_agent = user_agent
        self.account_id = None
        self.application = None
        self.bypass = False
        self.background = background
        self.started = time.perf_counter()
        self.slow = slow
        self.faults = []
        self.inputs = None
        self.personal = set()


_scope = contextvars.ContextVar("jaaql_slow_query_scope", default=None)


def current_scope() -> Scope:
    return _scope.get()


@contextmanager
def request_scope(route: str, method: str, path: str, user_agent: str = None, slow: bool = True):
    token = _scope.set(Scope(route=route, method=method, path=path, user_agent=user_agent, slow=slow))
    try:
        yield
    finally:
        _scope.reset(token)


@contextmanager
def background(name: str):
    token = _scope.set(Scope(background=name))
    try:
        yield
    finally:
        _scope.reset(token)


def note_caller(account_id, bypass: bool):
    # The account by its id only: a username is an email address, which a report does not carry
    scope = _scope.get()
    if scope is not None:
        scope.account_id = account_id
        scope.bypass = bool(bypass)


def note_application(inputs):
    scope = _scope.get()
    if scope is not None and isinstance(inputs, dict):
        # Kept by reference, for a server-error report only: the model may change the inputs before one is made
        scope.inputs = inputs
        if isinstance(inputs.get(KEY__application), str):
            scope.application = inputs[KEY__application]


def note_personal(*values):
    """
    Values of the person the request handles, which no line JAAQL prints and no report shows from then on: the claims of a sign-in's ID
    token, the parameters of the federation procedure (jaaql/mvc/model.py). Every string in values, at any depth, is kept in the request's
    scope; none outside one
    """
    scope = _scope.get()
    if scope is None:
        return
    pending = [(value, 0) for value in values]
    while pending:
        value, depth = pending.pop()
        if depth > VALUE__max_depth:
            continue
        if isinstance(value, str):
            if len(value) >= PERSONAL__min_length:
                scope.personal.add(value)
        elif isinstance(value, dict):
            pending.extend((inner, depth + 1) for inner in value.values())
        elif isinstance(value, (list, tuple, set)):
            pending.extend((inner, depth + 1) for inner in value)


def without_personal(text: str) -> str:
    # text with every personal value the request has noted (note_personal) replaced by <redacted>
    scope = _scope.get()
    if scope is None or not scope.personal or not isinstance(text, str):
        return text
    return _without(text, scope.personal)


def _hide_request_values():
    # For a database error's line in the log: the values of the request's own parameters where they stand as words of their own, as a
    # report hides them (server_errors.INPUT__value_keys), which a procedure's RAISE can quote. None outside a request with inputs
    scope = _scope.get()
    if scope is None or not isinstance(scope.inputs, dict):
        return None
    from jaaql.utilities import server_errors
    values = set()
    server_errors._input_values(scope.inputs, values)
    return (lambda text: hide_values(text, values)) if values else None


def print_exc():
    # traceback.print_exc(), with a database error shown without the values it refused (DETAIL: Key (email)=(...), Failing row contains
    # (...), the input a cast could not read: jaaql/utilities/logged_errors.py) or the request's own values, and without the personal values
    # the request has noted, which a procedure's RAISE can quote
    sys.stderr.write(without_personal(logged_errors.format_exc(hide=_hide_request_values())))


def loggable(ex) -> str:
    # str(ex) as JAAQL prints it: a database error without the values it refused (logged_errors) or the request's own values, and without
    # the personal values the request has noted
    return without_personal(logged_errors.loggable(ex, _hide_request_values()))


def _without(text: str, values) -> str:
    # The longest first, so that a value inside another (a name inside an address) leaves no part of the other
    for value in sorted(values, key=len, reverse=True):
        text = text.replace(value, VALUE__redacted)
    return text


def kind_of(value, sized: bool = True) -> str:
    """
    What a report says of a value in place of the value: its kind, and its size unless sized is False (a secret's)
    """
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "text" + (", %d character%s" % (len(value), "" if len(value) == 1 else "s") if sized else "")
    if isinstance(value, (bytes, bytearray)):
        return "binary" + (", %d byte%s" % (len(value), "" if len(value) == 1 else "s") if sized else "")
    if isinstance(value, (list, tuple)):
        return "list" + (" of %d" % len(value) if sized else "")
    if isinstance(value, dict):
        return "object" + (" of %d key%s" % (len(value), "" if len(value) == 1 else "s") if sized else "")
    return _printable(type(value).__name__)


def parameter_kind(name, value, encrypted: bool = False) -> str:
    # A parameter's kind as a report shows it: a secret's (SLOW_QUERY__redacted_key) without its size, a #parameter's, which the database
    # only ever sees encrypted, saying so
    if SLOW_QUERY__redacted_key.search(str(name)):
        return "secret " + kind_of(value, sized=False)
    return ("encrypted " if encrypted and value is not None else "") + kind_of(value)


def parameter_kinds(parameters: dict, encrypted_names=()) -> str:
    """
    The parameters of a statement as a report shows them: each by its name, kind and size, never its value. encrypted_names: the #parameters,
    which the database only ever sees encrypted, by their values as sent ({name: value}) or by their names only
    """
    parameters = parameters or {}
    encrypted_names = encrypted_names or ()
    known = isinstance(encrypted_names, dict)
    entries = [(key, value, key in encrypted_names, True) for key, value in parameters.items()] + \
        [(key, encrypted_names[key] if known else None, True, known) for key in encrypted_names if key not in parameters]
    shown = []
    length = 0
    for idx, (key, value, encrypted, has_value) in enumerate(entries):
        kind = parameter_kind(key, value, encrypted) if has_value else "secret" if SLOW_QUERY__redacted_key.search(str(key)) else "encrypted"
        entry = _printable(str(key)) + " (" + kind + ")"
        if length + len(entry) > PARAMETER_KINDS__max_length:
            shown.append("and %d more" % (len(entries) - idx))
            break
        shown.append(entry)
        length += len(entry) + 2
    return ", ".join(shown)


def parameter_values(value, values: set, depth: int = 0):
    """
    Adds to values every text in value (a request's parameters, at any depth) long enough to be looked for in a report's text (hide_values),
    and every number long enough not to be a line number or a count, which a database error can quote as it quotes a text
    """
    if depth > VALUE__max_depth or value is None or isinstance(value, bool):
        return
    if isinstance(value, dict):
        for inner in value.values():
            parameter_values(inner, values, depth + 1)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            parameter_values(inner, values, depth + 1)
    elif isinstance(value, str):
        if len(value) >= VALUE__min_hidden_length:
            values.add(value)
    elif isinstance(value, (int, float)):
        if len(str(value)) >= NUMBER__min_hidden_length:
            values.add(str(value))


def hide_values(text: str, values) -> str:
    """
    text with every value in values replaced by <redacted> where it stands as a word of its own: not inside a longer word or number, so that
    a parameter "user" leaves relation "user_account" as it is. The longest first
    """
    if not values or not isinstance(text, str):
        return text
    for value in sorted(values, key=len, reverse=True):
        if value in text:
            text = re.sub(r"(?<![\w.@-])" + re.escape(value) + r"(?![\w@-])", VALUE__redacted, text)
    return text


def report_text(text: str) -> str:
    """
    Any text of a report, as the last step: without the query string of a URL and without anything shaped like an e-mail address
    """
    if not isinstance(text, str):
        return text
    return REGEX__email.sub(EMAIL__shown, REGEX__url_query.sub(r"\1?" + VALUE__redacted, text))


def account_text(account_id) -> str:
    """
    The account as a report names it: by its id, which is a random UUID for every account but JAAQL's own roles and one made with a role of
    its choosing (attach_as); an id that is an e-mail address is not shown
    """
    if account_id is None:
        return "-"
    account = _printable(str(account_id))
    return ACCOUNT__email_id if "@" in account else account


class Label:
    """
    What a query is, for the report and for Sentinel's cooldown: <kind>:<name>, or for /execute <kind>:<ref> for the compiled query that
    took longest of those that ran (refs: {query key: "<file>:<index>"}). A transform without one is labelled from its SQL
    """
    __slots__ = ("kind", "name", "refs")

    def __init__(self, kind: str, name: str = None, refs: dict = None):
        self.kind = kind
        self.name = name
        self.refs = refs


class Measurement:
    __slots__ = ("scope", "label", "application", "database", "statements", "end_seconds", "ended_with", "failure")

    def __init__(self, scope: Scope, label: Label, application: str, database: str):
        self.scope = scope
        self.label = label
        self.application = application
        self.database = database
        # (query key, statement text as sent with its :parameters, {parameter: value}, {#parameter: value as sent} (or their names), seconds)
        self.statements = []
        self.end_seconds = 0.0
        self.ended_with = None
        self.failure = None

    def statement(self, query_key, text, parameters: dict, encrypted_names, timing: list):
        self.statements.append((query_key, text, parameters, encrypted_names, sum(timing) if timing else 0.0))

    def total(self) -> float:
        return sum(statement[4] for statement in self.statements) + self.end_seconds

    def finish(self):
        total = self.total()
        if total > THRESHOLD_SECONDS:
            try:
                _slow(self, total)
            except Exception as ex:
                print(ERR__report_failed % (type(ex).__name__, str(ex)[:200]))


def start(label: Label, operation, db_interface) -> Measurement:
    """
    A measurement for one transform, or None (nothing is timed) when slow-query reports are off or the transform runs outside a scope that
    times its queries
    """
    if not THRESHOLD_SECONDS > 0:
        return None
    scope = _scope.get()
    if scope is None or not scope.slow:
        return None
    application = operation.get(KEY__application) if isinstance(operation, dict) else None
    return Measurement(scope, label, application if isinstance(application, str) else None, getattr(db_interface, "db_name", None))


# Throttle -----------------------------------------------------------------------------------------------------------------------------

DECISION__report = "reported"
DECISION__repeat = "repeat, not reported"
DECISION__capped = "over %d reports this hour, not reported" % SLOW_QUERY__max_reports_per_hour
DECISION__account_capped = "over %d reports this hour for this account, not reported" % SLOW_QUERY__max_reports_per_account_per_hour


def _now() -> float:
    return time.monotonic()


class Throttle:
    """
    Which reports a process makes: one per identity an hour, counting its runs in between into its next report, at most max_per_hour reports
    an hour and max_per_account of them for one account, and at most max_tracked identities kept track of. limits() gives those three, read
    at every decision. Slow-query reports and server-error reports have one each, so neither spends the other's budget
    """

    def __init__(self, limits):
        self.limits = limits
        self.lock = threading.Lock()
        # identity -> [monotonic time of its last report or None (never reported), runs since, slowest of those, time of its last run],
        # the one longest not seen first
        self.identities = OrderedDict()
        # (monotonic time, account id or None) of each report in the last hour
        self.reported_at = deque()

    def reset(self):
        with self.lock:
            self.identities.clear()
            self.reported_at.clear()

    @staticmethod
    def _recently_reported(entry, now) -> bool:
        return entry[0] is not None and now - entry[0] < SLOW_QUERY__repeat_seconds

    def _forget(self, now, max_per_hour: int, max_tracked: int):
        # The identities not seen for a day, then beyond max_tracked the ones longest not seen, never one reported in the last hour (there
        # are at most max_per_hour of those), which would be reported again
        while self.identities:
            identity, entry = next(iter(self.identities.items()))
            if now - entry[3] < FORGET__seconds:
                break
            del self.identities[identity]
        excess = len(self.identities) - max_tracked
        if excess > 0:
            oldest = islice(self.identities.items(), excess + max_per_hour)
            for identity in [identity for identity, entry in oldest if not self._recently_reported(entry, now)][:excess]:
                del self.identities[identity]

    @staticmethod
    def _counted(entry, seconds: float, decision: str):
        entry[1] += 1
        entry[2] = max(entry[2], seconds)
        return decision, None

    def decide(self, identity: str, seconds: float = 0.0, account_id=None):
        """
        (DECISION__report, (runs since its last report, slowest of those)) when a report is to be made, else (the reason, None)
        """
        max_per_hour, max_per_account, max_tracked = self.limits()
        now = _now()
        with self.lock:
            entry = self.identities.pop(identity, None)
            if entry is None:
                entry = [None, 0, 0.0, now]
            entry[3] = now
            self.identities[identity] = entry
            self._forget(now, max_per_hour, max_tracked)
            if self._recently_reported(entry, now):
                return self._counted(entry, seconds, DECISION__repeat)
            while self.reported_at and now - self.reported_at[0][0] >= HOUR:
                self.reported_at.popleft()
            if len(self.reported_at) >= max_per_hour:
                return self._counted(entry, seconds, "over %d reports this hour, not reported" % max_per_hour)
            if account_id is not None and sum(1 for _, reported_for in self.reported_at if reported_for == account_id) >= max_per_account:
                return self._counted(entry, seconds, "over %d reports this hour for this account, not reported" % max_per_account)
            repeats = (entry[1], entry[2])
            entry[0], entry[1], entry[2] = now, 0, 0.0
            self.reported_at.append((now, account_id))
            return DECISION__report, repeats


_slow_query_throttle = Throttle(lambda: (SLOW_QUERY__max_reports_per_hour, SLOW_QUERY__max_reports_per_account_per_hour,
                                         SLOW_QUERY__max_tracked_queries))
_identities = _slow_query_throttle.identities
_reported_at = _slow_query_throttle.reported_at


def reset_throttle():
    _slow_query_throttle.reset()


def _throttle(identity: str, seconds: float, account_id=None):
    return _slow_query_throttle.decide(identity, seconds, account_id)


# The report ---------------------------------------------------------------------------------------------------------------------------

def _sha1(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8", "replace")).hexdigest()


def _collapse(text: str) -> str:
    return " ".join(str(text).split())


def _masked_statement(text: str) -> str:
    """
    A statement as the request wrote it, with the text of each encrypted literal (#'...', which the database only ever sees encrypted) replaced
    by <encrypted>: the literals InterpretJAAQL.encrypt_literals encrypts, found by the same scan, so a #' in a comment, an ordinary literal
    such as '#', a "..." identifier or a dollar-quoted body opens none. A #' that is never closed is none either: JAAQL sends it as written
    """
    if "#'" not in text:
        return text
    # Imported here, as interpret_jaaql imports this module
    from jaaql.interpreter.interpret_jaaql import _scan_encrypted_literals
    return LITERAL__encrypted.join(_scan_encrypted_literals(text)[0])


def _masked(text: str) -> str:
    """
    Free text (a message quoting a statement, a request's inputs other than its SQL) with the text of every encrypted literal replaced by
    <encrypted>. Without the SQL around it there is no telling which #' opens one: the #' that ends an ordinary literal such as '#' reads as
    one that runs to the next quote, which may open the real one. So every #' is taken to open one, also inside another's text, and all the
    text they cover is masked: more than the literals, never less
    """
    if "#'" not in text:
        return text
    spans = []
    start = text.find("#'")
    while start != -1:
        literal = REGEX__encrypted_literal.match(text, start)
        if literal is not None:
            if spans and start + 2 <= spans[-1][1]:
                spans[-1][1] = max(spans[-1][1], literal.end() - 1)
            else:
                spans.append([start + 2, literal.end() - 1])
        start = text.find("#'", start + 1)
    parts = []
    last = 0
    for begin, end in spans:
        parts.append(text[last:begin])
        parts.append(VALUE__encrypted)
        last = end
    parts.append(text[last:])
    return "".join(parts)


def _masked_strings(value, mask, depth: int = 0):
    # value with mask applied to every string in it, at any depth
    if depth > VALUE__max_depth:
        return VALUE__redacted
    if isinstance(value, str):
        return mask(value)
    if isinstance(value, dict):
        return {key: _masked_strings(inner, mask, depth + 1) for key, inner in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked_strings(inner, mask, depth + 1) for inner in value]
    return value


def _printable(text: str) -> str:
    # One line of printable characters, whatever a request named its procedure, template or application
    return "".join(ch if ch.isprintable() else "?" for ch in _collapse(text))


def _ref_of(label: Label, query_key):
    return label.refs.get(query_key) if label is not None and label.refs else None


def label_of(measurement: Measurement) -> str:
    return _printable(_label_of(measurement))


def _label_of(measurement: Measurement) -> str:
    label = measurement.label
    if label is not None and label.refs:
        # The compiled query that took longest: a request picks which ones it runs, so naming them all would make every combination a
        # query of its own
        slowest = None
        for statement in measurement.statements:
            ref = label.refs.get(statement[0])
            if ref is not None and (slowest is None or statement[4] > slowest[1]):
                slowest = (ref, statement[4])
        return label.kind + ":" + (slowest[0] if slowest is not None else next(iter(label.refs.values())))
    if label is not None and label.name is not None:
        return label.kind + ":" + str(label.name)
    texts = [_masked_statement(str(statement[1])) for statement in measurement.statements]
    if len(texts) == 1:
        match = REGEX__procedure_call.match(texts[0])
        if match is not None and REGEX__procedure_name.fullmatch(match.group(1)) is not None:
            return "proc:" + match.group(1)
    return "sql:" + _sha1("\n;\n".join(_collapse(text) for text in texts))[:12]


def source_system_of(application) -> str:
    return REGEX__source_system_unsafe.sub("-", (application or "").lower())[:SOURCE_SYSTEM__max_length] or SOURCE_SYSTEM__fallback


def short_label(label: str) -> str:
    # The label goes into source_file (varchar 255) with the prefix and the host: a long one is cut and keeps a hash of the whole
    room = SOURCE_FILE__max_length - len(SOURCE_FILE__prefix) - 1 - len(_host[:SOURCE_FILE__max_host_length])
    if len(label) <= min(LABEL__max_length, room):
        return label
    return label[:min(LABEL__cut_length, room - 13)] + "~" + _sha1(label)[:12]


def source_file_of(label: str) -> str:
    return SOURCE_FILE__prefix + short_label(label) + "@" + _host[:SOURCE_FILE__max_host_length]


def _ascii(text: str) -> str:
    return "".join(ch if " " <= ch <= "~" else "?" for ch in text)


def _where(scope: Scope) -> str:
    return scope.background if scope.background is not None else (scope.method or "") + " " + (scope.path or scope.route or "")


def _location(scope: Scope) -> str:
    if scope.background is not None:
        return (_public_url or _host) + " (" + scope.background + ")"
    return (_public_url or "") + _api_prefix + (scope.path or scope.route or "")


def _seconds(value: float) -> str:
    return "%.2f s" % value


def _redacted(value, secrets: set, depth: int = 0):
    """
    The value with the value of every entry whose name matches SLOW_QUERY__redacted_key replaced by <redacted>, at any depth and inside
    JSON text; each scalar replaced is added to secrets
    """
    if depth > VALUE__max_depth:
        return VALUE__redacted
    if isinstance(value, dict):
        redacted = {}
        for key, inner in value.items():
            if SLOW_QUERY__redacted_key.search(str(key)):
                _collect(inner, secrets, depth + 1)
                redacted[key] = VALUE__redacted
            else:
                redacted[key] = _redacted(inner, secrets, depth + 1)
        return redacted
    if isinstance(value, (list, tuple)):
        return [_redacted(inner, secrets, depth + 1) for inner in value]
    if isinstance(value, str) and value.lstrip().startswith(("{", "[")):
        try:
            parsed = json.loads(value)
        except (ValueError, RecursionError):
            return value
        if isinstance(parsed, (dict, list)):
            redacted = _redacted(parsed, secrets, depth + 1)
            if redacted != parsed:
                return json.dumps(redacted, ensure_ascii=False)
    return value


def _collect(value, secrets: set, depth: int):
    if depth > VALUE__max_depth or value is None or isinstance(value, bool):
        return
    if isinstance(value, dict):
        for inner in value.values():
            _collect(inner, secrets, depth + 1)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            _collect(inner, secrets, depth + 1)
    elif str(value) != "":
        secrets.add(str(value))


def _hidden_of(measurement: Measurement) -> (set, set):
    # What the report's text never shows: the values of the person the request handles and of its secrets, wherever they stand, and the
    # values of its parameters where they stand as words of their own (hide_values)
    secrets = set(measurement.scope.personal)
    values = set()
    for statement in measurement.statements:
        _redacted(statement[2] or {}, secrets)
        parameter_values(statement[2] or {}, values)
        if isinstance(statement[3], dict):
            parameter_values(statement[3], values)
    return secrets, values


def _hidden(text: str, secrets: set, values: set) -> str:
    return report_text(hide_values(_without(text, secrets), values))


def failure_line(failure) -> str:
    """
    The first line of what a failure says, as JAAQL's log says it: a database error by logged_errors' line (PostgreSQL's first line, its
    SQLSTATE and where, never its DETAIL, HINT, QUERY or CONTEXT, nor a handled error's messages), anything else by its message's first line,
    with the text of every encrypted literal it quotes masked
    """
    described = logged_errors.described(failure)
    if described is not None:
        return described
    message = getattr(failure, "message", None)
    if isinstance(message, dict):
        # A dict query's wrapper, {error, set, query, parameters}: the error only
        message = message.get("error")
    if message is None:
        message = str(failure)
    elif not isinstance(message, str):
        message = json.dumps(message, default=str)
    lines = [line for line in str(message).strip().splitlines() if line.strip()]
    # An error can quote the statement as the request wrote it, encrypted literals and all
    return _masked(lines[0].strip()) if lines else ""


def _outcome(failure, secrets: set, values: set = frozenset()) -> str:
    if failure is None:
        return "completed"
    return "failed - " + type(failure).__name__ + ": " + _hidden(failure_line(failure), secrets, values)[:OUTCOME__max_length]


def _parameters(parameters: dict, encrypted_names) -> str:
    kinds = parameter_kinds(parameters, encrypted_names)
    return "\tParameters, values not shown: " + kinds + "\n" if kinds else ""


def _statement_text(text) -> str:
    text = _masked_statement(str(text))
    if len(text) > STATEMENT__max_length:
        text = text[:STATEMENT__max_length] + "\n[statement truncated]"
    return "".join("\t" + line + "\n" for line in text.strip("\r\n").splitlines())


def stacktrace_of(measurement: Measurement, total: float, label: str, application: str, repeats) -> str:
    scope = measurement.scope
    statements = measurement.statements
    statement_seconds = sum(statement[4] for statement in statements)
    ended_with = measurement.ended_with or "end of transaction"
    if scope.background is not None:
        route = "Background: " + scope.background + " on " + (_public_url or _host)
        account = ""
        so_far = ""
    else:
        route = "Route: " + _printable(_where(scope)) + " on " + (_public_url or _host)
        account = " | account: " + account_text(scope.account_id)
        so_far = "; request time so far " + _seconds(time.perf_counter() - scope.started)
    secrets, values = _hidden_of(measurement)
    lines = [
        "Slow query: " + _seconds(total) + ", over the %g s threshold" % THRESHOLD_SECONDS,
        "Query: " + label,
        "Outcome: " + _outcome(measurement.failure, secrets, values),
        route,
        "Application: " + _printable(application or "-") + " | database: " + (measurement.database or "-") + account,
        "At: " + datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC") + " | JAAQL " + VERSION + " | worker pid " + str(os.getpid()),
        "Database time: " + _seconds(total) + " = statements " + _seconds(statement_seconds) + " + " + ended_with + " " +
        _seconds(measurement.end_seconds),
        "  (wall clock in this worker, to which its other requests add while they hold it; not counted: authorization verification and "
        "connection checkout" + so_far + ")",
    ]
    if repeats is not None and repeats[0] > 0:
        lines.append("Repeats: %d more slow run%s of this query in this worker since its last report, slowest %s" % (
            repeats[0], "" if repeats[0] == 1 else "s", _seconds(repeats[1])))
    text = "\n".join(lines) + "\n"
    for idx, (query_key, statement_text, parameters, encrypted_names, seconds) in enumerate(statements[:STATEMENTS__max_listed]):
        ref = _ref_of(measurement.label, query_key)
        text += "\nStatement %d of %d | query key %s%s | %s\n" % (idx + 1, len(statements), query_key,
                                                                 "" if ref is None else ", compiled query " + _printable(ref), _seconds(seconds))
        text += _statement_text(statement_text) + _parameters(parameters, encrypted_names)
    if len(statements) > STATEMENTS__max_listed:
        rest = statements[STATEMENTS__max_listed:]
        text += "\n... and %d more statements, %s together\n" % (len(rest), _seconds(sum(statement[4] for statement in rest)))
    # Without the trailing newline, which Sentinel's ingest route strips
    return (text if len(text) <= STACKTRACE__max_length else text[:STACKTRACE__max_length] + "\n[report truncated]").rstrip("\n")


def condensed_of(total: float, label: str, measurement: Measurement) -> str:
    condensed = "Slow query: " + _seconds(total) + " " + label
    if label.startswith("sql:") and measurement.statements:
        condensed += " " + _printable(_masked_statement(str(measurement.statements[0][1])))[:SQL_PREVIEW__length]
    return condensed[:ERROR_CONDENSED__max_length]


def payload_of(measurement: Measurement, total: float, label: str, application: str, repeats) -> dict:
    # Exactly the keys Sentinel's ingest route binds, all of them: it refuses a report with any other key
    user_agent = measurement.scope.user_agent
    return {
        "location": report_text(_location(measurement.scope))[:LOCATION__max_length],
        "source_file": source_file_of(label),
        "error_condensed": report_text(condensed_of(total, short_label(label), measurement))[:ERROR_CONDENSED__max_length],
        "file_line_number": None,
        "file_col_number": None,
        "version": ("JAAQL " + VERSION)[:VERSION__max_length],
        "source_system": source_system_of(application),
        "stacktrace": report_text(stacktrace_of(measurement, total, label, application, repeats)),
        # Encrypted at rest by Sentinel, which encodes ASCII only
        "user_agent": _ascii(user_agent)[:USER_AGENT__max_length] if user_agent else "JAAQL/" + VERSION,
    }


def is_tooling(scope: Scope, application: str = None) -> bool:
    # Admin tooling, not the application: a request whose queries name no application, on jaaql-monitor's route or with a bypass key
    return scope.background is None and not (application or scope.application) and \
        (scope.bypass or scope.route in SLOW_QUERY__unreported_without_application)


def _slow(measurement: Measurement, total: float):
    scope = measurement.scope
    application = measurement.application or scope.application
    if is_tooling(scope, application):
        return
    label = label_of(measurement)
    # One line, whatever the request named its application or path
    line = LINE__slow_query % (total, label, _printable(_where(scope)), _printable(application or "-"))
    if not sentinel.is_configured():
        print(line)
        return
    decision, repeats = _throttle(source_system_of(application) + ":" + source_file_of(label), total, scope.account_id)
    if decision == DECISION__report and not sentinel.send(payload_of(measurement, total, label, application, repeats)):
        decision = "Sentinel queue full, not reported"
    print(line + " - " + decision)
