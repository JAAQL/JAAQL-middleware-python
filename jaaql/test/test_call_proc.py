"""
The SQL that /call-proc and a security event's procedure call build from the request: names, parameter keys and explicit types;
/call-proc's refusal of federation procedures; the procedure name's pattern; and which functions /call-proc calls for whom
(jaaql/mvc/application_functions.py): any for jaaql, a superuser and dba, only the application's own in schema public for everyone else.

    python -m unittest jaaql.test.test_call_proc

Needs only the package's requirements: submit, the federation procedure lookup and the catalog are replaced, so no database is reached
(test_anonymous_rights_postgres calls the route against a real database)
"""
import json
import re
import unittest
from http import HTTPStatus
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import REGEX__dmbs_procedure_name
from jaaql.exceptions.http_status_exception import HttpStatusException, ATTR__client_fault
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden, UnhandledProcedureError
from jaaql.mvc import application_functions, handmade_queries, model
from jaaql.mvc.application_functions import application_function_guard, called_name, unknown_procedure
from jaaql.mvc.model import JAAQLModel, _explicit_type

# The pattern up to JAAQL 5.3.39: between $ and . the hyphen made the range $ % & ' ( ) * + , - .
REGEX__procedure_name_until_5_3_39 = r'^[0-9a-zA-Z_$-.\+]{1,63}$'
# The characters that range let in by accident, which no procedure's name holds
CHARACTERS__let_in_by_the_range = "%&'()*,"
# Every shape of name the generated and hand-written procedures of the real sites have (Productions and Collaborations, their generated
# __dbms__ folders): letters of both cases, digits, _ . + - $, more than one dot, a leading underscore, up to 63 characters
NAMES__real_shapes = ["lesson.insert", "lesson.insert+", "lesson.update+", "person.update__internal", "boeking.aanmaken-les", "worker.edit-hours",
                      "aanstelling__$log.check_overlaps", "BS.iso_extended_week_number", "boeking.les.leerlingen.afmelden.aanpassen",
                      "_system.federate", "person__disclosed_keys", "startgroep.indelen_van_overige_activiteiten_uitstellen", "a" * 63]

# The explicit types of the generated __dbms__.ts of 41 projects: a FIESTA realm name for the generated table functions, and
# the Postgres datatype FIESTA writes for a realm (weaver_output.c) for the parameters of hand-written procedures
TYPES__generated = ["project_code", "_datetime", "_string", "boolean", "jsonb", "postgres_user_id", "position_", "value_",
                    "full_url_allowing_anchor_and_parameters", "kadastraal_registratienummer", "iso_weeknummer",
                    "integer", "smallint", "bigint", "bool", "date", "text", "timestamptz", "timestamp", "uuid", "bytea", "numeric",
                    "numeric(12)", "numeric(4,2)", "numeric(5,2)", "character varying(16)", "character varying(64)",
                    "character varying(4096)"]

TYPES__unsafe = [
    "text) , other => (SELECT 1",
    "text||(SELECT email FROM person LIMIT 1)::int",
    "int; DROP TABLE person",
    "numeric(5,2)) , other => (SELECT 1",
    "character varying(64) , other => (SELECT 1)",
    "text--",
    "text/**/",
    "text\n",
    "numeric(4,2)\n",
    " text",
    "text ",
    "character  varying(64)",
    "character varying (64)",
    "numeric(4, 2)",
    "numeric(4,2,1)",
    "numeric(a)",
    "numeric()",
    "text[]",
    "public.text",
    "\"text\"",
    "1text",
    "x" * 64,
]


def stub_model():
    stub = SimpleNamespace(vault=None, config=None, get_db_crypt_key=lambda: b"key", jaaql_lookup_connection=None,
                           cached_canned_query_service=None)
    stub._application_function_guard = lambda guard, name, anonymous: JAAQLModel._application_function_guard(stub, guard, name, anonymous)
    stub._super_interface = lambda database: "super interface of " + database
    return stub


