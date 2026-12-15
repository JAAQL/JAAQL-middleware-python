"""
A rendered document is given only to the account that asked for it, as filed on the fiesta sandwich board (JAAQL documents: a rendered
document is served to anyone who has its id, without a session, and GET /documents answers 500 for a finished document that is not a file),
from the security review before JAAQL 5.3.38.

    python -m unittest jaaql.test.test_rendered_document_owner

The real routes (POST and GET /documents, GET and HEAD /rendered_documents, a log-in, a sign-out) and the real token check, against JAAQL's
own account, validated_ip_address, ended_session, application, document_template and document_request tables in a scratch Postgres, with
requested_by added by jaaql/scripts/document_requests.sql as securing adds it at every boot. Two invented people log in with a password:
person A asks for a document and gets it in each of their sessions, by the session cookie (as BATON's new tab carries it) and by the
Authentication-Token header; person B, the anonymous account, a request without a session and A's own session once signed out are answered
exactly as for an id that does not exist, and the anonymous account may not ask for one. What JAAQL stores to render the page with is a
token of A's own session, which the renderer gives its browser as the session cookie and never puts in the page's address, and which the
renderer stops using once A signs out. The render itself is played by writing its result into the row, as the email service writes it
(test_chrome_driver renders a real page in the image's Chrome).

Runs only when JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database>; it creates, then drops, the
database jaaql_test_document_owner (and the roles jaaql and registered when the server has neither)
"""
import json
import os
import unittest
import uuid
from unittest import mock

import psycopg

from jaaql.constants import JWT_PURPOSE__oauth, USERNAME__anonymous, PASSWORD__anonymous
from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface, jaaql__encrypt, jaaql__decrypt
from jaaql.email.email_manager_service import DrivenChrome
from jaaql.mvc import ended_sessions
from jaaql.mvc.base_model import VAULT_KEY__jwt_crypt_key
from jaaql.mvc.model import JAAQLModel, FILE__document_requests
from jaaql.test.test_client_errors import statement_of
from jaaql.test.test_ended_sessions import EndedSessionsModel
from jaaql.test.test_server_errors import ServerErrorCase, ENVIRON__test_postgres_uri, CONFIG
from jaaql.test.test_slow_queries import CRYPT_KEY, SUPER_KEY
from jaaql.utilities import crypt_utils
from jaaql.utilities.utils import get_jaaql_root
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH
from monitor.main import HEADER__security, HEADER__security_bypass, HEADER__security_specify_user

# Invented people and data only
PERSON_A, PERSON_A_NAME, PERSON_A_PASSWORD = "spe_test_person_a", "wendelien.a@example.invalid", "Spe-person-A-Password-1"
PERSON_B, PERSON_B_NAME, PERSON_B_PASSWORD = "spe_test_person_b", "joris.b@example.invalid", "Spe-person-B-Password-1"
ANONYMOUS = "spe_test_anonymous"
TEST_DATABASE = "jaaql_test_document_owner"
APPLICATION = "spe-app"
BASE_URL = "https://spe-app.example"
TEMPLATE = "pupil_report"
CONTENT = b"%PDF-1.7\n% a synthetic report of an invented pupil\n%%EOF\n"
UNKNOWN_ID = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"


