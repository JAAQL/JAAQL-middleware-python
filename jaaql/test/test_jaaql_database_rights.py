"""
Database jaaql fails closed, and a closed box is impossible to miss. Every boot secures it (jaaql/scripts/secure_jaaql_rights.sql,
JAAQLModel.secure_on_bootup); should that fail, at boot, at an install or after JAAQL's migrations, the box answers everyone but its own tools
503, and each worker keeps trying, about once a minute for the whole box, until one has secured it, which opens every worker at once (the
state is shared with the master that forked them). What it says, and where:
- a success logs what securing took away and one line saying the box's state, in gunicorn.log and in the container's own output (docker
  logs and the journal, as boxes keep it), and, after a closure, that the box is open again;
- a closure logs a report naming what is left and the statement that removes it, in both, when it closes, when the reason changes and every
  hour while it stays closed: a bounded number of lines an hour, not one per attempt and worker;
- Sentinel, where the box reports to one, is told when the box closes, reminded every six hours, and told when it opens;
- outsiders are told it is being put right for the first minutes, then that it stays closed until its administrator puts it right;
- the box's own tools are served, and every answer to them carries X-JAAQL-Closed saying since when and why.
A failure after the migrations no longer fails /internal/migrations, so the migrations manager still runs its later steps. And whatever that
state, /submit, /call-proc and /execute refuse database jaaql to every account but jaaql, a superuser and dba, naming the account refused.
Since the leftovers of the review before 5.3.39 (card jZNbTBpc): an open box whose securing has to wait behind another session's lock stays
open and tries again (it closed for about half a minute); a name that holds a newline cannot forge a line in either log or in Sentinel's
report; and X-JAAQL-Closed is on every answer to the box's own tools, a 401 and a 404 too.

    python -m unittest jaaql.test.test_jaaql_database_rights

Needs only the package's requirements: the database is replaced (test_jaaql_database_securing_postgres has the states against a real one)
"""
import contextlib
import importlib.util
import io
import os
import re
import tempfile
import threading
import time
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import DB__jaaql, ENDPOINT__is_alive
from jaaql.db import db_utils_no_circ
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.mvc import box_peer, model, jaaql_database_rights
from jaaql.mvc.jaaql_database_rights import SecuringState, SharedFlag, jaaql_database_guard, ERR__jaaql_database_unsecured, \
    ERR__jaaql_database_closed, ERR__jaaql_database_refused, ERR__database_choice_refused, ERR__application_in_jaaql_database, \
    JaaqlDatabaseUnsecured, Finding, HEADER__closed, NOTICE__seconds, REPORT__seconds, SECURE__opening_seconds, Secured
from jaaql.constants import VERSION
from jaaql.mvc.model import JAAQLModel
from jaaql.utilities import sentinel
from jaaql.test.test_slow_queries import SlowQueryCase

GUNICORN_CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docker", "gunicorn_config.py")
SENTINEL_KEYS = {"location", "source_file", "error_condensed", "file_line_number", "file_col_number", "version", "source_system", "stacktrace",
                 "user_agent"}
LEFT = [Finding("owner", "registered", "registered", "itself", "TABLE public.handmade", "OWNER", None,
                "ALTER TABLE public.handmade OWNER TO jaaql", False, 3),
        Finding("right", "registered", '"helper"', "member", "email_template", "INSERT", "dba",
                'REVOKE INSERT ON TABLE email_template FROM "helper" CASCADE', True, 2)]


def securing_model(secure, state=None):
    # What try_to_secure_jaaql_database, keep_jaaql_database_secured, secure_on_bootup and execute_migrations need of a model
    stub = SimpleNamespace(is_container=True, has_installed=True, jaaql_database_secured=state or SecuringState(False), securing_retries=False,
                           secure_jaaql_database=secure, local_super_access_key="k", local_jaaql_access_key="j",
                           jaaql_lookup_connection=None, config=None, is_super_admin=lambda connection: None)
    for method in ["try_to_secure_jaaql_database", "keep_jaaql_database_secured", "_say", "_report_closed", "jaaql_database_closed_answer",
                   "jaaql_database_closed_header", "_keep_open_and_retry"]:
        setattr(stub, method, getattr(JAAQLModel, method).__get__(stub))
    stub.reload_cache = mock.Mock()
    stub.apply_public_frames = mock.Mock()
    stub.keep_closed_since = mock.Mock()
    stub.first_start_on_version = SharedFlag(False)
    return stub


def failing(times, error="permission denied for table remote_procedure", errors=None):
    calls = []

    def secure(on_locked=None):
        calls.append(time.monotonic())
        if on_locked is not None:
            on_locked()
        if len(calls) <= times:
            raise (errors(len(calls)) if errors is not None else Exception(error))
        return ["took away: registered may INSERT on email_template (granted by dba) [REVOKE INSERT ON TABLE email_template FROM "
                "registered CASCADE, as dba]"] if len(calls) == times + 1 else []
    secure.calls = calls
    return secure


class Clock:
    # time.time for the model, moved by hand
    def __init__(self):
        self.now = 1_800_000_000.0

    def __call__(self):
        return self.now


class OutputCase(unittest.TestCase):
    """
    What the model prints (gunicorn.log) and what it writes into the container's own output (a file here, /proc/1/fd/1 on a box)
    """

    def setUp(self):
        self.printed = io.StringIO()
        self.quiet = contextlib.ExitStack()
        self.quiet.enter_context(contextlib.redirect_stdout(self.printed))
        self.quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
        handle, self.output = tempfile.mkstemp()
        os.close(handle)
        self.quiet.enter_context(mock.patch.object(jaaql_database_rights, "CONTAINER__output", self.output))
        self.quiet.enter_context(mock.patch.dict(os.environ, {"LOG_TO_OUTPUT": ""}))

    def tearDown(self):
        self.quiet.close()
        os.unlink(self.output)

    def log_lines(self, prefix=""):
        return [line for line in self.printed.getvalue().splitlines() if line.startswith(prefix)]

    def container_lines(self, prefix=""):
        with open(self.output, encoding="utf-8") as file:
            return [line for line in file.read().splitlines() if line.startswith(prefix)]