class TestExplicitType(unittest.TestCase):

    def assertUnsafe(self, explicit_types, parameter_key="p"):
        with self.assertRaises(HttpStatusException) as caught:
            _explicit_type(explicit_types, parameter_key)
        self.assertEqual(HTTPStatus.UNPROCESSABLE_ENTITY, caught.exception.response_code)

    def test_generated_types_are_accepted_unchanged(self):
        for explicit_type in TYPES__generated:
            self.assertEqual(explicit_type, _explicit_type({"p": explicit_type}, "p"))

    def test_the_longest_postgres_identifier_is_accepted(self):
        self.assertEqual("x" * 63, _explicit_type({"p": "x" * 63}, "p"))

    def test_absent_types_give_none(self):
        self.assertIsNone(_explicit_type(None, "p"))
        self.assertIsNone(_explicit_type({}, "p"))
        self.assertIsNone(_explicit_type({"p": None}, "p"))
        self.assertIsNone(_explicit_type({"p": ""}, "p"))
        self.assertIsNone(_explicit_type({"q": "text) , x => (SELECT 1"}, "p"))

    def test_anything_but_one_bare_identifier_is_refused(self):
        for explicit_type in TYPES__unsafe:
            with self.subTest(explicit_type=explicit_type):
                self.assertUnsafe({"p": explicit_type})

    def test_values_that_are_not_strings_are_refused(self):
        for explicit_type in [1, ["text"], {"text": 1}, True]:
            with self.subTest(explicit_type=explicit_type):
                self.assertUnsafe({"p": explicit_type})

    def test_explicit_types_must_be_an_object(self):
        for explicit_types in [["text"], "text", 1]:
            with self.subTest(explicit_types=explicit_types):
                self.assertUnsafe(explicit_types)


