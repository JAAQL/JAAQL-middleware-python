"""
What JAAQL's reports to Sentinel say of a request's values: no more than JAAQL's own log does. A slow-query report and a server-error report
show each parameter by its name, kind and size, never its value; name the account by its id, never by an id that is an e-mail address; show a
database error by the line JAAQL's log shows (jaaql/utilities/logged_errors.py: PostgreSQL's first line, its SQLSTATE and where, never its
DETAIL, HINT, QUERY or CONTEXT); and leave out of every text the values of the request's parameters, the query string of a URL and anything
shaped like an e-mail address. A server-error report for a request answered with a client error says the status it was really answered with
and the error code of its body.

    python -m unittest jaaql.test.test_report_values

The unit tests need only the package's requirements (stand-in database interfaces, Sentinel a stub HTTP server on 127.0.0.1).
TestReportValuesAgainstPostgres makes real database errors, with their DETAIL, against a scratch Postgres; it runs only when
JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database
jaaql_test_reportv
"""
import contextlib
import io
import json
import os
import unittest
from unittest import mock

import psycopg
from werkzeug.exceptions import MethodNotAllowed

from jaaql.constants import KEY__database
from jaaql.db import db_utils_no_circ, db_pg_interface
from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.mvc import model, handmade_queries, jaaql_database_rights
from jaaql.mvc.exception_queries import QUERY__fetch_application_schemas, KEY__is_default
from jaaql.mvc.generated_queries import KG__application_schema__name, KG__application__is_live
from jaaql.test.test_server_errors import ServerErrorCase, ErrorStubModel, RaisingInterface, raiser
from jaaql.test.test_slow_queries import SlowQueryCase, StubModel, StubVault, TimedInterface, SLOW, ENVIRON__test_postgres_uri, CONFIG
from jaaql.utilities import sentinel, slow_queries, server_errors

PERSON_EMAIL = "wendelien.oosterhuis@example.org"
PERSON_NAME = "Wendelien Oosterhuis-Klapwijk"


