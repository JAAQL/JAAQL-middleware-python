"""
What a sign-in through the identity server leaves in gunicorn.log and in JAAQL's reports to Sentinel: never the person's e-mail address, name,
subject id or any other claim of the ID token. The federation procedure's run is printed as "Federated user", without the parameters it was
given (it printed them, the e-mail address, the subject id and the claims the registry names, at every sign-in). Whatever fails on the way,
the federation procedure among it, is printed and reported with those values replaced by <redacted>: a unique violation's DETAIL quotes the
value it refused, a procedure's RAISE the values it names. A slow federation procedure's report shows its parameters, the person's values
<redacted>. A nonce mismatch and the verification email lines name no claim and no Keycloak user id.

    python -m unittest jaaql.test.test_sign_in_log

TestTheSignInLog needs only the package's requirements: the code exchange runs through the real route, model and interpreter, with the
identity provider, the jaaql lookups and the application's database stood in, the database stand-in raising the errors PostgreSQL raises,
with their text. TestTheSignInLogAgainstPostgres runs the federation procedures in a scratch Postgres; it runs only when
JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database
jaaql_test_sign_in_log
"""
import contextlib
import io
import json
import logging
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import jwt
import psycopg
import psycopg.errors as pg
from cryptography.hazmat.primitives.asymmetric import rsa

from jaaql.constants import ENDPOINT__oidc_get_token, ROLE__jaaql
from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.exceptions.http_status_exception import HttpSingletonStatusException
from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_server_errors import ServerErrorCase, ErrorStubModel, RaisingInterface, RETURN_PAGE
from jaaql.test.test_slow_queries import TimedInterface, CONFIG, PUBLIC_URL, APPLICATION, ENVIRON__test_postgres_uri, closed_port
from jaaql.utilities import sentinel, slow_queries
from jaaql.utilities.utils_no_project_imports import COOKIE_OIDC, COOKIE_OIDC_RETURN, COOKIE_JAAQL_AUTH

# An invented person: nothing of theirs may reach the log or a report
EMAIL = "janneke.vriesema@example.invalid"
NAME = "Janneke van Vriesema"
GIVEN_NAME = "Janneke"
FAMILY_NAME = "van Vriesema"
SUB = "0f3a5c7e-2b4d-4e6f-8a1c-3e5b7d9f1a2c"
SESSION = "5b1d9e3f-7a2c-4b6d-9e1f-3a5c7e9b1d2f"
PERSONAL = [EMAIL, NAME, GIVEN_NAME, FAMILY_NAME, SUB, SESSION]

ISSUER = PUBLIC_URL + "/realms/r"
CLIENT_ID = "client"
PROVIDER = "Relay Systems"
TENANT = "default"
PROCEDURE = "_system.federate"
REFUSAL = '[{"table_name": "site_user", "index": 0, "message": "This login has been disabled.", "column_name": "email"}]'
NEW_ACCOUNT = "4c8e2a6f-1b3d-4f5a-8c7e-9d1b3f5a7c9e"
KNOWN_ACCOUNT = "7e9a1c3e-5f7b-4d9f-a1c3-e5f7b9d1f3a5"
REALM_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
# As jaaql/config/config-docker.ini has it on a box: the database errors JAAQL logs are logged
LOGGED_CONFIG = dict(CONFIG, SYSTEM={"logging": True}, DEBUG={"output_query_exceptions": "true"})

UNIQUE_VIOLATION = 'duplicate key value violates unique constraint "person_email_key"\nDETAIL:  Key (email)=(%s) already exists.' % EMAIL
RAISED = "No person with the e-mail address %s (%s)\nCONTEXT:  PL/pgSQL function \"_system.federate\"(character varying) line 3 at RAISE" % (
    EMAIL, NAME)


def id_token(email_verified=True, nonce="n1"):
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "azp": CLIENT_ID, "typ": "ID", "sub": SUB, "sid": SESSION, "nonce": nonce,
                       "email": EMAIL, "email_verified": email_verified, "preferred_username": EMAIL, "name": NAME, "given_name": GIVEN_NAME,
                       "family_name": FAMILY_NAME, "iat": now, "exp": now + 300, "auth_time": now}, REALM_KEY, algorithm="RS256",
                      headers={"kid": "realm-key"})