class TestCallProc(unittest.TestCase):

    def call_proc(self, inputs, federation_procedures=(), every_right=True):
        # every_right: the account is jaaql, a superuser or dba (True, as the box's tools), or a person (False)
        with mock.patch.object(model, "submit", return_value="submitted") as submitted, \
                mock.patch.object(model, "keeps_every_right", return_value=every_right) as asked, \
                mock.patch.object(model, "is_federation_procedure", side_effect=lambda _, name: name in federation_procedures) as looked_up:
            self.looked_up = looked_up
            self.asked = asked
            result = JAAQLModel.call_proc(stub_model(), inputs, "account")
        return result, submitted

    def test_a_federation_procedure_is_refused(self):
        with mock.patch.object(model, "submit") as submitted, \
                mock.patch.object(model, "is_federation_procedure", return_value=True) as looked_up:
            with self.assertRaises(RequestForbidden) as caught:
                JAAQLModel.call_proc(stub_model(), {"query": "_system.federate", "parameters": {
                    "account_id": "attacker", "email": "victim@example.com"}}, "attacker")
        self.assertEqual((HTTPStatus.FORBIDDEN, 1028), (caught.exception.response_code, caught.exception.error_code))
        looked_up.assert_called_once_with(None, "_system.federate")
        submitted.assert_not_called()

    def test_other_procedures_are_looked_up_by_their_exact_name_and_called(self):
        result, submitted = self.call_proc({"query": "project.federate_single_policy", "parameters": {"a": 1}},
                                           federation_procedures=("_system.federate",))
        self.assertEqual("submitted", result)
        self.looked_up.assert_called_once_with(None, "project.federate_single_policy")

    def test_a_trailing_newline_does_not_pass_the_name_or_key_checks(self):
        # Postgres truncates identifiers to 63 bytes, so "<63 characters>\n" would resolve to the procedure "<63 characters>"
        for inputs in [{"query": "a" * 63 + "\n", "parameters": {}}, {"query": "x", "parameters": {"a\n": 1}}]:
            with self.subTest(inputs=inputs):
                with self.assertRaises(HttpStatusException) as caught:
                    self.call_proc(inputs, federation_procedures=("a" * 63,))
                self.assertEqual(HTTPStatus.UNPROCESSABLE_ENTITY, caught.exception.response_code)
                self.looked_up.assert_not_called()

    def test_a_bad_request_is_refused_before_the_lookup(self):
        with self.assertRaises(HttpStatusException):
            self.call_proc({"query": "_system.federate", "parameters": {"a": "1"}, "explicit_types": {"a": "text--"}},
                           federation_procedures=("_system.federate",))
        self.looked_up.assert_not_called()

    def test_a_generated_call_builds_the_same_sql_as_before(self):
        # As before for jaaql, a superuser and dba; for every other account named in the application's schema public
        for every_right, called in [(True, "\"person.update\""), (False, "public.\"person.update\"")]:
            with self.subTest(every_right=every_right):
                result, submitted = self.call_proc({
                    "application": "app",
                    "query": "person.update",
                    "parameters": {"number": 1, "email": "a@b.nl", "note": None, "start": "2026-10-06T10:00:00"},
                    "explicit_types": {"number": "person_number", "email": "_email", "note": "comment", "start": "_datetime"}
                }, every_right=every_right)
                self.assertEqual("submitted", result)
                self.assertEqual({"_jaaql_procedure": "SELECT * FROM " + called + "("
                                                      "\n\tnumber => :number::person_number,"
                                                      "\n\temail => :email,"
                                                      "\n\tnote => :note,"
                                                      "\n\tstart => :start )"},
                                 submitted.call_args.args[4]["query"])

    def test_a_hand_written_procedure_call_builds_the_same_sql_as_before(self):
        # LesBij's generated client for its lesson.save procedure
        for every_right, called in [(True, "\"lesson.save\""), (False, "public.\"lesson.save\"")]:
            with self.subTest(every_right=every_right):
                _, submitted = self.call_proc({
                    "application": "app",
                    "query": "lesson.save",
                    "parameters": {"number": 1, "location": "Almere", "start": 9.25, "is_kwaliteitsles": True, "comment": None},
                    "explicit_types": {"number": "integer", "location": "character varying(64)", "start": "numeric(4,2)",
                                       "is_kwaliteitsles": "bool", "comment": "text"}
                }, every_right=every_right)
                self.assertEqual({"_jaaql_procedure": "SELECT * FROM " + called + "("
                                                      "\n\tnumber => :number::integer,"
                                                      "\n\tlocation => :location::character varying(64),"
                                                      "\n\tstart => :start::numeric(4,2),"
                                                      "\n\tis_kwaliteitsles => :is_kwaliteitsles::bool,"
                                                      "\n\tcomment => :comment )"},
                                 submitted.call_args.args[4]["query"])

    def test_a_call_without_explicit_types_is_unchanged(self):
        for inputs in [{"query": "x", "parameters": {"a": 1}}, {"query": "x", "parameters": {"a": 1}, "explicit_types": None}]:
            with self.subTest(inputs=inputs):
                _, submitted = self.call_proc(dict(inputs))
                self.assertEqual({"_jaaql_procedure": "SELECT * FROM \"x\"(\n\ta => :a )"}, submitted.call_args.args[4]["query"])
                _, submitted = self.call_proc(dict(inputs), every_right=False)
                self.assertEqual({"_jaaql_procedure": "SELECT * FROM public.\"x\"(\n\ta => :a )"}, submitted.call_args.args[4]["query"])

    def test_a_person_s_call_is_guarded_in_its_database_and_the_box_s_tools_calls_are_not(self):
        for every_right in [True, False]:
            with self.subTest(every_right=every_right):
                with mock.patch.object(application_functions, "execute_supplied_statement_singleton",
                                       return_value={"own": 1, "from_extensions": 0}) as catalog, \
                        mock.patch.object(model, "jaaql_database_guard", return_value=lambda database: None):
                    _, submitted = self.call_proc({"query": "lesson.save", "parameters": {}}, every_right=every_right)
                    self.asked.assert_called_once_with(None, "account")
                    submitted.call_args.kwargs["database_guard"]("site_database")
                if every_right:
                    catalog.assert_not_called()
                else:
                    catalog.assert_called_once_with("super interface of site_database", application_functions.QUERY__application_functions,
                                                    {"name": "lesson.save"}, as_objects=True)

    def test_whether_the_account_keeps_every_right_is_asked_only_of_a_valid_request(self):
        for inputs in [{"query": "a%b", "parameters": {}}, {"query": "x", "parameters": {"a b": 1}}]:
            with self.subTest(inputs=inputs):
                with self.assertRaises(HttpStatusException):
                    self.call_proc(inputs, every_right=False)
                self.asked.assert_not_called()

    def test_the_anonymous_account_is_never_taken_for_one_that_keeps_every_right(self):
        stub = stub_model()
        stub.public_frames = lambda: SimpleNamespace(check_procedure=lambda name: None)
        stub._hold_anonymous_to_the_application = lambda inputs: inputs.update(application="app")
        with mock.patch.object(model, "submit", return_value="submitted") as submitted, \
                mock.patch.object(model, "keeps_every_right", return_value=True) as asked, \
                mock.patch.object(model, "is_federation_procedure", return_value=False):
            JAAQLModel.call_proc(stub, {"query": "demo.insert", "parameters": {}}, "account", is_the_anonymous_user=True)
        asked.assert_not_called()
        self.assertTrue(submitted.call_args.args[4]["query"]["_jaaql_procedure"].startswith("SELECT * FROM public.\"demo.insert\"("))

    def test_an_unsafe_type_is_refused_before_anything_is_submitted(self):
        for explicit_type in TYPES__unsafe:
            with self.subTest(explicit_type=explicit_type):
                with self.assertRaises(HttpStatusException):
                    self.call_proc({"query": "x", "parameters": {"a": "1"}, "explicit_types": {"a": explicit_type}})

    def test_an_unsafe_type_is_refused_even_for_a_null_value(self):
        with self.assertRaises(HttpStatusException):
            self.call_proc({"query": "x", "parameters": {"a": None}, "explicit_types": {"a": "text) , b => (SELECT 1"}})