class TestFailingClosed(OutputCase):

    def test_the_state_is_shared_with_every_process_forked_after_it_was_made(self):
        if not hasattr(os, "fork"):
            self.skipTest("no fork here")
        flag, state = SharedFlag(False), SecuringState(False)
        child = os.fork()
        if child == 0:
            flag.set(True)
            state.claim_attempt(100.0)
            state.closed(state.next_sequence(), 100.0, b"reason", "the reason")
            os._exit(0)
        os.waitpid(child, 0)
        self.assertTrue(flag.get())
        self.assertEqual(100.0, state.closed_since())
        self.assertIn("attempt 1: the reason", state.closed_header())
        self.assertEqual(2, state.claim_attempt(101.0))

    def test_a_failed_attempt_closes_the_box_and_says_so_and_a_successful_one_opens_it_and_says_that(self):
        stub = securing_model(failing(1))
        stub.jaaql_database_secured.set(True)
        self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        self.assertFalse(stub.jaaql_database_secured.get())
        for lines in [self.log_lines("JAAQL IS CLOSED"), self.container_lines("JAAQL IS CLOSED")]:
            self.assertEqual(1, len(lines), lines)
            self.assertIn("(boot, attempt 1): permission denied for table remote_procedure", lines[0])
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "retry"))
        self.assertTrue(stub.jaaql_database_secured.get())
        for lines in [self.log_lines(), self.container_lines()]:
            self.assertEqual(1, len([line for line in lines if line.startswith("Database jaaql is secured") and "(retry)" in line]), lines)
            self.assertEqual(1, len([line for line in lines if line.startswith("Database jaaql (retry): took away: registered may INSERT")]))
            opened = [line for line in lines if line.startswith("JAAQL IS OPEN again")]
            self.assertEqual(1, len(opened), lines)
            self.assertIn("(retry, attempt 2) after being closed since", opened[0])

    def test_what_is_left_is_named_with_the_statement_that_removes_it(self):
        stub = securing_model(failing(1, errors=lambda n: JaaqlDatabaseUnsecured(LEFT, {
            LEFT[1].statement: "permission denied"})))
        JAAQLModel.try_to_secure_jaaql_database(stub, "boot")
        lines = self.container_lines("JAAQL IS CLOSED")
        self.assertEqual(3, len(lines), lines)
        # One that keeps the box closed and one PostgreSQL refused: counted apart, as the second is one securing takes by itself
        self.assertIn("securing ran, but 2 rights are still in place in database jaaql: 1 that it does not take away by itself, and 1 that "
                      "PostgreSQL refused to take away or that came while it ran", lines[0])
        self.assertEqual("JAAQL IS CLOSED: registered owns table public.handmade, and so has every right on it. Run as a superuser in database "
                         "jaaql: ALTER TABLE public.handmade OWNER TO jaaql;", lines[1])
        self.assertEqual('JAAQL IS CLOSED: registered may INSERT on email_template through "helper", a role it is a member of (granted by dba). '
                         'To remove it by hand, run as a superuser in database jaaql: SET ROLE dba; REVOKE INSERT ON TABLE email_template '
                         'FROM "helper" CASCADE; RESET ROLE; Securing ran this and PostgreSQL refused it: permission denied', lines[2])
        self.assertEqual(lines, self.log_lines("JAAQL IS CLOSED"))
        # The box's own tools are told the same, short
        header = stub.jaaql_database_closed_header()
        self.assertTrue(header.startswith("since "), header)
        self.assertIn("attempt 1: securing ran, but 2 rights are still in place in database jaaql: 1 that it does not take away by itself, "
                      "and 1 that PostgreSQL refused to take away or that came while it ran; the first: registered owns table public.handmade",
                      header)
        self.assertLessEqual(len(header), jaaql_database_rights.HEADER__closed_max_length)

    def test_a_closed_box_says_so_once_an_hour_and_when_the_reason_changes_not_at_every_attempt(self):
        # A day closed, one attempt a minute: before this, every attempt of every worker wrote its traceback and line to gunicorn.log (about
        # 1,555 lines an hour, review of 5.3.38) and nothing reached the container's output
        clock = Clock()
        reasons = {"now": "permission denied for table remote_procedure"}
        stub = securing_model(failing(10 ** 6, errors=lambda n: Exception(reasons["now"])))
        with mock.patch.object(jaaql_database_rights, "now", clock):
            for minute in range(24 * 60):
                if minute == 90:
                    reasons["now"] = "canceling statement due to lock timeout"
                JAAQLModel.try_to_secure_jaaql_database(stub, "retry by worker 7")
                clock.now += 60
        closed = self.container_lines("JAAQL IS CLOSED")
        # When it closed (minute 0), an hour later, when the reason changed (minute 90), then every hour from then: minutes 150 to 1410
        minutes = [0, 60, 90] + list(range(150, 24 * 60, 60))
        self.assertEqual(25, len(minutes))
        self.assertEqual([minute + 1 for minute in minutes], [int(re.search(r"attempt (\d+)\)", line).group(1)) for line in closed])
        self.assertEqual(closed, self.log_lines("JAAQL IS CLOSED"))
        self.assertEqual(len(closed), len(self.log_lines()))

    def test_two_reasons_that_take_turns_make_no_report_a_minute(self):
        # A lock timeout and a right left, taking turns at every attempt for a day: a change of reason is told at most every 10 minutes
        clock = Clock()
        stub = securing_model(failing(10 ** 6, errors=lambda n: Exception("canceling statement due to lock timeout" if n % 2 else
                                                                         "securing ran, but 1 right in database jaaql is left")))
        with mock.patch.object(jaaql_database_rights, "now", clock):
            for minute in range(24 * 60):
                JAAQLModel.try_to_secure_jaaql_database(stub, "retry by worker 7")
                clock.now += 60
        self.assertLessEqual(len(self.container_lines("JAAQL IS CLOSED")), 24 * 6 + 1)
        self.assertEqual(len(self.container_lines("JAAQL IS CLOSED")), len(self.log_lines("JAAQL IS CLOSED")))

    def test_an_attempt_that_finishes_late_never_overrules_a_later_one(self):
        # Attempts take their sequence number while they hold securing's advisory lock: the later one's outcome stands
        state = SecuringState(False)
        early, late = state.next_sequence(), state.next_sequence()
        self.assertIsNotNone(state.opened(late))
        self.assertIsNone(state.closed(early, 1.0, b"r", "stale"))
        self.assertTrue(state.get())
        self.assertIsNotNone(state.closed(state.next_sequence(), 2.0, b"r", "now"))
        self.assertIsNone(state.opened(late))
        self.assertFalse(state.get())

    def test_an_attempt_that_waits_too_long_for_another_changes_nothing(self):
        def overlapped(on_locked=None):
            raise jaaql_database_rights.AttemptOverlapped()
        for secured in [True, False]:
            stub = securing_model(overlapped)
            stub.jaaql_database_secured.set(secured)
            self.assertEqual(secured, JAAQLModel.try_to_secure_jaaql_database(stub, "after JAAQL's migrations"))
            self.assertEqual(secured, stub.jaaql_database_secured.get())
        self.assertEqual([], self.log_lines("JAAQL IS"))

    def test_an_open_box_that_waits_behind_another_sessions_lock_stays_open_and_tries_again(self):
        # The review's run: a securing after JAAQL's migrations that had to wait behind another session's uncommitted GRANT gave up after
        # 10 s, and the box answered everyone outside it 503 until a worker's retry opened it again, about half a minute later
        class LockWait(Exception):
            sqlstate = jaaql_database_rights.SQLSTATE__lock_not_available

        def lock_wait(n):
            return jaaql_database_rights.SecuringFailed("taking away registered may INSERT on remote_procedure (REVOKE INSERT ON TABLE "
                                                        "remote_procedure FROM registered CASCADE, as jaaql)",
                                                        LockWait("canceling statement due to lock timeout"))
        secure = failing(2, errors=lock_wait)
        stub = securing_model(secure)
        stub.jaaql_database_secured.set(True)
        with mock.patch.object(model, "SECURE__retry_seconds", (0.01,)):
            self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "after JAAQL's migrations"))
            self.assertTrue(stub.jaaql_database_secured.get())
            self.assertEqual("", stub.jaaql_database_closed_header())
            for _ in range(500):
                if len(secure.calls) >= 3 and not stub.securing_pending_retries:
                    break
                time.sleep(0.01)
        self.assertEqual(3, len(secure.calls))
        self.assertTrue(stub.jaaql_database_secured.get())
        self.assertFalse(stub.securing_pending)
        for lines in [self.log_lines(), self.container_lines()]:
            self.assertEqual([], [line for line in lines if "JAAQL IS" in line], lines)
            kept = [line for line in lines if "securing met another session changing the same rights (it waits at most 10s) and gave up" in line]
            self.assertEqual(2, len(kept), lines)
            self.assertTrue(kept[0].startswith("Database jaaql (after JAAQL's migrations, attempt 1): securing met another session"), kept[0])
            self.assertIn("canceling statement due to lock timeout). The box stays open, as it was secured and read back before; this worker "
                          "tries again in", kept[0])
            self.assertEqual(1, len([line for line in lines if line.startswith("Database jaaql is secured")]), lines)

    def test_a_box_not_open_yet_still_closes_when_its_securing_waits_behind_a_lock(self):
        # Until database jaaql is secured and read back, the box answers 503 to everyone outside it: a boot's wait closes it as before
        class LockWait(Exception):
            sqlstate = jaaql_database_rights.SQLSTATE__lock_not_available
        stub = securing_model(failing(1, errors=lambda n: jaaql_database_rights.SecuringFailed("running ended_sessions.sql",
                                                                                              LockWait("canceling statement due to lock timeout"))))
        self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        self.assertFalse(stub.jaaql_database_secured.get())
        self.assertEqual(1, len(self.log_lines("JAAQL IS CLOSED")))
        # And an open box closes for any other cause, as before
        stub = securing_model(failing(1))
        stub.jaaql_database_secured.set(True)
        self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "after JAAQL's migrations"))
        self.assertFalse(stub.jaaql_database_secured.get())

    def test_a_name_that_holds_a_newline_cannot_forge_a_line(self):
        # Role and object names went into gunicorn.log, the container's output and Sentinel's report as they were: a role named with a newline
        # (only a superuser or jaaql can make one) wrote a line of its own, such as one saying the box is open
        forged = 'x\nJAAQL IS OPEN again: database jaaql was secured (forged)\r\x1b[2K\u2028'
        left = [Finding("right", "registered", '"%s"' % forged, "member", "email_template", "INSERT", forged,
                        'REVOKE INSERT ON TABLE email_template FROM "%s" CASCADE' % forged, True, 2)]
        stub = securing_model(failing(1, errors=lambda n: JaaqlDatabaseUnsecured(left, {left[0].statement: "permission denied\nforged"})))
        stub.jaaql_database_secured.set(True)
        self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        taken = jaaql_database_rights.taken_text(left[0])
        stub = securing_model(lambda on_locked=None: (on_locked() if on_locked else None) or [taken])
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "retry"))
        for lines in [self.log_lines(), self.container_lines()]:
            self.assertEqual([], [line for line in lines if line.startswith("JAAQL IS OPEN") or line.startswith("forged")], lines)
            self.assertEqual(2, len([line for line in lines if line.startswith("JAAQL IS CLOSED")]), lines)
            self.assertEqual(1, len([line for line in lines if line.startswith("Database jaaql (retry): took away:")]), lines)
            self.assertTrue(any('"x\\nJAAQL IS OPEN again: database jaaql was secured (forged)\\r\\x1b[2K\\u2028"' in line
                                for line in lines), lines)
            for line in lines:
                self.assertTrue(line.isprintable(), line)
        self.assertEqual("a\\nb\\x00c\\td\u00e9", jaaql_database_rights.loggable("a\nb\x00c\td\u00e9"))

    def test_the_statement_to_run_by_hand_quotes_a_grantor_postgresql_needs_quoted(self):
        finding = Finding("right", "registered", "registered", "itself", "email_template", "INSERT", "3f2a9c1e-0b7d-4c55-9e21-7c3d2f1a0b9e",
                          "REVOKE INSERT ON TABLE email_template FROM registered CASCADE", True, 2)
        self.assertIn('SET ROLE "3f2a9c1e-0b7d-4c55-9e21-7c3d2f1a0b9e"; REVOKE', jaaql_database_rights.fix_of(finding))
        self.assertIn("SET ROLE dba; REVOKE", jaaql_database_rights.fix_of(finding._replace(grantor="dba")))
        self.assertIn('SET ROLE "user"; REVOKE', jaaql_database_rights.fix_of(finding._replace(grantor="user")))

    def test_a_boot_that_fails_to_secure_leaves_the_box_closed_and_still_grants_the_public_frames(self):
        stub = securing_model(failing(1))
        with mock.patch.object(model.DBPGInterface, "close_all_pools"):
            JAAQLModel.secure_on_bootup(stub)
        self.assertFalse(stub.jaaql_database_secured.get())
        stub.apply_public_frames.assert_called_once()
        stub = securing_model(failing(0))
        with mock.patch.object(model.DBPGInterface, "close_all_pools"):
            JAAQLModel.secure_on_bootup(stub)
        self.assertTrue(stub.jaaql_database_secured.get())

    def test_each_worker_keeps_trying_until_the_box_is_secured(self):
        secure = failing(3)
        stub = securing_model(secure)
        with mock.patch.object(model, "SECURE__retry_seconds", (0.01, 0.02)):
            JAAQLModel.keep_jaaql_database_secured(stub)
            JAAQLModel.keep_jaaql_database_secured(stub)
            for _ in range(500):
                if stub.jaaql_database_secured.get() and not stub.securing_retries:
                    break
                time.sleep(0.01)
        self.assertTrue(stub.jaaql_database_secured.get())
        self.assertEqual(4, len(secure.calls))
        # One report for the closure, the reason unchanged, and one line when it opened
        self.assertEqual(1, len(self.log_lines("JAAQL IS CLOSED")))
        self.assertEqual(1, len(self.log_lines("JAAQL IS OPEN again")))

    def test_the_workers_of_one_box_try_once_a_turn_between_them(self):
        # Two workers' loops on the state they share: an attempt one has just made is the other's for that turn too
        state = SecuringState(False)
        secure = failing(10 ** 6)
        workers = [securing_model(secure, state), securing_model(secure, state)]
        with mock.patch.object(model, "SECURE__retry_seconds", (0.1,)):
            for worker in workers:
                JAAQLModel.keep_jaaql_database_secured(worker)
            time.sleep(1.05)
            state.set(True)
            for _ in range(100):
                if not any(worker.securing_retries for worker in workers):
                    break
                time.sleep(0.01)
        self.assertLessEqual(len(secure.calls), 12)
        self.assertGreaterEqual(len(secure.calls), 6)

    def test_no_worker_tries_when_the_box_is_secured(self):
        secure = failing(0)
        stub = securing_model(secure)
        stub.jaaql_database_secured.set(True)
        JAAQLModel.keep_jaaql_database_secured(stub)
        self.assertFalse(stub.securing_retries)
        self.assertEqual([], secure.calls)

    def test_a_failure_after_the_migrations_answers_them_done_and_keeps_trying(self):
        stub = securing_model(failing(1))
        stub.keep_jaaql_database_secured = mock.Mock()
        with mock.patch.object(model, "run_migrations") as migrations, mock.patch.object(model, "get_base_url", return_value="http://box"):
            JAAQLModel.execute_migrations(stub, None)
        migrations.assert_called_once()
        self.assertFalse(stub.jaaql_database_secured.get())
        stub.keep_jaaql_database_secured.assert_called_once()

    def test_with_log_to_output_the_lines_are_written_once(self):
        # gunicorn's own output is the container's then
        stub = securing_model(failing(1))
        with mock.patch.dict(os.environ, {"LOG_TO_OUTPUT": "TRUE"}):
            JAAQLModel.try_to_secure_jaaql_database(stub, "boot")
        self.assertEqual([], self.container_lines())
        self.assertEqual(1, len(self.log_lines("JAAQL IS CLOSED")))

    def test_outsiders_are_told_it_is_being_put_right_then_that_it_stays_closed(self):
        clock = Clock()
        stub = securing_model(failing(10 ** 6))
        with mock.patch.object(jaaql_database_rights, "now", clock):
            self.assertEqual(ERR__jaaql_database_unsecured, stub.jaaql_database_closed_answer())
            JAAQLModel.try_to_secure_jaaql_database(stub, "boot")
            self.assertEqual(ERR__jaaql_database_unsecured, stub.jaaql_database_closed_answer())
            clock.now += SECURE__opening_seconds
            self.assertEqual(ERR__jaaql_database_closed, stub.jaaql_database_closed_answer())

    def test_gunicorn_secures_at_every_boot_and_every_worker_takes_over_a_failure(self):
        spec = importlib.util.spec_from_file_location("jaaql_test_gunicorn_config", GUNICORN_CONFIG)
        config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(config)
        calls = []
        booted = SimpleNamespace(install_on_bootup=lambda: calls.append("install"), secure_on_bootup=lambda: calls.append("secure"),
                                 set_jaaql_lookup_connection=lambda: calls.append("lookup"),
                                 keep_jaaql_database_secured=lambda: calls.append("keep"), reload_cache=lambda: None,
                                 query_cache_is_stale=lambda: False)
        config.when_ready(SimpleNamespace(app=SimpleNamespace(wsgi=lambda: SimpleNamespace(model=booted))))
        self.assertEqual(["install", "secure"], calls)
        with mock.patch("gevent.signal_handler"):
            config.post_worker_init(SimpleNamespace(wsgi=SimpleNamespace(model=booted)))
        self.assertEqual(["install", "secure", "lookup", "keep"], calls)


