"""
GET /signed-in-account: who the session's account is, for BATON's header to show. It answers from the session (the jaaql_auth cookie or the
Authentication-Token header) with the account's own e-mail address and username, read from the account and never from the token's username,
which for a sign-in through the identity server is its subject id: an account made through /accounts has a username and no e-mail address,
one federated at a sign-in through the identity server an e-mail address and no username. The anonymous account (the log-in of BATON's public
frames) is nobody: anonymous true, both null, and no account is read. Without a session it is 401. The answer is never cached by the
browser (Cache-Control: no-store), HEAD answers as GET without the body, and nothing of the person is printed or reported to Sentinel.

    python -m unittest jaaql.test.test_signed_in_account

The unit tests need only the package's requirements: the session is a real token, verified by the real verify_auth_token, and JAAQL's own
account lookups are stood in. TestSignedInAccountAgainstPostgres runs JAAQL's own account table and create_account function (jaaql/scripts)
in a scratch Postgres, the e-mail address encrypted as a sign-in stores it; it runs only when JAAQL_TEST_POSTGRES_URI is set to
postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database jaaql_test_signed_in and the roles
jaaql_test_signed_in_*
"""
import contextlib
import io
import json
import os
import unittest
from datetime import datetime
from http import HTTPStatus
from unittest import mock

import psycopg

from jaaql.constants import JWT_PURPOSE__oauth, KEY__username, KEY__password, KEY__ip_address, KEY__ip_id, KEY__created, KEY__remember_me, \
    USERNAME__anonymous
from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.exceptions.http_status_exception import HttpSingletonStatusException
from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized
from jaaql.mvc import base_controller, model, ended_sessions
from jaaql.mvc.base_model import VAULT_KEY__jwt_crypt_key
from jaaql.mvc.exception_queries import create_account, fetch_account_from_id, KEY__account_id
from jaaql.mvc.generated_queries import account__select
from jaaql.mvc.controller import JAAQLController
from jaaql.mvc.model import JAAQLModel, KEY__is_the_anonymous_user
from jaaql.constants import ENVIRON__sentinel_url
from jaaql.test.test_client_errors import statement_of
from jaaql.test.test_server_errors import ServerErrorCase, CONFIG, ENVIRON__test_postgres_uri
from jaaql.utilities import crypt_utils
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH
from monitor.main import HEADER__security

ROUTE = "/signed-in-account"
USER_AGENT = {"User-Agent": "Mozilla/5.0 (Test)"}
# Invented people and accounts: nothing of theirs may be printed or reported
EMAIL = "anna.testpersoon@example.invalid"
SUB = "6b0d5a4e-2f61-4c7a-9b3e-5d1f0c8e7a21"
USERNAME = "planner.shared"
FEDERATED = "f3a9c2d0-1b7e-4e55-8a06-2c4d9e7b1f10"
MADE = "made-through-accounts"
CRYPT_KEY = b"k" * 32
SALT = "repeatable-salt"
TEST_DATABASE = "jaaql_test_signed_in"
TEST_ROLE_PREFIX = "jaaql_test_signed_in_"
# The token check's one query, before any test stands in for it
SESSION_ACCOUNT = ended_sessions.session_account


def row(account_id, username=None, email=None, sub=None):
    # A row of JAAQL's account table as account__select answers it, its sub and e-mail address decrypted
    return {"id": account_id, "sub": sub or username, "username": username, "email": email, "email_verified": True, "created_timestamp": None,
            "deletion_timestamp": None, "provider": None, "tenant": None, "api_key": None}


