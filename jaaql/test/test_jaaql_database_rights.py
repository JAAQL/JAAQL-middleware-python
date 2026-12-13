"""
Database jaaql fails closed. Every boot secures it (jaaql/scripts/secure_jaaql_rights.sql, JAAQLModel.secure_on_bootup); should that fail, at
boot, at an install or after JAAQL's migrations, the box answers everyone but its own tools 503 "temporarily unavailable", every attempt is
logged, and each worker keeps trying until one has secured it, which opens every worker at once (the state is shared with the master that
forked them). A success logs one line saying the box's state. A failure after the migrations no longer fails /internal/migrations, so the
migrations manager still runs its later steps. And whatever that state, /submit, /call-proc and /execute refuse database jaaql to every account
but jaaql, a superuser and dba.

    python -m unittest jaaql.test.test_jaaql_database_rights

Needs only the package's requirements: the database is replaced (test_anonymous_rights_postgres has the same against a real one)
"""
import contextlib
import importlib.util
import io
import os
import threading
import time
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import DB__jaaql, ENDPOINT__is_alive
from jaaql.db import db_utils_no_circ
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.mvc import model, jaaql_database_rights
from jaaql.mvc.jaaql_database_rights import SharedFlag, jaaql_database_guard, ERR__jaaql_database_unsecured, ERR__jaaql_database_refused, \
    ERR__database_choice_refused
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_slow_queries import SlowQueryCase

GUNICORN_CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docker", "gunicorn_config.py")


def securing_model(secure):
    # What try_to_secure_jaaql_database, keep_jaaql_database_secured, secure_on_bootup and execute_migrations need of a model
    stub = SimpleNamespace(is_container=True, has_installed=True, jaaql_database_secured=SharedFlag(False), securing_attempts=0,
                           securing_retries=False, secure_jaaql_database=secure, local_super_access_key="k", local_jaaql_access_key="j",
                           jaaql_lookup_connection=None, config=None, is_super_admin=lambda connection: None)
    stub.try_to_secure_jaaql_database = lambda when, then="Each worker tries again in a few seconds": \
        JAAQLModel.try_to_secure_jaaql_database(stub, when, then)
    stub.keep_jaaql_database_secured = lambda: JAAQLModel.keep_jaaql_database_secured(stub)
    stub.reload_cache = mock.Mock()
    stub.apply_public_frames = mock.Mock()
    return stub


def failing(times, error="permission denied for table remote_procedure"):
    calls = []

    def secure():
        calls.append(time.monotonic())
        if len(calls) <= times:
            raise Exception(error)
        return 0, 0, 0
    secure.calls = calls
    return secure


