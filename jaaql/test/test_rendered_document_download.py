"""
A rendered document is given only to the account that asked for it (document_request.requested_by). GET /rendered_documents downloads it
under the name its render gave it (document_request.file_name), inline or, with as_attachment, as an attachment: one asked for without
create_file once, as its download deletes it, one asked for with create_file as often as wanted until the purge (it was a file under www
that anyone could download up to JAAQL 5.3.39). A HEAD answers the download's status and headers without the document and leaves it. Every
other session, a request without a session and one whose token JAAQL does not accept are answered exactly as for an id that does not
exist, and so is a document of nobody (asked for before 5.3.40). A render that finished without a document is answered 422.

    python -m unittest jaaql.test.test_rendered_document_download

Needs only the package's requirements, as jaaql.test.test_server_errors: JAAQL's lookup connection is a stand-in database interface
holding the document_request rows, and the token check a stand-in that knows two sessions (test_rendered_document_owner drives the real
token check and the real tables)
"""
import json
import unittest
from datetime import datetime, timezone
from unittest import mock

from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_server_errors import ServerErrorCase, SUPER_KEY
from jaaql.test.test_slow_queries import TimedInterface
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH
from monitor.main import HEADER__security_bypass, HEADER__security

RENDERED_DOCUMENTS = "/rendered_documents"
DOCUMENT_ID = "b47dc954-d608-4e1b-8a8c-d8b754ee554b"
UNKNOWN_ID = "0b1c2d3e-4f50-4a6b-8c7d-9e0f1a2b3c4d"
CONTENT = b"%PDF-1.7\n% a synthetic rendered document\n%%EOF\n"
FETCH_COLUMNS = ["base_url", "document_id", "file_name", "create_file", "completed", "rendered"]
# The account the stand-in model's bypass logs in as (StubModel), the account of the session token TOKEN_A, and another account's
OWNER = "account-1"
OTHER = "account-2"
TOKEN_A = "token-of-a-session-of-account-1"
TOKEN_B = "token-of-a-session-of-account-2"
SESSIONS = {TOKEN_A: OWNER, TOKEN_B: OTHER}


class Documents(TimedInterface):
    """
    JAAQL's lookup connection holding document_request rows: each uuid with its content (None: its render finished without a document),
    whose it is and whether it was asked for with create_file. Answers the statements a download runs (the document's row, which is only
    the account's own, then DELETE ... RETURNING content, or SELECT content) and keeps the start of each
    """

    def __init__(self, rows=None, file_name="invoice-2026-11.pdf"):
        super().__init__()
        self.rows = dict(rows if rows is not None else {DOCUMENT_ID: CONTENT})
        self.owners = {}
        self.files = set()
        self.file_name = file_name
        self.statements = []
        self.parameters = []
        self.completed = datetime(2026, 11, 18, 9, 0, tzinfo=timezone.utc)

    def execute_query(self, conn, query, parameters=None, wait_hook=None, prepare=False, capture_provenance=None, capture_timing=None):
        self.statements.append(" ".join(query.split()[:3]))
        self.parameters.append(dict(parameters or {}))
        document_id = str((parameters or {}).get("document_id"))
        there = document_id in self.rows
        content = self.rows.get(document_id)
        if query.startswith("SELECT app.base_url"):
            mine = there and parameters.get("requested_by") is not None and self.owners.get(document_id, OWNER) == parameters["requested_by"]
            return FETCH_COLUMNS, [0] * len(FETCH_COLUMNS), [[
                "https://lesbij.example", DOCUMENT_ID, self.file_name, document_id in self.files, self.completed, content is not None]] \
                if mine else []
        if query.startswith("DELETE FROM document_request"):
            self.rows.pop(document_id, None)
        return ["content"], [0], [[content]] if there else []