class SignedInCase(ServerErrorCase):
    """
    The route with the real JAAQLModel method and the real token verification; account_rows stands in for JAAQL's account table
    """

    def setUp(self):
        super().setUp()
        self.account_rows = {}
        self.read = []
        self.model.vigilant_sessions = False
        # What JAAQL writes to stderr (a traceback) is looked at too, not thrown away
        self.errors = io.StringIO()
        self.quiet.enter_context(contextlib.redirect_stderr(self.errors))
        self.quiet.enter_context(mock.patch.object(self.model, "signed_in_account", JAAQLModel.signed_in_account.__get__(self.model), create=True))
        self.quiet.enter_context(mock.patch.object(self.model, "get_db_crypt_key", lambda: CRYPT_KEY, create=True))
        self.quiet.enter_context(mock.patch.object(model, "fetch_account_from_id", side_effect=self.fetch_account))
        self.quiet.enter_context(mock.patch.object(model.ended_sessions, "session_account", side_effect=self.session_account))
        self.quiet.enter_context(mock.patch.object(model, "account__select", side_effect=self.select_account))

    def fetch_account(self, connection, account_id, singleton_code=None, singleton_message=None):
        # verify_auth_token's check that the session's account still exists
        if account_id not in self.account_rows:
            raise HttpSingletonStatusException(singleton_message or "account does not exist", singleton_code)
        return self.account_rows[account_id]

    def session_account(self, connection, decoded, invalid_token_message):
        # verify_auth_token's one query: the session's account (never signed out here, jaaql/test/test_ended_sessions.py does that)
        return self.fetch_account(connection, decoded[KEY__account_id], HTTPStatus.UNAUTHORIZED, invalid_token_message)

    def select_account(self, connection, encryption_key, account_id):
        self.read.append(account_id)
        if account_id not in self.account_rows:
            raise HttpSingletonStatusException("account does not exist")
        return dict(self.account_rows[account_id])

    def token(self, account_id, username):
        # The session a login issues (get_auth_token, _federate_and_issue_jwt): the token's username is the identity server's subject id
        # after a sign-in through it, the login name after a password login, and "anonymous" for BATON's public frames
        return crypt_utils.jwt_encode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: account_id, KEY__username: username, KEY__password: None, KEY__ip_address: "127.0.0.1", KEY__ip_id: "ip-1",
            KEY__created: datetime.now().isoformat(), KEY__is_the_anonymous_user: username == USERNAME__anonymous, KEY__remember_me: True
        }, JWT_PURPOSE__oauth)

    def ask(self, token=None, method="GET", header=False):
        # As BATON asks, with the session cookie; header: with the Authentication-Token header instead, as a tool logged in by /oauth/token
        self.client.delete_cookie(COOKIE_JAAQL_AUTH)
        headers = dict(USER_AGENT)
        if token is not None and header:
            headers[HEADER__security] = token
        elif token is not None:
            self.client.set_cookie(COOKIE_JAAQL_AUTH, token)
        return self.answers(lambda: self.client.open(ROUTE, method=method, headers=headers))

    def assertAnswer(self, answered, body):
        (status, headers, data), reports = answered
        self.assertEqual(200, status, data)
        self.assertEqual(body, json.loads(data))
        self.assertEqual(["no-store"], [value for name, value in headers if name == "Cache-Control"])
        self.assertEqual([], reports)

    def assertNothingOfThePersonPrinted(self, failed=False):
        written = self.printed.getvalue() + self.errors.getvalue()
        for value in (EMAIL, SUB, USERNAME):
            self.assertNotIn(value, written)
        if not failed:
            self.assertEqual([], self.lines())


