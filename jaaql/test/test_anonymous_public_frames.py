"""
The anonymous account, the log-in of BATON's public frames that anyone on the internet holds (nginx turns every POST /api/oauth/cookie from
outside the box into it), may run and call exactly what the application's public frames use, as the microcompiler writes it into queries.json
("public": {"files": [...], "procedures": [...]}), and nothing else, on every route that runs SQL or a procedure for a session. A person's
session is unaffected. A queries.json without "public" (written by a microcompiler that does not say) leaves the anonymous account nothing.

    python -m unittest jaaql.test.test_anonymous_public_frames

Needs only the package's requirements: submit and the query cache are replaced, so no database is reached
"""
import base64
import contextlib
import io
import json
import os
import tempfile
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden, UnhandledQueryError, HandledProcedureError
from jaaql.mvc import model, base_model, application_functions
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.public_frames import PublicFrames, same_sql, view_sql, prepared_sql
from jaaql.mvc import controller as controller_module
from jaaql.test.test_slow_queries import SlowQueryCase, StubModel
from jaaql.utilities import server_errors

PUBLIC_QUERY = "SELECT name, price\nFROM product -- only what is on sale\nWHERE on_sale AND price < :most"
PRIVATE_QUERY = "SELECT email, phone FROM person WHERE number = :number"
QUERIES = {
    "Application/Frames/index.frame.ts": [PUBLIC_QUERY],
    "Application/Abstract/01.SiteFrame.abstract.ts": ["SELECT title FROM site"],
    "Application/Frames/person__edit.frame.ts": [PRIVATE_QUERY],
    "__health__": ["SELECT 1;"],
}
PUBLIC = {"files": ["Application/Abstract/01.SiteFrame.abstract.ts", "Application/Frames/index.frame.ts"],
          "procedures": ["demo.insert", "sign_up"]}


def caches(public=PUBLIC):
    loaded = {"application": "app", "queries": {key: list(value) for key, value in QUERIES.items()}}
    if public is not None:
        loaded["public"] = public
    return loaded


def stub_model(public=PUBLIC):
    stub = SimpleNamespace(query_caches=caches(public), db_cache={}, vault=None, config=None, get_db_crypt_key=lambda: b"key",
                           jaaql_lookup_connection=None, cached_canned_query_service=None, prevent_arbitrary_queries=False)
    stub.query_cache_is_stale = lambda: False
    stub.reload_cache = mock.Mock()
    stub._lookup_cached_query = lambda trimmed: JAAQLModel._lookup_cached_query(stub, trimmed)
    stub.public_frames = lambda: JAAQLModel.public_frames(stub)
    stub._hold_anonymous_to_the_application = lambda inputs: JAAQLModel._hold_anonymous_to_the_application(stub, inputs)
    # Which functions of the name the database has is asked of it (test_a_public_name_with_more_than_one_function_...): not here
    stub._application_function_guard = lambda guard, name, anonymous: guard
    return stub


class AnonymousCase(unittest.TestCase):

    def run_route(self, route, inputs, anonymous, public=PUBLIC):
        stub = stub_model(public)
        # A person's account keeps no special right (jaaql/mvc/application_functions.py)
        with mock.patch.object(model, "submit", return_value="submitted") as submitted, \
                mock.patch.object(model, "keeps_every_right", return_value=False), \
                mock.patch.object(model, "is_federation_procedure", return_value=False):
            if route == "execute":
                result = JAAQLModel.execute(stub, inputs, "account", is_the_anonymous_user=anonymous)
            elif route == "call_proc":
                result = JAAQLModel.call_proc(stub, inputs, "account", is_the_anonymous_user=anonymous)
            else:
                result = JAAQLModel.submit(stub, inputs, "account", ip_address="127.0.0.1", is_the_anonymous_user=anonymous)
        return result, submitted

    def assertRefused(self, route, inputs, public=PUBLIC):
        with mock.patch.object(model, "submit") as submitted:
            with self.assertRaises(RequestForbidden) as caught:
                self.run_route(route, inputs, True, public)
        self.assertEqual(HTTPStatus.FORBIDDEN, caught.exception.response_code)
        submitted.assert_not_called()
        return caught.exception

    def assertServed(self, route, inputs, anonymous=True, public=PUBLIC):
        result, submitted = self.run_route(route, inputs, anonymous, public)
        self.assertEqual("submitted", result)
        return submitted.call_args.args[4]