TAKEN = ["took away: registered may DELETE on account (granted by jaaql) [REVOKE DELETE ON TABLE account FROM registered CASCADE, as jaaql]",
         "took away: registered may INSERT on application (granted by jaaql) [REVOKE INSERT ON TABLE application FROM registered CASCADE, as "
         "jaaql]",
         "took away: the anonymous account is a member of registered (granted by jaaql), and so has that role's rights [REVOKE registered "
         "FROM \"0c7f\" CASCADE, as jaaql]"]
REPLACED = "JAAQL's own create_account(text) could not be replaced in place (it returns text where JAAQL's returns postgres_role): dropped"


def secured(*returned):
    # Securing that succeeds at every call, the nth call returning returned[n] (the last one repeated)
    calls = []

    def secure(on_locked=None):
        if on_locked is not None:
            on_locked()
        calls.append(1)
        return returned[min(len(calls), len(returned)) - 1]
    return secure


class TestWhatAStartOfTheBoxKnowsOfTheOneBefore(OutputCase):
    """
    What securing keeps in database jaaql from one start to the next (jaaql/scripts/securing_state.sql): the JAAQL version that last secured
    it, so that what the first start of a version takes away is told in one line, and since when the box has been closed
    """

    def test_the_first_start_of_a_version_tells_its_clean_up_in_one_line(self):
        first = Secured([REPLACED] + TAKEN, first=True, taken_from={"registered": 2, "the anonymous account": 1})
        after_migrations = Secured(TAKEN[:1], first=False, taken_from={"registered": 1})
        stub = securing_model(secured(first, after_migrations))
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        summary = ("Database jaaql (boot): the first start of JAAQL %s here took away 3 rights (registered 2, the anonymous account 1), the "
                   "one-time clean-up expected after an install or an upgrade from a JAAQL older than 5.3.38; each is listed in gunicorn.log"
                   % VERSION)
        container = self.container_lines()
        self.assertEqual(["Database jaaql (boot): " + REPLACED, summary], container[:2])
        self.assertTrue(container[2].startswith("Database jaaql is secured"), container)
        self.assertEqual(3, len(container), container)
        self.assertEqual(["Database jaaql (boot): " + line for line in TAKEN], self.log_lines()[:3])
        self.assertEqual(container, self.log_lines()[3:])
        # The same start, after JAAQL's migrations (secured_by is this version by now): still the first start's clean-up
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "after JAAQL's migrations"))
        self.assertEqual(1, len(self.container_lines("Database jaaql (after JAAQL's migrations): the first start of JAAQL")))
        self.assertEqual([], self.container_lines("Database jaaql (after JAAQL's migrations): took away"))
        self.assertEqual(4, len(self.log_lines("Database jaaql (boot): took away")) + len(self.log_lines(
            "Database jaaql (after JAAQL's migrations): took away")))

    def test_a_right_taken_at_a_later_start_keeps_its_own_line(self):
        stub = securing_model(secured(Secured(TAKEN[:1], first=False, taken_from={"registered": 1})))
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        for lines in [self.container_lines(), self.log_lines()]:
            self.assertEqual("Database jaaql (boot): " + TAKEN[0], lines[0])
            self.assertEqual([], [line for line in lines if "first start" in line])

    def test_a_first_start_that_takes_nothing_says_nothing_of_it(self):
        stub = securing_model(secured(Secured([], first=True)))
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        self.assertEqual(1, len(self.container_lines()))
        self.assertTrue(self.container_lines()[0].startswith("Database jaaql is secured"))

    def test_a_box_that_closes_notes_since_when_once(self):
        clock = Clock()
        stub = securing_model(failing(3))
        with mock.patch.object(jaaql_database_rights, "now", clock):
            for _ in range(3):
                self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "retry by worker 7"))
                clock.now += 60
        stub.keep_closed_since.assert_called_once_with(1_800_000_000.0)

    def test_a_box_started_again_while_it_was_closed_says_once_that_it_is_open_again(self):
        # Closed in the start before this one (a docker restart, a reboot, a rebuild): this start's own state knows nothing of it
        clock = Clock()
        closed_at = clock.now - 2 * 3600
        stub = securing_model(secured(Secured([], closed_since=closed_at), Secured([])))
        with mock.patch.object(jaaql_database_rights, "now", clock):
            self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
            self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "after JAAQL's migrations"))
        for lines in [self.container_lines("JAAQL IS OPEN again"), self.log_lines("JAAQL IS OPEN again")]:
            self.assertEqual(["JAAQL IS OPEN again: database jaaql was secured (boot, attempt 1) after being closed since %s (2 hours 0 minutes)"
                              % jaaql_database_rights.moment(closed_at)], lines)


