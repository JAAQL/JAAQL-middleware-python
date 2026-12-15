"""
A sign-out ends its session on the server (jaaql/mvc/ended_sessions.py), as filed on the fiesta sandwich board (JAAQL sign-out: the session's
token is still accepted after sign-out until it expires). Before, JAAQL kept no record that a session had ended: a copy of the session's token
taken before the sign-out was still served on every route until its expiry, and POST /oauth/refresh-cookie and /oauth/refresh refreshed it
into a new one for as long as it was refreshed within the refresh period, after POST /logout-cookie and after the whole sign-out through the
identity provider alike.

    python -m unittest jaaql.test.test_ended_sessions

- Every token of a sign-in names its session (a random uuid), which every refresh carries over to the token it issues; another sign-in of
  the same account is another session. A sign-out writes the session of the token it was sent with into ended_session, and from then on
  every token of that session, the one signed out with, copies taken before and the tokens refreshed from it, is refused on the token routes
  and the refresh routes, by every worker and after a restart. Other sessions of the account are served as before.
- The token check reads whether the session ended in the query it already made for the session's account: no query of its own.
- The anonymous account's sessions are never written.
- A token issued before sessions had an id is served until its own expiry and its sign-out ends it, but it is not refreshed.
- A refresh of a session that began with a sign-in through Keycloak asks Keycloak's admin API whether the account was deleted, disabled,
  signed out, given a new password, or every session of the realm signed out since: then the session ends there. Keycloak that cannot be
  asked ends nothing.
- The table is JAAQL's own (jaaql/scripts/ended_sessions.sql): owned by the jaaql role, no right for anyone else, made where it is missing,
  and its rows are deleted once no token of their session can be used any more. A right on it given by hand is taken away by securing
  (test_jaaql_database_securing_postgres), as the role that granted it, also when it was passed on with a grant option.
- When the table cannot be read (renamed away, its rights taken, a lock held on it), every request with a person's session is answered 503,
  temporarily unavailable, without PostgreSQL's own text, and no such request waits longer than ended_sessions.LOCK__wait for the lock;
  a visitor of a public page is served; a sign-out deletes its cookie all the same. As the security review of JAAQL 5.3.39 found it, each of
  those got 422 with PostgreSQL's message, a sign-out kept its cookie, and a lock held every signed-in request for as long as it lasted.

TestIdentityProviderVerdict needs only the package's requirements: Keycloak is a stand-in HTTP server answering as Keycloak 26.8.7 does.
TestEndedSessionsAgainstPostgres drives the real routes and model methods against JAAQL's own account, validated_ip_address and
ended_session tables in a scratch Postgres; it runs only when JAAQL_TEST_POSTGRES_URI is set to
postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database jaaql_test_ended_sessions (and the roles
jaaql and registered when the server has neither).
"""
import json
import os
import urllib.parse
import threading
import time
import unittest
import uuid
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import jwt
import psycopg

from jaaql.constants import JWT_PURPOSE__oauth, KEY__username, KEY__password, KEY__ip_address, KEY__ip_id, KEY__created, KEY__remember_me, \
    USERNAME__anonymous, PASSWORD__anonymous
from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface, jaaql__encrypt
from jaaql.mvc import model, ended_sessions
from jaaql.mvc.base_model import VAULT_KEY__jwt_crypt_key
from jaaql.mvc.exception_queries import KEY__account_id
from jaaql.mvc.model import JAAQLModel, KEY__is_the_anonymous_user
from jaaql.test.test_client_errors import statement_of
from jaaql.test.test_cross_site_sign_in_out import CrossSiteCase, set_cookies, LOGOUT_QUERY, BATON_ON_ITS_ORIGIN, PERSON_STARTED, \
    OLD_BROWSER_NAVIGATION, CHROMIUM_ANSWERED, FIREFOX_ANSWERED, LINK_ON_ANOTHER_SITE, LINK_ON_A_SIBLING_HOST, FORM_ON_ANOTHER_SITE, \
    FORM_ON_A_SIBLING_HOST, BOX_TOOL
from jaaql.test.test_server_errors import ServerErrorCase, ErrorStubModel, CONFIG, ENVIRON__test_postgres_uri
from jaaql.test.test_slow_queries import CRYPT_KEY
from jaaql.utilities import crypt_utils
from jaaql.utilities.utils import get_jaaql_root
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH, COOKIE_OIDC_ID_TOKEN, COOKIE_OIDC_LOGOUT
from monitor.main import HEADER__security

# Invented accounts only
PERSON = "gjt_test_person"
PERSON_NAME = "gjt-person@example.invalid"
PERSON_PASSWORD = "Gj-person-Password-1"
FEDERATED = "gjt_test_federated"
KC_USER = "0f6c3f0e-7f52-4d0c-9d8e-2b1a5c4e7d90"
ANONYMOUS = "gjt_test_anonymous"
TEST_DATABASE = "jaaql_test_ended_sessions"
REALM = "Ended-Test"
TOKEN_EXPIRY_MS = 1800000
REFRESH_EXPIRY_MS = 604800000