class TestExecute(AnonymousCase):

    def test_the_anonymous_account_runs_the_public_frames_queries(self):
        for reference in ["Application/Frames/index.frame.ts:0", "Application/Abstract/01.SiteFrame.abstract.ts:0"]:
            with self.subTest(reference=reference):
                sent = self.assertServed("execute", {"query": {"rows": reference}, "parameters": {"most": 10}})
                self.assertEqual("app", sent["application"])

    def test_the_anonymous_account_is_refused_every_other_compiled_query(self):
        for reference in ["Application/Frames/person__edit.frame.ts:0", "__health__:0"]:
            with self.subTest(reference=reference):
                refused = self.assertRefused("execute", {"query": {"rows": reference}})
                self.assertIn(reference, refused.message)
        # One query of another frame among public ones refuses the whole request
        self.assertRefused("execute", {"query": {"a": "Application/Frames/index.frame.ts:0", "b": {"query": "Application/Frames/person__edit.frame.ts:0"}}})

    def test_a_file_that_does_not_exist_and_one_no_public_frame_runs_get_the_same_answer_before_any_lookup(self):
        stub = stub_model()
        stub._lookup_cached_query = mock.Mock(side_effect=AssertionError("looked up"))
        messages = []
        for reference in ["Application/Frames/person__edit.frame.ts:0", "Application/Frames/nothing.frame.ts:0",
                          "Application/Frames/person__edit.frame.ts:99"]:
            with self.subTest(reference=reference):
                with self.assertRaises(RequestForbidden) as caught:
                    JAAQLModel.execute(stub, {"query": {"rows": {"query": reference}}}, "account", is_the_anonymous_user=True)
                messages.append(caught.exception.message.replace(reference, "<reference>"))
        self.assertEqual(1, len(set(messages)))
        stub._lookup_cached_query.assert_not_called()

    def test_a_queries_json_that_does_not_say_leaves_the_anonymous_account_nothing(self):
        self.assertRefused("execute", {"query": {"rows": "Application/Frames/index.frame.ts:0"}}, public=None)
        self.assertRefused("execute", {"query": {"rows": "Application/Frames/index.frame.ts:0"}}, public={"files": [], "procedures": []})

    def test_a_person_runs_every_compiled_query_as_before(self):
        for public in [PUBLIC, None]:
            for reference in ["Application/Frames/person__edit.frame.ts:0", "Application/Frames/index.frame.ts:0"]:
                with self.subTest(public=public, reference=reference):
                    self.assertServed("execute", {"query": {"rows": reference}}, anonymous=False, public=public)


class TestCallProc(AnonymousCase):

    def test_the_anonymous_account_calls_a_procedure_its_public_frames_call_in_the_application(self):
        sent = self.assertServed("call_proc", {"query": "demo.insert", "parameters": {"email": "a@b.c"}})
        self.assertEqual("app", sent["application"])
        # Without an application a call ran in database jaaql, where JAAQL's own security definer functions live
        sent = self.assertServed("call_proc", {"query": "demo.insert", "parameters": {}, "application": "other"})
        self.assertEqual("app", sent["application"])

    def test_the_anonymous_account_is_refused_every_other_procedure(self):
        for name in ["person.update", "remote_procedure.insert", "email_dispatcher.update", "account.update", "application.update",
                     "pg_sleep", "demo.insert__internal"]:
            with self.subTest(name=name):
                self.assertIn(name, self.assertRefused("call_proc", {"query": name, "parameters": {}}).message)
        self.assertRefused("call_proc", {"query": "demo.insert", "parameters": {}}, public=None)

    def test_the_anonymous_account_chooses_no_database_or_role(self):
        for extra in [{"database": "jaaql"}, {"database": "postgres"}, {"role": "dba"}]:
            with self.subTest(extra=extra):
                self.assertRefused("call_proc", {"query": "demo.insert", "parameters": {}, **extra})

    def test_a_public_name_with_more_than_one_function_is_refused_in_the_database_the_call_resolves_to(self):
        for functions, refused in [(2, True), (1, False)]:
            stub = stub_model()
            stub._application_function_guard = lambda guard, name, anonymous: JAAQLModel._application_function_guard(stub, guard, name, anonymous)
            stub._super_interface = lambda database: "super interface of " + database
            asked = []

            def resolve(*args, **kwargs):
                kwargs["database_guard"]("database")
                return "submitted"

            def count(interface, query, parameters=None, as_objects=False):
                asked.append((interface, parameters["name"]))
                return {"own": functions, "from_extensions": 0}

            with mock.patch.object(model, "submit", side_effect=resolve), mock.patch.object(model, "is_federation_procedure", return_value=False), \
                    mock.patch.object(model, "keeps_every_right", return_value=False), \
                    mock.patch.object(application_functions, "execute_supplied_statement_singleton", side_effect=count), \
                    contextlib.redirect_stdout(io.StringIO()) as printed:
                if refused:
                    with self.assertRaises(RequestForbidden):
                        JAAQLModel.call_proc(stub, {"query": "demo.insert", "parameters": {"email": "a"}}, "account", is_the_anonymous_user=True)
                    self.assertIn("demo.insert, which has 2 functions of that name in database database", printed.getvalue())
                else:
                    self.assertEqual("submitted", JAAQLModel.call_proc(stub, {"query": "demo.insert", "parameters": {}}, "account",
                                                                       is_the_anonymous_user=True))
                # A person's call is asked about too, and served whatever the number of functions: PostgreSQL picks by the arguments
                self.assertEqual("submitted", JAAQLModel.call_proc(stub, {"query": "demo.insert", "parameters": {}}, "account"))
            self.assertEqual([("super interface of database", "demo.insert")] * 2, asked)

    def test_a_person_calls_every_procedure_as_before(self):
        for name in ["person.update", "demo.insert"]:
            with self.subTest(name=name):
                self.assertServed("call_proc", {"query": name, "parameters": {}}, anonymous=False, public=None)