class TestTheWordsOfAReport(unittest.TestCase):

    def test_a_value_is_shown_by_its_kind_and_size(self):
        cases = [(None, "null"), (True, "boolean"), (7, "integer"), (2.5, "number"), ("", "text, 0 characters"), ("x", "text, 1 character"),
                 (PERSON_NAME, "text, 29 characters"), (b"\x00\x01", "binary, 2 bytes"), ([1, 2], "list of 2"), ({"a": 1}, "object of 1 key"),
                 ({"a": 1, "b": 2}, "object of 2 keys")]
        for value, expected in cases:
            with self.subTest(value=value):
                self.assertEqual(expected, slow_queries.kind_of(value))
        self.assertEqual("text", slow_queries.kind_of("hunter2", sized=False))

    def test_a_secret_is_never_sized_and_an_encrypted_parameter_says_so(self):
        self.assertEqual("secret text", slow_queries.parameter_kind("password", "hunter2"))
        self.assertEqual("secret text", slow_queries.parameter_kind("refresh_token", "r"))
        self.assertEqual("encrypted text, 32 characters", slow_queries.parameter_kind("email", PERSON_EMAIL, encrypted=True))
        self.assertEqual("null", slow_queries.parameter_kind("email", None, encrypted=True))
        self.assertEqual("name (text, 29 characters), password (secret text), email (encrypted text, 32 characters)",
                         slow_queries.parameter_kinds({"name": PERSON_NAME, "password": "hunter2"}, {"email": PERSON_EMAIL}))
        # The #parameters by their names only, as an older caller gives them
        self.assertEqual("id (integer), email (encrypted)", slow_queries.parameter_kinds({"id": 1}, ["email"]))

    def test_report_text_leaves_out_addresses_and_url_queries(self):
        self.assertEqual("mail to <e-mail address> refused", slow_queries.report_text("mail to " + PERSON_EMAIL + " refused"))
        self.assertEqual('role "<e-mail address>" does not exist', slow_queries.report_text('role "j.o+lb@sub.example.co.uk" does not exist'))
        self.assertEqual("for url: http://kc/admin/realms/r/users?<redacted>",
                         slow_queries.report_text("for url: http://kc/admin/realms/r/users?email=a%40b.c&exact=true"))
        # SQL operators, a slow-query label's host and a decorator are no e-mail addresses
        for kept in ["SELECT a @> b, c <@ d", "jsonb_path @@ '$.a'", "@wraps(view_func)", "postgres@localhost"]:
            self.assertEqual(kept, slow_queries.report_text(kept))

    def test_a_value_is_hidden_only_where_it_stands_as_a_word_of_its_own(self):
        values = set()
        slow_queries.parameter_values({"table": "user", "name": PERSON_NAME, "nested": [{"note": "ab"}], "amount": 1234567, "line": 12}, values)
        self.assertEqual({"user", PERSON_NAME, "1234567"}, values)
        self.assertEqual('relation "user_account" refused <redacted> and <redacted>: "<redacted>"',
                         slow_queries.hide_values('relation "user_account" refused ' + PERSON_NAME + ' and 1234567: "user"', values))
        self.assertEqual("PL/pgSQL function f() line 12 at RAISE", slow_queries.hide_values("PL/pgSQL function f() line 12 at RAISE", values))

    def test_an_account_is_named_by_its_id_unless_that_is_an_e_mail_address(self):
        self.assertEqual("-", slow_queries.account_text(None))
        self.assertEqual("6a1f0c3e-2b7d-4f7e-9c61-0d6c4b8a2f11", slow_queries.account_text("6a1f0c3e-2b7d-4f7e-9c61-0d6c4b8a2f11"))
        self.assertEqual("dba", slow_queries.account_text("dba"))
        self.assertEqual(slow_queries.ACCOUNT__email_id, slow_queries.account_text(PERSON_EMAIL))


class TestSlowQueryReports(SlowQueryCase):

    def make_model(self):
        # An account made with a role of its choosing (attach_as) that is its e-mail address, as /accounts allows
        return StubModel(account=PERSON_EMAIL)

    def test_a_slow_procedure_shows_its_parameters_by_kind_and_its_account_without_an_address(self):
        with mock.patch.object(db_utils_no_circ, "get_required_db", return_value=TimedInterface()), \
                mock.patch.object(model, "is_federation_procedure", return_value=False), contextlib.redirect_stdout(io.StringIO()):
            res = self.post("/call-proc", {"query": "pupil.save", "parameters": {"t": SLOW, "name": PERSON_NAME, "email": PERSON_EMAIL,
                                                                                 "birth_year": 2011, "consent": True}}, bypass=False)
        self.assertEqual(200, res.status_code, res.data)
        body = self.report()
        everything = without_source_file(body)
        for value in [PERSON_NAME, "Wendelien", "Oosterhuis", PERSON_EMAIL, "2011", "@"]:
            self.assertNotIn(value, everything)
        trace = body["stacktrace"]
        self.assertIn("\nQuery: call-proc:pupil.save\n", trace)
        self.assertIn(" | account: " + slow_queries.ACCOUNT__email_id + "\n", trace)
        self.assertTrue(trace.endswith("\tParameters, values not shown: birth_year (integer), consent (boolean), email (text, 32 characters), "
                                       "name (text, 29 characters), t (number)"), trace[-300:])
        self.assertEqual("slow-query:call-proc:pupil.save@lesbij.example.test", body["source_file"])

    def test_a_slow_failure_names_its_error_without_the_values_it_quotes(self):
        with slow_queries.request_scope("/submit", "POST", "/submit"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), self.assertRaises(Exception):
            # TimedInterface's failure quotes every other parameter's value, as a database error can quote the value it refused
            run_query("SELECT fail(:t, :name, :email)", {"t": SLOW, "name": PERSON_NAME, "email": PERSON_EMAIL})
        body = self.report()
        self.assertNotIn("Oosterhuis", json.dumps(body))
        self.assertNotIn("@", without_source_file(body))
        self.assertRegex(body["stacktrace"], r"\nOutcome: failed - \w+: it failed after 3\.1 s refusing <redacted> refusing <redacted>\n")