class TestSentinelIsTold(SlowQueryCase):
    """
    Through the stub of Sentinel's ingest route the other reports of JAAQL's are tested against (test_slow_queries)
    """

    def setUp(self):
        super().setUp()
        self.quiet = contextlib.ExitStack()
        self.quiet.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
        self.quiet.enter_context(mock.patch.object(jaaql_database_rights, "CONTAINER__output", os.devnull))

    def tearDown(self):
        self.quiet.close()
        super().tearDown()

    def test_when_the_box_closes_every_six_hours_while_it_stays_closed_and_when_it_opens(self):
        clock = Clock()
        secure = failing(13 * 60, errors=lambda n: JaaqlDatabaseUnsecured(LEFT, {}))
        stub = securing_model(secure)
        with mock.patch.object(jaaql_database_rights, "now", clock):
            while JAAQLModel.try_to_secure_jaaql_database(stub, "retry by worker 7") is False:
                clock.now += 60
        # Closed at 0, reminded at 6 and 12 hours, opened after 13
        self.assertTrue(self.stub.wait_for(4))
        time.sleep(0.2)
        bodies = self.stub.bodies()
        self.assertEqual(4, len(bodies), [body["error_condensed"] for body in bodies])
        for body in bodies:
            self.assertEqual(SENTINEL_KEYS, set(body))
        sources = [body["source_file"].split("@")[0] + "@" for body in bodies]
        self.assertEqual(["jaaql-closed@"] * 3 + ["jaaql-opened@"], sources)
        self.assertTrue(bodies[0]["error_condensed"].startswith("JAAQL is closed to everyone but the box's own tools: securing ran, but 2 rights"))
        self.assertTrue(bodies[1]["error_condensed"].startswith("JAAQL is still closed, since "), bodies[1]["error_condensed"])
        self.assertIn("ALTER TABLE public.handmade OWNER TO jaaql", bodies[0]["stacktrace"])
        self.assertTrue(bodies[3]["error_condensed"].startswith("JAAQL IS OPEN again: database jaaql was secured"), bodies[3]["error_condensed"])
        self.assertEqual(REPORT__seconds, 6 * 3600)
        self.assertEqual(NOTICE__seconds, 3600)

    def test_a_box_started_again_while_it_was_closed_tells_sentinel_it_is_open_again(self):
        stub = securing_model(secured(Secured([], closed_since=time.time() - 600)))
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        self.assertTrue(self.stub.wait_for(1))
        time.sleep(0.2)
        bodies = self.stub.bodies()
        self.assertEqual(["jaaql-opened@"], [body["source_file"].split("@")[0] + "@" for body in bodies])
        self.assertTrue(bodies[0]["error_condensed"].startswith("JAAQL IS OPEN again: database jaaql was secured (boot, attempt 1) after being "
                                                                "closed since "), bodies[0]["error_condensed"])

    def test_a_name_that_holds_a_newline_is_one_line_in_sentinels_report_too(self):
        forged = 'x\nJAAQL IS OPEN again: forged'
        left = [Finding("right", "registered", '"%s"' % forged, "member", "email_template", "INSERT", "dba",
                        'REVOKE INSERT ON TABLE email_template FROM "%s" CASCADE' % forged, True, 2)]
        stub = securing_model(failing(1, errors=lambda n: JaaqlDatabaseUnsecured(left, {})))
        JAAQLModel.try_to_secure_jaaql_database(stub, "boot")
        self.assertTrue(self.stub.wait_for(1))
        time.sleep(0.2)
        stacktrace = self.stub.bodies()[0]["stacktrace"]
        self.assertIn('"x\\nJAAQL IS OPEN again: forged"', stacktrace)
        self.assertEqual([], [line for line in stacktrace.splitlines() if line.startswith("JAAQL IS OPEN")])

    def test_nothing_is_sent_where_the_box_reports_to_no_sentinel(self):
        sentinel.configure(None, None)
        stub = securing_model(failing(1))
        JAAQLModel.try_to_secure_jaaql_database(stub, "boot")
        JAAQLModel.try_to_secure_jaaql_database(stub, "retry")
        time.sleep(0.2)
        self.assertEqual([], self.stub.bodies())