class DocumentCase(ServerErrorCase):

    def setUp(self):
        super().setUp()
        self.documents = Documents()
        self.model.jaaql_lookup_connection = self.documents
        # What JAAQL reads to send a session cookie back as it came
        self.model.vigilant_sessions = False
        self.model.is_https = False
        for name, real in (("fetch_document_stream", lambda inputs, *args, **kwargs: JAAQLModel.fetch_document_stream(self.model, inputs, *args,
                                                                                                                       **kwargs)),
                           ("fetch_document", lambda inputs, *args: JAAQLModel.fetch_document(self.model, inputs, *args)),
                           ("_rendered_document", lambda inputs, account_id: JAAQLModel._rendered_document(self.model, inputs, account_id))):
            patch = mock.patch.object(self.model, name, create=True, side_effect=real)
            patch.start()
            self.addCleanup(patch.stop)
        # The token check: the two sessions it knows, and any other token refused as the real one refuses it
        check = mock.patch.object(self.model, "verify_auth_token", create=True, side_effect=self.verify)
        check.start()
        self.addCleanup(check.stop)

    @staticmethod
    def verify(token, ip_address):
        if token not in SESSIONS:
            raise UserUnauthorized()
        return SESSIONS[token], SESSIONS[token] + "@example.invalid", None, False, False

    def download(self, as_attachment=None, method="GET", document_id=DOCUMENT_ID, session="bypass"):
        query = {"document_id": document_id}
        if as_attachment is not None:
            query["as_attachment"] = as_attachment
        headers = {"User-Agent": "Mozilla/5.0 (Test)"}
        self.client.delete_cookie(COOKIE_JAAQL_AUTH, path="/")
        if session == "bypass":
            headers[HEADER__security_bypass] = SUPER_KEY
        elif session is not None and session.startswith("cookie:"):
            self.client.set_cookie(COOKIE_JAAQL_AUTH, session[len("cookie:"):], path="/")
        elif session is not None:
            headers[HEADER__security] = session
        res = self.client.open(RENDERED_DOCUMENTS, method=method, query_string=query, headers=headers)
        self.client.delete_cookie(COOKIE_JAAQL_AUTH, path="/")
        return res

    @staticmethod
    def answer(res):
        return res.status_code, res.headers.get("Content-Type"), res.get_data()


class TestRenderedDocumentDownload(DocumentCase):

    def test_a_rendered_document_downloads_once_under_its_own_name(self):
        res = self.download()
        self.assertEqual((200, CONTENT), (res.status_code, res.get_data()))
        self.assertEqual("application/pdf", res.headers["Content-Type"])
        self.assertEqual("inline; filename=invoice-2026-11.pdf", res.headers["Content-Disposition"])
        self.assertEqual(str(len(CONTENT)), res.headers["Content-Length"])
        self.assertEqual(["SELECT app.base_url, rd.uuid", "DELETE FROM document_request"], self.documents.statements)
        self.assertEqual({}, self.documents.rows)
        # Deleted by the download
        again = self.download()
        self.assertEqual((404, 1030, "Document id not found"), (again.status_code, json.loads(again.get_data())["error_code"],
                                                                json.loads(again.get_data())["message"]))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_as_an_attachment(self):
        res = self.download(as_attachment="true")
        self.assertEqual((200, CONTENT), (res.status_code, res.get_data()))
        self.assertEqual("attachment; filename=invoice-2026-11.pdf", res.headers["Content-Disposition"])

    def test_a_name_beyond_ascii_is_given_as_rfc_5987_asks(self):
        self.documents.file_name = "factuur-café.pdf"
        res = self.download(as_attachment="true")
        self.assertEqual((200, CONTENT), (res.status_code, res.get_data()))
        self.assertEqual("attachment; filename=factuur-cafe.pdf; filename*=UTF-8''factuur-caf%C3%A9.pdf", res.headers["Content-Disposition"])

    def test_a_head_answers_as_the_download_and_leaves_the_document(self):
        head = self.download(method="HEAD")
        self.assertEqual((200, b""), (head.status_code, head.get_data()))
        self.assertEqual(["SELECT app.base_url, rd.uuid", "SELECT content FROM"], self.documents.statements)
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)
        self.assertEqual(head.status_code, self.download(method="HEAD").status_code)
        got = self.download()
        self.assertEqual((200, CONTENT), (got.status_code, got.get_data()))
        self.assertEqual(sorted(got.headers.items()), sorted(head.headers.items()))
        self.assertEqual({}, self.documents.rows)
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_a_document_asked_for_with_create_file_is_downloaded_again_until_the_purge(self):
        # Up to 5.3.39 such a document was a file under www/rendered_documents, which nginx served to anyone with its address
        self.documents.files.add(DOCUMENT_ID)
        first, second = self.download(), self.download(as_attachment="true")
        self.assertEqual((200, CONTENT), (first.status_code, first.get_data()))
        self.assertEqual((200, CONTENT), (second.status_code, second.get_data()))
        self.assertEqual("attachment; filename=invoice-2026-11.pdf", second.headers["Content-Disposition"])
        self.assertNotIn("DELETE FROM document_request", self.documents.statements)
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)

    def test_a_document_still_rendering_or_not_there_is_answered_as_documented(self):
        # 425 and 404, as GET /documents documents them, unreported. Up to 5.3.30 a download of a document still rendering was answered 500
        # and reported (Exception: Response with code '425' was not expected, as the route documented no 425), and an id not found 422 on
        # both routes. /rendered_documents answers with JAAQL's error body, the 425 as DocumentStillRendering (error_code 1018, as BATON's
        # DOCUMENT_STILL_RENDERING); /documents as plain text (text/plain), as BATON's render polling (pollDocumentRender) reads it and polls
        # again: on JAAQL's error body BATON would throw at a render's first poll, alert the user and report it
        def answered(route):
            res = self.client.get(route, query_string={"document_id": DOCUMENT_ID}, headers={HEADER__security_bypass: SUPER_KEY})
            if route == "/documents":
                return res.status_code, res.headers["Content-Type"], res.get_data().decode()
            return res.status_code, res.headers["Content-Type"], json.loads(res.get_data())["error_code"], json.loads(res.get_data())["message"]

        self.documents.completed = None
        self.assertEqual((425, "application/json", 1018, "Document still rendering"), answered(RENDERED_DOCUMENTS))
        self.assertEqual((425, "text/plain; charset=utf-8", "Document still rendering"), answered("/documents"))
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)
        self.documents.rows.clear()
        self.assertEqual((404, "application/json", 1030, "Document id not found"), answered(RENDERED_DOCUMENTS))
        self.assertEqual((404, "text/plain; charset=utf-8", "Document id not found"), answered("/documents"))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_a_render_that_gave_no_document_is_answered_422_on_both_routes(self):
        # Until 5.3.40 its download was answered 500 (BytesIO.write(None)), and GET /documents of a create_file one gave the address of a
        # file that was never written
        self.documents.rows[DOCUMENT_ID] = None
        for files in (set(), {DOCUMENT_ID}):
            self.documents.files = files
            res = self.download()
            self.assertEqual((422, 1033, "Document could not be rendered"), (res.status_code, res.get_json()["error_code"],
                                                                          res.get_json()["message"]))
            poll = self.client.get("/documents", query_string={"document_id": DOCUMENT_ID}, headers={HEADER__security_bypass: SUPER_KEY})
            self.assertEqual((422, b"Document could not be rendered"), (poll.status_code, poll.get_data()))
        self.assertEqual([], self.lines())
        self.assertNoReport()