class DocumentOwnerModel(EndedSessionsModel):
    """EndedSessionsModel with the real JAAQLModel methods of the document routes"""
    render_document = JAAQLModel.render_document
    fetch_document = JAAQLModel.fetch_document
    fetch_document_stream = JAAQLModel.fetch_document_stream
    _rendered_document = JAAQLModel._rendered_document
    session_for_the_box = JAAQLModel.session_for_the_box


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestOnlyTheAccountThatAskedGetsTheDocument(ServerErrorCase):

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
            with open(os.path.join(get_jaaql_root(), "scripts", "01.install_domains.generated.sql"), encoding="utf-8") as file:
                conn.execute(file.read())
            for table in ("account", "validated_ip_address", "application", "document_template", "document_request"):
                conn.execute(statement_of("04.install_jaaql_data_structures.generated.sql", r"create table " + table + r" \(.*?\);"))
            conn.execute(statement_of("06.install_jaaql.exceptions.sql", r"ALTER TABLE validated_ip_address .*?;"))
            for script in (ended_sessions.FILE__ended_sessions, FILE__document_requests):
                with open(os.path.join(get_jaaql_root(), "scripts", script), encoding="utf-8") as file:
                    conn.execute(file.read())
            for account_id, name, password in ((PERSON_A, PERSON_A_NAME, PERSON_A_PASSWORD), (PERSON_B, PERSON_B_NAME, PERSON_B_PASSWORD),
                                               (ANONYMOUS, USERNAME__anonymous, PASSWORD__anonymous)):
                conn.execute("INSERT INTO account (id, sub, username, email_verified, api_key) VALUES (%s, %s, %s, true, %s)",
                             (account_id, account_id, name, jaaql__encrypt(password, CRYPT_KEY)))
            conn.execute("INSERT INTO application (name, base_url) VALUES (%s, %s)", (APPLICATION, BASE_URL))
            conn.execute("INSERT INTO document_template (application, name, content_path) VALUES (%s, %s, 'report.html')", (APPLICATION, TEMPLATE))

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
        return DocumentOwnerModel(self.interface())

    def setUp(self):
        super().setUp()
        for table in ("document_request", "ended_session", "validated_ip_address"):
            self.admin("DELETE FROM " + table)

    def admin(self, sql, params=None):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            cursor = conn.execute(sql, params)
            return cursor.fetchall() if cursor.description else None

    def log_in(self, username, password):
        res = self.client.post("/oauth/token", json={"username": username, "password": password})
        self.assertEqual(200, res.status_code, res.get_data())
        return res.get_json()

    def send(self, method, route, session=None, cookie=False, **kwargs):
        # A request in session (a token) by its cookie or its Authentication-Token header, or without a session
        self.client.delete_cookie(COOKIE_JAAQL_AUTH)
        headers = dict(kwargs.pop("headers", {}))
        if session is not None and cookie:
            self.client.set_cookie(COOKIE_JAAQL_AUTH, session)
        elif session is not None:
            headers[HEADER__security] = session
        res = self.client.open(route, method=method, headers=headers, **kwargs)
        self.client.delete_cookie(COOKIE_JAAQL_AUTH)
        return res

    def ask(self, session, create_file=True, parameters=None):
        res = self.send("POST", "/documents", session, json={"application": APPLICATION, "name": TEMPLATE, "create_file": create_file,
                                                             "parameters": parameters if parameters is not None else {"pupil": 7}})
        self.assertEqual(200, res.status_code, res.get_data())
        return res.get_json()["document_id"]

    def render(self, document_id, content=CONTENT):
        # What the email service writes when the page has rendered (content None: the render failed)
        self.admin("UPDATE document_request SET completed = current_timestamp, file_name = 'pupil-report.pdf', content = %s WHERE uuid = %s",
                   (content, document_id))

    def poll(self, session, document_id, cookie=False):
        res = self.send("GET", "/documents", session, cookie, query_string={"document_id": document_id})
        return res.status_code, res.headers.get("Content-Type"), res.get_data()

    def fetch(self, session, document_id, cookie=True, method="GET"):
        res = self.send(method, "/rendered_documents", session, cookie, query_string={"document_id": document_id})
        return res.status_code, res.headers.get("Content-Type"), res.get_data()

    def claims(self, token):
        return crypt_utils.jwt_decode(self.model.vault.get_obj(VAULT_KEY__jwt_crypt_key), token, JWT_PURPOSE__oauth, allow_expired=True)

    def sign_out(self, token):
        self.client.set_cookie(COOKIE_JAAQL_AUTH, token)
        res = self.client.post("/logout-cookie", headers={"Sec-Fetch-Site": "same-origin"})
        self.client.delete_cookie(COOKIE_JAAQL_AUTH)
        self.assertEqual(200, res.status_code, res.get_data())

    def test_person_a_asks_and_gets_it_and_nobody_else_does(self):
        a, b = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD), self.log_in(PERSON_B_NAME, PERSON_B_PASSWORD)
        anonymous = self.log_in(USERNAME__anonymous, PASSWORD__anonymous)
        a_elsewhere = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        document_id = self.ask(a)
        self.assertEqual([(PERSON_A,)], self.admin("SELECT requested_by FROM document_request WHERE uuid = %s", (document_id,)))

        # While it renders: A is told so, everyone else is answered as for an id that does not exist
        unknown_poll = self.poll(a, UNKNOWN_ID)
        self.assertEqual((404, "text/plain; charset=utf-8", b"Document id not found"), unknown_poll)
        self.assertEqual((425, "text/plain; charset=utf-8", b"Document still rendering"), self.poll(a, document_id))
        for session in (b, anonymous):
            self.assertEqual(self.poll(session, UNKNOWN_ID), self.poll(session, document_id))
            self.assertEqual(unknown_poll, self.poll(session, document_id))

        self.render(document_id)
        status, _, address = self.poll(a, document_id)
        self.assertEqual((201, BASE_URL + "/api/rendered_documents?document_id=" + document_id), (status, json.loads(address)))
        self.assertEqual(201, self.poll(a_elsewhere, document_id, cookie=True)[0])

        # A gets it, in either session, by cookie or header, as often as wanted until the purge (asked for with create_file)
        for session, cookie in ((a, True), (a, False), (a_elsewhere, True)):
            self.assertEqual((200, "application/pdf", CONTENT), self.fetch(session, document_id, cookie))
            self.assertEqual((200, "application/pdf", b""), self.fetch(session, document_id, cookie, method="HEAD"))

        # Everyone else: exactly what an id that does not exist gets, also without a session and with a token that is no token
        unknown = {method: self.fetch(None, UNKNOWN_ID, method=method) for method in ("GET", "HEAD")}
        self.assertEqual(404, unknown["GET"][0])
        self.assertEqual(1030, json.loads(unknown["GET"][2])["error_code"])
        for name, session, cookie in (("B by cookie", b, True), ("B by header", b, False), ("the anonymous account", anonymous, True),
                                      ("no session", None, True), ("a token that is none", "not-a-token", True)):
            for method in ("GET", "HEAD"):
                with self.subTest(who=name, method=method):
                    self.assertEqual(unknown[method], self.fetch(session, document_id, cookie, method))
                    self.assertEqual(unknown[method], self.fetch(session, UNKNOWN_ID, cookie, method))
            with self.subTest(who=name, route="/documents"):
                if session is not None and session != "not-a-token":
                    self.assertEqual(unknown_poll, self.poll(session, document_id, cookie))
                else:
                    # /documents needs a session: without one it is answered 401 whatever the id, as before
                    self.assertEqual(self.poll(session, UNKNOWN_ID, cookie), self.poll(session, document_id, cookie))
        # Still A's, untouched by all of that
        self.assertEqual((200, "application/pdf", CONTENT), self.fetch(a, document_id))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_a_document_that_is_no_file_answers_200_with_an_address_that_works_once(self):
        # Until 5.3.40 its poll answered 500 (a str and a UUID added together), with an address that was no route
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        b = self.log_in(PERSON_B_NAME, PERSON_B_PASSWORD)
        document_id = self.ask(a, create_file=False)
        self.render(document_id)
        status, _, address = self.poll(a, document_id)
        self.assertEqual((200, BASE_URL + "/api/rendered_documents?document_id=" + document_id), (status, json.loads(address)))
        self.assertEqual(self.fetch(None, UNKNOWN_ID), self.fetch(b, document_id))
        self.assertEqual((200, "application/pdf", CONTENT), self.fetch(a, document_id, method="HEAD")[:2] + (CONTENT,))
        self.assertEqual((200, "application/pdf", CONTENT), self.fetch(a, document_id))
        self.assertEqual(self.fetch(None, UNKNOWN_ID), self.fetch(a, document_id))
        self.assertEqual([], self.admin("SELECT uuid FROM document_request"))

    def test_a_render_that_gave_no_document_is_answered_422(self):
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        for create_file in (True, False):
            document_id = self.ask(a, create_file=create_file)
            self.render(document_id, content=None)
            self.assertEqual((422, "text/plain; charset=utf-8", b"Document could not be rendered"), self.poll(a, document_id))
            status, _, body = self.fetch(a, document_id)
            self.assertEqual((422, 1033, "Document could not be rendered"), (status, json.loads(body)["error_code"], json.loads(body)["message"]))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_once_a_signs_out_that_session_gets_nothing_and_a_new_one_of_a_does(self):
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        document_id = self.ask(a)
        stored = self.stored_token(document_id)
        chrome = self.renderer()
        self.assertFalse(chrome.session_ended(stored))
        self.sign_out(a)
        # The renderer would not render it now: no request of its page would be answered
        self.assertTrue(chrome.session_ended(stored))
        self.render(document_id)
        self.assertEqual(401, self.poll(a, document_id)[0])
        self.assertEqual(self.fetch(None, UNKNOWN_ID), self.fetch(a, document_id))
        again = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        self.assertEqual((200, "application/pdf", CONTENT), self.fetch(again, document_id))

    def test_the_anonymous_account_may_not_ask_for_a_document(self):
        anonymous = self.log_in(USERNAME__anonymous, PASSWORD__anonymous)
        res = self.send("POST", "/documents", anonymous, json={"application": APPLICATION, "name": TEMPLATE, "create_file": True,
                                                               "parameters": {}})
        self.assertEqual((403, b"The anonymous account may not render a document, which is given only to the account that asked for it"),
                         (res.status_code, res.get_data()))
        res = self.send("POST", "/documents", anonymous, headers={"Accept": "application/json"},
                        json={"application": APPLICATION, "name": TEMPLATE, "create_file": True, "parameters": {}})
        self.assertEqual((403, 1028), (res.status_code, res.get_json()["error_code"]))
        self.assertEqual([], self.admin("SELECT uuid FROM document_request"))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_parameters_that_are_no_object_are_refused_at_once(self):
        # Until 5.3.41 they were taken (200) and the renderer failed on them three times with growing pauses, holding every other render up
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        for parameters in [[1, 2], "a string", 3]:
            with self.subTest(parameters=parameters):
                res = self.send("POST", "/documents", a, headers={"Accept": "application/json"},
                                json={"application": APPLICATION, "name": TEMPLATE, "create_file": True, "parameters": parameters})
                self.assertEqual((400, 1029), (res.status_code, res.get_json()["error_code"]))
                self.assertIn("Expected 'parameters' to be an object", res.get_json()["message"])
        self.assertEqual([], self.admin("SELECT uuid FROM document_request"))
        # None at all is as before
        self.ask(a, parameters={})

    def test_a_cloud_procedure_renders_for_the_person_it_runs_for(self):
        # BATON's cloud runtime sets itself up with the box's key and the person's user name (X-JAAQL-Specify-User), and has no session of
        # theirs: until 5.3.41 POST /documents answered 401 (and the runtime then signed out). Now the page is rendered in a new session of
        # that person's account, which is theirs to fetch as any document they asked for
        with mock.patch.object(self.model, "get_bypass_user", return_value=(PERSON_A, None)):
            res = self.send("POST", "/documents", None, headers={HEADER__security_bypass: SUPER_KEY,
                                                                 HEADER__security_specify_user: PERSON_A_NAME},
                            json={"application": APPLICATION, "name": TEMPLATE, "create_file": True, "parameters": {"pupil": 7}})
        self.assertEqual(200, res.status_code, res.get_data())
        document_id = res.get_json()["document_id"]
        stored = self.claims(self.stored_token(document_id))
        self.assertEqual((PERSON_A, PERSON_A_NAME, False), (stored["account_id"], stored["username"], stored["is_the_anonymous_user"]))
        self.assertIn(ended_sessions.KEY__session, stored)
        self.assertEqual([(PERSON_A,)], self.admin("SELECT requested_by FROM document_request WHERE uuid = %s", (document_id,)))
        self.render(document_id)
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        self.assertEqual((200, "application/pdf", CONTENT), self.fetch(a, document_id))

    def test_a_document_of_nobody_is_given_to_nobody(self):
        # As a box's rows rendered before 5.3.40 are: requested_by empty
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        document_id = self.ask(a)
        self.render(document_id)
        self.admin("UPDATE document_request SET requested_by = NULL")
        self.assertEqual(self.poll(a, UNKNOWN_ID), self.poll(a, document_id))
        self.assertEqual(self.fetch(None, UNKNOWN_ID), self.fetch(a, document_id))

    def stored_token(self, document_id):
        encrypted = self.admin("SELECT encrypted_access_token FROM document_request WHERE uuid = %s", (document_id,))[0][0]
        return jaaql__decrypt(encrypted, CRYPT_KEY)

    def renderer(self):
        chrome = DrivenChrome.__new__(DrivenChrome)
        chrome.db_interface = self.interface()
        return chrome

    def test_the_page_is_rendered_in_a_s_own_session_which_is_never_in_its_address(self):
        a = self.log_in(PERSON_A_NAME, PERSON_A_PASSWORD)
        document_id = self.ask(a, parameters={"pupil": 7, "oauth_token": "a caller's", "BS_document_id": "a caller's", "@validity": "2026-12-01"})
        stored = self.stored_token(document_id)
        self.assertNotEqual(a, stored)
        self.assertEqual((PERSON_A, self.claims(a)[ended_sessions.KEY__session]),
                         (self.claims(stored)["account_id"], self.claims(stored)[ended_sessions.KEY__session]))
        parameters = json.loads(jaaql__decrypt(self.admin("SELECT encrypted_parameters FROM document_request WHERE uuid = %s",
                                                          (document_id,))[0][0], CRYPT_KEY))
        address = DrivenChrome.page_address(BASE_URL + "/report.html", parameters, document_id)
        path, _, query = address.partition("?")
        self.assertEqual(BASE_URL + "/report.html", path)
        self.assertEqual(["@validity=2026-12-01", "pupil=7"], sorted(query.split("&")[:-1]))
        self.assertEqual("BS_document_id=" + document_id, query.split("&")[-1])
        for token in (a, stored):
            self.assertNotIn(token, address)
        uuid.UUID(document_id)


if __name__ == "__main__":
    unittest.main()
