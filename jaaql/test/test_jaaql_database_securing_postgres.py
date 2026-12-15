"""
Every state of JAAQL's own database that the security review before JAAQL 5.3.39 (three rounds, before 5.3.38) built on a real box and found
keeping the box closed for good, and the ones it found left open, against a scratch Postgres: securing puts each right by itself, as the role
that granted it and through whichever role it reached registered, and the box opens (secure_jaaql_database returns, naming what it took
away). What securing does not take away by itself, an object one of the people's roles owns or a superuser among them, keeps the box closed
and is named with the statement that removes it. And what securing takes away and what it reads back are one list
(jaaql/scripts/secure_jaaql_rights.sql): run with nothing taken away, the read-back names exactly what securing would have taken.

And the leftovers the review before 5.3.39 filed (card jZNbTBpc): a right on ended_session or securing_state passed on with a grant option
kept the box closed at every boot, and a plain one went without a line; a group role of registered's that owned something in database jaaql
lost all its members, in every database of the box; a box closed for one right said "1 right left" while all the others were in place too;
an older overload of configure_database_for_use_with_jaaql made the deploy's call of it ambiguous.

JaaqlDatabaseCase (test_anonymous_rights_postgres) installs JAAQL's own database as install() does, with the anonymous account, a person and
dba; each test builds its state on that database as a superuser, as an administrator would by hand, secures, and takes away whatever the
state made that securing left (roles, objects), so the next starts from a secured database.

    python -m unittest jaaql.test.test_jaaql_database_securing_postgres

Runs only when JAAQL_TEST_POSTGRES_URI is set, as test_anonymous_rights_postgres
"""
import threading
import time
import unittest
from unittest import mock

import psycopg

from jaaql.db.db_utils import create_interface
from jaaql.constants import VERSION
from jaaql.mvc.jaaql_database_rights import FUNCTIONS__created, QUERY__function_shape, JaaqlDatabaseUnsecured, QUERY__keep_closed_since, \
    read_rule, findings, take_away, jaaql_database_guard, ERR__application_in_jaaql_database, ERR__jaaql_database_refused
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.test.test_anonymous_rights_postgres import JaaqlDatabaseCase, CONFIG, JAAQL_PASSWORD, SCRIPTS, OWNED_DATABASE

PREFIX = "jaaql_test_state_"
HELPER = PREFIX + "helper"