def without_source_file(body: dict) -> str:
    # Every field but source_file, whose @ joins a slow query's label to the box's host
    return json.dumps({key: value for key, value in body.items() if key != "source_file"})


def run_query(query, parameters):
    from jaaql.test.test_slow_queries import run
    return run(query, parameters)


class TestServerErrorReports(ServerErrorCase):

    def make_model(self):
        return ErrorStubModel(account=PERSON_EMAIL)

    def test_an_exception_quoting_a_parameter_value_or_an_address_shows_neither(self):
        failure = raiser(lambda: RuntimeError("could not save %s; mail to piet.de.vries@example.net refused" % PERSON_NAME))
        with mock.patch.object(model, "is_federation_procedure", side_effect=failure):
            (status, _, _), reports = self.answers(lambda: self.call_proc({"name": PERSON_NAME, "year": 2011}, bypass=False))
        self.assertEqual(500, status)
        body = reports[0]
        everything = json.dumps(body)
        for value in [PERSON_NAME, "Oosterhuis", "piet", "@"]:
            self.assertNotIn(value, everything)
        self.assertEqual("RuntimeError: could not save <redacted>; mail to <e-mail address> refused", body["error_condensed"])
        trace = body["stacktrace"]
        self.assertIn(" | account: " + slow_queries.ACCOUNT__email_id + "\n", trace)
        self.assertIn('"parameters": {"name": "text, 29 characters", "year": "integer"}', trace)
        self.assertTrue(trace.endswith("RuntimeError: could not save <redacted>; mail to <e-mail address> refused"), trace[-200:])

    def test_a_pool_that_cannot_be_made_says_the_status_and_error_code_it_was_answered(self):
        # Card H2yhm0mk: the server fault behind a 422 says what the client really got, its error code with it
        refused = psycopg.OperationalError('connection failed: FATAL:  password authentication failed for user "postgres"')
        with mock.patch.object(db_pg_interface, "JaaqlConnectionPool", side_effect=raiser(lambda: refused)):
            (status, _, data), reports = self.answers(lambda: self.post("/submit", {"query": "SELECT 1", "database": "reportv_refused"},
                                                                        application=None))
        self.assertEqual((422, 1033), (status, json.loads(data)["error_code"]))
        self.assertIn("\nAnswered: 422 (error_code 1033), a server-side failure JAAQL answers as a client error\n", reports[0]["stacktrace"])
        self.assertIn("answered 422 (error_code 1033), a server-side failure JAAQL answers as a client error - reported", self.lines()[0])

    def test_what_was_answered_is_said_as_each_route_answers_it(self):
        app = self.controller.app
        with app.test_request_context("/submit", method="POST"):
            self.assertEqual("422 (error_code 1033)", server_errors.answered_of(HttpStatusException("refused")))
            self.assertEqual("404 (error_code 1030)", server_errors.answered_of(HttpStatusException("missing", 404)))
            self.assertEqual("403 (error_code 1028)", server_errors.answered_of(HttpStatusException("forbidden", 403)))
            self.assertEqual("405 (error_code 1031)", server_errors.answered_of(MethodNotAllowed(valid_methods=["POST"])))
            self.assertEqual("503", server_errors.answered_of(HttpStatusException("unavailable", 503)))
            self.assertEqual("500", server_errors.answered_of(HttpStatusException("broken", 500)))
            self.assertEqual("500 (error_code 1099)", server_errors.answered_of(KeyError("x")))
        # /email answers its client errors as text, with JAAQL's body only to a caller whose Accept names application/json
        with app.test_request_context("/email", method="POST"):
            self.assertEqual("422", server_errors.answered_of(HttpStatusException("refused")))
        with app.test_request_context("/email", method="POST", headers={"Accept": "application/json"}):
            self.assertEqual("422 (error_code 1033)", server_errors.answered_of(HttpStatusException("refused")))

    def test_the_requests_waiting_for_a_failed_verification_are_answered_as_the_report_says(self):
        self.assertEqual("422 (error_code 1033) to the requests waiting for this verification", server_errors.ANSWERED__verification_failed)
        self.model.verdict = (False, "the verifier failed", 500)
        with self.interface(RaisingInterface()):
            (status, _, data), _ = self.answers(lambda: self.post("/submit", {"query": {"a": "SELECT 1"}}, bypass=False))
            self.assertEqual((422, 1033), (status, json.loads(data)["error_code"]))
            (status, _, data), _ = self.answers(lambda: self.post("/submit", {"query": "SELECT 1"}, bypass=False))
            self.assertEqual((422, 1033), (status, json.loads(data)["error_code"]))
            (status, _, data), _ = self.answers(lambda: self.post("/execute", {"query": {"a": "slow:0"}, "parameters": {"t": 0.1}}, bypass=False))
            self.assertEqual((422, 1033), (status, json.loads(data)["error_code"]))

    def test_a_box_closed_by_a_role_named_by_an_address_does_not_report_the_address(self):
        jaaql_database_rights.report_to_sentinel(jaaql_database_rights.SENTINEL__closed_source, "JAAQL is closed: " + PERSON_EMAIL +
                                                 " may UPDATE account", ["JAAQL IS CLOSED: role " + PERSON_EMAIL + " may UPDATE account (granted by dba)"])
        body = self.report()
        self.assertNotIn("@" + "example", json.dumps(body))
        self.assertIn("JAAQL is closed: <e-mail address> may UPDATE account", body["error_condensed"])
        self.assertIn("role <e-mail address> may UPDATE account", body["stacktrace"])


