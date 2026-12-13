"""
The anonymous account, the log-in of BATON's public frames that anyone on the internet holds (nginx turns every POST /api/oauth/cookie from
outside the box into it), may run and call exactly what the application's public frames use, as the microcompiler writes it into queries.json
("public": {"files": [...], "procedures": [...]}), and nothing else, on every route that runs SQL or a procedure for a session. A person's
session is unaffected. A queries.json without "public" (written by a microcompiler that does not say) leaves the anonymous account nothing.

    python -m unittest jaaql.test.test_anonymous_public_frames

Needs only the package's requirements: submit and the query cache are replaced, so no database is reached
"""
import base64
import json
import os
import tempfile
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.mvc import model, base_model
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.public_frames import PublicFrames, same_sql, view_sql, prepared_sql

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
    return stub


class AnonymousCase(unittest.TestCase):

    def run_route(self, route, inputs, anonymous, public=PUBLIC):
        stub = stub_model(public)
        with mock.patch.object(model, "submit", return_value="submitted") as submitted, \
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

    def test_a_person_sends_queries_as_before(self):
        for query in [PRIVATE_QUERY, "SELECT 1"]:
            with self.subTest(query=query):
                self.assertServed("submit", {"query": query}, anonymous=False, public=None)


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