class TestOnlyTheAccountThatAskedForItGetsIt(DocumentCase):
    """
    The account that asked for a document gets it in any session of its own, by the session cookie (which BATON's new tab carries) or the
    Authentication-Token header; every other session, a request without one, a token JAAQL refuses and an id that is no uuid get exactly
    what an id that does not exist gets
    """

    def test_the_account_in_a_session_of_its_own_by_cookie_or_header(self):
        self.documents.files.add(DOCUMENT_ID)
        for session in ("cookie:" + TOKEN_A, TOKEN_A, "bypass"):
            with self.subTest(session=session):
                self.assertEqual((200, "application/pdf", CONTENT), self.answer(self.download(session=session)))
                self.assertEqual((200, "application/pdf", b""), self.answer(self.download(session=session, method="HEAD")))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_everyone_else_is_answered_as_for_an_id_that_does_not_exist(self):
        unknown = {method: self.answer(self.download(document_id=UNKNOWN_ID, method=method)) for method in ("GET", "HEAD")}
        self.assertEqual(404, unknown["GET"][0])
        self.assertEqual({"error_code": 1030, "message": "Document id not found"},
                         {key: json.loads(unknown["GET"][2])[key] for key in ("error_code", "message")})
        refused = {"another account's session (cookie)": "cookie:" + TOKEN_B, "another account's session (header)": TOKEN_B,
                   "no session": None, "a token JAAQL does not accept (cookie)": "cookie:expired-or-signed-out",
                   "a token JAAQL does not accept (header)": "expired-or-signed-out"}
        for documents_files in (set(), {DOCUMENT_ID}):
            self.documents.files = documents_files
            for name, session in refused.items():
                for method in ("GET", "HEAD"):
                    with self.subTest(create_file=bool(documents_files), who=name, method=method):
                        self.assertEqual(unknown[method], self.answer(self.download(session=session, method=method)))
                        self.assertEqual(unknown[method], self.answer(self.download(session=session, method=method, as_attachment="true")))
        # An id that is no uuid at all is not found either, before anything is asked of the database
        statements = len(self.documents.statements)
        self.assertEqual(unknown["GET"], self.answer(self.download(document_id="not-a-uuid")))
        self.assertEqual(statements, len(self.documents.statements))
        # And the account's own document is still there, undownloaded
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)
        self.assertEqual((200, "application/pdf", CONTENT), self.answer(self.download(session="cookie:" + TOKEN_A)))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_a_document_of_nobody_is_given_to_nobody(self):
        # Asked for before 5.3.40: requested_by is empty
        self.documents.owners[DOCUMENT_ID] = None
        unknown = self.answer(self.download(document_id=UNKNOWN_ID))
        for session in ("cookie:" + TOKEN_A, TOKEN_B, "bypass", None):
            with self.subTest(session=session):
                self.assertEqual(unknown, self.answer(self.download(session=session)))
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)

    def test_the_document_is_looked_up_with_the_account_asking(self):
        # The owner is part of the query, so another account's document and no document are one and the same answer of the database
        self.download(session=TOKEN_B)
        self.assertEqual({"document_id": DOCUMENT_ID, "requested_by": OTHER}, self.documents.parameters[0])