class TestSignedInAccount(SignedInCase):

    def test_a_sign_in_through_the_identity_server_shows_the_accounts_email_never_the_subject_id(self):
        self.account_rows[FEDERATED] = row(FEDERATED, email=EMAIL, sub=SUB)
        answered = self.ask(self.token(FEDERATED, SUB))
        self.assertAnswer(answered, {"anonymous": False, "email": EMAIL, "username": None})
        self.assertNotIn(SUB.encode(), answered[0][2])
        self.assertEqual([FEDERATED] * 3, self.read)
        self.assertNothingOfThePersonPrinted()

    def test_an_account_made_through_accounts_has_its_username_and_no_email(self):
        self.account_rows[MADE] = row(MADE, username=USERNAME)
        for header in (False, True):
            with self.subTest(header=header):
                self.assertAnswer(self.ask(self.token(MADE, USERNAME), header=header), {"anonymous": False, "email": None, "username": USERNAME})
        self.assertNothingOfThePersonPrinted()

    def test_an_account_with_neither_is_answered_with_both_null(self):
        # An empty address is no address
        self.account_rows[FEDERATED] = row(FEDERATED, email="", sub=SUB)
        self.assertAnswer(self.ask(self.token(FEDERATED, SUB)), {"anonymous": False, "email": None, "username": None})
        self.assertNothingOfThePersonPrinted()

    def test_the_anonymous_account_is_nobody_and_no_account_is_read(self):
        self.assertAnswer(self.ask(self.token("anonymous-account", USERNAME__anonymous)), {"anonymous": True, "email": None, "username": None})
        self.assertEqual([], self.read)
        self.assertNothingOfThePersonPrinted()

    def test_without_a_session_or_with_one_that_does_not_verify_it_is_401_and_reads_no_account(self):
        self.account_rows[FEDERATED] = row(FEDERATED, email=EMAIL, sub=SUB)
        for token in (None, "not.a.token", self.token(FEDERATED, SUB) + "x", self.token("gone-since", SUB)):
            with self.subTest(token=token and token[:12]):
                (status, headers, data), reports = self.ask(token)
                self.assertEqual((401, [], UserUnauthorized().error_code), (status, reports, json.loads(data)["error_code"]), data)
                # ueXCoCki: every answer that says nothing of caching itself is no-store, its refusals too
                self.assertEqual(["no-store"], [value for name, value in headers if name == "Cache-Control"])
                self.assertNotIn(EMAIL.encode(), data)
        self.assertEqual([], self.read)
        self.assertNothingOfThePersonPrinted()

    def test_head_answers_as_get_without_the_body(self):
        self.account_rows[FEDERATED] = row(FEDERATED, email=EMAIL, sub=SUB)
        token = self.token(FEDERATED, SUB)
        (got, got_headers, data), _ = self.ask(token)
        (head, head_headers, body), reports = self.ask(token, method="HEAD")
        self.assertEqual((200, got_headers, b"", []), (head, head_headers, body, reports))
        self.assertIn(EMAIL.encode(), data)
        self.assertNothingOfThePersonPrinted()

    def test_the_address_is_masked_in_the_report_and_the_traceback_of_a_failure_after_it_was_read(self):
        # Once read, the person's values are the request's personal values (slow_queries.note_personal): a failure past the read that quotes
        # them is answered 500 and reported, as any server error is, and a server that is not production prints its traceback, both with
        # <redacted> in their place
        self.account_rows[FEDERATED] = row(FEDERATED, email=EMAIL, sub=SUB)
        quoting = mock.patch.object(base_controller.BaseJAAQLController, "validate_output",
                                    side_effect=lambda *args: (_ for _ in ()).throw(RuntimeError("could not answer for " + EMAIL)))
        for production in (True, False):
            with self.subTest(production=production), quoting:
                if not production:
                    with mock.patch.dict(os.environ, {ENVIRON__sentinel_url: self.stub.url}):
                        controller = JAAQLController(self.model, False, "http+unix://%2Ftmp%2Fjaaql.sock")
                    controller.create_app()
                    self.client = controller.app.test_client()
                self.errors.truncate(0)
                self.errors.seek(0)
                (status, _, data), reports = self.ask(self.token(FEDERATED, SUB))
                self.assertEqual((500, 1), (status, len(reports)), data)
                self.assertNotIn(EMAIL.encode(), data)
                self.assertNotIn(EMAIL, json.dumps(reports))
                self.assertIn("could not answer for <redacted>", reports[0]["stacktrace"])
                self.assertTrue(self.lines())
                if not production:
                    self.assertIn("could not answer for <redacted>", self.errors.getvalue())
                self.assertNothingOfThePersonPrinted(failed=True)


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestSignedInAccountAgainstPostgres(SignedInCase):
    """
    JAAQL's own account table (04.install_jaaql_data_structures.generated.sql, its domains as text) and create_account
    (02.install_super_user.exceptions.sql) in a scratch database: an account federated at a sign-in through the identity server, its e-mail
    address encrypted as create_account stores it, and one made through /accounts, each answered from its session by the real lookups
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
            cls.made_registered = not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = 'registered'").fetchall()
            if cls.made_registered:
                admin.execute("CREATE ROLE registered")
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            for domain in ["postgres_role", "encrypted__oidc_sub", "username", "encrypted__email", "provider_name", "tenant_name", "api_key"]:
                conn.execute("CREATE DOMAIN " + domain + " AS text")
            conn.execute("CREATE TABLE identity_provider_service (name text PRIMARY KEY, requires_email_verification boolean)")
            conn.execute("INSERT INTO identity_provider_service VALUES ('keycloak', false)")
            conn.execute(statement_of("04.install_jaaql_data_structures.generated.sql", r"create table account \(.*?\);"))
            conn.execute(statement_of("ended_sessions.sql", r"CREATE TABLE public\.ended_session \(.*?\);"))
            conn.execute(statement_of("02.install_super_user.exceptions.sql",
                                      r"create (?:or replace )?function create_account\(.*?\$\$ language plpgsql SECURITY DEFINER;"))

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            for (role,) in admin.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE %s", (TEST_ROLE_PREFIX + "%",)).fetchall():
                admin.execute('DROP ROLE "%s"' % role)
            if cls.made_registered:
                admin.execute("DROP ROLE IF EXISTS registered")
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        # The real lookups, on the scratch database
        self.quiet.enter_context(mock.patch.object(model, "fetch_account_from_id", fetch_account_from_id))
        self.quiet.enter_context(mock.patch.object(model.ended_sessions, "session_account", SESSION_ACCOUNT))
        self.quiet.enter_context(mock.patch.object(model, "account__select", self.real_select))
        self.interface = create_interface(CONFIG, self.address, self.port, TEST_DATABASE, self.pool_user, self.password)
        self.model.jaaql_lookup_connection = self.interface

    def real_select(self, connection, encryption_key, account_id):
        self.read.append(account_id)
        return account__select(connection, encryption_key, account_id)

    def admin(self, sql, params=None):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            return conn.execute(sql, params).fetchall()

    def test_each_account_is_answered_from_its_own_row(self):
        federated = create_account(self.interface, CRYPT_KEY, SALT, None, SUB, EMAIL, "keycloak", "default", attach_as=TEST_ROLE_PREFIX + "anna")
        made = create_account(self.interface, CRYPT_KEY, SALT, USERNAME, USERNAME, attach_as=TEST_ROLE_PREFIX + "planner")
        self.addCleanup(self.admin, "DELETE FROM account WHERE id IN (%s, %s) RETURNING id", (federated, made))
        # Stored encrypted: neither the address nor the subject id is in the row as it is
        stored = self.admin("SELECT email::text, sub::text, username::text FROM account WHERE id = %s", (federated,))[0]
        self.assertNotIn(EMAIL, stored[0])
        self.assertNotIn(SUB, stored[1])
        self.assertIsNone(stored[2])
        self.assertAnswer(self.ask(self.token(federated, SUB)), {"anonymous": False, "email": EMAIL, "username": None})
        self.assertAnswer(self.ask(self.token(made, USERNAME)), {"anonymous": False, "email": None, "username": USERNAME})
        self.assertAnswer(self.ask(self.token("anonymous-account", USERNAME__anonymous)), {"anonymous": True, "email": None, "username": None})
        self.assertEqual([federated] * 3 + [made] * 3, self.read)
        self.assertNothingOfThePersonPrinted()