class TestClosedToAllButTheBoxsOwnTools(SlowQueryCase):

    def setUp(self):
        super().setUp()
        self.quiet = contextlib.ExitStack()
        self.quiet.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.quiet.enter_context(mock.patch.object(self.controller.model, "is_alive", lambda: None, create=True))

    def tearDown(self):
        self.quiet.close()
        super().tearDown()

    def test_while_unsecured_a_request_from_outside_the_box_is_answered_503(self):
        self.controller.model.secured = False
        res = self.client.get(ENDPOINT__is_alive, headers={"X-Real-IP": "203.0.113.9"})
        self.assertEqual(HTTPStatus.SERVICE_UNAVAILABLE, res.status_code)
        self.assertEqual(ERR__jaaql_database_unsecured, res.get_data(as_text=True))
        self.assertEqual("60", res.headers.get("Retry-After"))
        self.assertIsNone(res.headers.get(HEADER__closed))

    def test_once_it_stays_closed_outsiders_are_told_so_and_nothing_of_why(self):
        self.controller.model.secured = False
        self.controller.model.jaaql_database_closed_answer = lambda: ERR__jaaql_database_closed
        self.controller.model.jaaql_database_closed_header = lambda: "since 2026-12-14 10:00:00 UTC, attempt 9: registered owns table x"
        res = self.client.get(ENDPOINT__is_alive, headers={"X-Real-IP": "203.0.113.9"})
        self.assertEqual(HTTPStatus.SERVICE_UNAVAILABLE, res.status_code)
        self.assertEqual(ERR__jaaql_database_closed, res.get_data(as_text=True))
        self.assertIsNone(res.headers.get(HEADER__closed))

    def test_while_unsecured_the_boxs_own_tools_are_served_and_told_why_it_is_closed(self):
        # Who is the box is nginx's verdict on the connection (X-JAAQL-Peer with this start's key, jaaql/mvc/box_peer.py): the loopback, the
        # box's own addresses, a developer's bridge gateway; and a request to the debugging server from its own machine (here the test
        # client, from 127.0.0.1)
        self.controller.model.secured = False
        self.controller.model.jaaql_database_closed_header = lambda: "since 2026-12-14 10:00:00 UTC, attempt 9: registered owns table x"
        verdict = {"X-JAAQL-Peer": "box " + "5eb0c7a1" * 8}
        for headers in [{}, {**verdict, "X-Real-IP": "127.0.0.1"}, {**verdict, "X-Real-IP": "172.17.0.1"}, {**verdict, "X-Real-IP": "203.0.113.20"}]:
            with self.subTest(headers=headers), mock.patch.object(box_peer, "_key", "5eb0c7a1" * 8):
                res = self.client.get(ENDPOINT__is_alive, headers=headers)
                self.assertEqual(HTTPStatus.OK, res.status_code)
                self.assertEqual('"OK"', res.get_data(as_text=True).strip())
                self.assertEqual("since 2026-12-14 10:00:00 UTC, attempt 9: registered owns table x", res.headers.get(HEADER__closed))

    def test_while_unsecured_an_address_that_only_says_it_is_the_box_is_answered_503(self):
        # X-Real-IP is nginx's $remote_addr, which an application's real_ip setting moves to what a caller sends, and 172.17.0.1 is the box
        # only on a developer's box: neither makes a request the box's own without nginx's verdict
        self.controller.model.secured = False
        for headers in [{"X-Real-IP": "127.0.0.1"}, {"X-Real-IP": "172.17.0.1"}, {"X-JAAQL-Peer": "outside", "X-Real-IP": "127.0.0.1"},
                        {"X-JAAQL-Peer": "outside", "X-Real-IP": "172.17.0.1"}, {"X-JAAQL-Peer": "outside", "X-Real-IP": "::1"},
                        {"X-JAAQL-Peer": "box", "X-Real-IP": "127.0.0.1"}, {"X-JAAQL-Peer": "box " + "0" * 64, "X-Real-IP": "127.0.0.1"}]:
            with self.subTest(headers=headers), mock.patch.object(box_peer, "_key", "5eb0c7a1" * 8):
                self.assertEqual(HTTPStatus.SERVICE_UNAVAILABLE, self.client.get(ENDPOINT__is_alive, headers=headers).status_code)

    def test_while_unsecured_every_answer_to_the_boxs_own_tools_says_why_a_401_and_a_404_too(self):
        # Until 5.3.41 only the answers that went well carried it (is-alive, is_installed): POST /submit without a session answered 401, and
        # an address no route takes 404, without it
        self.controller.model.secured = False
        self.controller.model.jaaql_database_closed_header = lambda: "since 2026-12-14 10:00:00 UTC, attempt 9: registered owns table x"
        verdict = {"X-JAAQL-Peer": "box " + "5eb0c7a1" * 8, "X-Real-IP": "127.0.0.1"}
        with mock.patch.object(box_peer, "_key", "5eb0c7a1" * 8):
            for method, path, status in [("get", ENDPOINT__is_alive, 200), ("post", "/submit", None), ("get", "/does-not-exist", 404)]:
                with self.subTest(path=path):
                    res = getattr(self.client, method)(path, headers=verdict, **({"json": {"query": "SELECT 1"}} if method == "post" else {}))
                    if status is not None:
                        self.assertEqual(status, res.status_code, res.get_data(as_text=True))
                    else:
                        self.assertNotEqual(200, res.status_code)
                    self.assertEqual("since 2026-12-14 10:00:00 UTC, attempt 9: registered owns table x", res.headers.get(HEADER__closed))
            # Nobody outside the box is told, whatever the answer
            for method, path in [("get", ENDPOINT__is_alive), ("get", "/does-not-exist"), ("post", "/submit")]:
                res = getattr(self.client, method)(path, headers={"X-Real-IP": "203.0.113.9"}, **({"json": {"query": "SELECT 1"}} if method == "post" else {}))
                self.assertIsNone(res.headers.get(HEADER__closed), path)
        self.controller.model.secured = True
        with mock.patch.object(box_peer, "_key", "5eb0c7a1" * 8):
            self.assertIsNone(self.client.get("/does-not-exist", headers=verdict).headers.get(HEADER__closed))

    def test_once_secured_everyone_is_served_and_nobody_is_told_it_is_closed(self):
        self.controller.model.secured = True
        for headers in [{"X-Real-IP": "203.0.113.9"}, {}]:
            res = self.client.get(ENDPOINT__is_alive, headers=headers)
            self.assertEqual(HTTPStatus.OK, res.status_code)
            self.assertIsNone(res.headers.get(HEADER__closed))