class SignInStubModel(ErrorStubModel):
    """
    ErrorStubModel with the real sign-in: the code exchange, the federation and the issue of the session; JAAQL's own account lookups
    and writes are stood in by the test
    """
    _federate_and_issue_jwt = JAAQLModel._federate_and_issue_jwt
    _check_email_confirmation_grace_period = JAAQLModel._check_email_confirmation_grace_period
    _oidc_id_token_cookie_attrs = JAAQLModel._oidc_id_token_cookie_attrs
    _oidc_logout_path = JAAQLModel._oidc_logout_path

    def __init__(self):
        super().__init__()
        self.token_expiry_ms = 900000
        self.refresh_expiry_ms = 604800000
        self.vigilant_sessions = False
        self.created = []

    def fetch_jwks_client(self, *args):
        return SimpleNamespace(get_signing_key_from_jwt=lambda token: SimpleNamespace(key=REALM_KEY.public_key()))

    def get_vault_repeatable_salt(self):
        return "salt"

    def get_repeatable_salt(self, *args):
        return "salt"

    def create_account_with_potential_api_key(self, connection, sub, provider=None, tenant=None, username=None, email=None, **kwargs):
        self.created.append(sub)
        return NEW_ACCOUNT


class Federating(TimedInterface):
    """
    The application's database: the federation procedure runs and answers its one row, in the seconds given
    """

    def __init__(self, seconds=0.0):
        super().__init__()
        self.logging = True
        self.seconds = seconds
        self.parameters = []

    def execute_query(self, conn, query, parameters=None, wait_hook=None, prepare=False, capture_provenance=None, capture_timing=None):
        self.parameters.append(dict(parameters or {}))
        if capture_timing is not None:
            capture_timing.append(self.seconds)
        return ["federated"], [0], [[None]]


def refusing(make):
    # The application's database, its federation procedure raising what make() builds, as the database raises it
    interface = RaisingInterface(make, role=ROLE__jaaql)
    interface.logging = True
    return interface


class Refusal(psycopg.Error):
    # As a FIESTA procedure refuses a person: _status.errors, raised as JQ000
    diag = SimpleNamespace(sqlstate="JQ000", message_primary=REFUSAL, message_detail=None)

    def __init__(self):
        super().__init__(REFUSAL)