class TestStatesSecuringPutsRight(JaaqlDatabaseCase):

    def setUp(self):
        self.undo = []
        self.secure()

    def tearDown(self):
        with self.connect() as db:
            db.execute("RESET ROLE")
            for statement in reversed(self.undo):
                db.execute(statement)
            for (role,) in db.execute("SELECT rolname FROM pg_roles WHERE rolname LIKE %s", (PREFIX + "%",)).fetchall():
                db.execute('DROP OWNED BY "%s"' % role)
                db.execute('DROP ROLE "%s"' % role)
        self.secure()

    def run_as_superuser(self, *statements):
        with self.connect() as db:
            for statement in statements:
                db.execute(statement.replace("{anonymous}", '"%s"' % self.anonymous))

    def holds(self, check, role, *arguments):
        with self.connect() as db:
            return db.execute("SELECT " + check + "(%s" + ", %s" * len(arguments) + ")", (role,) + arguments).fetchone()[0]

    def secured_saying(self, *parts):
        # Securing succeeds, so the box opens, and its lines name what it took away
        lines = self.secure()
        text = "\n".join(lines)
        for part in parts:
            self.assertIn(part, text)
        return lines

    def rule(self):
        return read_rule(SCRIPTS)

    def left(self):
        with self.connect() as db:
            return findings(db.cursor(), self.rule())

    def test_securing_keeps_which_version_secured_last_and_since_when_the_box_is_closed(self):
        # setUp secured the database: by this version, and nothing was closed
        again = self.secure()
        self.assertEqual((False, None), (again.first, again.closed_since))
        # As the first start of a new version finds it, after an earlier start noted that the box closed (JAAQLModel.keep_closed_since), twice
        with self.connect() as db:
            db.execute("UPDATE securing_state SET secured_by = '5.3.30'")
            db.execute(QUERY__keep_closed_since, {"since": 1_800_000_000.0})
            db.execute(QUERY__keep_closed_since, {"since": 1_800_003_600.0})
        upgraded = self.secure()
        self.assertEqual((True, 1_800_000_000.0), (upgraded.first, upgraded.closed_since))
        after = self.secure()
        self.assertEqual((False, None), (after.first, after.closed_since))
        with self.connect() as db:
            self.assertEqual((VERSION, None), db.execute("SELECT secured_by, closed_since FROM securing_state").fetchone())
            self.assertEqual("jaaql", db.execute("SELECT relowner::regrole::text FROM pg_class WHERE oid = 'securing_state'::regclass").fetchone()[0])
        for role in ["registered", "unconfirmed", self.person, self.anonymous]:
            for right in ["SELECT", "UPDATE"]:
                self.assertFalse(self.holds("has_table_privilege", role, "securing_state", right), (role, right))

    # (1) and (2) of the review: rights that reach registered through another role

    def test_a_write_registered_holds_through_another_role_is_taken_from_that_role(self):
        self.run_as_superuser("CREATE ROLE %s NOLOGIN" % HELPER, "GRANT INSERT ON email_template TO %s" % HELPER,
                              "GRANT %s TO registered" % HELPER)
        self.assertTrue(self.holds("has_table_privilege", "registered", "email_template", "INSERT"))
        self.secured_saying("registered may INSERT on email_template through %s, a role it is a member of (granted by jaaql)" % HELPER,
                            "REVOKE INSERT ON TABLE email_template FROM %s CASCADE, as jaaql" % HELPER)
        self.assertFalse(self.holds("has_table_privilege", "registered", "email_template", "INSERT"))
        self.assertFalse(self.holds("has_table_privilege", self.person, "email_template", "INSERT"))
        # The role keeps its members, and what it has elsewhere: only the right registered may not have went
        self.assertTrue(self.holds("pg_has_role", "registered", HELPER, "MEMBER"))

    def test_registered_made_a_member_of_jaaql_is_a_member_no_more(self):
        self.run_as_superuser("GRANT jaaql TO registered")
        self.assertTrue(self.holds("has_table_privilege", self.person, "remote_procedure", "INSERT"))
        self.secured_saying("registered is a member of jaaql (granted by %s)" % self.user, "REVOKE jaaql FROM registered CASCADE")
        self.assertFalse(self.holds("pg_has_role", self.person, "jaaql", "MEMBER"))
        self.assertFalse(self.holds("has_table_privilege", self.person, "remote_procedure", "INSERT"))
        self.assertTrue(self.holds("pg_has_role", self.person, "registered", "MEMBER"))

    def test_registered_made_a_member_of_unconfirmed_holding_a_write(self):
        self.run_as_superuser("GRANT unconfirmed TO registered", "GRANT INSERT ON remote_procedure TO unconfirmed")
        self.undo.append("REVOKE unconfirmed FROM registered")
        self.secured_saying("REVOKE INSERT ON TABLE remote_procedure FROM unconfirmed CASCADE, as jaaql")
        for role in ["registered", "unconfirmed", self.person]:
            self.assertFalse(self.holds("has_table_privilege", role, "remote_procedure", "INSERT"), role)

    def test_registered_made_a_member_of_a_predefined_role_that_writes_every_table(self):
        self.run_as_superuser("GRANT pg_write_all_data TO registered")
        self.secured_saying("registered is a member of pg_write_all_data", "REVOKE pg_write_all_data FROM registered CASCADE")
        self.assertFalse(self.holds("pg_has_role", "registered", "pg_write_all_data", "MEMBER"))

    def test_a_write_granted_to_registered_by_a_role_other_than_the_owner(self):
        # The superuser's REVOKE removes only the owner's grant: securing runs it as the role that granted it
        self.run_as_superuser("GRANT INSERT ON email_template TO dba WITH GRANT OPTION", "SET ROLE dba",
                              "GRANT INSERT ON email_template TO registered", "RESET ROLE")
        self.undo.append("REVOKE INSERT ON email_template FROM dba CASCADE")
        self.secured_saying("registered may INSERT on email_template (granted by dba)", "REVOKE INSERT ON TABLE email_template FROM "
                            "registered CASCADE, as dba")
        self.assertFalse(self.holds("has_table_privilege", "registered", "email_template", "INSERT"))

    def test_execute_granted_to_registered_by_a_role_other_than_the_owner(self):
        function = '"remote_procedure.delete"(internet_name, object_name)'
        self.run_as_superuser("GRANT EXECUTE ON FUNCTION %s TO dba WITH GRANT OPTION" % function, "SET ROLE dba",
                              "GRANT EXECUTE ON FUNCTION %s TO registered" % function, "RESET ROLE")
        self.undo.append("REVOKE EXECUTE ON FUNCTION %s FROM dba CASCADE" % function)
        self.secured_saying("registered may EXECUTE on \"remote_procedure.delete\"(internet_name,object_name) (granted by dba)")
        self.assertFalse(self.holds("has_function_privilege", "registered", function, "EXECUTE"))

    def test_the_anonymous_accounts_membership_granted_by_another_role(self):
        # Revoked as the superuser, the grant jaaql made stays; as jaaql it goes
        self.run_as_superuser("GRANT registered TO jaaql WITH ADMIN OPTION", "SET ROLE jaaql", "GRANT registered TO {anonymous}", "RESET ROLE")
        self.undo.append("REVOKE registered FROM jaaql CASCADE")
        self.secured_saying("the anonymous account is a member of registered (granted by jaaql)",
                            'REVOKE registered FROM "%s" CASCADE, as jaaql' % self.anonymous)
        self.assertFalse(self.holds("pg_has_role", self.anonymous, "registered", "MEMBER"))

    def test_the_anonymous_account_in_another_role(self):
        self.run_as_superuser("CREATE ROLE %s NOLOGIN" % HELPER, "GRANT SELECT ON remote_procedure TO %s" % HELPER,
                              "GRANT %s TO {anonymous}" % HELPER)
        self.secured_saying("the anonymous account is a member of %s" % HELPER)
        self.assertFalse(self.holds("pg_has_role", self.anonymous, HELPER, "MEMBER"))

    def test_temporary_given_to_public_by_a_role_other_than_the_owner(self):
        self.run_as_superuser("GRANT TEMPORARY ON DATABASE jaaql TO dba WITH GRANT OPTION", "SET ROLE dba",
                              "GRANT TEMPORARY ON DATABASE jaaql TO PUBLIC", "RESET ROLE")
        self.undo.append("REVOKE TEMPORARY ON DATABASE jaaql FROM dba CASCADE")
        self.secured_saying("may TEMPORARY on jaaql through PUBLIC, which every role holds (granted by dba)")
        self.assertFalse(self.holds("has_database_privilege", "public", "jaaql", "TEMPORARY"))

    def test_a_security_definer_procedure_registered_may_call(self):
        # REVOKE EXECUTE ON FUNCTION is refused for a procedure ("is not a function"): the statement says PROCEDURE
        self.run_as_superuser("CREATE PROCEDURE %sproc() LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'" % PREFIX,
                              "GRANT EXECUTE ON PROCEDURE %sproc() TO registered" % PREFIX)
        self.undo.append("DROP PROCEDURE %sproc()" % PREFIX)
        self.secured_saying("REVOKE EXECUTE ON PROCEDURE %sproc() FROM registered CASCADE" % PREFIX)
        self.assertFalse(self.holds("has_function_privilege", "registered", PREFIX + "proc()", "EXECUTE"))

    # Rights neither 5.3.38's securing nor its read-back touched

    def test_column_grants_made_after_the_first_secured_boot(self):
        self.run_as_superuser("GRANT UPDATE (command), INSERT (command) ON remote_procedure TO registered",
                              "GRANT SELECT (password) ON email_dispatcher TO registered")
        self.assertTrue(self.holds("has_column_privilege", "registered", "remote_procedure", "command", "UPDATE"))
        self.secured_saying("registered may UPDATE on remote_procedure.command", "REVOKE UPDATE (command) ON TABLE remote_procedure",
                            "registered may SELECT on email_dispatcher.password")
        for table, column, privilege in [("remote_procedure", "command", "UPDATE"), ("remote_procedure", "command", "INSERT"),
                                         ("email_dispatcher", "password", "SELECT")]:
            self.assertFalse(self.holds("has_column_privilege", "registered", table, column, privilege), (table, privilege))

    def test_writes_and_definer_functions_in_another_schema_of_database_jaaql(self):
        schema = PREFIX + "schema"
        self.run_as_superuser("CREATE SCHEMA %s" % schema, "GRANT USAGE ON SCHEMA %s TO registered" % schema,
                              "CREATE TABLE %s.t (id int)" % schema, "GRANT SELECT, INSERT ON %s.t TO registered" % schema,
                              "CREATE FUNCTION %s.f() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'" % schema,
                              "GRANT EXECUTE ON FUNCTION %s.f() TO PUBLIC" % schema)
        self.undo.append("DROP SCHEMA %s CASCADE" % schema)
        self.secured_saying("registered may INSERT on %s.t" % schema, "may EXECUTE on %s.f() through PUBLIC" % schema)
        self.assertFalse(self.holds("has_table_privilege", "registered", schema + ".t", "INSERT"))
        self.assertTrue(self.holds("has_table_privilege", "registered", schema + ".t", "SELECT"))
        self.assertFalse(self.holds("has_function_privilege", "registered", schema + ".f()", "EXECUTE"))

    def test_truncate_trigger_references_maintain_and_a_sequence(self):
        self.run_as_superuser("GRANT TRUNCATE, TRIGGER, REFERENCES, MAINTAIN ON remote_procedure TO registered",
                              "CREATE SEQUENCE %sseq" % PREFIX, "GRANT USAGE, UPDATE ON SEQUENCE %sseq TO registered" % PREFIX)
        self.undo.append("DROP SEQUENCE %sseq" % PREFIX)
        self.secured_saying("TRUNCATE on remote_procedure", "TRIGGER on remote_procedure", "REFERENCES on remote_procedure",
                            "MAINTAIN on remote_procedure", "REVOKE USAGE ON SEQUENCE %sseq" % PREFIX)
        for privilege in ["TRUNCATE", "TRIGGER", "REFERENCES", "MAINTAIN"]:
            self.assertFalse(self.holds("has_table_privilege", "registered", "remote_procedure", privilege), privilege)
        self.assertFalse(self.holds("has_sequence_privilege", "registered", PREFIX + "seq", "UPDATE"))

    def test_an_old_overload_of_configure_database_for_use_with_jaaql_executable_by_public(self):
        self.run_as_superuser("CREATE DOMAIN %sold_name AS varchar(63)" % PREFIX,
                              "CREATE FUNCTION configure_database_for_use_with_jaaql(database %sold_name) RETURNS void LANGUAGE plpgsql "
                              "SECURITY DEFINER AS 'BEGIN NULL; END'" % PREFIX,
                              "GRANT EXECUTE ON FUNCTION configure_database_for_use_with_jaaql(%sold_name) TO PUBLIC" % PREFIX)
        self.undo.append("DROP DOMAIN %sold_name CASCADE" % PREFIX)
        # Before, the overload was left (stripped of EXECUTE), and the deploy's call, which names no type, answered "function
        # configure_database_for_use_with_jaaql(unknown) is not unique": now it is dropped, as a function in another shape is
        self.secured_saying("Another function of JAAQL's own name, configure_database_for_use_with_jaaql(%sold_name) (its parameters are "
                            "(database %sold_name) where JAAQL's are (database object_name), so a call that names no type would be "
                            "ambiguous): dropped" % (PREFIX, PREFIX))
        with self.connect() as db:
            self.assertIsNone(db.execute("SELECT to_regprocedure('configure_database_for_use_with_jaaql(%sold_name)')" % PREFIX).fetchone()[0])
        # JAAQL's own is still dba's to run, and does its job, called as the deploy calls it
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE, "::object_name"))
        self.assertFalse(self.holds("has_function_privilege", "registered", "configure_database_for_use_with_jaaql(object_name)", "EXECUTE"))

    def test_an_old_overload_something_depends_on_is_renamed_aside_and_the_deploys_call_works(self):
        self.run_as_superuser("CREATE DOMAIN %sold_name AS varchar(63)" % PREFIX,
                              "CREATE FUNCTION configure_database_for_use_with_jaaql(database %sold_name) RETURNS int LANGUAGE sql "
                              "AS 'SELECT 1'" % PREFIX,
                              "CREATE VIEW %sview AS SELECT configure_database_for_use_with_jaaql(NULL::%sold_name) AS done" % (PREFIX, PREFIX))
        self.undo += ["DROP DOMAIN %sold_name CASCADE" % PREFIX]
        self.secured_saying("on view %sview depends on it: renamed to configure_database_for_use_with_jaaql_replaced_by_jaaql, which that "
                            "keeps using" % PREFIX)
        with self.connect() as db:
            self.assertEqual([(1,)], db.execute("SELECT done FROM %sview" % PREFIX).fetchall())
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))

    def test_an_applications_objects_in_schema_public_of_database_jaaql_are_taken_away_and_named(self):
        self.run_as_superuser("CREATE TABLE public.%sapp_table (id int)" % PREFIX, "ALTER TABLE public.%sapp_table OWNER TO dba" % PREFIX,
                              "CREATE FUNCTION public.%sapp_fn() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'" % PREFIX,
                              "ALTER FUNCTION public.%sapp_fn() OWNER TO dba" % PREFIX, "SET ROLE dba",
                              "GRANT SELECT, INSERT ON public.%sapp_table TO registered" % PREFIX,
                              "GRANT EXECUTE ON FUNCTION public.%sapp_fn() TO registered" % PREFIX, "RESET ROLE")
        self.undo.append("DROP TABLE public.%sapp_table" % PREFIX)
        self.undo.append("DROP FUNCTION public.%sapp_fn()" % PREFIX)
        self.secured_saying("registered may INSERT on %sapp_table (granted by dba)" % PREFIX,
                            "registered may EXECUTE on %sapp_fn() (granted by dba)" % PREFIX)

    # (5) JAAQL's own functions found in a shape CREATE OR REPLACE cannot change

    def function_shape(self, signature):
        with self.connect() as db:
            return db.execute(QUERY__function_shape, {"signature": signature}).fetchone()

    def test_the_shapes_securing_expects_are_those_the_scripts_create(self):
        for signature, arguments, result in FUNCTIONS__created:
            with self.subTest(signature=signature):
                shape = self.function_shape(signature)
                self.assertEqual(("f", arguments, result), (shape[2], shape[3], shape[4]))
        # Securing creates them in public and nowhere else (with pg_catalog first on its search path it made them a second time there)
        self.secure()
        with self.connect() as db:
            self.assertEqual([("public", 4)], db.execute(
                "SELECT n.nspname, count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE p.proname IN ('create_account', "
                "'mark_account_registered', 'does_user_own_this_database', 'configure_database_for_use_with_jaaql') GROUP BY 1").fetchall())

    def test_jaaqls_functions_in_another_shape_are_replaced(self):
        shapes = [
            # The reviewers' state: other parameter names
            ("mark_account_registered(postgres_role)", "CREATE FUNCTION mark_account_registered(account_id postgres_role) RETURNS void "
             "LANGUAGE sql SECURITY DEFINER AS 'SELECT NULL::void'"),
            # Defaults taken away, another result
            ("create_account(text, text, text, text, text, text, postgres_role, boolean, boolean)",
             "CREATE FUNCTION create_account(username text, sub text, provider text, tenant text, email text, api_key text, attach_as "
             "postgres_role, already_exists boolean, allow_already_exists boolean) RETURNS text LANGUAGE sql SECURITY DEFINER AS "
             "'SELECT NULL::text'"),
            # A procedure of the same name and arguments
            ("does_user_own_this_database(name, object_name)", "CREATE PROCEDURE does_user_own_this_database(_user name, database object_name) "
             "LANGUAGE sql AS 'SELECT 1'"),
            ("configure_database_for_use_with_jaaql(object_name)", "CREATE FUNCTION configure_database_for_use_with_jaaql(db object_name) "
             "RETURNS void LANGUAGE plpgsql SECURITY DEFINER AS 'BEGIN NULL; END'"),
        ]
        for signature, statement in shapes:
            name = signature.split("(")[0]
            self.run_as_superuser("ALTER FUNCTION %s RENAME TO %s%s" % (signature, PREFIX, name), statement)
            self.undo.append("DROP FUNCTION %s%s%s" % (PREFIX, name, signature[len(name):]))
        self.secured_saying("JAAQL's own mark_account_registered(postgres_role) could not be replaced in place (its parameters are "
                            "(account_id postgres_role) where JAAQL's are (id postgres_role)): dropped, and created again as JAAQL's",
                            "it returns text where JAAQL's returns postgres_role", "does_user_own_this_database(name,object_name) could "
                            "not be replaced in place (it is a procedure")
        for signature, arguments, result in FUNCTIONS__created:
            shape = self.function_shape(signature)
            self.assertEqual(("f", arguments, result), (shape[2], shape[3], shape[4]), signature)
        # Each keeps the rights its callers need: jaaql's to make accounts, dba's to set a database up
        for function in ["create_account(text, text, text, text, text, text, postgres_role, boolean, boolean)",
                         "mark_account_registered(postgres_role)"]:
            self.assertTrue(self.holds("has_function_privilege", "jaaql", function, "EXECUTE"), function)
            self.assertFalse(self.holds("has_function_privilege", self.person, function, "EXECUTE"), function)
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))
        with self.connect() as db:
            db.execute("SET ROLE jaaql")
            self.assertEqual("account_already_existed", db.execute("SELECT create_account('dba', 'dba', attach_as => 'dba', "
                                                                   "allow_already_exists => true)").fetchone()[0])

    def test_a_function_in_another_shape_that_something_depends_on_is_renamed_aside(self):
        # A plain DROP would refuse, and CASCADE would drop the view: renamed aside, the view keeps using it
        self.run_as_superuser("ALTER FUNCTION does_user_own_this_database(name, object_name) RENAME TO %skept" % PREFIX,
                              "CREATE FUNCTION does_user_own_this_database(who name, database object_name) RETURNS boolean LANGUAGE sql "
                              "AS 'SELECT false'",
                              "CREATE VIEW %sview AS SELECT does_user_own_this_database(current_user, 'x') AS owns" % PREFIX)
        self.undo += ["DROP FUNCTION %skept(name, object_name)" % PREFIX,
                      "DROP FUNCTION does_user_own_this_database_replaced_by_jaaql(name, object_name)", "DROP VIEW %sview" % PREFIX]
        self.secured_saying("on view %sview depends on it: renamed to does_user_own_this_database_replaced_by_jaaql" % PREFIX)
        with self.connect() as db:
            self.assertEqual([(False,)], db.execute("SELECT owns FROM %sview" % PREFIX).fetchall())
        shape = self.function_shape("does_user_own_this_database(name, public.object_name)")
        self.assertEqual("_user name, database object_name", shape[3])
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))

    def test_older_shapes_of_the_four_functions_from_jaaqls_history_start_open(self):
        # Every shape git log of jaaql/scripts shows them in: those of other arguments, older overloads CREATE OR REPLACE never met, are
        # dropped (until 5.3.41 they stayed, without EXECUTE for anyone but their owner and jaaql); those of JAAQL's arguments, earlier
        # bodies, are replaced as before
        self.run_as_superuser(
            "CREATE DOMAIN %saddressable AS varchar(63)" % PREFIX,
            # 51a40df, 2023-01 (install_1.sql)
            "CREATE FUNCTION does_user_own_this_database(_user name, database %saddressable) RETURNS boolean LANGUAGE plpgsql AS "
            "'BEGIN RETURN false; END'" % PREFIX,
            "CREATE FUNCTION configure_database_for_use_with_jaaql(database %saddressable) RETURNS void LANGUAGE plpgsql SECURITY DEFINER "
            "AS 'BEGIN NULL; END'" % PREFIX,
            "CREATE FUNCTION create_account(enc_username text, is_public boolean = false, attach_as %saddressable = null) RETURNS "
            "%saddressable LANGUAGE plpgsql SECURITY DEFINER AS 'BEGIN RETURN NULL; END'" % (PREFIX, PREFIX),
            # 106fb00, 2023-02, and b4803a7, 2024-02 (02.install_super_user.exceptions.sql)
            "CREATE FUNCTION create_account(username text, attach_as postgres_role = null, already_exists boolean = false, "
            "is_the_anonymous_user boolean = false) RETURNS postgres_role LANGUAGE plpgsql SECURITY DEFINER AS 'BEGIN RETURN NULL; END'",
            "CREATE FUNCTION create_account(username text, attach_as postgres_role = null, already_exists boolean = false, "
            "is_the_anonymous_user boolean = false, allow_already_exists boolean = false) RETURNS postgres_role LANGUAGE plpgsql SECURITY "
            "DEFINER AS 'BEGIN RETURN NULL; END'",
            # As a box made before the image took EXECUTE on new functions from PUBLIC had them
            "GRANT EXECUTE ON FUNCTION create_account(text, postgres_role, boolean, boolean), create_account(text, postgres_role, boolean, "
            "boolean, boolean), create_account(text, boolean, %saddressable), configure_database_for_use_with_jaaql(%saddressable) TO "
            "PUBLIC" % (PREFIX, PREFIX),
            # 3a573bb, 2024-03 to 5.3.37: mark_account_registered and create_account (b13d41b) with these arguments, giving every account
            # registered; 106fb00 to 5.3.37: does_user_own_this_database and configure_database_for_use_with_jaaql without a search path
            "CREATE OR REPLACE FUNCTION mark_account_registered(id postgres_role) RETURNS void AS $$ BEGIN EXECUTE 'GRANT registered TO ' || "
            "quote_ident(mark_account_registered.id); END $$ LANGUAGE plpgsql SECURITY DEFINER",
            "CREATE OR REPLACE FUNCTION does_user_own_this_database(_user name, database object_name) RETURNS boolean AS $$ DECLARE owner "
            "boolean; BEGIN SELECT (datdba::regrole)::text = _user::text INTO owner FROM pg_database WHERE datname = database; RETURN "
            "owner; END $$ LANGUAGE plpgsql")
        self.undo.append("DROP DOMAIN %saddressable CASCADE" % PREFIX)
        self.secured_saying("Another function of JAAQL's own name, create_account(text,postgres_role,boolean,boolean) (",
                            "Another function of JAAQL's own name, configure_database_for_use_with_jaaql(%saddressable) (" % PREFIX)
        with self.connect() as db:
            for function in ["create_account(text, postgres_role, boolean, boolean)", "create_account(text, postgres_role, boolean, boolean, "
                             "boolean)", "create_account(text, boolean, %saddressable)" % PREFIX,
                             "configure_database_for_use_with_jaaql(%saddressable)" % PREFIX,
                             "does_user_own_this_database(name, %saddressable)" % PREFIX]:
                self.assertIsNone(db.execute("SELECT to_regprocedure(%s)", (function,)).fetchone()[0], function)
        for signature, arguments, result in FUNCTIONS__created:
            shape = self.function_shape(signature)
            self.assertEqual(("f", arguments, result), (shape[2], shape[3], shape[4]), signature)
        # mark_account_registered is JAAQL's again: it gives the anonymous account nothing
        with self.connect() as db:
            db.execute("SELECT mark_account_registered(%s)", (self.anonymous,))
        self.assertFalse(self.holds("pg_has_role", self.anonymous, "registered", "MEMBER"))
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))

    # (1) ended_session and securing_state, which are JAAQL's alone: their rights are rows of the one list

    def test_a_grant_chain_on_ended_session_starts_open_and_each_right_taken_has_its_line(self):
        # The reviewer's state: registered given SELECT with the grant option, and passing it on. ended_sessions.sql's plain REVOKE failed
        # with "dependent privileges exist" at every boot, and the box stayed closed until someone ran REVOKE ... CASCADE by hand
        self.run_as_superuser("SET ROLE jaaql", "GRANT SELECT ON ended_session TO registered WITH GRANT OPTION", "SET ROLE registered",
                              "GRANT SELECT ON ended_session TO unconfirmed", "RESET ROLE",
                              # Plain grants by hand, which went without a line: to PUBLIC, to dba, a column to the anonymous account
                              "GRANT DELETE ON ended_session TO PUBLIC", "GRANT INSERT ON ended_session TO dba",
                              "GRANT UPDATE (kept_until) ON ended_session TO {anonymous}", "GRANT SELECT ON securing_state TO dba")
        lines = self.secured_saying(
            "took away: registered may SELECT on ended_session (granted by jaaql): registered loses it [REVOKE SELECT ON TABLE ended_session "
            "FROM registered CASCADE, as jaaql]",
            "registered may DELETE on ended_session through PUBLIC, which every role holds (granted by jaaql): PUBLIC, and so every role, "
            "loses it in database jaaql [REVOKE DELETE ON TABLE ended_session FROM PUBLIC CASCADE, as jaaql]",
            "took away: dba may INSERT on ended_session (granted by jaaql): dba loses it [REVOKE INSERT ON TABLE ended_session FROM dba "
            "CASCADE, as jaaql]",
            "the anonymous account may UPDATE on ended_session.kept_until (granted by jaaql)",
            "took away: dba may SELECT on securing_state (granted by jaaql)")
        self.assertGreaterEqual(len([line for line in lines if "took away:" in line]), 5, lines)
        with self.connect() as db:
            self.assertEqual([], db.execute("SELECT attname FROM pg_attribute WHERE attrelid = 'ended_session'::regclass AND attacl IS NOT "
                                            "NULL").fetchall())
            for table in ["ended_session", "securing_state"]:
                self.assertEqual([], db.execute("SELECT a.grantee::regrole::text, a.privilege_type FROM pg_class c, aclexplode(c.relacl) a WHERE "
                                                "c.oid = %s::regclass AND a.grantee <> c.relowner", (table,)).fetchall(), table)
        for role in ["registered", "unconfirmed", "dba", self.anonymous, self.person]:
            for privilege in ["SELECT", "INSERT", "UPDATE", "DELETE"]:
                self.assertFalse(self.holds("has_table_privilege", role, "ended_session", privilege), (role, privilege))
        # Nothing is left for the next boot
        self.assertEqual([], self.secure())

    # (2) a group role registered is a member of that owns something here keeps its members

    def test_a_group_role_that_owns_something_here_keeps_its_members_and_loses_its_rights_here(self):
        group = PREFIX + "staff"
        self.run_as_superuser("CREATE ROLE %s NOLOGIN" % group, "GRANT %s TO registered" % group,
                              "CREATE TABLE public.%snote (id serial, body text)" % PREFIX, "ALTER TABLE public.%snote OWNER TO %s" % (PREFIX, group),
                              "CREATE SEQUENCE public.%scounter" % PREFIX, "ALTER SEQUENCE public.%scounter OWNER TO %s" % (PREFIX, group),
                              "CREATE FUNCTION public.%splain() RETURNS int LANGUAGE sql AS 'SELECT 1'" % PREFIX,
                              "ALTER FUNCTION public.%splain() OWNER TO %s" % (PREFIX, group),
                              "GRANT INSERT ON remote_procedure TO %s" % group)
        self.undo += ["DROP TABLE IF EXISTS public.%snote" % PREFIX, "DROP SEQUENCE IF EXISTS public.%scounter" % PREFIX,
                      "DROP FUNCTION IF EXISTS public.%splain()" % PREFIX]
        self.assertTrue(self.holds("has_table_privilege", self.person, PREFIX + "note", "INSERT"))
        lines = self.secured_saying(
            "took away: %s, a role registered is a member of, owns table %snote, and so registered has every right on it: handed to jaaql: "
            "%s and its members lose every right on it that came from owning it, here only; %s keeps its members and all it has in every "
            "other database [ALTER TABLE %snote OWNER TO jaaql, as %s]" % (group, PREFIX, group, group, PREFIX, self.user),
            "owns sequence %scounter" % PREFIX, "owns function %splain()" % PREFIX,
            "took away: registered may INSERT on remote_procedure through %s, a role it is a member of (granted by jaaql): %s, and every role "
            "that is a member of it, lose it in database jaaql only" % (group, group))
        self.assertNotIn("REVOKE %s FROM registered" % group, "\n".join(lines))
        # The membership is kept: it is per cluster, and the group's rights in every application database go with it
        self.assertTrue(self.holds("pg_has_role", "registered", group, "MEMBER"))
        self.assertTrue(self.holds("pg_has_role", self.person, group, "MEMBER"))
        with self.connect() as db:
            self.assertEqual([("jaaql",), ("jaaql",), ("jaaql",)], db.execute(
                "SELECT relowner::regrole::text FROM pg_class WHERE relname IN (%s, %s, %s) ORDER BY 1",
                (PREFIX + "note", PREFIX + "counter", PREFIX + "note_id_seq")).fetchall())
        for table in [PREFIX + "note", "remote_procedure"]:
            self.assertFalse(self.holds("has_table_privilege", self.person, table, "INSERT"), table)
        self.assertEqual([], self.secure())

    def test_a_view_or_a_security_definer_function_a_group_role_owns_here_keeps_the_box_closed(self):
        # Each runs with its owner's rights: handed to jaaql, it would act as jaaql, so the administrator looks at it first
        group = PREFIX + "staff"
        self.run_as_superuser("CREATE ROLE %s NOLOGIN" % group, "GRANT %s TO registered" % group,
                              "CREATE VIEW public.%sreport AS SELECT 1 AS one" % PREFIX, "ALTER VIEW public.%sreport OWNER TO %s" % (PREFIX, group),
                              "CREATE FUNCTION public.%sdefiner() RETURNS int LANGUAGE sql SECURITY DEFINER AS 'SELECT 1'" % PREFIX,
                              "ALTER FUNCTION public.%sdefiner() OWNER TO %s" % (PREFIX, group),
                              "CREATE TABLE public.%splain (id int)" % PREFIX, "ALTER TABLE public.%splain OWNER TO %s" % (PREFIX, group))
        self.undo += ["DROP VIEW IF EXISTS public.%sreport" % PREFIX, "DROP FUNCTION IF EXISTS public.%sdefiner()" % PREFIX,
                      "DROP TABLE IF EXISTS public.%splain" % PREFIX]
        with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
            self.secure()
        lines = "\n".join(caught.exception.lines())
        self.assertIn("JAAQL IS CLOSED: %s, a role registered is a member of, owns view %sreport, and so registered has every right on it; it "
                      "runs with its owner's rights (a view, a rule, a security definer function), so securing does not hand it to jaaql by "
                      "itself: check what it does, then hand it to jaaql or drop it. Run as a superuser in database jaaql: ALTER VIEW %sreport "
                      "OWNER TO jaaql;" % (group, PREFIX, PREFIX), lines)
        self.assertIn("owns function %sdefiner()" % PREFIX, lines)
        self.assertIn("securing ran, but 3 rights are still in place in database jaaql: 2 that it does not take away by itself, and 1 it "
                      "takes away by itself once those are gone", str(caught.exception))
        # Nothing was committed: the membership and the table are as they were
        self.assertTrue(self.holds("pg_has_role", "registered", group, "MEMBER"))
        with self.connect() as db:
            self.assertEqual(group, db.execute("SELECT relowner::regrole::text FROM pg_class WHERE relname = %s", (PREFIX + "plain",)).fetchone()[0])
        self.run_as_superuser("DROP VIEW public.%sreport" % PREFIX, "DROP FUNCTION public.%sdefiner()" % PREFIX)
        self.secured_saying("owns table %splain" % PREFIX)

    # (4) a box closed for one right says how many are still in place in all

    def test_a_box_closed_for_one_right_says_how_many_are_still_in_place_in_all(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
        self.run_as_superuser("CREATE TABLE public.%sowned (id int)" % PREFIX, "ALTER TABLE public.%sowned OWNER TO registered" % PREFIX)
        self.undo.append("DROP TABLE IF EXISTS public.%sowned" % PREFIX)
        waiting = len([finding for finding in self.left() if finding.automatic])
        self.assertGreater(waiting, 100)
        with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
            self.secure()
        # Until 5.3.41: "securing ran, but 1 right in database jaaql is left", while the anonymous account was still in registered
        self.assertTrue(str(caught.exception).startswith(
            "securing ran, but %d rights are still in place in database jaaql: 1 that it does not take away by itself, and %d it takes away "
            "by itself once that one is gone (one transaction: nothing is taken until everything can be)" % (waiting + 1, waiting)),
            str(caught.exception))
        self.assertTrue(self.holds("pg_has_role", self.anonymous, "registered", "MEMBER"))
        self.run_as_superuser("ALTER TABLE %sowned OWNER TO jaaql" % PREFIX)
        self.secure()
        self.assertFalse(self.holds("pg_has_role", self.anonymous, "registered", "MEMBER"))

    # (6) another session changing the same rights

    def test_a_securing_that_meets_another_session_changing_the_same_rights_waits_for_it_and_goes_on(self):
        # The review's run after JAAQL's migrations: securing's REVOKE waited behind another session's uncommitted GRANT on the same table,
        # and when that session committed, PostgreSQL refused the REVOKE with "tuple concurrently updated": the box closed. Now the statement
        # is run once more, and what that session granted is taken in the next pass
        self.run_as_superuser("GRANT INSERT ON remote_procedure TO registered")
        granted = threading.Event()

        def other_session():
            with psycopg.connect(self.jaaql_uri) as conn:
                conn.execute("GRANT SELECT ON remote_procedure TO unconfirmed")
                granted.set()
                time.sleep(2)
                conn.commit()
        other = threading.Thread(target=other_session, daemon=True)
        other.start()
        self.assertTrue(granted.wait(10))
        started = time.monotonic()
        self.secured_saying("REVOKE INSERT ON TABLE remote_procedure FROM registered CASCADE, as jaaql",
                            "REVOKE SELECT ON TABLE remote_procedure FROM unconfirmed CASCADE, as jaaql")
        self.assertGreater(time.monotonic() - started, 1.0)
        other.join(10)
        self.assertFalse(self.holds("has_table_privilege", "unconfirmed", "remote_procedure", "SELECT"))

    # What securing does not take away by itself: the box stays closed, and says what to run

    def test_an_object_registered_owns_keeps_the_box_closed_and_is_named_with_its_statement(self):
        self.run_as_superuser("CREATE TABLE public.%sowned (id int)" % PREFIX, "ALTER TABLE public.%sowned OWNER TO registered" % PREFIX)
        self.undo.append("DROP TABLE IF EXISTS public.%sowned" % PREFIX)
        with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
            self.secure()
        lines = "\n".join(caught.exception.lines())
        self.assertIn("JAAQL IS CLOSED: registered owns table %sowned, and so has every right on it. Run as a superuser in database "
                      "jaaql: ALTER TABLE %sowned OWNER TO jaaql;" % (PREFIX, PREFIX), lines)
        self.assertIn("1 right in database jaaql is left", str(caught.exception))
        # What securing took away in that attempt is rolled back with it; the administrator runs the statement and the next attempt opens
        self.run_as_superuser("ALTER TABLE %sowned OWNER TO jaaql" % PREFIX)
        self.secure()

    def test_a_superuser_among_the_peoples_roles_keeps_the_box_closed(self):
        self.run_as_superuser("ALTER ROLE unconfirmed SUPERUSER")
        self.undo.append("ALTER ROLE unconfirmed NOSUPERUSER")
        with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
            self.secure()
        self.assertIn("unconfirmed is a superuser. Run as a superuser in database jaaql: ALTER ROLE unconfirmed NOSUPERUSER;",
                      "\n".join(caught.exception.lines()))

    def test_a_statement_postgresql_refuses_is_named_with_its_message(self):
        # A rule whose one row's statement PostgreSQL refuses: the others would still run, and what is left names the refusal
        rule = ("SELECT 'right', 'registered', 'registered', 'itself', '%sgone', 'INSERT', 'jaaql', 'REVOKE INSERT ON TABLE %sgone FROM "
                "registered CASCADE', true, 2" % (PREFIX, PREFIX))
        with self.connect() as db:
            db.execute("BEGIN")
            taken, left, failures = take_away(db.cursor(), rule)
            db.execute("ROLLBACK")
        self.assertEqual([], taken)
        line = JaaqlDatabaseUnsecured(left, failures).lines()[0]
        self.assertIn("SET ROLE jaaql; REVOKE INSERT ON TABLE %sgone FROM registered CASCADE; RESET ROLE;" % PREFIX, line)
        self.assertIn('PostgreSQL refused it: relation "%sgone" does not exist' % PREFIX, line)

    # One list

    def test_the_read_back_names_exactly_what_securing_takes_away(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
            db.execute("GRANT INSERT ON email_template TO dba WITH GRANT OPTION")
            db.execute("SET ROLE dba")
            db.execute("GRANT INSERT ON email_template TO registered")
            db.execute("RESET ROLE")
        self.undo.append("REVOKE INSERT ON email_template FROM dba CASCADE")
        before = self.left()
        self.assertGreater(len(before), 100)
        with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
            with mock.patch("jaaql.mvc.model.take_away", lambda cursor, rule: take_away(cursor, rule, passes=0)):
                self.secure()
        self.assertEqual(before, caught.exception.left)
        lines = self.secure()
        self.assertEqual(len(before), len([line for line in lines if "took away:" in line]))
        self.assertEqual([], self.left())

    # Database jaaql's guard

    def test_the_jaaql_account_is_served_in_database_jaaql_whichever_role_owns_it(self):
        self.run_as_superuser("ALTER DATABASE jaaql OWNER TO %s" % self.user)
        self.undo.append("ALTER DATABASE jaaql OWNER TO jaaql")
        interface = create_interface(CONFIG, self.address, self.port, "jaaql", "jaaql", JAAQL_PASSWORD)
        try:
            jaaql_database_guard(interface, "jaaql")("jaaql")
            jaaql_database_guard(interface, "dba")("jaaql")
            with self.assertRaises(RequestForbidden) as caught:
                jaaql_database_guard(interface, self.person)("jaaql")
            self.assertEqual(ERR__jaaql_database_refused % self.person, caught.exception.message)
        finally:
            interface.close()
        # And securing still opens the box
        self.secure()

    def test_an_application_whose_data_is_in_database_jaaql_is_refused_to_its_people_saying_why(self):
        interface = create_interface(CONFIG, self.address, self.port, "jaaql", "jaaql", JAAQL_PASSWORD)
        try:
            with self.assertRaises(RequestForbidden) as caught:
                jaaql_database_guard(interface, self.person, application="jaaqlapp")("jaaql")
            self.assertEqual(ERR__application_in_jaaql_database % ("jaaqlapp", self.person), caught.exception.message)
            jaaql_database_guard(interface, "dba", application="jaaqlapp")("jaaql")
        finally:
            interface.close()


if __name__ == "__main__":
    unittest.main()