class TestSubmit(AnonymousCase):

    def test_the_anonymous_account_sends_a_public_frames_query_as_a_development_site_sends_it(self):
        # The frame's script indents each line of its query again; queries.json holds it trimmed
        indented = "\n" + "\n".join("\t" * 8 + line for line in PUBLIC_QUERY.splitlines()) + ";\n"
        for query in [PUBLIC_QUERY, indented, {"rows": indented}, {"rows": {"query": indented, "parameters": {"most": 3}}}]:
            with self.subTest(query=query):
                sent = self.assertServed("submit", {"query": query, "parameters": {"most": 3}})
                self.assertEqual("app", sent["application"])

    def test_the_anonymous_account_sends_nothing_else(self):
        joined = PUBLIC_QUERY.replace("sale\nWHERE", "sale WHERE")  # the line comment would swallow the WHERE
        for query in [PRIVATE_QUERY, "SELECT * FROM product", joined, PUBLIC_QUERY + " OR true", {"rows": PRIVATE_QUERY}, None, 3,
                      {"a": PUBLIC_QUERY, "b": PRIVATE_QUERY}]:
            with self.subTest(query=query):
                self.assertRefused("submit", {"query": query, "parameters": {"most": 3}})
        for extra in [{"database": "jaaql"}, {"role": "dba"}, {"restrictions": {"rows": "registered"}}]:
            with self.subTest(extra=extra):
                self.assertRefused("submit", {"query": PUBLIC_QUERY, "parameters": {"most": 3}, **extra})
        self.assertRefused("submit", {"query": {"rows": {"store": "rows", "own": PUBLIC_QUERY}}})
        self.assertRefused("submit", {"query": PUBLIC_QUERY}, public=None)

    def test_the_testers_texts_that_compared_equal_and_ran_as_another_statement_are_refused(self):
        public = dict(PUBLIC, files=PUBLIC["files"] + ["Application/Frames/notices.frame.ts"])
        notices = "SELECT N.title, N.body\nFROM notice N -- the public notices only\nWHERE N.is_public"
        literal = "SELECT N.title FROM notice N\nWHERE N.body <> 'a\n   b'"
        with mock.patch.dict(QUERIES, {"Application/Frames/notices.frame.ts": [notices, literal]}):
            self.assertServed("submit", {"query": notices}, public=public)
            self.assertServed("submit", {"query": "\t" + notices.replace("\n", "\r\n\t") + ";"}, public=public)
            for separator in ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]:
                with self.subTest(separator=repr(separator)):
                    self.assertRefused("submit", {"query": notices.replace("only\nWHERE", "only" + separator + "WHERE")}, public=public)
            self.assertRefused("submit", {"query": literal.replace("a\n   b", "a\nb")}, public=public)

    def test_a_person_sends_queries_as_before(self):
        for query in [PRIVATE_QUERY, "SELECT 1"]:
            with self.subTest(query=query):
                self.assertServed("submit", {"query": query}, anonymous=False, public=None)


SIGN_UP = dict(PUBLIC, security_events=[{"name": "sign_up", "type": "C"}])
SECURITY_EVENT = {"application": "app", "name": "sign_up", "type": "C", "database_procedure": "sign_up.request"}


def sign_up_model(public=SIGN_UP, existing=None):
    stub = stub_model(public)
    stub.gate = mock.Mock(return_value={"person": 1})
    stub._gate_run_singleton = stub.gate
    stub._kc_get_token = lambda: "admin-token"
    stub._kc_find_user_id_by_username = lambda token, username: existing
    stub._kc_create_new_user = mock.Mock(return_value="new-user")
    stub._kc_send_set_password_email = mock.Mock()
    stub._create_jaaql_account_for_keycloak_user = mock.Mock(return_value="new-account")
    stub.security_event__sign_up = lambda inputs, account_id, event: JAAQLModel.security_event__sign_up(stub, inputs, account_id, event)
    stub._sign_up_after_the_answer = lambda *args: JAAQLModel._sign_up_after_the_answer(stub, *args)
    stub._sign_up_for_the_address = lambda *args: JAAQLModel._sign_up_for_the_address(stub, *args)
    # The work after the answer, kept to be done when the test says (done()), as the thread that does it after the answer would
    stub.after_the_answer = []
    stub._after_the_answer = stub.after_the_answer.append
    stub.done = lambda: [work() for work in stub.after_the_answer] and None
    return stub