class SignInLogCase(ServerErrorCase):

    def make_model(self):
        return SignInStubModel()

    def setUp(self):
        super().setUp()
        # Everything a worker writes to gunicorn.log: stdout, stderr and the logging module (the database errors JAAQL logs)
        self.log = io.StringIO()
        self.quiet.enter_context(contextlib.redirect_stdout(self.log))
        self.quiet.enter_context(contextlib.redirect_stderr(self.log))
        handler = logging.StreamHandler(self.log)
        logging.getLogger().addHandler(handler)
        self.addCleanup(logging.getLogger().removeHandler, handler)

    def sign_in(self, interface, known=True, token=None, fetch_parameters=None, procedure=PROCEDURE, application=None):
        """
        One sign-in through the code exchange route, the person's account known to JAAQL already or not, the application's federation
        procedure running on interface. application: what its row has beside its name. Returns the answer's status, its Location and the
        cookies it sets
        """
        self.model.idp_session = SimpleNamespace(post=lambda *args, **kwargs: SimpleNamespace(
            json=lambda: {"id_token": token or id_token(), "access_token": "an-access-token"}))
        oidc_state = {"application": APPLICATION, "provider": PROVIDER, "tenant": TENANT, "database": "app", "code_verifier": "v" * 50,
                      "state": "s1", "nonce": "n1", "redirect_uri": RETURN_PAGE, "schema": "default"}
        registry = {model.KG__database_user_registry__client_id: CLIENT_ID, model.KG__database_user_registry__federation_procedure: procedure,
                    model.KG__database_user_registry__database: "app"}
        account = {model.KG__account__id: KNOWN_ACCOUNT if known else NEW_ACCOUNT, model.KG__account__email_verified: True}

        def found(*args, **kwargs):
            # The account JAAQL has for the identity provider's user, or none yet
            if not known:
                raise HttpSingletonStatusException("No account")
            return dict(account)

        client = self.controller.app.test_client(use_cookies=False)
        cookies = {"Cookie": "%s=oidc-cookie; %s=%s" % (COOKIE_OIDC, COOKIE_OIDC_RETURN, RETURN_PAGE)}
        with mock.patch.dict(os.environ, {"KEYCLOAK_URL": "http://127.0.0.1:%d" % closed_port(), "KEYCLOAK_REALM": "r", "OIDC_ISSUER": ""}), \
                mock.patch.object(model.crypt_utils, "jwt_decode", return_value=oidc_state), \
                mock.patch.object(model.crypt_utils, "jwt_encode", return_value="a.session.jwt"), \
                mock.patch.object(model, "jaaql__decrypt", side_effect=lambda value, key: value), \
                mock.patch.object(model, "jaaql__encrypt", side_effect=lambda value, *args: "encrypted"), \
                mock.patch.object(model, "application__select", return_value={"default_schema": "default", "base_url": PUBLIC_URL,
                                                                                     **(application or {})}), \
                mock.patch.object(model, "user_registry__select", return_value={"discovery_url": ISSUER}), \
                mock.patch.object(model, "database_user_registry__select", return_value=registry), \
                mock.patch.object(model, "fetch_parameters_for_federation_procedure",
                                  side_effect=fetch_parameters or (lambda *args: [{model.KG__federation_procedure_parameter__name: "name"}])), \
                mock.patch.object(model, "fetch_account_from_sub", side_effect=found), \
                mock.patch.object(model, "account__select", return_value=dict(account)), \
                mock.patch.object(model, "mark_account_registered"), \
                mock.patch.object(model, "create_interface_for_db", return_value=SimpleNamespace(close=lambda: None)), \
                mock.patch.object(model, "execute_supplied_statement"), \
                mock.patch.object(model, "execute_supplied_statement_singleton",
                                  return_value={model.KG__validated_ip_address__uuid: "an-address"}), \
                self.interface(interface):
            res = client.get(ENDPOINT__oidc_get_token + "?code=the-code&state=s1", headers=cookies)
        self.assertTrue(sentinel.wait_idle(10))
        return res.status_code, res.headers.get("Location"), res.headers.getlist("Set-Cookie")

    def assertNothingPersonal(self, text, where="gunicorn.log"):
        for value in PERSONAL:
            self.assertNotIn(value, text, "%s holds %r:\n%s" % (where, value, text))

    def assertSignedIn(self, answer):
        status, location, cookies = answer
        self.assertEqual((302, RETURN_PAGE), (status, location))
        self.assertTrue(any(cookie.startswith(COOKIE_JAAQL_AUTH + "=a.session.jwt") for cookie in cookies), self.logged())

    def assertNotSignedIn(self, answer):
        status, location, cookies = answer
        self.assertEqual((302, RETURN_PAGE), (status, location))
        self.assertFalse(any(cookie.startswith(COOKIE_JAAQL_AUTH + "=a.session") for cookie in cookies), cookies)

    def logged(self):
        return self.log.getvalue()