class StubKeycloak:
    """
    Keycloak's admin API for one realm, as Keycloak 26.8.7 answers it: users/{id}, users/{id}/credentials and the realm itself
    """

    def __init__(self):
        self.users = {}
        self.credentials = {}
        self.realm_not_before = 0
        self.realm_found = True
        self.status = None
        self.delay = 0
        self.asked = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                stub.asked.append((self.path, self.headers.get("Authorization")))
                if stub.delay:
                    time.sleep(stub.delay)
                if stub.status:
                    return self.answer(stub.status, {"error": "unknown_error"})
                parts = self.path.split("/")
                if not stub.realm_found or parts[3] != REALM:
                    return self.answer(404, {"error": "Realm not found."})
                if len(parts) == 4:
                    return self.answer(200, {"realm": REALM, "notBefore": stub.realm_not_before})
                user = stub.users.get(parts[5])
                if user is None:
                    return self.answer(404, {"error": "User not found"})
                if len(parts) == 7 and parts[6] == "credentials":
                    return self.answer(200, stub.credentials.get(parts[5], []))
                return self.answer(200, user)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class TestIdentityProviderVerdict(unittest.TestCase):
    """
    What a refresh of a session that began with a sign-in through Keycloak makes of Keycloak's answers about the account
    """

    @classmethod
    def setUpClass(cls):
        cls.keycloak = StubKeycloak()

    @classmethod
    def tearDownClass(cls):
        cls.keycloak.close()

    def setUp(self):
        self.keycloak.users = {KC_USER: {"id": KC_USER, "enabled": True, "notBefore": 0}}
        self.keycloak.credentials = {KC_USER: [{"type": "password", "createdDate": 1797000000123}, {"type": "otp", "createdDate": 1797999999000}]}
        self.keycloak.realm_not_before = 0
        self.keycloak.realm_found = True
        self.keycloak.status = None
        self.keycloak.delay = 0
        self.keycloak.asked = []
        ended_sessions._forget_admin_token()
        self.tokens = []

    def fetch_token(self):
        self.tokens.append(1)
        return "admin-token-%d" % len(self.tokens)

    def verdict(self, issued_at=1797100000, realm=REALM):
        return ended_sessions.identity_provider_verdict(self.keycloak.url, realm, KC_USER, issued_at, self.fetch_token)

    def test_a_session_keycloak_has_not_ended_goes_on(self):
        self.assertIsNone(self.verdict())
        # The account, its credentials and the realm, each asked with the admin client's token
        self.assertEqual(["/admin/realms/%s/users/%s" % (REALM, KC_USER), "/admin/realms/%s/users/%s/credentials" % (REALM, KC_USER),
                          "/admin/realms/" + REALM], [path for path, _ in self.keycloak.asked])
        self.assertEqual({"Bearer admin-token-1"}, {auth for _, auth in self.keycloak.asked})

    def test_each_way_keycloak_ends_a_session_ends_it(self):
        cases = {
            "deleted": (lambda: self.keycloak.users.pop(KC_USER), "the account no longer exists at the identity provider"),
            "disabled": (lambda: self.keycloak.users[KC_USER].update(enabled=False), "the account is disabled at the identity provider"),
            "signed out": (lambda: self.keycloak.users[KC_USER].update(notBefore=1797100001), "the identity provider signed the account out"),
            "password reset": (lambda: self.keycloak.credentials[KC_USER].append({"type": "password", "createdDate": 1797100001000}),
                               "the account's password was changed at the identity provider"),
            "every session of the realm": (lambda: setattr(self.keycloak, "realm_not_before", 1797100001),
                                           "the identity provider signed every session of the realm out"),
        }
        for name, (make, reason) in cases.items():
            with self.subTest(name):
                self.setUp()
                make()
                self.assertEqual(reason, self.verdict())

    def test_what_happened_before_the_sign_in_ends_nothing(self):
        # A sign-out, a new password (also one set during the sign-in itself, in the same second as its ID token) or a realm-wide sign-out
        # before the sign-in
        self.keycloak.users[KC_USER]["notBefore"] = 1797100000
        self.keycloak.credentials[KC_USER] = [{"type": "password", "createdDate": 1797100000999}]
        self.keycloak.realm_not_before = 1797099999
        self.assertIsNone(self.verdict())

    def test_keycloak_that_cannot_be_asked_ends_nothing(self):
        for name, make in {"a realm Keycloak does not have": lambda: setattr(self.keycloak, "realm_found", False),
                           "refused": lambda: setattr(self.keycloak, "status", 403),
                           "failing": lambda: setattr(self.keycloak, "status", 503),
                           "too slow": lambda: setattr(self.keycloak, "delay", 3.5)}.items():
            with self.subTest(name), mock.patch.object(ended_sessions, "TIMEOUT__identity_provider", (1, 1)), \
                    mock.patch("builtins.print") as printed:
                self.setUp()
                ended_sessions._last_unreachable_note[0] = 0.0
                make()
                self.assertIsNone(self.verdict())
                # Said, without the address asked (it holds the Keycloak user's id)
                self.assertTrue(printed.called)
                self.assertNotIn(KC_USER, str(printed.call_args_list))
        with mock.patch("builtins.print"):
            self.assertIsNone(ended_sessions.identity_provider_verdict("http://127.0.0.1:9", REALM, KC_USER, 1797100000, self.fetch_token))
        with mock.patch("builtins.print"):
            self.assertIsNone(ended_sessions.identity_provider_verdict(self.keycloak.url, REALM, KC_USER, 1797100000,
                                                                       lambda: (_ for _ in ()).throw(RuntimeError("no admin client"))))

    def test_the_admin_token_is_kept_until_shortly_before_it_expires(self):
        fetched = []
        with mock.patch.object(ended_sessions.jwt, "decode", return_value={"exp": int(time.time()) + 60}):
            for _ in range(3):
                ended_sessions.identity_provider_verdict(self.keycloak.url, REALM, KC_USER, 1797100000, lambda: fetched.append(1) or "admin")
        self.assertEqual(1, len(fetched))
        ended_sessions._forget_admin_token()
        with mock.patch.object(ended_sessions.jwt, "decode", return_value={"exp": int(time.time()) + 10}):
            for _ in range(2):
                ended_sessions.identity_provider_verdict(self.keycloak.url, REALM, KC_USER, 1797100000, lambda: fetched.append(1) or "admin")
        self.assertEqual(3, len(fetched))

    def test_the_realm_is_the_one_the_registry_names(self):
        self.assertEqual("LesBij", ended_sessions.realm_of("https://lesbij.nl/realms/LesBij/.well-known/openid-configuration"))
        self.assertEqual("Sign Out", ended_sessions.realm_of("http://kc:8080/realms/Sign%20Out/.well-known/openid-configuration"))
        self.assertIsNone(ended_sessions.realm_of("https://login.microsoftonline.com/tenant/v2.0/.well-known/openid-configuration"))
        self.assertIsNone(ended_sessions.realm_of(None))