class TestSecurityEvent(unittest.TestCase):

    def setUp(self):
        # Nothing may reach the identity server's admin API but what a test allows
        self.identity_server = [mock.patch.object(model.requests, verb, side_effect=AssertionError("sent to the identity server"))
                                for verb in ["get", "post", "put", "delete"]]
        for patch in self.identity_server:
            patch.start()

    def tearDown(self):
        for patch in self.identity_server:
            patch.stop()

    def assertRefusedBeforeAnything(self, inputs, public=SIGN_UP):
        stub = sign_up_model(public)
        with self.assertRaises(RequestForbidden) as caught:
            JAAQLModel.hold_anonymous_to_a_public_sign_up(stub, inputs)
        self.assertEqual(HTTPStatus.FORBIDDEN, caught.exception.response_code)
        stub.gate.assert_not_called()
        return caught.exception.message

    def test_the_anonymous_account_never_starts_a_reset_or_a_delete_of_a_public_name(self):
        for kind in ["R", "D", None, "c"]:
            with self.subTest(kind=kind):
                self.assertIn("only a sign-up (C)", self.assertRefusedBeforeAnything({"application": "app", "name": "sign_up", "type": kind,
                                                                                     "parameters": {"email": "victim@example.com"}}))
        # And whatever queries.json says, the model's reset and delete refuse the anonymous account before the gate runs
        stub = sign_up_model(dict(PUBLIC, security_events=[{"name": "sign_up", "type": "R"}, {"name": "sign_up", "type": "D"}]))
        for start in [JAAQLModel.security_event__reset_user_password, JAAQLModel.security_event__delete_user]:
            with self.subTest(start=start.__name__):
                with self.assertRaises(RequestForbidden):
                    start(stub, {"email": "victim@example.com", "parameters": {"email": "victim@example.com"}}, "anonymous-role",
                          dict(SECURITY_EVENT, type="R"), is_the_anonymous_user=True)
        stub.gate.assert_not_called()

    def test_the_anonymous_account_starts_only_a_sign_up_its_public_frames_start(self):
        for name in ["staff", "demo.insert", None]:
            with self.subTest(name=name):
                self.assertIn("may start only the sign-ups", self.assertRefusedBeforeAnything({"application": "app", "name": name, "type": "C"}))
        # A manifest of BATON 1.20.48 named events among the procedures without their type: it starts none
        self.assertRefusedBeforeAnything({"application": "app", "name": "sign_up", "type": "C"}, public=dict(PUBLIC, procedures=["sign_up"]))
        self.assertRefusedBeforeAnything({"application": "app", "name": "sign_up", "type": "C"}, public=None)

    def test_the_anonymous_account_starts_a_sign_up_of_the_loaded_application_whichever_it_names(self):
        stub = sign_up_model()
        for named in ["other", "app", None]:
            inputs = {"application": named, "name": "sign_up", "type": "C"}
            JAAQLModel.hold_anonymous_to_a_public_sign_up(stub, inputs)
            self.assertEqual("app", inputs["application"])
        self.assertRefusedBeforeAnything({"application": "app", "name": "sign_up", "type": "C", "database": "jaaql"})

    def test_a_sign_up_for_an_address_with_a_user_runs_nothing_changes_nothing_and_answers_as_for_a_new_one(self):
        inputs = {"application": "app", "name": "sign_up", "type": "C", "email": "someone@example.com",
                  "parameters": {"email": "someone@example.com"}}
        existing = sign_up_model(existing="their-user")
        answered_existing = JAAQLModel.security_event__create_user(existing, dict(inputs), "anonymous-role", SECURITY_EVENT,
                                                                   is_the_anonymous_user=True)
        existing.done()
        existing.gate.assert_not_called()
        existing._kc_create_new_user.assert_not_called()
        existing._kc_send_set_password_email.assert_not_called()
        existing._create_jaaql_account_for_keycloak_user.assert_not_called()
        new = sign_up_model()
        with mock.patch.object(model, "fetch_account_from_username", side_effect=model.HttpSingletonStatusException("none", 0)):
            answered_new = JAAQLModel.security_event__create_user(new, dict(inputs), "anonymous-role", SECURITY_EVENT,
                                                                  is_the_anonymous_user=True)
            new.gate.assert_not_called()
            new.done()
        new._create_jaaql_account_for_keycloak_user.assert_called_once_with(SECURITY_EVENT, "new-user", "someone@example.com", True)
        new.gate.assert_called_once()
        new._kc_create_new_user.assert_called_once_with("admin-token", "someone@example.com")
        new._kc_send_set_password_email.assert_called_once_with("admin-token", "new-user")
        # No password, subject or account in the answer, which is the same for both
        self.assertEqual({"response": None}, answered_new)
        self.assertEqual(answered_new, answered_existing)

    def test_a_user_made_meanwhile_is_left_as_it_is(self):
        stub = sign_up_model()
        stub._kc_create_new_user = mock.Mock(return_value=None)
        JAAQLModel.security_event__sign_up(stub, {"email": "someone@example.com", "parameters": {"email": "someone@example.com"}}, "anon",
                                           SECURITY_EVENT)
        stub.done()
        stub._kc_send_set_password_email.assert_not_called()
        stub._create_jaaql_account_for_keycloak_user.assert_not_called()

    def test_the_answer_comes_before_the_identity_server_and_the_site_are_asked_anything(self):
        # Until 5.3.41 an address with an account answered in 0.04 s and a new one in 0.5 s (the user made and the mail sent first), and a new
        # one 502 when the mail failed. Now both are answered before anything is asked, so the answer, its status and its time are the same
        inputs = {"application": "app", "name": "sign_up", "type": "C", "email": "someone@example.com",
                  "parameters": {"email": "someone@example.com"}}
        answers = []
        for existing in ["their-user", None]:
            stub = sign_up_model(existing=existing)
            stub._kc_get_token = mock.Mock(side_effect=AssertionError("asked before the answer"))
            answers.append(JAAQLModel.security_event__create_user(stub, dict(inputs), "anonymous-role", SECURITY_EVENT, is_the_anonymous_user=True))
            stub.gate.assert_not_called()
            self.assertEqual(1, len(stub.after_the_answer))
        self.assertEqual([{"response": None}] * 2, answers)

    def test_a_mail_that_fails_after_the_answer_is_logged_and_tells_the_visitor_nothing(self):
        stub = sign_up_model()
        stub._kc_send_set_password_email = mock.Mock(side_effect=model.VerificationEmailNotSent())
        printed = io.StringIO()
        with mock.patch.object(model, "fetch_account_from_username", side_effect=model.HttpSingletonStatusException("none", 0)), \
                contextlib.redirect_stdout(printed):
            answered = JAAQLModel.security_event__sign_up(stub, {"email": "someone@example.com", "parameters": {"email": "someone@example.com"}},
                                                          "anon", SECURITY_EVENT)
            stub.done()
        self.assertEqual({"response": None}, answered)
        self.assertIn("A public sign-up was not completed: VerificationEmailNotSent", printed.getvalue())
        self.assertNotIn("someone@example.com", printed.getvalue())
        self.assertEqual(0, model._sign_ups_waiting[0])

    def reports_after_the_answer(self, failure, parameters):
        # What Sentinel is sent for a sign-up of parameters whose work after the answer fails with failure, where the gate procedure runs
        stub = sign_up_model()
        stub.gate.side_effect = failure
        sent = []
        server_errors.reset_throttle()
        self.addCleanup(server_errors.reset_throttle)
        with mock.patch.object(server_errors.sentinel, "is_configured", return_value=True), \
                mock.patch.object(server_errors.sentinel, "send", side_effect=lambda payload: sent.append(payload) or True), \
                contextlib.redirect_stdout(io.StringIO()):
            inputs = {"application": "app", "name": "sign_up", "type": "C", "email": parameters["email"], "parameters": parameters}
            answered = JAAQLModel.security_event__sign_up(stub, inputs, "anon", SECURITY_EVENT)
            stub.done()
        self.assertEqual({"response": None}, answered)
        stub.gate.assert_called_once()
        return sent

    def test_a_sign_up_the_site_s_gate_procedure_refuses_is_not_reported_as_a_server_error(self):
        # Before the answer the gate's refusal was answered 422 and never reported. Done after the answer (5.3.41 until this fix), every
        # refused sign-up was reported to Sentinel as a server error, quoting what the gate's RAISE said of the visitor's values
        parameters = {"email": "someone@example.com", "full_name": "Jan Pietersen-Voorbeeld"}
        for refusal in [UnhandledQueryError("We already know Jan Pietersen-Voorbeeld and cannot sign them up again", None),
                        HandledProcedureError("JAAQL handled error: person.email VALIDATION (row 0)", 0, "person"),
                        model.HttpSingletonStatusException("Expected exactly one row, found 0", actual_count=0)]:
            with self.subTest(refusal=type(refusal).__name__):
                self.assertEqual([], self.reports_after_the_answer(refusal, parameters))

    def test_a_server_failure_after_the_answer_is_reported_without_the_visitor_s_values(self):
        parameters = {"email": "someone@example.com", "full_name": "Jan Pietersen-Voorbeeld"}
        failure = model.HttpStatusException('could not open file "/srv/Jan Pietersen-Voorbeeld.txt"', HTTPStatus.INTERNAL_SERVER_ERROR)
        reports = self.reports_after_the_answer(failure, parameters)
        self.assertEqual(1, len(reports))
        self.assertIn("\nAnswered: 200, before the sign-up was done\n", reports[0]["stacktrace"])
        self.assertIn('could not open file "/srv/<redacted>.txt"', reports[0]["error_condensed"])
        for value in ["Pietersen", "someone@example.com"]:
            self.assertNotIn(value, json.dumps(reports[0]))

    def test_an_address_in_another_case_than_the_identity_server_s_is_the_same_user(self):
        # Keycloak keeps the username in lower case and finds it in any case: the exact compare took EXISTING@Example.TEST for a new address
        answer = mock.Mock(status_code=200)
        answer.json.return_value = [{"id": "their-user", "username": "existing@example.test"}]
        stub = SimpleNamespace()
        with mock.patch.dict(os.environ, {"KEYCLOAK_REALM": "r"}), mock.patch.object(model.identity_provider, "sent", return_value=answer):
            for written in ["existing@example.test", "EXISTING@Example.TEST", "Existing@EXAMPLE.test"]:
                with self.subTest(written=written):
                    self.assertEqual("their-user", JAAQLModel._kc_find_user_by_username(stub, "admin-token", written)["id"])
            self.assertIsNone(JAAQLModel._kc_find_user_by_username(stub, "admin-token", "existing@example.tes"))

    def test_at_most_so_many_sign_ups_wait_and_past_them_every_address_is_answered_alike(self):
        stub = sign_up_model()
        inputs = {"email": "someone@example.com", "parameters": {"email": "someone@example.com"}}
        with mock.patch.object(model, "_sign_ups_waiting", [model.SIGN_UPS__waiting_most]):
            with self.assertRaises(model.HttpStatusException) as caught:
                JAAQLModel.security_event__sign_up(stub, dict(inputs), "anon", SECURITY_EVENT)
        self.assertEqual(HTTPStatus.SERVICE_UNAVAILABLE, caught.exception.response_code)
        self.assertEqual([], stub.after_the_answer)