class TestTheSignInLog(SignInLogCase):

    def test_a_sign_in_prints_that_the_federation_ran_and_nothing_of_the_person(self):
        for known in [True, False]:
            with self.subTest(known=known):
                self.log.seek(0)
                self.log.truncate()
                federating = Federating()
                self.assertSignedIn(self.sign_in(federating, known=known))
                # The procedure was given the person's values, as before
                self.assertEqual({"tenant": TENANT, "application": APPLICATION, "account_id": KNOWN_ACCOUNT if known else NEW_ACCOUNT,
                                  "provider": PROVIDER, "email": EMAIL, "sub": SUB, "name": NAME}, federating.parameters[-1])
                logged = self.logged()
                self.assertNothingPersonal(logged)
                self.assertEqual(1, logged.splitlines().count("Federated user"))
                # The line that followed it was what the procedure was given: its statement, its parameters and their values
                self.assertNotIn("'parameters':", logged)
                self.assertNoReport()

    def test_a_federation_procedure_refusing_the_person_on_a_known_account(self):
        # Best-effort on a known account: the sign-in goes on, and the log says why the procedure did not link, without the values
        cases = {
            "unique violation": (lambda: pg.UniqueViolation(UNIQUE_VIOLATION),
                                 "Key (email)=(<redacted>) already exists."),
            "raise": (lambda: pg.RaiseException(RAISED), "No person with the e-mail address <redacted> (<redacted>)"),
        }
        for name, (make, said) in cases.items():
            with self.subTest(name):
                self.log.seek(0)
                self.log.truncate()
                self.assertSignedIn(self.sign_in(refusing(make), known=True))
                logged = self.logged()
                self.assertNothingPersonal(logged)
                self.assertIn("Federation procedure (existing-account re-link) skipped: ", logged)
                self.assertIn(said, logged)
                self.assertNotIn("Federated user", logged.splitlines())

    def test_a_refusal_ends_a_known_account_s_sign_in_only_where_the_application_says_so(self):
        # As a FIESTA procedure refuses a person (_status.errors), and as one fails: only the refusal is the application's decision
        deciding = {model.KG__application__federation_refusal_ends_sign_in: True}
        for known, application, make, signed_in in [
            (True, {}, Refusal, True), (True, {model.KG__application__federation_refusal_ends_sign_in: False}, Refusal, True),
            (True, deciding, Refusal, False), (False, {}, Refusal, False), (False, deciding, Refusal, False),
            (True, deciding, lambda: pg.UndefinedFunction("function _system.federate does not exist"), True),
            (True, deciding, lambda: pg.QueryCanceled("canceling statement due to statement timeout"), True),
        ]:
            with self.subTest(known=known, application=application, refused=make is Refusal):
                answer = self.sign_in(refusing(make), known=known, application=application)
                (self.assertSignedIn if signed_in else self.assertNotSignedIn)(answer)
        self.assertSignedIn(self.sign_in(Federating(), known=True, application=deciding))
        self.assertNothingPersonal(self.logged())

    def test_a_federation_procedure_failing_on_a_new_account(self):
        # Not best-effort for a new account: the sign-in is refused with its redirect, the failure printed and reported without the values
        cases = {
            "unique violation": (lambda: pg.UniqueViolation(UNIQUE_VIOLATION), "Key (email)=(<redacted>) already exists.", False),
            "raise": (lambda: pg.RaiseException(RAISED), "No person with the e-mail address <redacted> (<redacted>)", False),
            # JAAQL's own SQL failing with an SQLSTATE that is not the client's: a server error, reported to Sentinel
            "server's": (lambda: pg.NoDataFound(RAISED), "No person with the e-mail address <redacted> (<redacted>)", True),
        }
        for name, (make, said, reported) in cases.items():
            with self.subTest(name):
                self.log.seek(0)
                self.log.truncate()
                self.stub.reset()
                self.assertNotSignedIn(self.sign_in(refusing(make), known=False))
                logged = self.logged()
                self.assertNothingPersonal(logged)
                self.assertIn("OIDC code exchange failed: ", logged)
                self.assertIn(said, logged)
                if reported:
                    body = self.report()
                    self.assertServerContract(body)
                    self.assertNothingPersonal(json.dumps(body, ensure_ascii=False), "the server-error report")
                    self.assertIn("<redacted>", body["stacktrace"])
                else:
                    self.assertNoReport()

    def test_a_slow_federation_procedure_is_reported_without_the_persons_values(self):
        self.assertSignedIn(self.sign_in(Federating(seconds=4.0), known=True))
        body = self.report()
        self.assertTrue(body["source_file"].startswith("slow-query:federation:" + PROCEDURE + "@"), body["source_file"])
        trace = body["stacktrace"]
        self.assertNothingPersonal(json.dumps(body, ensure_ascii=False), "the slow-query report")
        # Every parameter by its name, kind and size, never its value: neither the application's configuration nor the person's
        for parameter, value in [("tenant", TENANT), ("application", APPLICATION), ("provider", PROVIDER), ("account_id", KNOWN_ACCOUNT)]:
            self.assertIn(" %s (%s)" % (parameter, slow_queries.kind_of(value)), trace)
            self.assertNotIn(value, trace.split("\nStatement 1 of 1")[1])
        for parameter in ["email", "sub", "name"]:
            self.assertRegex(trace, r" %s \(text, \d+ characters?\)" % parameter)
        self.assertNothingPersonal(self.logged())

    def test_a_nonce_mismatch_names_no_nonce(self):
        self.assertNotSignedIn(self.sign_in(Federating(), token=id_token(nonce="a-nonce-of-another-login")))
        logged = self.logged()
        self.assertIn("Nonce mismatch: the ID token's nonce is not the login's", logged)
        self.assertNotIn("a-nonce-of-another-login", logged)
        self.assertNotIn("n1\n", logged)

    def test_the_new_accounts_verification_email_names_no_keycloak_user(self):
        # Keycloak is out of reach: the sign-in goes on, and the warning names neither the address nor the user
        self.assertSignedIn(self.sign_in(Federating(), known=False, token=id_token(email_verified=False)))
        logged = self.logged()
        self.assertNothingPersonal(logged)
        self.assertIn("Warning: the verification email of a new account was not sent: the identity server cannot be reached: connection refused",
                      logged)

    def test_a_failure_before_the_procedure_runs(self):
        # The registry's parameters cannot be read: the log says so, the values never reach it
        def failing(*args):
            raise HttpSingletonStatusException("Lookup failed for %s" % EMAIL)

        self.assertSignedIn(self.sign_in(Federating(), known=True, fetch_parameters=failing))
        logged = self.logged()
        self.assertNothingPersonal(logged)
        self.assertIn("Federation procedure (existing-account re-link) skipped: Lookup failed for <redacted>", logged)