class TestFailingClosed(unittest.TestCase):

    def setUp(self):
        self.printed = io.StringIO()
        self.quiet = contextlib.ExitStack()
        self.quiet.enter_context(contextlib.redirect_stdout(self.printed))
        self.quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))

    def tearDown(self):
        self.quiet.close()

    def test_the_state_is_shared_with_every_process_forked_after_it_was_made(self):
        flag = SharedFlag(False)
        if not hasattr(os, "fork"):
            self.skipTest("no fork here")
        child = os.fork()
        if child == 0:
            flag.set(True)
            os._exit(0)
        os.waitpid(child, 0)
        self.assertTrue(flag.get())

    def test_a_failed_attempt_closes_the_box_and_says_so_and_a_successful_one_opens_it_with_one_line(self):
        stub = securing_model(failing(1))
        stub.jaaql_database_secured.set(True)
        self.assertFalse(JAAQLModel.try_to_secure_jaaql_database(stub, "boot"))
        self.assertFalse(stub.jaaql_database_secured.get())
        closed = [line for line in self.printed.getvalue().splitlines() if line.startswith("JAAQL IS CLOSED")]
        self.assertEqual(1, len(closed), self.printed.getvalue())
        self.assertIn("boot, attempt 1", closed[0])
        self.assertIn("permission denied for table remote_procedure", closed[0])
        self.assertTrue(JAAQLModel.try_to_secure_jaaql_database(stub, "retry"))
        self.assertTrue(stub.jaaql_database_secured.get())
        secured = [line for line in self.printed.getvalue().splitlines() if line.startswith("Database jaaql is secured")]
        self.assertEqual(1, len(secured))
        self.assertIn("(retry)", secured[0])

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
        self.assertEqual(3, len([line for line in self.printed.getvalue().splitlines() if line.startswith("JAAQL IS CLOSED")]))
        self.assertIn("It is tried again in 0.02 seconds", self.printed.getvalue())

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

    def test_gunicorn_secures_at_every_boot_and_every_worker_takes_over_a_failure(self):
        spec = importlib.util.spec_from_file_location("jaaql_test_gunicorn_config", GUNICORN_CONFIG)
        config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(config)
        calls = []
        booted = SimpleNamespace(install_on_bootup=lambda: calls.append("install"), secure_on_bootup=lambda: calls.append("secure"),
                                 set_jaaql_lookup_connection=lambda: calls.append("lookup"),
                                 keep_jaaql_database_secured=lambda: calls.append("keep"), reload_cache=lambda: None)
        config.when_ready(SimpleNamespace(app=SimpleNamespace(wsgi=lambda: SimpleNamespace(model=booted))))
        self.assertEqual(["install", "secure"], calls)
        with mock.patch("gevent.signal_handler"):
            config.post_worker_init(SimpleNamespace(wsgi=SimpleNamespace(model=booted)))
        self.assertEqual(["install", "secure", "lookup", "keep"], calls)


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

    def test_while_unsecured_the_boxs_own_tools_are_served(self):
        # Who is the box is nginx's verdict on the connection (X-JAAQL-Peer, jaaql/mvc/box_peer.py): the loopback, the box's own addresses,
        # a developer's bridge gateway; and a request straight to gunicorn without nginx (here the test client, from 127.0.0.1)
        self.controller.model.secured = False
        for headers in [{}, {"X-JAAQL-Peer": "box", "X-Real-IP": "127.0.0.1"}, {"X-JAAQL-Peer": "box", "X-Real-IP": "172.17.0.1"},
                        {"X-JAAQL-Peer": "box", "X-Real-IP": "203.0.113.20"}]:
            with self.subTest(headers=headers):
                self.assertEqual(HTTPStatus.OK, self.client.get(ENDPOINT__is_alive, headers=headers).status_code)

    def test_while_unsecured_an_address_that_only_says_it_is_the_box_is_answered_503(self):
        # X-Real-IP is nginx's $remote_addr, which an application's real_ip setting moves to what a caller sends, and 172.17.0.1 is the box
        # only on a developer's box: neither makes a request the box's own without nginx's verdict
        self.controller.model.secured = False
        for headers in [{"X-Real-IP": "127.0.0.1"}, {"X-Real-IP": "172.17.0.1"}, {"X-JAAQL-Peer": "outside", "X-Real-IP": "127.0.0.1"},
                        {"X-JAAQL-Peer": "outside", "X-Real-IP": "172.17.0.1"}, {"X-JAAQL-Peer": "outside", "X-Real-IP": "::1"}]:
            with self.subTest(headers=headers):
                self.assertEqual(HTTPStatus.SERVICE_UNAVAILABLE, self.client.get(ENDPOINT__is_alive, headers=headers).status_code)

    def test_once_secured_everyone_is_served(self):
        self.controller.model.secured = True
        self.assertEqual(HTTPStatus.OK, self.client.get(ENDPOINT__is_alive, headers={"X-Real-IP": "203.0.113.9"}).status_code)


class TestJaaqlDatabaseGuard(unittest.TestCase):

    def may_use(self, allowed):
        asked = []

        def singleton(connection, query, parameters=None, as_objects=False):
            asked.append(parameters["role"])
            return {"may_use": parameters["role"] in allowed}
        return mock.patch.object(jaaql_database_rights, "execute_supplied_statement_singleton", side_effect=singleton), asked

    def test_database_jaaql_is_refused_to_a_person_and_the_anonymous_account(self):
        patch, asked = self.may_use({"jaaql", "dba", "postgres"})
        with patch:
            for account in ["person-role", "anonymous-role"]:
                with self.subTest(account=account):
                    with self.assertRaises(RequestForbidden) as caught:
                        jaaql_database_guard(None, account)(DB__jaaql)
                    self.assertEqual(HTTPStatus.FORBIDDEN, caught.exception.response_code)
                    self.assertEqual(ERR__jaaql_database_refused, caught.exception.message)
            for account in ["jaaql", "dba", "postgres"]:
                jaaql_database_guard(None, account)(DB__jaaql)
            # Any other database is not asked about at all
            jaaql_database_guard(None, "person-role")("database")
        self.assertEqual(["person-role", "anonymous-role", "jaaql", "dba", "postgres"], asked)

    def test_a_request_that_names_a_database_itself_is_refused_to_a_person_whichever_it_is(self):
        patch, asked = self.may_use({"dba"})
        with patch:
            for database in ["database", "other_site", DB__jaaql]:
                with self.subTest(database=database):
                    with self.assertRaises(RequestForbidden) as caught:
                        jaaql_database_guard(None, "person-role", named_database=database)(database)
                    self.assertEqual(ERR__jaaql_database_refused if database == DB__jaaql else ERR__database_choice_refused,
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
        with mock.patch.object(model, "submit", return_value="submitted") as submitted, \
                mock.patch.object(model, "is_federation_procedure", return_value=False):
            JAAQLModel.submit(stub, {"query": "SELECT 1"}, "person-role", ip_address="127.0.0.1")
            JAAQLModel.call_proc(stub, {"query": "account.update", "parameters": {}}, "person-role")
            JAAQLModel.execute(stub, {"query": {"a": "index.frame.ts:0"}}, "person-role")
            JAAQLModel.submit(stub, {"query": "SELECT 1"}, "dba", server_authored_query=True)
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