class TestTheBuildsCheck(unittest.TestCase):

    def test_the_build_hears_what_the_grants_would_warn_of_and_only_the_box_may_ask(self):
        # GET /public-frames, which BATON's build asks after it has written queries.json: the lines the grants would log, nothing granted
        warned = "Public frames: public query index.frame.ts:4 calls fn_pl(), whose body (LANGUAGE plpgsql) JAAQL cannot read ..."
        stub = SimpleNamespace(public_frames=mock.Mock(), apply_public_frames=lambda check: check.append(warned))
        from jaaql.mvc.box_peer import PeerAddress
        self.assertEqual([warned], JAAQLModel.public_frames_check(stub, PeerAddress("127.0.0.1", True)))
        with self.assertRaises(model.UserUnauthorized):
            JAAQLModel.public_frames_check(stub, PeerAddress("203.0.113.9", False))


class AnonymousStubModel(StubModel):
    hold_anonymous_to_a_public_sign_up = JAAQLModel.hold_anonymous_to_a_public_sign_up

    def __init__(self):
        super().__init__(account="anonymous-role")
        self.query_caches = dict(caches(SIGN_UP))
        self.security_event__create_user = mock.Mock(return_value={"response": None})
        self.security_event__reset_user_password = mock.Mock()
        self.security_event__delete_user = mock.Mock()

    def verify_auth_token(self, auth_token, ip_address):
        return self.account, "anonymous", None, True, False

    def verify_auth_token_threaded(self, auth_token, ip_address, complete):
        complete.put((True, None, None))
        return self.verify_auth_token(auth_token, ip_address)