class TestPersonalValues(unittest.TestCase):

    def test_noted_in_the_request_only(self):
        self.assertEqual("x " + EMAIL, slow_queries.without_personal("x " + EMAIL))
        with slow_queries.request_scope("/oidc/exchange-auth-code", "GET", "/oidc/exchange-auth-code"):
            slow_queries.note_personal(EMAIL, {"name": NAME, "list": [SUB]}, 42, True, None, "ab")
            self.assertEqual("<redacted> wrote to <redacted> as <redacted>; ab 42", slow_queries.without_personal(
                "%s wrote to %s as %s; ab 42" % (NAME, EMAIL, SUB)))
        self.assertEqual(EMAIL, slow_queries.without_personal(EMAIL))

    def test_the_longest_first(self):
        with slow_queries.request_scope("/oidc/exchange-auth-code", "GET", "/oidc/exchange-auth-code"):
            slow_queries.note_personal(GIVEN_NAME, NAME)
            self.assertEqual("<redacted>, <redacted>", slow_queries.without_personal(NAME + ", " + GIVEN_NAME))

    def test_print_exc(self):
        printed = io.StringIO()
        with slow_queries.request_scope("/oidc/exchange-auth-code", "GET", "/oidc/exchange-auth-code"), contextlib.redirect_stderr(printed):
            slow_queries.note_personal(EMAIL)
            try:
                raise pg.UniqueViolation(UNIQUE_VIOLATION)
            except pg.UniqueViolation:
                slow_queries.print_exc()
        self.assertIn("Traceback (most recent call last):\n", printed.getvalue())
        self.assertIn("DETAIL:  Key (email)=(<redacted>) already exists.\n", printed.getvalue())
        self.assertNotIn(EMAIL, printed.getvalue())