class TestProcedureName(unittest.TestCase):

    def test_every_real_shape_of_name_passes(self):
        for name in NAMES__real_shapes:
            with self.subTest(name=name):
                self.assertIsNotNone(re.fullmatch(REGEX__dmbs_procedure_name, name))

    def test_the_characters_the_range_let_in_are_refused(self):
        # Fails on the pattern up to 5.3.39, whose $-. was the range $ % & ' ( ) * + , - .
        for character in CHARACTERS__let_in_by_the_range:
            for name in [character, "lesson" + character + "insert", "lesson.insert" + character]:
                with self.subTest(name=name):
                    self.assertIsNotNone(re.fullmatch(REGEX__procedure_name_until_5_3_39, name), "the old pattern let it in")
                    self.assertIsNone(re.fullmatch(REGEX__dmbs_procedure_name, name))

    def test_the_hyphen_dollar_plus_and_dot_are_themselves(self):
        for name in ["-", "$", "+", ".", "a-b", "a$b", "a+b", "a.b"]:
            with self.subTest(name=name):
                self.assertIsNotNone(re.fullmatch(REGEX__dmbs_procedure_name, name))
        # No other character between them: # is between " and $, / after .
        for name in ["a#b", "a/b", "a\"b", "a b", "a;b", "a\\b", "a:b", "a=b", "a@b", "a[b", "a^b", "a`b", "a{b", "a|b", "a~b", "a!b",
                     "a<b", "a>b", "a?b", "é", "a\tb", "", "a" * 64, "a\n"]:
            with self.subTest(name=name):
                self.assertIsNone(re.fullmatch(REGEX__dmbs_procedure_name, name))

    def test_every_route_that_calls_by_name_refuses_them(self):
        for character in CHARACTERS__let_in_by_the_range:
            name = "lesson" + character + "insert"
            with self.subTest(name=name):
                with mock.patch.object(model, "submit") as submitted, mock.patch.object(model, "keeps_every_right") as asked, \
                        mock.patch.object(model, "is_federation_procedure") as looked_up:
                    with self.assertRaises(HttpStatusException) as caught:
                        JAAQLModel.call_proc(stub_model(), {"query": name, "parameters": {}}, "account")
                    self.assertEqual(HTTPStatus.UNPROCESSABLE_ENTITY, caught.exception.response_code)
                    with self.assertRaises(HttpStatusException):
                        JAAQLModel._gate_run_singleton(stub_model(), {"application": "app", "parameters": {}}, "account",
                                                       {"database_procedure": name})
                submitted.assert_not_called()
                asked.assert_not_called()
                looked_up.assert_not_called()


def catalog(own, from_extensions):
    return mock.patch.object(application_functions, "execute_supplied_statement_singleton",
                             return_value={"own": own, "from_extensions": from_extensions})