class TestSecurityEventRoute(SlowQueryCase):
    # POST /security-event with the anonymous account's session, through the controller: what is refused is refused before the event is
    # even looked up

    def make_model(self):
        return AnonymousStubModel()

    def send(self, **body):
        return self.post("/security-event", dict({"name": "sign_up", "type": "C", "parameters": {"email": "victim@example.com"},
                                                  "explicit_types": {}}, **body), application=body.pop("application", "app"), bypass=False)

    def test_a_reset_a_delete_or_another_event_is_refused_before_it_is_looked_up(self):
        with mock.patch.object(controller_module, "security_event__select", side_effect=AssertionError("looked up")):
            for body in [{"type": "R"}, {"type": "D"}, {"name": "staff"}, {"database": "jaaql"}]:
                with self.subTest(body=body):
                    self.assertEqual(HTTPStatus.FORBIDDEN, self.send(**body).status_code)
        model_ = self.controller.model
        for start in [model_.security_event__create_user, model_.security_event__reset_user_password, model_.security_event__delete_user]:
            start.assert_not_called()

    def test_a_sign_up_runs_in_the_loaded_application_whichever_it_names_as_the_anonymous_account(self):
        looked_up = []
        with mock.patch.object(controller_module, "security_event__select",
                               side_effect=lambda connection, application, name, type: looked_up.append(application) or
                               dict(SECURITY_EVENT, application=application)):
            res = self.send(application="other")
        self.assertEqual(HTTPStatus.OK, res.status_code, res.get_data(as_text=True))
        self.assertEqual(["app"], looked_up)
        self.assertTrue(self.controller.model.security_event__create_user.call_args.kwargs.get("is_the_anonymous_user"))