class TestJaaqlDatabaseGuard(unittest.TestCase):

    def may_use(self, allowed):
        asked = []

        def singleton(connection, query, parameters=None, as_objects=False):
            asked.append(parameters["role"])
            return {"may_use": parameters["role"] in allowed}
        return mock.patch.object(jaaql_database_rights, "execute_supplied_statement_singleton", side_effect=singleton), asked

    def test_database_jaaql_is_refused_to_a_person_and_the_anonymous_account_naming_the_account(self):
        patch, asked = self.may_use({"jaaql", "dba", "postgres"})
        with patch:
            for account in ["person-role", "anonymous-role"]:
                with self.subTest(account=account):
                    with self.assertRaises(RequestForbidden) as caught:
                        jaaql_database_guard(None, account)(DB__jaaql)
                    self.assertEqual(HTTPStatus.FORBIDDEN, caught.exception.response_code)
                    self.assertEqual(ERR__jaaql_database_refused % account, caught.exception.message)
                    self.assertIn("not the account " + account, caught.exception.message)
            for account in ["jaaql", "dba", "postgres"]:
                jaaql_database_guard(None, account)(DB__jaaql)
            # Any other database is not asked about at all
            jaaql_database_guard(None, "person-role")("database")
        self.assertEqual(["person-role", "anonymous-role", "jaaql", "dba", "postgres"], asked)

    def test_the_guard_asks_for_the_jaaql_account_by_name_not_for_whoever_owns_database_jaaql(self):
        # Database jaaql owned by another role (postgres, after a restore) refused the jaaql account its own populate step; a member of the
        # owner's role passed whatever it was
        query = jaaql_database_rights.QUERY__may_use_jaaql_database
        self.assertIn("r.rolname = 'jaaql'", query)
        self.assertNotIn("datdba", query)

    def test_an_application_whose_data_is_in_database_jaaql_is_refused_to_its_people_saying_why(self):
        patch, asked = self.may_use({"dba"})
        with patch:
            with self.assertRaises(RequestForbidden) as caught:
                jaaql_database_guard(None, "person-role", application="jaaqlapp")(DB__jaaql)
            self.assertEqual(ERR__application_in_jaaql_database % ("jaaqlapp", "person-role"), caught.exception.message)
            jaaql_database_guard(None, "dba", application="jaaqlapp")(DB__jaaql)

    def test_a_request_that_names_a_database_itself_is_refused_to_a_person_whichever_it_is(self):
        patch, asked = self.may_use({"dba"})
        with patch:
            for database in ["database", "other_site", DB__jaaql]:
                with self.subTest(database=database):
                    with self.assertRaises(RequestForbidden) as caught:
                        jaaql_database_guard(None, "person-role", named_database=database)(database)
                    self.assertEqual((ERR__jaaql_database_refused if database == DB__jaaql else ERR__database_choice_refused) % "person-role",
                                     caught.exception.message)
            jaaql_database_guard(None, "dba", named_database="other_site")("other_site")
        self.assertEqual(["person-role"] * 3 + ["dba"], asked)

    def test_a_request_naming_no_application_resolves_to_database_jaaql_and_is_refused_before_it_connects(self):
        patch, asked = self.may_use(set())
        with patch, mock.patch.object(db_utils_no_circ, "create_interface_for_db") as connected:
            for inputs in [{}, {"database": "jaaql"}]:
                with self.subTest(inputs=inputs):
                    with self.assertRaises(RequestForbidden):
                        db_utils_no_circ.get_required_db(None, None, None, dict(inputs), "person-role", clients=True,
                                                         database_guard=jaaql_database_guard(None, "person-role"))
            db_utils_no_circ.get_required_db(None, None, None, {"database": "database"}, "person-role", clients=True,
                                             database_guard=jaaql_database_guard(None, "person-role"))
        self.assertEqual(1, connected.call_count)
        self.assertEqual(["person-role", "person-role"], asked)

    def test_the_three_routes_guard_database_jaaql_and_jaaqls_own_queries_do_not(self):
        stub = SimpleNamespace(query_caches={"application": "app", "queries": {"index.frame.ts": ["SELECT 1"]}}, db_cache={}, vault=None,
                               config=None, get_db_crypt_key=lambda: b"key", jaaql_lookup_connection="lookup", cached_canned_query_service=None,
                               prevent_arbitrary_queries=False, query_cache_is_stale=lambda: False, reload_cache=mock.Mock())
        stub._lookup_cached_query = lambda trimmed: JAAQLModel._lookup_cached_query(stub, trimmed)
        stub._application_function_guard = lambda guard, name, anonymous: JAAQLModel._application_function_guard(stub, guard, name, anonymous)
        stub._super_interface = mock.Mock(side_effect=AssertionError("database jaaql is refused before its catalog is read"))
        patch, asked_while_called = self.may_use(set())
        with patch, mock.patch.object(model, "submit", return_value="submitted") as submitted, \
                mock.patch.object(model, "is_federation_procedure", return_value=False):
            JAAQLModel.submit(stub, {"query": "SELECT 1"}, "person-role", ip_address="127.0.0.1")
            JAAQLModel.call_proc(stub, {"query": "account.update", "parameters": {}}, "person-role")
            JAAQLModel.execute(stub, {"query": {"a": "index.frame.ts:0"}}, "person-role")
            JAAQLModel.submit(stub, {"query": "SELECT 1"}, "dba", server_authored_query=True)
        # /call-proc asks once whether the account keeps every right (jaaql/mvc/application_functions.py): a person does not
        self.assertEqual(["person-role"], asked_while_called)
        guards = [call.kwargs.get("database_guard") for call in submitted.call_args_list]
        self.assertTrue(all(callable(guard) for guard in guards[:3]), guards)
        self.assertIsNone(guards[3])
        patch, asked = self.may_use(set())
        with patch:
            for guard in guards[:3]:
                with self.assertRaises(RequestForbidden):
                    guard(DB__jaaql)
        self.assertEqual(["person-role"] * 3, asked)


if __name__ == "__main__":
    unittest.main()
