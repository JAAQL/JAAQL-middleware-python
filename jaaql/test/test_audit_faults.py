"""
The nightly purge of old records says when it has stopped (jaaql/mvc/audit_faults.py): /internal/deep-health asks audit.fault of every
application's database, as dba, and answers 503 with its causes before the application's own, and once a day the box's cron has them sent to
Sentinel, for the boxes nobody asks for their deep health. What audit.fault says and when is in jaaql.test.test_audit_trail.

    python -m unittest jaaql.test.test_audit_faults

Needs only the package's requirements: the databases are stood in
"""
import contextlib
import io
import os
import threading
import unittest
from datetime import datetime
from types import SimpleNamespace
from unittest import mock

import psycopg.errors as pg

from jaaql.constants import ENVIRON__deep_health_application, KEY__database, QUERY_CACHE_KEY__health, ROLE__dba
from jaaql.mvc import audit_faults, model
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_server_errors import ServerErrorCase
from jaaql.test.test_slow_queries import TimedInterface

FAILING = "nightly purge of old records: failing"
STOPPED = "nightly purge of old records: not running"
DEEP_HEALTH = "/internal/deep-health"


class Databases:
    """
    The applications' databases by name: the causes audit.fault gives there, None where there is no audit trail, or an exception to raise.
    Answers JAAQLModel.submit; asked keeps who asked what of which
    """

    def __init__(self, causes: dict):
        self.causes = causes
        self.asked = []

    def submit(self, inputs, account_id, as_objects=False, server_authored_query=False):
        query, database = inputs["query"], inputs.get(KEY__database)
        self.asked.append((database, query, account_id, server_authored_query))
        if query == model.QUERY__deep_health_faults:
            return [{"cause": "gateway heartbeat: stale"}]
        causes = self.causes[database]
        if isinstance(causes, Exception):
            raise causes
        if query == audit_faults.QUERY__has_faults:
            return [{"has_faults": causes is not None}]
        return [{"cause": cause} for cause in causes]

    def patched(self):
        return mock.patch.object(audit_faults, "execute_supplied_statement", return_value=[{KEY__database: name} for name in self.causes])


class TestDeepHealth(ServerErrorCase):

    def setUp(self):
        super().setUp()
        self.model.query_caches["queries"][QUERY_CACHE_KEY__health] = ["SELECT 1 AS health"]
        self.model.jaaql_lookup_connection = TimedInterface()
        self.enterContext(mock.patch.object(self.model, "deep_health", lambda: JAAQLModel.deep_health(self.model), create=True))
        model.DEEP_HEALTH__audit_unavailable.reset()
        self.addCleanup(model.DEEP_HEALTH__audit_unavailable.reset)

    def deep_health(self, causes, application=None):
        databases = Databases(causes)
        with databases.patched(), mock.patch.object(self.model, "submit", databases.submit, create=True), mock.patch.dict(os.environ):
            os.environ.pop(ENVIRON__deep_health_application, None)
            if application:
                os.environ[ENVIRON__deep_health_application] = application
            (status, _, data), reports = self.answers(lambda: self.client.get(DEEP_HEALTH))
        self.assertEqual([], reports)
        return status, data.decode(), databases.asked

    def test_healthy_while_every_purge_runs_and_where_there_is_no_audit_trail(self):
        status, _, asked = self.deep_health({"database": [], "older": None})
        self.assertEqual(200, status)
        self.assertEqual([("database", audit_faults.QUERY__has_faults, ROLE__dba, True), ("database", audit_faults.QUERY__faults, ROLE__dba, True),
                          ("older", audit_faults.QUERY__has_faults, ROLE__dba, True)], asked[:3])

    def test_a_stopped_purge_is_a_cause_whichever_database_it_is_in(self):
        self.assertEqual((503, "Deep health: " + STOPPED), self.deep_health({"database": [], "second": [STOPPED], "third": [STOPPED]})[:2])
        self.assertEqual((503, "Deep health: " + FAILING + "; " + STOPPED), self.deep_health({"database": [STOPPED], "second": [FAILING]})[:2])

    def test_it_comes_before_the_application_s_own_causes(self):
        self.assertEqual((503, "Deep health: " + STOPPED + "; gateway heartbeat: stale"), self.deep_health({"database": [STOPPED]}, "sentinel")[:2])

    def test_a_database_that_cannot_be_asked_is_unhealthy_and_the_body_does_not_say_why(self):
        status, body, _ = self.deep_health({"database": pg.ConnectionTimeout("connection to server on socket failed: timeout expired")})
        self.assertEqual((503, "Deep health: application check unavailable"), (status, body))
        self.assertIn("Deep health answered 503: audit.fault could not be read (ConnectionTimeout: connection to server on socket failed: "
                      "timeout expired); 0 more since the last line", self.printed.getvalue())


class TestTheDailyReport(unittest.TestCase):

    def report(self, causes, hour=9, minute=0):
        databases = Databases(causes)
        printed = io.StringIO()
        with databases.patched(), mock.patch.object(audit_faults, "report_to_sentinel") as sent, contextlib.redirect_stdout(printed):
            before = set(threading.enumerate())
            audit_faults.report_audit_faults(SimpleNamespace(jaaql_lookup_connection=None, submit=databases.submit),
                                             datetime(2026, 12, 22, hour, minute))
            for thread in set(threading.enumerate()) - before:
                thread.join()
        return [call.args for call in sent.call_args_list], printed.getvalue(), databases.asked

    def test_once_a_day_what_is_wrong_goes_to_sentinel(self):
        self.assertEqual([("jaaql-audit-purge@", "Audit trail: " + STOPPED, [audit_faults.LINE__where])], self.report({"database": [STOPPED]})[0])
        self.assertEqual([], self.report({"database": []})[0])

    def test_at_any_other_minute_nothing_is_asked(self):
        for hour, minute in [(9, 1), (8, 59), (21, 0), (0, 0)]:
            with self.subTest(hour=hour, minute=minute):
                self.assertEqual(([], "", []), self.report({"database": [STOPPED]}, hour, minute))

    def test_a_database_that_cannot_be_asked_is_reported_too(self):
        # As deep-health answers 503 for it: otherwise the alarm of a box nobody asks would itself have stopped without a word
        sent, printed, _ = self.report({"database": RuntimeError("the database is starting up")})
        self.assertEqual([("jaaql-audit-purge@", "Audit trail: audit.fault could not be read",
                           ["the database is starting up", audit_faults.LINE__where])], sent)
        self.assertEqual("Audit trail: audit.fault could not be read; the database is starting up\n", printed)

    def test_cron_never_waits_for_it(self):
        # cron asks again after 20 s or a 500, and every job of that minute would start twice
        asked, answer, answered = threading.Event(), threading.Event(), threading.Event()

        def slow(model):
            asked.set()
            answer.wait(5)
            answered.set()
            return []

        with mock.patch.object(audit_faults, "audit_faults", side_effect=slow):
            audit_faults.report_audit_faults(None, datetime(2026, 12, 22, 9, 0))
            self.assertFalse(answered.is_set())
            self.assertTrue(asked.wait(4))
            answer.set()


if __name__ == "__main__":
    unittest.main()