class TestAnonymousRoutes(SlowQueryCase):
    # Through the controller with the anonymous account's session: what it may never do is refused before the model does anything

    def make_model(self):
        stub = AnonymousStubModel()
        stub.prepare_queries = lambda inputs, account_id, **kwargs: JAAQLModel.prepare_queries(stub, inputs, account_id, **kwargs)
        stub.fetch_domains = lambda inputs, account_id, **kwargs: JAAQLModel.fetch_domains(stub, inputs, account_id, **kwargs)
        stub.handle_webhook = mock.Mock(side_effect=AssertionError("ran"))
        return stub

    def test_prepare_domains_and_a_secure_webhook_are_refused(self):
        for route, body in [("/prepare", {"database": "database", "queries": []}), ("/domains", {"database": "database"})]:
            with self.subTest(route=route):
                with mock.patch.object(model, "create_interface_for_db", side_effect=AssertionError("connected")):
                    self.assertEqual(HTTPStatus.FORBIDDEN, self.post(route, body, application=None, bypass=False).status_code)
        for method in [self.client.get, self.client.post]:
            with self.subTest(method=method.__name__):
                self.assertEqual(HTTPStatus.FORBIDDEN, method("/secure/app/report", json={}, headers={"Authentication-Token": "a.token"}).status_code)
        self.controller.model.handle_webhook.assert_not_called()


class TestEmail(unittest.TestCase):

    def test_the_anonymous_account_e_mails_a_template_of_the_loaded_application_whichever_it_names(self):
        stub = stub_model()
        looked_up = []

        def template(connection, application, name):
            looked_up.append(application)
            raise StopIteration
        with mock.patch.object(model, "application__select", lambda connection, application: looked_up.append(application)), \
                mock.patch.object(model, "email_template__select", template):
            for anonymous in [True, False]:
                with self.assertRaises(StopIteration):
                    JAAQLModel.send_email(stub, anonymous, "account", {"application": "other", "template": "contact", "parameters": {}},
                                          "anonymous", None)
        self.assertEqual(["app", "app", "other", "other"], looked_up)
        with self.assertRaises(RequestForbidden):
            JAAQLModel.send_email(stub, True, "account", {"application": "app", "template": "contact", "parameters": {}, "database": "jaaql"},
                                  "anonymous", None)


class TestWhatExists(unittest.TestCase):

    def test_an_unknown_template_is_answered_to_the_anonymous_account_as_one_it_may_not_send(self):
        stub = stub_model()
        answers = []
        for template in [None, {"can_be_sent_anonymously": False}]:
            def select(connection, application, name, template=template):
                if template is None:
                    raise model.HttpSingletonStatusException("email_template does not exist")
                return template
            with mock.patch.object(model, "application__select", return_value={}), mock.patch.object(model, "email_template__select", select):
                with self.assertRaises(model.HttpStatusException) as caught:
                    JAAQLModel.send_email(stub, True, "account", {"application": "app", "template": "t", "parameters": {}}, "anonymous", None)
            answers.append((caught.exception.message, caught.exception.response_code))
        self.assertEqual([("Cannot send this template anonymously", HTTPStatus.UNPROCESSABLE_ENTITY)] * 2, answers)

    def test_an_unknown_remote_procedure_and_one_of_any_kind_but_public_get_the_anonymous_account_one_answer(self):
        stub = stub_model()
        answers, applications = [], []
        for access in [None, "P", "W", "S"]:
            def select(connection, application, name, access=access):
                applications.append(application)
                if access is None:
                    raise model.HttpSingletonStatusException("remote_procedure does not exist")
                return {"access": access, "command": "true"}
            with mock.patch.object(model, "remote_procedure__select", select):
                with self.assertRaises(model.HttpStatusException) as caught:
                    JAAQLModel.handle_procedure(stub, {"application": "other", "name": "p", "args": None}, True, "token", "anonymous",
                                                "203.0.113.9", "account", None)
            answers.append((caught.exception.message, caught.exception.response_code))
        self.assertEqual(1, len(set(answers)), answers)
        self.assertEqual(["app"] * 4, applications)