TEST_DATABASE = "jaaql_test_sign_in_log"


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestTheSignInLogAgainstPostgres(SignInLogCase):
    """
    The federation procedures run in PostgreSQL, whose errors say what they say: a unique violation's DETAIL, a RAISE's text and CONTEXT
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
        signature = "(name varchar, tenant varchar, provider varchar, email varchar, sub varchar, application varchar, account_id varchar)"
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            try:
                conn.execute("CREATE SCHEMA jaaql_extension")
                conn.execute("GRANT USAGE ON SCHEMA jaaql_extension TO PUBLIC")
                conn.execute("CREATE EXTENSION jaaql")
            except psycopg.Error as ex:
                raise unittest.SkipTest("the jaaql extension is not available: " + str(ex))
            conn.execute("""
                CREATE TABLE person (number serial PRIMARY KEY, name varchar, email varchar UNIQUE, username varchar);
                CREATE FUNCTION "sil.links" """ + signature + """ RETURNS TABLE (linked int) LANGUAGE plpgsql AS $f$
                BEGIN
                    INSERT INTO person (name, email, username) VALUES (name, email, account_id)
                        ON CONFLICT ON CONSTRAINT person_email_key DO UPDATE SET username = EXCLUDED.username;
                    RETURN QUERY SELECT 1;
                END $f$;
                CREATE FUNCTION "sil.unique" """ + signature + """ RETURNS TABLE (linked int) LANGUAGE plpgsql AS $f$
                BEGIN
                    INSERT INTO person (name, email, username) VALUES (name, email, account_id);
                    RETURN QUERY SELECT 1;
                END $f$;
                CREATE FUNCTION "sil.raises" """ + signature + """ RETURNS TABLE (linked int) LANGUAGE plpgsql AS $f$
                BEGIN
                    RAISE EXCEPTION 'No person with the e-mail address % (%), subject %', email, name, sub;
                END $f$;
                CREATE FUNCTION "sil.refuses" """ + signature + """ RETURNS TABLE (linked int) LANGUAGE plpgsql AS $f$
                BEGIN
                    RAISE EXCEPTION USING ERRCODE = 'JQ000', MESSAGE = '""" + REFUSAL + """';
                END $f$;
                CREATE FUNCTION "sil.slow" """ + signature + """ RETURNS TABLE (linked int) LANGUAGE plpgsql AS $f$
                BEGIN
                    PERFORM pg_sleep(0.6);
                    RETURN QUERY SELECT 1;
                END $f$;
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

    def application_database(self):
        # Logging as a box logs: the database errors JAAQL logs and the query exceptions it prints
        return create_interface(LOGGED_CONFIG, self.address, self.port, TEST_DATABASE, self.pool_user, self.password)

    def sign_in_with(self, procedure, known=True, application=None):
        return self.sign_in(self.application_database(), known=known, procedure=procedure, application=application)

    def test_a_refusal_ends_a_known_account_s_sign_in_only_where_the_application_says_so(self):
        deciding = {model.KG__application__federation_refusal_ends_sign_in: True}
        self.assertSignedIn(self.sign_in_with("sil.refuses"))
        self.assertNotSignedIn(self.sign_in_with("sil.refuses", application=deciding))
        self.assertSignedIn(self.sign_in_with("sil.gone", application=deciding))

    def test_the_procedure_links_the_person_and_the_log_shows_none_of_it(self):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            conn.execute("DELETE FROM person")
        self.assertSignedIn(self.sign_in_with("sil.links", known=False))
        self.assertSignedIn(self.sign_in_with("sil.links", known=True))
        with psycopg.connect(self.test_uri) as conn:
            self.assertEqual([(NAME, EMAIL, KNOWN_ACCOUNT)], conn.execute("SELECT name, email, username FROM person").fetchall())
        logged = self.logged()
        self.assertNothingPersonal(logged)
        self.assertEqual(2, logged.splitlines().count("Federated user"))

    def test_the_procedure_refusing_the_person(self):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            conn.execute("DELETE FROM person")
            conn.execute("INSERT INTO person (name, email) VALUES ('Someone Else', %s)", [EMAIL])
        # PostgreSQL's error is printed without its DETAIL, which quotes the address it refused (jaaql/utilities/logged_errors.py)
        unique = ('duplicate key value violates unique constraint "person_email_key" (SQLSTATE 23505; schema public, table person, '
                  'constraint person_email_key; in PL/pgSQL function "sil.unique"(character varying,character varying,character varying,'
                  'character varying,character varying,character varying,character varying) line 3 at SQL statement; not logged: DETAIL, the '
                  'rest of CONTEXT)')
        cases = [("sil.unique", True, unique),
                 ("sil.unique", False, unique),
                 ("sil.raises", True, "No person with the e-mail address <redacted> (<redacted>), subject <redacted>"),
                 ("sil.raises", False, "No person with the e-mail address <redacted> (<redacted>), subject <redacted>")]
        for procedure, known, said in cases:
            with self.subTest(procedure=procedure, known=known):
                self.log.seek(0)
                self.log.truncate()
                answer = self.sign_in_with(procedure, known=known)
                if known:
                    self.assertSignedIn(answer)
                else:
                    self.assertNotSignedIn(answer)
                logged = self.logged()
                self.assertNothingPersonal(logged)
                self.assertIn(said, logged)
                self.assertNotIn("DETAIL:", logged)
                # The database errors JAAQL logs, as a box has them
                self.assertIn("Traceback (most recent call last):", logged)
                self.assertNoReport()

    def test_a_slow_procedure(self):
        with mock.patch.object(slow_queries, "THRESHOLD_SECONDS", 0.5):
            self.assertSignedIn(self.sign_in_with("sil.slow"))
            body = self.report()
        self.assertTrue(body["source_file"].startswith("slow-query:federation:sil.slow@"), body["source_file"])
        self.assertNothingPersonal(json.dumps(body, ensure_ascii=False), "the slow-query report")
        self.assertRegex(body["stacktrace"], r"\tParameters, values not shown: .*\bemail \(text, \d+ characters?\)")
        self.assertNothingPersonal(self.logged())


if __name__ == "__main__":
    unittest.main()