class TestSignOutsWhenTheSessionCannotBeNoted(unittest.TestCase):
    """
    A sign-out whose session cannot be written into ended_session (ended_sessions.SessionsUnavailable) deletes its cookies all the same:
    until 5.3.41 it answered 422 with PostgreSQL's text and kept them
    """

    def model(self):
        from jaaql.mvc.response import JAAQLResponse

        def unavailable(*tokens):
            try:
                raise RuntimeError('relation "ended_session" does not exist')
            except RuntimeError as cause:
                raise ended_sessions.SessionsUnavailable() from cause
        stub = mock.Mock(is_https=False, vigilant_sessions=False, is_container=True, end_sessions=unavailable)
        stub._oidc_logout_path = lambda: "/api/oidc/logout"
        return stub, JAAQLResponse()

    def test_the_sign_out_through_the_identity_provider_goes_on_with_its_cookies_deleted(self):
        stub, response = self.model()
        with mock.patch("builtins.print") as printed:
            JAAQLModel._end_oidc_application_session(stub, response, "a-session-token")
        self.assertEqual({COOKIE_JAAQL_AUTH, COOKIE_OIDC_ID_TOKEN}, set(response.cookies))
        for cookie in response.cookies.values():
            self.assertIn("Expires=Thu, 01 Jan 1970", cookie)
        self.assertIn("could not write its session into table ended_session", printed.call_args[0][0])

    def test_the_sign_out_by_cookie_answers_503_and_deletes_the_cookie(self):
        stub, response = self.model()
        with mock.patch("builtins.print"), self.assertRaises(ended_sessions.SessionsUnavailable) as caught:
            JAAQLModel.logout_cookie(stub, response, "a-session-token")
        self.assertEqual(503, caught.exception.response_code)
        self.assertEqual(ended_sessions.ERR__sessions_unavailable, caught.exception.message)
        self.assertEqual([response.cookies[COOKIE_JAAQL_AUTH]], caught.exception.cookies)


class TestSessionIds(unittest.TestCase):

    def test_a_sign_in_mints_a_session_a_refresh_carries_it(self):
        first, second = ended_sessions.new_session(), ended_sessions.new_session()
        self.assertNotEqual(first[ended_sessions.KEY__session], second[ended_sessions.KEY__session])
        uuid.UUID(first[ended_sessions.KEY__session])
        oidc = ended_sessions.new_session(KC_USER, 1797100000)
        self.assertEqual({ended_sessions.KEY__identity_provider_user: KC_USER, ended_sessions.KEY__identity_provider_issued_at: 1797100000},
                         {key: value for key, value in oidc.items() if key != ended_sessions.KEY__session})
        decoded = {KEY__account_id: PERSON, KEY__created: "2026-12-13T21:00:00", **oidc, "other": 1}
        self.assertEqual(oidc, ended_sessions.carried(decoded))
        self.assertEqual(oidc[ended_sessions.KEY__session], ended_sessions.session_of(decoded))

    def test_a_sign_in_through_keycloak_keeps_its_id_token_s_fingerprint_and_a_refresh_carries_it(self):
        id_token = jwt.encode({"sub": KC_USER, "iat": 1797100000}, "k" * 32, algorithm="HS256")
        oidc = ended_sessions.new_session(KC_USER, 1797100000, id_token)
        self.assertEqual(ended_sessions.fingerprint(id_token), oidc[ended_sessions.KEY__identity_provider_token])
        self.assertNotIn(id_token, json.dumps(oidc))
        decoded = {KEY__account_id: PERSON, KEY__created: "2026-12-13T21:00:00", **oidc}
        self.assertEqual(oidc, ended_sessions.carried(decoded))
        self.assertTrue(ended_sessions.is_the_kept_id_token(decoded, id_token))
        another = jwt.encode({"sub": KC_USER, "iat": 1797100000, "nonce": "another"}, "k" * 32, algorithm="HS256")
        for name, token in [("another token of the same user and second", another), ("empty", ""), ("none", None), ("no JWT", "not-a-token")]:
            with self.subTest(name):
                self.assertFalse(ended_sessions.is_the_kept_id_token(decoded, token))

    def test_a_session_from_before_the_fingerprint_names_its_token_by_user_and_iat(self):
        decoded = {KEY__account_id: PERSON, KEY__created: "2026-12-13T21:00:00", **ended_sessions.new_session(KC_USER, 1797100000)}
        kept = jwt.encode({"sub": KC_USER, "iat": 1797100000}, "k" * 32, algorithm="HS256")
        self.assertTrue(ended_sessions.is_the_kept_id_token(decoded, kept))
        for name, claims in [("another user", {"sub": "another", "iat": 1797100000}), ("another sign-in", {"sub": KC_USER, "iat": 1797100001}),
                             ("no iat", {"sub": KC_USER})]:
            with self.subTest(name):
                self.assertFalse(ended_sessions.is_the_kept_id_token(decoded, jwt.encode(claims, "k" * 32, algorithm="HS256")))
        # A password log-in's session names no ID token at all
        self.assertFalse(ended_sessions.is_the_kept_id_token({KEY__account_id: PERSON, **ended_sessions.new_session()}, kept))

    def test_a_token_from_before_has_a_session_of_its_own_that_every_copy_shares(self):
        token = {KEY__account_id: PERSON, KEY__created: "2026-12-13T21:00:00.123456"}
        self.assertEqual(ended_sessions.session_of(dict(token)), ended_sessions.session_of(dict(token)))
        self.assertNotEqual(ended_sessions.session_of(token), ended_sessions.session_of({**token, KEY__created: "2026-12-13T21:00:00.123457"}))
        self.assertNotEqual(ended_sessions.session_of(token), ended_sessions.session_of({**token, KEY__account_id: "another"}))
        self.assertEqual({}, ended_sessions.carried(token))

    def test_a_row_is_kept_as_long_as_any_token_of_the_session_could_be_used(self):
        self.assertEqual(REFRESH_EXPIRY_MS + 3600000, ended_sessions.kept_for_ms(TOKEN_EXPIRY_MS, REFRESH_EXPIRY_MS))
        self.assertEqual(9000000 + 3600000, ended_sessions.kept_for_ms(9000000, 60000))