TEST_DATABASE = "jaaql_test_reportv"


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "needs " + ENVIRON__test_postgres_uri)
class TestReportValuesAgainstPostgres(ServerErrorCase):
    """
    Real database errors, whose text carries the values they refused in DETAIL, reported by JAAQL's own query and by a slow query
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        uri = os.environ[ENVIRON__test_postgres_uri]
        cls.admin_uri = uri
        cls.address, cls.port, _, cls.pool_user, cls.password = DBInterface.fracture_uri(uri)
        cls.test_uri = uri.rsplit("/", 1)[0] + "/" + TEST_DATABASE
        with psycopg.connect(uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + TEST_DATABASE)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            try:
                conn.execute("CREATE SCHEMA jaaql_extension")
                conn.execute("GRANT USAGE ON SCHEMA jaaql_extension TO PUBLIC")
                conn.execute("CREATE EXTENSION jaaql")
            except psycopg.Error as ex:
                raise unittest.SkipTest("the jaaql extension is not available: " + str(ex))
            conn.execute("""
                CREATE TABLE pupil (email text CONSTRAINT pupil_email_unique UNIQUE, name text);
                INSERT INTO pupil VALUES ('""" + PERSON_EMAIL + """', '""" + PERSON_NAME + """');
                CREATE FUNCTION "pupil.slow_save"(email text, name text) RETURNS TABLE (saved int) LANGUAGE plpgsql AS $f$
                BEGIN PERFORM pg_sleep(0.4); INSERT INTO pupil VALUES (email, name); RETURN QUERY SELECT 1; END $f$;
            """)

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        real_lookup = db_utils_no_circ.execute_supplied_statement

        def lookup(connection, query, parameters=None, **kwargs):
            if query == QUERY__fetch_application_schemas:
                return [{KG__application_schema__name: "default", KEY__database: TEST_DATABASE, KEY__is_default: True,
                         KG__application__is_live: True}]
            return real_lookup(connection, query, parameters, **kwargs)

        self.quiet.enter_context(mock.patch.object(db_utils_no_circ, "execute_supplied_statement", side_effect=lookup))

    def make_model(self):
        stub_model = ErrorStubModel(vault=StubVault(os.environ[ENVIRON__test_postgres_uri]), account=self.pool_user)
        stub_model.db_cache = {"default": {KG__application_schema__name: "default", KEY__database: TEST_DATABASE, KEY__is_default: True,
                                           KG__application__is_live: True}}
        return stub_model

    def refused_with_a_detail(self):
        # A real error as the server raises it, of a class that is JAAQL's own fault when its own query raises it (not the data's, 22 and 23,
        # which are the client's): its text quotes the person in DETAIL and HINT
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            try:
                conn.execute("DO $$ BEGIN RAISE EXCEPTION 'the pupil could not be linked' USING ERRCODE = '42000', DETAIL = 'Key (email)=(" +
                             PERSON_EMAIL + ") is taken', HINT = 'Ask " + PERSON_NAME + "'; END $$")
            except psycopg.Error as ex:
                self.assertIn("DETAIL:", str(ex))
                self.assertIn(PERSON_EMAIL, str(ex))
                return ex
        self.fail("nothing raised")

    def test_jaaqls_own_query_refused_with_a_detail_is_reported_without_it(self):
        self.model.jaaql_lookup_connection = RaisingInterface(self.refused_with_a_detail)
        with mock.patch.object(model, "is_federation_procedure", handmade_queries.is_federation_procedure):
            (status, _, _), reports = self.answers(lambda: self.call_proc({"email": PERSON_EMAIL}))
        self.assertEqual(1, len(reports))
        body = reports[0]
        everything = json.dumps(body)
        self.assertNotIn(PERSON_EMAIL, everything)
        self.assertNotIn("Oosterhuis", everything)
        self.assertNotIn("DETAIL:", everything)
        self.assertEqual("SyntaxErrorOrAccessRuleViolation 42000: the pupil could not be linked", body["error_condensed"])
        self.assertTrue(body["stacktrace"].endswith("psycopg.errors.SyntaxErrorOrAccessRuleViolation: the pupil could not be linked (SQLSTATE "
                                                    "42000; in PL/pgSQL function inline_code_block line 1 at RAISE; not logged: DETAIL, HINT)"),
                        body["stacktrace"][-300:])

    def test_a_slow_procedure_refused_with_a_detail_is_reported_without_it(self):
        with mock.patch.object(slow_queries, "THRESHOLD_SECONDS", 0.2), mock.patch.object(model, "is_federation_procedure", return_value=False):
            res = self.post("/call-proc", {"query": "pupil.slow_save", "parameters": {"email": PERSON_EMAIL, "name": PERSON_NAME}})
        self.assertEqual(422, res.status_code, res.data)
        body = self.report()
        everything = json.dumps(body)
        self.assertNotIn(PERSON_EMAIL, everything)
        self.assertNotIn("Oosterhuis", everything)
        self.assertNotIn("DETAIL:", everything)
        self.assertIn('\nOutcome: failed - UnhandledProcedureError: duplicate key value violates unique constraint "pupil_email_unique" '
                      '(SQLSTATE 23505; schema public, table pupil, constraint pupil_email_unique; in PL/pgSQL function "pupil.slow_save"(text,'
                      'text) line 2 at SQL statement; not logged: DETAIL, the rest of CONTEXT)\n', body["stacktrace"])
        self.assertTrue(body["stacktrace"].endswith("\tParameters, values not shown: email (text, 32 characters), name (text, 29 characters)"),
                        body["stacktrace"][-200:])


if __name__ == "__main__":
    unittest.main()