class TestPollingForADocument(DocumentCase):
    """
    GET /documents answers the account that asked for a document, once it is rendered, the address of /rendered_documents on the
    application's own origin, for a document asked for with create_file (201) and without (200) alike: until 5.3.40 the first was a file
    under www that nginx served to anyone, and the second answered 500 (a str and a UUID added together) with an address that was no route
    """

    def poll(self, session=TOKEN_A, document_id=DOCUMENT_ID, **query):
        self.client.delete_cookie(COOKIE_JAAQL_AUTH, path="/")
        headers = {}
        if session is not None and session.startswith("cookie:"):
            self.client.set_cookie(COOKIE_JAAQL_AUTH, session[len("cookie:"):], path="/")
        elif session is not None:
            headers[HEADER__security] = session
        res = self.client.get("/documents", query_string={"document_id": document_id, **query}, headers=headers)
        self.client.delete_cookie(COOKIE_JAAQL_AUTH, path="/")
        return res

    def test_the_address_of_either_kind(self):
        for files, status in ((set(), 200), ({DOCUMENT_ID}, 201)):
            self.documents.files = files
            with self.subTest(create_file=bool(files)):
                res = self.poll()
                self.assertEqual((status, "https://lesbij.example/api/rendered_documents?document_id=" + DOCUMENT_ID),
                                 (res.status_code, res.get_json()))
                res = self.poll(session="cookie:" + TOKEN_A, as_attachment="true")
                self.assertEqual((status, "https://lesbij.example/api/rendered_documents?document_id=" + DOCUMENT_ID + "&as_attachment=true"),
                                 (res.status_code, res.get_json()))
        self.assertEqual({DOCUMENT_ID: CONTENT}, self.documents.rows)
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_the_address_answered_gives_the_document_to_that_account(self):
        for files in (set(), {DOCUMENT_ID}):
            self.documents.files = files
            self.documents.rows = {DOCUMENT_ID: CONTENT}
            address = self.poll().get_json()
            path, _, query = address[len("https://lesbij.example/api"):].partition("?")
            self.client.set_cookie(COOKIE_JAAQL_AUTH, TOKEN_A, path="/")
            res = self.client.get(path + "?" + query)
            self.client.delete_cookie(COOKIE_JAAQL_AUTH, path="/")
            self.assertEqual((200, CONTENT), (res.status_code, res.get_data()))

    def test_another_account_polls_as_for_an_id_that_does_not_exist(self):
        unknown = self.answer(self.poll(document_id=UNKNOWN_ID))
        self.assertEqual((404, "text/plain; charset=utf-8", b"Document id not found"), unknown)
        for files in (set(), {DOCUMENT_ID}):
            self.documents.files = files
            for completed in (None, self.documents.completed):
                self.documents.completed = completed
                with self.subTest(create_file=bool(files), rendered=completed is not None):
                    self.assertEqual(unknown, self.answer(self.poll(session=TOKEN_B)))
                    self.assertEqual(unknown, self.answer(self.poll(session="cookie:" + TOKEN_B)))
        self.documents.owners[DOCUMENT_ID] = None
        self.assertEqual(unknown, self.answer(self.poll()))
        self.assertEqual([], self.lines())
        self.assertNoReport()

    def test_without_a_session_it_is_refused_as_every_route_that_needs_one(self):
        # /documents needs a session (POST renders as it): without one it is answered 401, as before
        self.assertEqual(401, self.poll(session=None).status_code)
        self.assertEqual(401, self.poll(session="expired-or-signed-out").status_code)


if __name__ == "__main__":
    unittest.main()