class EndedSessionsModel(ErrorStubModel):
    """
    ErrorStubModel with the real JAAQLModel methods of a log-in, the token check, a refresh and a sign-out
    """
    get_auth_token = JAAQLModel.get_auth_token
    refresh_auth_token = JAAQLModel.refresh_auth_token
    logout_cookie = JAAQLModel.logout_cookie
    end_sessions = JAAQLModel.end_sessions
    ended_session_kept_for_ms = JAAQLModel.ended_session_kept_for_ms
    _session_ended_since = JAAQLModel._session_ended_since
    verify_auth_token_threaded = JAAQLModel.verify_auth_token_threaded

    def __init__(self, interface):
        super().__init__()
        self.jaaql_lookup_connection = interface
        self.token_expiry_ms = TOKEN_EXPIRY_MS
        self.refresh_expiry_ms = REFRESH_EXPIRY_MS
        self.vigilant_sessions = False
        self.is_container = True

    def get_repeatable_salt(self, addition=None):
        return b"salt" * 4

    def _check_email_confirmation_grace_period(self, account, email=None):
        pass

    def signed_in_account(self, account_id, is_the_anonymous_user, response):
        return {"anonymous": bool(is_the_anonymous_user), "email": None, "username": None}

    def _kc_get_token(self, timeout=20):
        return "admin-token"


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestEndedSessionsAgainstPostgres(ServerErrorCase):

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
            cls.made_roles = []
            for role in ("jaaql", "registered"):
                if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchall():
                    admin.execute("CREATE ROLE " + role)
                    cls.made_roles.append(role)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            for domain in ["postgres_role", "encrypted__oidc_sub", "username", "encrypted__email", "provider_name", "tenant_name", "api_key",
                           "encrypted__salted_ip"]:
                conn.execute("CREATE DOMAIN " + domain + " AS text")
            conn.execute(statement_of("04.install_jaaql_data_structures.generated.sql", r"create table account \(.*?\);"))
            conn.execute(statement_of("04.install_jaaql_data_structures.generated.sql", r"create table validated_ip_address \(.*?\);"))
            conn.execute(statement_of("06.install_jaaql.exceptions.sql", r"ALTER TABLE validated_ip_address .*?;"))
            # As the generated grants leave JAAQL's tables before secure_jaaql_rights.sql: every person may read them
            conn.execute("GRANT SELECT ON account, validated_ip_address TO registered")
            cls.install()
            cls.install()
            for account_id, name, password, provider in ((PERSON, PERSON_NAME, PERSON_PASSWORD, None),
                                                         (ANONYMOUS, USERNAME__anonymous, PASSWORD__anonymous, None),
                                                         (FEDERATED, None, None, "Keycloak")):
                conn.execute("INSERT INTO account (id, sub, username, email_verified, api_key, provider, tenant) VALUES (%s, %s, %s, true, %s, %s, %s)",
                             (account_id, account_id, name, jaaql__encrypt(password, CRYPT_KEY) if password else None, provider,
                              "default" if provider else None))

    @classmethod
    def install(cls):
        # The real script as a superuser, as often as wanted (JAAQLModel.secure_jaaql_database runs it in its transaction at every boot)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            with open(os.path.join(get_jaaql_root(), "scripts", ended_sessions.FILE__ended_sessions), encoding="utf-8") as file:
                conn.execute(file.read())

    @classmethod
    def tearDownClass(cls):
        DBPGInterface.close_all_pools()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            for role in cls.made_roles:
                admin.execute("DROP ROLE IF EXISTS " + role)
        super().tearDownClass()

    def interface(self):
        return create_interface(CONFIG, self.address, self.port, TEST_DATABASE, self.pool_user, self.password)

    def make_model(self):
        return EndedSessionsModel(self.interface())

    def setUp(self):
        super().setUp()
        self.admin("DELETE FROM ended_session")
        self.admin("DELETE FROM validated_ip_address")

    def admin(self, sql, params=None):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            cursor = conn.execute(sql, params)
            return cursor.fetchall() if cursor.description else None

    def log_in(self, username=PERSON_NAME, password=PERSON_PASSWORD, client=None):
        res = (client or self.client).post("/oauth/token", json={"username": username, "password": password})
        self.assertEqual(200, res.status_code, res.get_data())
        return res.get_json()

    def who(self, token, client=None, cookie=False):
        client = client or self.client
        client.delete_cookie(COOKIE_JAAQL_AUTH)
        if cookie:
            client.set_cookie(COOKIE_JAAQL_AUTH, token)
            res = client.get("/signed-in-account")
            client.delete_cookie(COOKIE_JAAQL_AUTH)
            return res.status_code
        return client.get("/signed-in-account", headers={HEADER__security: token}).status_code

    def refresh(self, token, client=None):
        res = (client or self.client).post("/oauth/refresh", headers={HEADER__security: token})
        return res.status_code, (res.get_json() if res.status_code == 200 else None)

    def refresh_cookie(self, token, client=None):
        client = client or self.client
        client.set_cookie(COOKIE_JAAQL_AUTH, token)
        res = client.post("/oauth/refresh-cookie")
        client.delete_cookie(COOKIE_JAAQL_AUTH)
        return res.status_code

    def sign_out(self, token, cookie=True, client=None):
        client = client or self.client
        if cookie:
            client.set_cookie(COOKIE_JAAQL_AUTH, token)
            res = client.post("/logout-cookie", headers={"Sec-Fetch-Site": "same-origin"})
            client.delete_cookie(COOKIE_JAAQL_AUTH)
        else:
            res = client.post("/logout-cookie", headers={HEADER__security: token})
        self.assertEqual(200, res.status_code, res.get_data())
        return res

    def claims(self, token):
        return crypt_utils.jwt_decode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), token, JWT_PURPOSE__oauth, allow_expired=True)

    def assertRefused(self, token, client=None):
        self.assertEqual((401, 401, 401, 401), (self.who(token, client), self.who(token, client, cookie=True), self.refresh(token, client)[0],
                                                self.refresh_cookie(token, client)))

    def assertServed(self, token, client=None):
        self.assertEqual((200, 200), (self.who(token, client), self.who(token, client, cookie=True)))
        status, _ = self.refresh(token, client)
        self.assertEqual(200, status)

    def test_a_sign_out_ends_the_session_and_every_copy_and_refresh_of_its_tokens(self):
        first = self.log_in()
        status, refreshed = self.refresh(first)
        self.assertEqual(200, status)
        status, refreshed_elsewhere = self.refresh(first)
        self.assertEqual(200, status)
        self.assertEqual({self.claims(first)[ended_sessions.KEY__session]},
                         {self.claims(token)[ended_sessions.KEY__session] for token in (refreshed, refreshed_elsewhere)})
        self.assertServed(refreshed_elsewhere)
        self.sign_out(refreshed)
        for token in (first, refreshed, refreshed_elsewhere):
            self.assertRefused(token)
        # One row: the session's id and how long it is kept, nothing else
        rows = self.admin("SELECT session::text, kept_until - current_timestamp FROM ended_session")
        self.assertEqual([self.claims(first)[ended_sessions.KEY__session]], [row[0] for row in rows])
        self.assertAlmostEqual(timedelta(milliseconds=REFRESH_EXPIRY_MS + 3600000).total_seconds(), rows[0][1].total_seconds(), delta=30)
        self.assertEqual(["kept_until", "session"], sorted(row[0] for row in self.admin(
            "SELECT attname FROM pg_attribute WHERE attrelid = 'ended_session'::regclass AND attnum > 0 AND NOT attisdropped")))

    def test_a_tool_signs_out_with_its_header(self):
        token = self.log_in()
        self.sign_out(token, cookie=False)
        self.assertRefused(token)
        self.assertServed(self.log_in())

    def test_another_session_of_the_same_account_is_untouched(self):
        browser, phone = self.log_in(), self.log_in()
        self.assertNotEqual(self.claims(browser)[ended_sessions.KEY__session], self.claims(phone)[ended_sessions.KEY__session])
        self.sign_out(browser)
        self.assertRefused(browser)
        self.assertServed(phone)
        self.sign_out(phone)
        self.assertRefused(phone)

    def test_every_worker_and_a_restarted_container_refuse_it(self):
        token, other = self.log_in(), self.log_in()
        first_worker = self.client
        self.assertEqual(200, self.who(token, first_worker))
        # Another worker, with a model and a controller of its own, serves the sign-out
        self.make_controller(EndedSessionsModel(self.interface()))
        other_worker = self.client
        self.assertEqual(200, self.who(token, other_worker))
        self.sign_out(token, client=other_worker)
        # The first worker, which had served the token, refuses it from its next request on
        self.assertRefused(token, first_worker)
        # A restart: every connection pool closed, a new model; the record is in the database
        DBPGInterface.close_all_pools()
        self.make_controller(EndedSessionsModel(self.interface()))
        self.assertRefused(token)
        self.assertServed(other)

    def test_the_token_check_reads_the_session_in_the_query_it_makes_for_the_account(self):
        token = self.log_in()
        statements = []
        real = model.ended_sessions.execute_supplied_statement_singleton

        def counted(connection, query, *args, **kwargs):
            statements.append(query)
            return real(connection, query, *args, **kwargs)
        with mock.patch.object(ended_sessions, "execute_supplied_statement_singleton", side_effect=counted), \
                mock.patch.object(model, "fetch_account_from_id", side_effect=AssertionError("a second query")):
            self.assertEqual(200, self.who(token))
        self.assertEqual([ended_sessions.QUERY__session_account], statements)

    def test_the_anonymous_account_is_never_written(self):
        token = self.log_in(USERNAME__anonymous, PASSWORD__anonymous)
        self.sign_out(token)
        self.assertEqual(200, self.who(token))
        self.assertEqual([(0,)], self.admin("SELECT count(*) FROM ended_session"))

    def test_a_token_from_before_is_served_until_it_expires_not_refreshed_and_its_sign_out_ends_it(self):
        old = crypt_utils.jwt_encode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: PERSON, KEY__username: PERSON_NAME, KEY__password: self.admin("SELECT api_key FROM account WHERE id = %s", (PERSON,))[0][0],
            KEY__ip_address: "127.0.0.1", KEY__ip_id: "ip-1", KEY__created: datetime.now().isoformat(), KEY__is_the_anonymous_user: False,
            KEY__remember_me: False}, JWT_PURPOSE__oauth, expiry_ms=TOKEN_EXPIRY_MS)
        self.log_in()
        self.assertEqual((200, 401, 401), (self.who(old), self.refresh(old)[0], self.refresh_cookie(old)))
        copy = str(old)
        self.sign_out(old)
        self.assertEqual((401, 401), (self.who(copy), self.who(copy, cookie=True)))

    def test_a_session_keycloak_ended_ends_at_its_next_refresh(self):
        self.admin("INSERT INTO validated_ip_address (account, encrypted_salted_ip_address, last_authentication_timestamp) VALUES (%s, %s, now())",
                   (FEDERATED, jaaql__encrypt("127.0.0.1", CRYPT_KEY, b"salt" * 4)))
        token = crypt_utils.jwt_encode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: FEDERATED, KEY__username: KC_USER, KEY__password: None, KEY__ip_address: "127.0.0.1", KEY__ip_id: "ip-1",
            KEY__created: datetime.now().isoformat(), KEY__is_the_anonymous_user: False, KEY__remember_me: True,
            **ended_sessions.new_session(KC_USER, 1797100000)}, JWT_PURPOSE__oauth, expiry_ms=TOKEN_EXPIRY_MS)
        asked = []

        def verdict(admin_base, realm, user, issued_at, fetch_token, session=None):
            asked.append((realm, user, issued_at, fetch_token()))
            return self.reason
        registry = {"discovery_url": "http://kc.example.invalid/realms/%s/.well-known/openid-configuration" % REALM}
        with mock.patch.object(model.ended_sessions, "identity_provider_verdict", side_effect=verdict), \
                mock.patch.object(model, "user_registry__select", return_value=registry) as registries, \
                mock.patch.dict(os.environ, {"KEYCLOAK_URL": "http://keycloak.backchannel.invalid"}):
            self.reason = None
            status, refreshed = self.refresh(token)
            self.assertEqual(200, status)
            self.assertEqual((REALM, KC_USER, 1797100000, "admin-token"), asked[0])
            self.assertEqual(("Keycloak", "default"), registries.call_args[0][1:])
            self.assertEqual(KC_USER, self.claims(refreshed)[ended_sessions.KEY__identity_provider_user])
            self.reason = "the account is disabled at the identity provider"
            self.assertEqual(200, self.who(refreshed))
            self.assertEqual(401, self.refresh(refreshed)[0])
            self.assertIn("A refresh was refused and its session ended: the account is disabled at the identity provider", self.printed.getvalue())
            self.assertNotIn(KC_USER, self.printed.getvalue())
        # Ended in JAAQL from then on, every token of the session
        self.assertEqual((401, 401), (self.who(token), self.who(refreshed)))
        self.assertEqual([(1,)], self.admin("SELECT count(*) FROM ended_session"))

    def test_a_refresh_from_an_address_the_account_never_signed_in_from_asks_keycloak_nothing(self):
        token = crypt_utils.jwt_encode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: FEDERATED, KEY__username: KC_USER, KEY__password: None, KEY__ip_address: "127.0.0.1", KEY__ip_id: "ip-1",
            KEY__created: datetime.now().isoformat(), KEY__is_the_anonymous_user: False, KEY__remember_me: True,
            **ended_sessions.new_session(KC_USER, 1797100000)}, JWT_PURPOSE__oauth, expiry_ms=TOKEN_EXPIRY_MS)
        with mock.patch.object(model.ended_sessions, "identity_provider_verdict", side_effect=AssertionError("asked")):
            self.assertEqual(401, self.refresh(token)[0])

    def test_a_password_changed_since_ends_the_session_at_its_refresh(self):
        token = self.log_in()
        self.addCleanup(self.admin, "UPDATE account SET api_key = %s WHERE id = %s",
                        (self.admin("SELECT api_key FROM account WHERE id = %s", (PERSON,))[0][0], PERSON))
        self.admin("UPDATE account SET api_key = %s WHERE id = %s", (jaaql__encrypt("Gj-a-new-Password-2", CRYPT_KEY), PERSON))
        self.assertEqual((401, 401), (self.who(token), self.refresh(token)[0]))
        self.assertEqual([(1,)], self.admin("SELECT count(*) FROM ended_session"))

    def test_a_password_log_in_is_never_asked_about_at_keycloak(self):
        token = self.log_in()
        with mock.patch.object(model.ended_sessions, "identity_provider_verdict", side_effect=AssertionError("asked")):
            self.assertEqual(200, self.refresh(token)[0])

    def test_rows_no_token_can_use_go(self):
        self.admin("INSERT INTO ended_session VALUES (gen_random_uuid(), now() - interval '1 second'), (gen_random_uuid(), now() + interval '1 day')")
        self.sign_out(self.log_in())
        self.assertEqual([(2,)], self.admin("SELECT count(*) FROM ended_session"))
        self.admin("INSERT INTO ended_session VALUES (gen_random_uuid(), now() - interval '1 second')")
        type(self).install()
        self.assertEqual([(2,)], self.admin("SELECT count(*) FROM ended_session"))
        self.admin("INSERT INTO ended_session VALUES (gen_random_uuid(), now() - interval '1 second')")
        ended_sessions.purge(self.model.jaaql_lookup_connection, force=True)
        self.assertEqual([(2,)], self.admin("SELECT count(*) FROM ended_session"))

    def test_the_table_is_jaaqls_own(self):
        self.assertEqual([("jaaql",)], self.admin("SELECT tableowner::text FROM pg_tables WHERE tablename = 'ended_session'"))
        granted = "SELECT count(*) FROM pg_class c, aclexplode(c.relacl) a WHERE c.relname = 'ended_session' AND a.grantee <> c.relowner"
        self.assertEqual([(0,)], self.admin(granted))
        # Made by another role, it is handed to jaaql again by the next boot (a right given on it by hand is taken away by securing itself,
        # with its line: test_jaaql_database_securing_postgres)
        self.admin("ALTER TABLE ended_session OWNER TO registered")
        type(self).install()
        self.assertEqual([("jaaql",)], self.admin("SELECT tableowner::text FROM pg_tables WHERE tablename = 'ended_session'"))
        self.assertEqual([(0,)], self.admin(granted))
        for role in ("registered", "jaaql"):
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                self.assertEqual(role == "jaaql", self.admin("SELECT has_table_privilege(%s, 'ended_session', %s)", (role, privilege))[0][0],
                                 (role, privilege))
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            conn.execute("SET ROLE registered")
            with self.assertRaises(psycopg.errors.InsufficientPrivilege):
                conn.execute("SELECT * FROM ended_session")
        # Database jaaql has no audit trail, and the table no trigger: nothing of it is kept anywhere else
        self.assertEqual([(0,)], self.admin("SELECT count(*) FROM pg_trigger WHERE tgrelid = 'ended_session'::regclass"))


    # When ended_session cannot be read

    def unavailable(self, res):
        self.assertEqual(503, res.status_code, res.get_data(as_text=True))
        text = res.get_data(as_text=True)
        self.assertIn(ended_sessions.ERR__sessions_unavailable, text)
        for postgres in ("ended_session", "relation", "permission denied", "lock", "does not exist"):
            self.assertNotIn(postgres, text)

    def deleted_cookie(self, res):
        return [value for value in res.headers.getlist("Set-Cookie") if value.startswith(COOKIE_JAAQL_AUTH + "=;") and "Expires=Thu, 01 Jan 1970" in value]

    def test_a_table_that_cannot_be_read_answers_every_session_temporarily_unavailable_and_a_sign_out_still_deletes_the_cookie(self):
        token, visitor = self.log_in(), self.log_in(USERNAME__anonymous, PASSWORD__anonymous)
        for broken, mended in [("ALTER TABLE ended_session RENAME TO ended_session_away", "ALTER TABLE ended_session_away RENAME TO ended_session"),
                               ("ALTER TABLE ended_session ALTER COLUMN session TYPE text",
                                "ALTER TABLE ended_session ALTER COLUMN session TYPE uuid USING session::uuid")]:
            with self.subTest(broken=broken):
                self.admin(broken)
                try:
                    self.unavailable(self.client.get("/signed-in-account", headers={HEADER__security: token}))
                    self.client.set_cookie(COOKIE_JAAQL_AUTH, token)
                    self.unavailable(self.client.get("/signed-in-account"))
                    self.client.delete_cookie(COOKIE_JAAQL_AUTH)
                    self.unavailable(self.client.post("/oauth/refresh", headers={HEADER__security: token}))
                    # A visitor of a public page is nobody, and is served
                    self.assertEqual(200, self.who(visitor))
                    if "RENAME" in broken:
                        # A sign-out answers that the server could not note it, and deletes the cookie all the same
                        self.client.set_cookie(COOKIE_JAAQL_AUTH, token)
                        res = self.client.post("/logout-cookie", headers={"Sec-Fetch-Site": "same-origin"})
                        self.client.delete_cookie(COOKIE_JAAQL_AUTH)
                        self.unavailable(res)
                        self.assertEqual(1, len(self.deleted_cookie(res)), res.headers.getlist("Set-Cookie"))
                finally:
                    self.admin(mended)
                # Served again at once, as the table can be read
                self.assertEqual(200, self.who(token))
        self.sign_out(token)
        self.assertRefused(token)

    def test_no_signed_in_request_waits_behind_a_lock_on_the_table_for_longer_than_a_set_time(self):
        token = self.log_in()
        locked, release = threading.Event(), threading.Event()

        def hold():
            with psycopg.connect(self.test_uri) as conn:
                conn.execute("LOCK TABLE ended_session IN ACCESS EXCLUSIVE MODE")
                locked.set()
                release.wait(30)
                conn.rollback()
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(locked.wait(10))
        try:
            started = time.monotonic()
            self.unavailable(self.client.get("/signed-in-account", headers={HEADER__security: token}))
            waited = time.monotonic() - started
            self.client.set_cookie(COOKIE_JAAQL_AUTH, token)
            res = self.client.post("/logout-cookie", headers={"Sec-Fetch-Site": "same-origin"})
            self.client.delete_cookie(COOKIE_JAAQL_AUTH)
            self.unavailable(res)
            self.assertEqual(1, len(self.deleted_cookie(res)))
        finally:
            release.set()
            holder.join(10)
        # One second's wait for the lock (ended_sessions.LOCK__wait), where the request waited for as long as the lock was held
        self.assertLess(waited, 4.0)
        self.assertEqual(200, self.who(token))

    def test_the_verifier_of_the_routes_that_check_in_parallel_answers_temporarily_unavailable_too(self):
        # /submit, /call-proc and /execute check the token in the worker's verification thread while their query waits for its verdict
        token = self.log_in()
        claims = self.claims(token)
        self.admin("ALTER TABLE ended_session RENAME TO ended_session_away")
        try:
            from queue import Queue
            from jaaql.db.db_pg_interface import await_verdict
            from jaaql.exceptions.http_status_exception import HttpStatusException
            requests, complete = Queue(), Queue()
            threading.Thread(target=JAAQLModel.verification_thread, args=(self.model, requests), daemon=True).start()
            requests.put((token, claims[KEY__ip_address], complete))
            with self.assertRaises(HttpStatusException) as caught:
                await_verdict(complete)
            self.assertEqual((503, ended_sessions.ERR__sessions_unavailable), (caught.exception.response_code, caught.exception.message))
        finally:
            self.admin("ALTER TABLE ended_session_away RENAME TO ended_session")