class TestApplicationFunctionGuard(unittest.TestCase):

    def guard(self, name="lesson.save", anonymous=False, inner=None):
        self.interfaces = []

        def interface(database):
            self.interfaces.append(database)
            return "super interface of " + database
        return application_function_guard(inner or (lambda database: None), interface, name, repr(name), anonymous)

    def answer(self, ex):
        # The answer a JAAQL error is, its status and its body as the controller writes it (base_controller interpretable_body)
        return ex.response_code, json.dumps({"error_code": ex.error_code, "message": ex.message, "table_name": ex.table_name, "index": ex.index,
                                             "column_name": ex.column_name, "descriptor": ex.descriptor, "set": ex.set}, sort_keys=True)

    def test_a_function_of_schema_public_that_no_extension_brings_is_called(self):
        for own in [1, 2, 5]:
            with self.subTest(own=own), catalog(own, 0) as asked:
                self.guard()("site")
            asked.assert_called_once_with("super interface of site", application_functions.QUERY__application_functions, {"name": "lesson.save"},
                                          as_objects=True)
        self.assertEqual(["site"], self.interfaces)

    def test_a_name_with_no_such_function_is_answered_as_an_unknown_procedure(self):
        # No function of that name in public: unknown, PostgreSQL's own (query_to_xml), another schema's ("audit.coverage" in audit); or
        # only an extension's (gen_random_uuid of pgcrypto), or the application's beside an extension's of the same name
        answers = set()
        for own, from_extensions in [(0, 0), (0, 1), (0, 3), (1, 1), (2, 1)]:
            with self.subTest(own=own, from_extensions=from_extensions), catalog(own, from_extensions):
                with self.assertRaises(UnhandledProcedureError) as caught:
                    self.guard("the.name")("site")
                answers.add(self.answer(caught.exception))
                self.assertTrue(getattr(caught.exception, ATTR__client_fault, False))
        self.assertEqual(1, len(answers))
        status, body = answers.pop()
        self.assertEqual(422, status)
        body = json.loads(body)
        self.assertEqual(1005, body["error_code"])
        self.assertEqual("The application has no procedure 'the.name'", body["message"])
        self.assertEqual("42883", body["descriptor"]["sqlstate"])
        self.assertEqual("42", body["descriptor"]["class"])
        self.assertEqual(body["message"], body["descriptor"]["message_primary"])

    def test_the_answer_is_that_of_an_unknown_procedure_whatever_the_name_is(self):
        answers = {name: self.answer(unknown_procedure(name, repr(name))) for name in ["no.such.procedure", "query_to_xml", "gen_random_uuid"]}
        self.assertEqual(1, len({(status, body.replace(name, "<name>")) for name, (status, body) in answers.items()}))

    def test_the_anonymous_account_is_refused_a_public_name_with_more_than_one_function(self):
        with catalog(2, 0), mock.patch("builtins.print") as printed:
            with self.assertRaises(RequestForbidden) as caught:
                self.guard("demo.insert", anonymous=True)("site")
        self.assertEqual(HTTPStatus.FORBIDDEN, caught.exception.response_code)
        printed.assert_called_once_with("Public frames: the anonymous account may not call demo.insert, which has 2 functions of that name in "
                                        "database site: a public procedure must have one")
        with catalog(1, 0):
            self.guard("demo.insert", anonymous=True)("site")
        with catalog(0, 1):
            with self.assertRaises(UnhandledProcedureError):
                self.guard("demo.insert", anonymous=True)("site")

    def test_the_database_guard_goes_first_and_its_refusal_reads_no_catalog(self):
        def refuse(database):
            raise RequestForbidden("database jaaql")
        with catalog(1, 0) as asked:
            with self.assertRaises(RequestForbidden):
                self.guard(inner=refuse)("jaaql")
        asked.assert_not_called()
        self.assertEqual([], self.interfaces)

    def test_the_name_is_called_in_schema_public_for_everyone_but_the_box_s_tools(self):
        self.assertEqual('"lesson.insert+"', called_name("lesson.insert+", True))
        self.assertEqual('public."lesson.insert+"', called_name("lesson.insert+", False))


class TestIsFederationProcedure(unittest.TestCase):

    def test_the_registered_name_is_looked_up_exactly(self):
        for rows, expected in [([{"name": "_system.federate"}], True), ([], False)]:
            with self.subTest(rows=rows):
                with mock.patch.object(handmade_queries, "execute_supplied_statement", return_value=rows) as executed:
                    self.assertIs(expected, handmade_queries.is_federation_procedure("connection", "_system.federate"))
                executed.assert_called_once_with("connection", "SELECT name FROM federation_procedure WHERE name = :name",
                                                 {"name": "_system.federate"}, as_objects=True)


class TestSecurityEventProcedure(unittest.TestCase):

    def run_singleton(self, parameters, explicit_types):
        with mock.patch.object(model, "submit", return_value="submitted") as submitted:
            JAAQLModel._gate_run_singleton(stub_model(), {"application": "app", "parameters": parameters, "explicit_types": explicit_types},
                                           "account", {"database_procedure": "person.add_user"})
        return submitted.call_args.args[4]["query"]

    def test_a_generated_call_builds_the_same_sql_as_before(self):
        self.assertEqual("SELECT * FROM \"person.add_user\"(\n\temail => :email::email,\n\tname => :name\n)",
                         self.run_singleton({"email": "a@b.nl", "name": "A"}, {"email": "email", "name": "_string"}))

    def test_an_unsafe_type_is_refused(self):
        for explicit_type in TYPES__unsafe:
            with self.subTest(explicit_type=explicit_type):
                with self.assertRaises(HttpStatusException):
                    self.run_singleton({"email": "a@b.nl"}, {"email": explicit_type})


if __name__ == "__main__":
    unittest.main()