class TestPublicFrames(unittest.TestCase):

    def test_what_queries_json_says(self):
        frames = PublicFrames(caches())
        self.assertTrue(frames.written)
        self.assertEqual(set(PUBLIC["files"]), set(frames.files))
        self.assertEqual({"demo.insert", "sign_up"}, set(frames.procedures))
        self.assertEqual(sorted([PUBLIC_QUERY, "SELECT title FROM site"]), sorted(frames.queries))
        for nothing in [None, {}, caches(None), {"public": "x"}, {"public": {"files": "x", "procedures": [1]}}]:
            with self.subTest(nothing=nothing):
                frames = PublicFrames(nothing)
                self.assertEqual((frozenset(), frozenset(), []), (frames.files, frames.procedures, frames.queries))

    def test_the_security_events_a_public_frame_starts_are_named_with_their_type(self):
        events = [{"name": "sign_up", "type": "C"}, {"name": "x"}, {"type": "C"}, "sign_up", {"name": 1, "type": "C"}]
        self.assertEqual({("sign_up", "C")}, set(PublicFrames(caches(dict(PUBLIC, security_events=events))).security_events))
        # A manifest of BATON 1.20.48 named the events among the procedures, without a type: it starts none
        self.assertEqual(frozenset(), PublicFrames(caches()).security_events)

    def test_a_query_is_compared_line_by_line(self):
        self.assertEqual(same_sql(PUBLIC_QUERY), same_sql("\n\t\t" + PUBLIC_QUERY.replace("\n", "\n\t\t\t") + " ;;\n"))
        self.assertNotEqual(same_sql(PUBLIC_QUERY), same_sql(PUBLIC_QUERY.replace("\n", " ")))
        for same in [PUBLIC_QUERY.replace("\n", "\r\n"), PUBLIC_QUERY.replace("\n", "\r"), PUBLIC_QUERY.replace("\n", "\n\n  \n"),
                     "  " + PUBLIC_QUERY + ";\n  ;  "]:
            with self.subTest(same=same):
                self.assertEqual(same_sql(PUBLIC_QUERY), same_sql(same))

    def test_only_line_feeds_and_carriage_returns_break_a_line_as_for_postgresql(self):
        # PostgreSQL ends a "--" comment only at \n or \r: with any of these in place of the line feed after the comment, the WHERE after it
        # was commented out, and str.splitlines() made the text compare equal
        for separator in ["\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]:
            with self.subTest(separator=repr(separator)):
                self.assertNotEqual(same_sql(PUBLIC_QUERY), same_sql(PUBLIC_QUERY.replace("sale\nWHERE", "sale" + separator + "WHERE")))

    def test_nothing_inside_a_literal_or_a_quoted_identifier_is_touched(self):
        for query, other in [("SELECT 'a\n   b' AS x", "SELECT 'a\nb' AS x"),
                             ("SELECT 'a  \nb' AS x", "SELECT 'a\nb' AS x"),
                             ("SELECT 'a\nb' AS x", "SELECT 'a\r\nb' AS x"),
                             ("SELECT 'a\n\nb' AS x", "SELECT 'a\nb' AS x"),
                             ('SELECT 1 AS "a\n  b"', 'SELECT 1 AS "a\nb"'),
                             ("SELECT $q$ a\n   b $q$", "SELECT $q$ a\nb $q$"),
                             ("SELECT E'it\\'s\n  x'", "SELECT E'it\\'s\nx'"),
                             ("SELECT 1 -- it's\nFROM t WHERE c = 'a\n  b'", "SELECT 1 -- it's\nFROM t WHERE c = 'a\nb'"),
                             ("SELECT 1 /* it's /* nested */ 'q */\n, 'a\n  b'", "SELECT 1 /* it's /* nested */ 'q */\n, 'a\nb'"),
                             ("SELECT 'it''s\n  x'", "SELECT 'it''s\nx'")]:
            with self.subTest(query=query):
                self.assertNotEqual(same_sql(query), same_sql(other))
                self.assertEqual(same_sql(query), same_sql("\n\t\t" + query + " ;\r\n"))
        # A standard string's backslash is no escape: the literal ends at the quote after it, and what follows is code
        self.assertEqual(same_sql("SELECT 'a\\' ,\n  'b\n c'"), same_sql("SELECT 'a\\' ,\n'b\n c'"))
        self.assertNotEqual(same_sql("SELECT 'a\\' ,\n  'b\n c'"), same_sql("SELECT 'a\\' ,\n'b\nc'"))

    def test_a_query_is_read_for_its_rights_with_its_arguments_as_null(self):
        query = "SELECT :a::int, #b, #'secret', ':not', \"x:y\", $$ :z $$ FROM t WHERE c = :a -- :w\n;"
        self.assertEqual("SELECT NULL::int, NULL, NULL, ':not', \"x:y\", $$ :z $$ FROM t WHERE c = NULL -- :w", view_sql(query))
        self.assertEqual(("SELECT $1::int, $2, NULL, ':not', \"x:y\", $$ :z $$ FROM t WHERE c = $1 -- :w", 2), prepared_sql(query))


class TestQueryCacheLoad(unittest.TestCase):

    def test_every_load_of_queries_json_brings_the_anonymous_accounts_rights_up_to_date(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "queries.json")
            with open(path, "w") as file:
                json.dump({"application": "app", "public": PUBLIC, "queries": {key: [base64.b64encode(q.encode()).decode() for q in value]
                                                                                 for key, value in QUERIES.items()}}, file)
            stub = SimpleNamespace(on_query_cache_loaded=mock.Mock())
            with mock.patch.object(base_model, "PATH__query_cache", path):
                base_model.BaseJAAQLModel.reload_cache(stub)
                self.assertEqual(PUBLIC, stub.query_caches["public"])
                stub.on_query_cache_loaded.assert_called_once_with()
                base_model.BaseJAAQLModel.reload_cache(stub, notify=False)
                stub.on_query_cache_loaded.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