class TestWhichSignOutsEndTheSessionOnTheServer(CrossSiteCase):
    """
    The routes of jaaql/test/test_cross_site_sign_in_out.py, now with a real session token in the cookie: where the application's session
    ends, its session is written as ended; where a page on another site or another host started the request, nothing is written
    """

    def setUp(self):
        super().setUp()
        self.written = []
        # What the sign-out writes into ended_session: the session and for how long (ended_sessions.QUERY__end_session)
        self.quiet.enter_context(mock.patch.object(ended_sessions, "execute_supplied_statement", side_effect=lambda connection, query, params: (
            self.written.append((params["session"], int(params["kept_for"].split()[0]))) if query == ended_sessions.QUERY__end_session else None)))
        self.token = self.session_token(PERSON_NAME)
        self.session = self.claims(self.token)[ended_sessions.KEY__session]

    def session_token(self, username):
        return crypt_utils.jwt_encode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: "account-of-" + username, KEY__username: username, KEY__password: None, KEY__ip_address: "127.0.0.1",
            KEY__ip_id: "ip-1", KEY__created: datetime.now().isoformat(), KEY__is_the_anonymous_user: username == USERNAME__anonymous,
            KEY__remember_me: True, **ended_sessions.new_session()}, JWT_PURPOSE__oauth, expiry_ms=TOKEN_EXPIRY_MS)

    def claims(self, token):
        return crypt_utils.jwt_decode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), token, JWT_PURPOSE__oauth, allow_expired=True)

    def begin(self, headers, cookies):
        res = self.send("GET", "/oidc/logout", headers, cookies=cookies, query=LOGOUT_QUERY)
        self.assertEqual(302, res.status_code, res.get_data())
        return dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(res.headers["Location"]).query)), set_cookies(res)

    def back(self, state, cookies, headers):
        res = self.send("GET", "/oidc/post-logout", headers, cookies=cookies, query=urllib.parse.urlencode({"state": state}))
        self.assertEqual(302, res.status_code, res.get_data())

    def assertWritten(self, sessions):
        self.assertEqual(sessions, [session for session, _ in self.written])
        self.assertTrue(all(kept == REFRESH_EXPIRY_MS + 3600000 for _, kept in self.written))
        self.written.clear()

    def test_the_one_click_sign_out_writes_the_session_at_once(self):
        for name, headers in [("Chromium", BATON_ON_ITS_ORIGIN), ("a navigation the person started", PERSON_STARTED),
                              ("a browser that does not say", OLD_BROWSER_NAVIGATION)]:
            with self.subTest(name):
                query, cookies = self.begin(headers, {COOKIE_JAAQL_AUTH: self.token, COOKIE_OIDC_ID_TOKEN: "an.id-token.kept"})
                self.assertEqual("", cookies[COOKIE_JAAQL_AUTH][0])
                self.assertWritten([self.session])
                # Its return from Keycloak writes it once more, which changes nothing
                self.back(query["state"], {COOKIE_JAAQL_AUTH: self.token, COOKIE_OIDC_LOGOUT: query["state"]}, CHROMIUM_ANSWERED)
                self.assertWritten([self.session])

    def test_a_sign_out_without_the_kept_token_writes_it_on_the_way_back(self):
        for name, answered in [("Chromium", CHROMIUM_ANSWERED), ("Firefox", FIREFOX_ANSWERED)]:
            with self.subTest(name):
                query, _ = self.begin(BATON_ON_ITS_ORIGIN, {COOKIE_JAAQL_AUTH: self.token})
                self.assertWritten([])
                self.back(query["state"], {COOKIE_JAAQL_AUTH: self.token, COOKIE_OIDC_LOGOUT: query["state"]}, answered)
                self.assertWritten([self.session])

    def test_a_sign_out_another_site_or_host_started_writes_nothing(self):
        query, _ = self.begin(LINK_ON_ANOTHER_SITE, {COOKIE_JAAQL_AUTH: self.token})
        self.back(query["state"], {COOKIE_JAAQL_AUTH: self.token}, LINK_ON_ANOTHER_SITE)
        query, _ = self.begin(LINK_ON_A_SIBLING_HOST, {COOKIE_JAAQL_AUTH: self.token, COOKIE_OIDC_ID_TOKEN: "an.id-token.kept"})
        self.back(query["state"], {COOKIE_JAAQL_AUTH: self.token, COOKIE_OIDC_LOGOUT: query["state"]}, LINK_ON_A_SIBLING_HOST)
        for name, headers in [("a form on another site", FORM_ON_ANOTHER_SITE), ("a form on another host", FORM_ON_A_SIBLING_HOST)]:
            with self.subTest(name):
                self.assertRefused(lambda: self.send("POST", "/logout-cookie", headers, cookies={COOKIE_JAAQL_AUTH: self.token}))
        self.assertWritten([])

    def test_the_sign_out_by_cookie_writes_the_cookie_and_the_header_session(self):
        tool = self.session_token("a-tool")
        res = self.send("POST", "/logout-cookie", {**BATON_ON_ITS_ORIGIN, HEADER__security: tool}, cookies={COOKIE_JAAQL_AUTH: self.token})
        self.assertEqual(200, res.status_code, res.get_data())
        self.assertEqual(sorted([self.session, self.claims(tool)[ended_sessions.KEY__session]]), sorted(s for s, _ in self.written))
        self.written.clear()
        # Not a token JAAQL signed, and the anonymous account's: nothing is written
        for token in ("not.a-token.at-all", self.session_token(USERNAME__anonymous)):
            self.assertEqual(200, self.send("POST", "/logout-cookie", BOX_TOOL, cookies={COOKIE_JAAQL_AUTH: token}).status_code)
        self.assertWritten([])

    def test_an_easyauth_sign_out_ends_the_session_on_the_site_only(self):
        self.model.use_easyauth = True
        res = self.send("GET", "/oidc/logout", BATON_ON_ITS_ORIGIN, cookies={COOKIE_JAAQL_AUTH: self.token}, query=LOGOUT_QUERY)
        self.assertEqual((302, "/.auth/logout"), (res.status_code, res.headers["Location"].split("?")[0]))
        self.assertEqual("", set_cookies(res)[COOKIE_JAAQL_AUTH][0])
        self.assertWritten([self.session])
        res = self.send("GET", "/oidc/logout", LINK_ON_ANOTHER_SITE, cookies={COOKIE_JAAQL_AUTH: self.token}, query=LOGOUT_QUERY)
        self.assertEqual(302, res.status_code)
        self.assertNotEqual("", set_cookies(res).get(COOKIE_JAAQL_AUTH, ("kept",))[0])
        self.assertWritten([])
