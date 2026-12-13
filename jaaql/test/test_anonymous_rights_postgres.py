"""
The database half of holding the anonymous account to the public frames, against a scratch Postgres.

TestUpgradeOfJaaqlDatabase installs JAAQL's own database as install() does (jaaql/scripts 01 to 06, as postgres and as the jaaql role), with
the anonymous account, a person and dba, and then puts it in the state every box of JAAQL 5.3.30 to 5.3.37 is in: the anonymous account a
member of registered (create_account gave every account that role), and registered allowed to write every table of JAAQL's own database and
to run their security definer insert, update and delete (one of which, "remote_procedure.insert", stores a shell command JAAQL runs). What
every boot then runs (JAAQLModel.secure_jaaql_database) must leave the anonymous account in no role but its own and registered unable to change
JAAQL's configuration, keep every person's and dba's membership and jaaql's rights, and change nothing when it runs again. A box installed
with this version never gives the anonymous account registered at all.

TestPublicFrameGrants gives the anonymous account's role, in an application database, exactly the rights its public frames' queries and
procedures need, as grant_public_frames reads them from PostgreSQL's own dependencies, and checks them by acting as that role.

    python -m unittest jaaql.test.test_anonymous_rights_postgres

Runs only when JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database> of a scratch server where no
database jaaql and no role registered, unconfirmed, jaaql or dba exists (the JAAQL image run as plain Postgres, as the suite's runner does);
it creates and drops the databases jaaql and jaaql_test_public_frames and those roles
"""
import os
import threading
import time
import unittest
from os.path import join
from types import SimpleNamespace
from unittest import mock

import psycopg

from jaaql.db.db_interface import DBInterface
from jaaql.db.db_utils import create_interface
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden
from jaaql.mvc import model
from jaaql.mvc.jaaql_database_rights import jaaql_database_guard
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.public_frames import PublicFrames, grant_public_frames
from jaaql.utilities.utils import get_jaaql_root

ENVIRON__test_postgres_uri = "JAAQL_TEST_POSTGRES_URI"
CONFIG = {"DEBUG": {"output_query_exceptions": "false"}, "DATABASE": {"interface": "postgres"}, "SYSTEM": {"logging": False}}
SCRIPTS = join(get_jaaql_root(), "scripts")
CLUSTER_ROLES = ["registered", "unconfirmed", "jaaql", "dba"]
APP_DATABASE = "jaaql_test_public_frames"
ANONYMOUS_ROLE = "jaaql_test_anonymous_role"
JAAQL_PASSWORD = "jaaql-test-password"


# Database jaaql as the image's docker/jaaql.sql makes it at a box's first boot, before JAAQL installs into it
JAAQL_DATABASE_AS_THE_IMAGE_MAKES_IT = ["CREATE SCHEMA IF NOT EXISTS jaaql_extension", "GRANT USAGE ON SCHEMA jaaql_extension TO PUBLIC",
                                        "CREATE EXTENSION IF NOT EXISTS jaaql", "CREATE EXTENSION IF NOT EXISTS plpgsql_check",
                                        "ALTER DEFAULT PRIVILEGES FOR ROLE postgres REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC"]


def cluster_is_clean(admin):
    return not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = ANY(%s)", (CLUSTER_ROLES,)).fetchall()


def make_jaaql_database(admin_uri):
    with psycopg.connect(admin_uri, autocommit=True) as admin:
        admin.execute("DROP DATABASE IF EXISTS jaaql WITH (FORCE)")
        admin.execute("CREATE DATABASE jaaql WITH ENCODING = 'UTF8' TEMPLATE = template0")
    with psycopg.connect(admin_uri.rsplit("/", 1)[0] + "/jaaql", autocommit=True) as db:
        for statement in JAAQL_DATABASE_AS_THE_IMAGE_MAKES_IT:
            db.execute(statement)


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestUpgradeOfJaaqlDatabase(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.admin_uri = os.environ[ENVIRON__test_postgres_uri]
        cls.address, cls.port, _, cls.user, cls.password = DBInterface.fracture_uri(cls.admin_uri)
        cls.jaaql_uri = cls.admin_uri.rsplit("/", 1)[0] + "/jaaql"
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            if not cluster_is_clean(admin):
                raise unittest.SkipTest("the scratch server already has one of the roles " + ", ".join(CLUSTER_ROLES))
            installed = admin.execute("SELECT 1 FROM pg_database WHERE datname = 'jaaql'").fetchall()
        if installed:
            with psycopg.connect(cls.jaaql_uri, autocommit=True) as db:
                if db.execute("SELECT to_regclass('public.account') IS NOT NULL").fetchone()[0]:
                    raise unittest.SkipTest("the scratch server's database jaaql has JAAQL installed in it already")
        make_jaaql_database(cls.admin_uri)
        cls.made = True
        super_interface = create_interface(CONFIG, cls.address, cls.port, "jaaql", cls.user, cls.password)
        conn = super_interface.get_conn()
        for script in ["01.install_domains.generated.sql", "02.install_super_user.exceptions.sql", "03.install_super_user.handwritten.sql"]:
            super_interface.execute_script_file(conn, join(SCRIPTS, script))
        super_interface.execute_query(conn, "SELECT setup_jaaql_role_with_password(%(password)s)", {"password": JAAQL_PASSWORD})
        super_interface.commit(conn)
        super_interface.put_conn(conn)
        jaaql_interface = create_interface(CONFIG, cls.address, cls.port, "jaaql", "jaaql", JAAQL_PASSWORD)
        conn = jaaql_interface.get_conn()
        for script in ["04.install_jaaql_data_structures.generated.sql", "ZZZZ.reset_references.sql",
                       "ZZZZ.generated_functions_views_and_permissions.sql", "05.install_static_data.generated.sql",
                       "06.install_jaaql.exceptions.sql"]:
            jaaql_interface.execute_script_file(conn, join(SCRIPTS, script))
        jaaql_interface.commit(conn)
        jaaql_interface.put_conn(conn)
        cls.super_interface = super_interface
        with cls.connect() as db:
            # The install's own accounts, as install() makes them with this version's create_account: the anonymous account first
            cls.anonymous = db.execute("SELECT create_account('anonymous', 'anonymous', api_key => 'jaaql_public_password')").fetchone()[0]
            cls.anonymous_in_registered_when_made = cls.member(db, cls.anonymous, "registered")
            db.execute("SELECT mark_account_registered(%s)", (cls.anonymous,))
            cls.anonymous_in_registered_when_marked = cls.member(db, cls.anonymous, "registered")
            cls.person = db.execute("SELECT create_account('person@example.com', 'person-sub')").fetchone()[0]
            db.execute("SELECT create_account('dba', 'dba', attach_as => 'dba')")

    @classmethod
    def tearDownClass(cls):
        if not getattr(cls, "made", False):
            return
        try:
            cls.super_interface.close()
        except Exception:
            pass
        # Database jaaql as the image left it, for whatever runs after
        make_jaaql_database(cls.admin_uri)
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            accounts = [role for (role,) in admin.execute(
                "SELECT r.rolname FROM pg_roles r JOIN pg_auth_members m ON m.member = r.oid JOIN pg_roles g ON g.oid = m.roleid "
                "WHERE g.rolname = 'registered' OR r.rolname = %s", (getattr(cls, "anonymous", ""),)).fetchall()]
            for role in sorted(set(accounts) | {"dba", "jaaql", "registered", "unconfirmed"}):
                admin.execute('DROP ROLE IF EXISTS "%s"' % role.replace('"', '""'))

    @classmethod
    def connect(cls):
        return psycopg.connect(cls.jaaql_uri, autocommit=True)

    @staticmethod
    def member(db, role, group):
        return db.execute("SELECT EXISTS (SELECT 1 FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid JOIN pg_roles r ON r.oid = m.member "
                          "WHERE g.rolname = %s AND r.rolname = %s)", (group, role)).fetchone()[0]

    def rights(self, db, role):
        # Every right role holds in database jaaql's schema public, directly or through its roles and PUBLIC
        tables = db.execute("SELECT c.relname, p FROM pg_class c, unnest(array['SELECT', 'INSERT', 'UPDATE', 'DELETE']) p "
                            "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'v') AND has_table_privilege(%s, c.oid, p) "
                            "ORDER BY 1, 2", (role,)).fetchall()
        functions = db.execute("SELECT p.oid::regprocedure::text FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND p.prosecdef "
                               "AND has_function_privilege(%s, p.oid, 'EXECUTE') ORDER BY 1", (role,)).fetchall()
        return tables, [name for (name,) in functions]

    def put_into_the_old_state(self, db):
        # As on a box of 5.3.37 or before: create_account gave the anonymous account registered, and the generated grants are in force
        db.execute('GRANT registered TO "%s"' % self.anonymous)
        db.execute("SET ROLE jaaql")
        with open(join(SCRIPTS, "ZZZZ.generated_functions_views_and_permissions.sql"), encoding="utf-8") as script:
            statements = script.read().split(";")
        for statement in statements:
            statement = "\n".join(line for line in statement.splitlines() if not line.strip().startswith("--")).strip()
            if statement.lower().startswith("grant ") and statement.lower().endswith("to registered"):
                db.execute(statement)
        db.execute("RESET ROLE")

    def secure(self):
        return JAAQLModel.secure_jaaql_database(SimpleNamespace(), self.super_interface)

    def test_a_box_installed_with_this_version_never_gives_the_anonymous_account_registered(self):
        self.assertFalse(self.anonymous_in_registered_when_made)
        self.assertFalse(self.anonymous_in_registered_when_marked)
        with self.connect() as db:
            self.assertTrue(self.member(db, self.person, "registered"))
            self.assertTrue(self.member(db, "dba", "registered"))

    def test_the_upgrade_puts_the_old_state_right(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
            tables, functions = self.rights(db, "registered")
            # The old state: registered may store a command JAAQL runs, point the mail and the sign-in elsewhere, rewrite any account
            self.assertTrue(self.member(db, self.anonymous, "registered"))
            for right in [("remote_procedure", "INSERT"), ("email_dispatcher", "UPDATE"), ("account", "UPDATE"), ("user_registry", "UPDATE"),
                          ("application", "UPDATE"), ("account", "SELECT")]:
                self.assertIn(right, tables)
            for function in ['"remote_procedure.insert"', '"remote_procedure.update"', '"email_dispatcher.update"', '"account.update"',
                             '"user_registry.update"', '"application.update"']:
                self.assertTrue(any(name.startswith(function + "(") for name in functions), function)
            jaaql_before = self.rights(db, "jaaql")
            dba_before = self.rights(db, "dba")

            self.secure()

            self.assertFalse(self.member(db, self.anonymous, "registered"))
            self.assertFalse(self.member(db, self.anonymous, "unconfirmed"))
            self.assertTrue(self.member(db, self.person, "registered"))
            self.assertTrue(self.member(db, "dba", "registered"))
            tables, functions = self.rights(db, "registered")
            self.assertEqual([], [right for right in tables if right[1] != "SELECT"])
            for relation in ["account", "email_dispatcher", "database_user_registry", "user_registry", "identity_provider_service",
                             "document_request", "validated_ip_address", "remote_procedure", "security_event", "application"]:
                self.assertNotIn((relation, "SELECT"), tables)
            self.assertEqual(["configure_database_for_use_with_jaaql(object_name)"], functions)
            self.assertEqual(jaaql_before, self.rights(db, "jaaql"))
            # dba's own rights came through registered only, as a person's: what JAAQL writes for the deploy it writes as jaaql
            self.assertEqual(self.rights(db, "registered"), self.rights(db, "dba"))
            self.assertNotEqual(dba_before, self.rights(db, "dba"))
            # The anonymous account's own role has nothing left in database jaaql but what PUBLIC has
            self.assertEqual(["configure_database_for_use_with_jaaql(object_name)"], self.rights(db, self.anonymous)[1])
            self.assertEqual([], [right for right in self.rights(db, self.anonymous)[0] if right[1] != "SELECT"])

    def test_running_it_again_changes_nothing(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
            self.secure()
            once = (self.rights(db, "registered"), self.rights(db, "jaaql"), self.member(db, self.anonymous, "registered"),
                    db.execute("SELECT relacl::text FROM pg_class WHERE relname = 'remote_procedure'").fetchone())
            self.secure()
            twice = (self.rights(db, "registered"), self.rights(db, "jaaql"), self.member(db, self.anonymous, "registered"),
                     db.execute("SELECT relacl::text FROM pg_class WHERE relname = 'remote_procedure'").fetchone())
            self.assertEqual(once, twice)

    def test_securing_that_leaves_the_database_open_raises_and_commits_nothing(self):
        # What securing leaves is read back from the catalogs before it commits: here a script that takes nothing away
        with self.connect() as db:
            self.put_into_the_old_state(db)
            with mock.patch.object(model, "FILE__secure_jaaql_rights", "02.install_super_user.exceptions.sql"):
                with self.assertRaises(Exception) as caught:
                    self.secure()
            self.assertIn("still show the anonymous account in 1 of registered and unconfirmed", str(caught.exception))
            self.assertTrue(self.member(db, self.anonymous, "registered"))
            self.assertEqual((0, 0, 0), self.secure())
            self.assertFalse(self.member(db, self.anonymous, "registered"))

    def test_a_session_holding_a_table_fails_the_securing_instead_of_holding_up_the_boot(self):
        # PostgreSQL 18 makes a GRANT or REVOKE wait for any open transaction that has read the table: with lock_timeout the attempt fails,
        # is logged and tried again, where the boot used to wait in the gunicorn master with nothing in the log
        with self.connect() as db:
            self.put_into_the_old_state(db)
        holder = psycopg.connect(self.jaaql_uri)
        holder.execute("SELECT count(*) FROM remote_procedure")
        holder.execute("GRANT SELECT ON remote_procedure TO registered")
        outcome = {}

        def secure():
            started = time.monotonic()
            try:
                self.secure()
                outcome["result"] = "secured"
            except Exception as ex:
                outcome["result"] = str(ex)
            outcome["seconds"] = time.monotonic() - started

        with mock.patch.object(model, "SECURE__lock_timeout", "1s"):
            securing = threading.Thread(target=secure)
            securing.start()
            securing.join(20)
        holder.rollback()
        holder.close()
        securing.join(30)
        self.assertIn("lock timeout", outcome.get("result", ""))
        self.assertLess(outcome["seconds"], 15)
        self.assertEqual((0, 0, 0), self.secure())

    def test_a_write_given_to_every_role_through_public_is_taken_away_too(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
            db.execute("SET ROLE jaaql")
            db.execute("GRANT INSERT ON remote_procedure TO PUBLIC")
            db.execute("GRANT SELECT ON email_dispatcher TO PUBLIC")
            db.execute("RESET ROLE")
            self.assertEqual((0, 0, 0), self.secure())
            for right in [("remote_procedure", "INSERT"), ("email_dispatcher", "SELECT")]:
                self.assertFalse(db.execute("SELECT has_table_privilege(%s, %s, %s)", (self.person,) + right).fetchone()[0], right)

    def test_database_jaaql_runs_queries_only_for_jaaql_a_superuser_and_dba(self):
        interface = create_interface(CONFIG, self.address, self.port, "jaaql", "jaaql", JAAQL_PASSWORD)
        try:
            for account in [self.person, self.anonymous]:
                with self.subTest(account=account):
                    with self.assertRaises(RequestForbidden):
                        jaaql_database_guard(interface, account)("jaaql")
            for account in ["jaaql", "dba", self.user]:
                with self.subTest(account=account):
                    jaaql_database_guard(interface, account)("jaaql")
        finally:
            interface.close()

    def test_a_box_where_the_anonymous_account_already_left_registered_is_left_so(self):
        # Five boxes had registered revoked from the anonymous account by hand before this version
        with self.connect() as db:
            self.put_into_the_old_state(db)
            db.execute('REVOKE registered FROM "%s"' % self.anonymous)
            self.secure()
            self.assertFalse(self.member(db, self.anonymous, "registered"))
            self.assertEqual([], [right for right in self.rights(db, "registered")[0] if right[1] != "SELECT"])


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestPublicFrameGrants(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.admin_uri = os.environ[ENVIRON__test_postgres_uri]
        cls.app_uri = cls.admin_uri.rsplit("/", 1)[0] + "/" + APP_DATABASE
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            cls.made_registered = not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = 'registered'").fetchall()
            if cls.made_registered:
                admin.execute("CREATE ROLE registered")
            admin.execute("DROP DATABASE IF EXISTS " + APP_DATABASE + " WITH (FORCE)")
            admin.execute("DROP ROLE IF EXISTS " + ANONYMOUS_ROLE)
            admin.execute("CREATE ROLE " + ANONYMOUS_ROLE)
            admin.execute("CREATE DATABASE " + APP_DATABASE)
        with psycopg.connect(cls.app_uri, autocommit=True) as db:
            db.execute("""
                CREATE TABLE product (name text, price numeric, on_sale boolean);
                CREATE TABLE person (email text, phone text);
                CREATE TABLE site (title text);
                CREATE FUNCTION price_band(price numeric) RETURNS text LANGUAGE sql AS $$ SELECT CASE WHEN price < 10 THEN 'low' ELSE 'high' END $$;
                REVOKE EXECUTE ON FUNCTION price_band(numeric) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION price_band(numeric) TO registered;
                CREATE VIEW on_sale_product AS SELECT name, price, price_band(price) AS band FROM product WHERE on_sale;
                CREATE FUNCTION "demo.insert"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 1 $$;
                CREATE FUNCTION "person.update"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 2 $$;
                REVOKE EXECUTE ON FUNCTION "demo.insert"(text), "person.update"(text) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION "demo.insert"(text), "person.update"(text) TO registered;
                GRANT SELECT ON product, person, site, on_sale_product TO registered;
                INSERT INTO product VALUES ('pen', 2, true), ('ink', 30, false);
                INSERT INTO person VALUES ('someone@example.com', '0123');
                INSERT INTO site VALUES ('Shop');
            """)
            db.execute("GRANT SELECT ON person TO " + ANONYMOUS_ROLE)
        cls.frames = PublicFrames({"application": "app", "public": {"files": ["index.frame.ts"], "procedures": ["demo.insert"]}, "queries": {
            "index.frame.ts": ["SELECT name, band\nFROM on_sale_product -- what is on sale\nWHERE price < :most::numeric",
                               "SELECT title FROM site WHERE title <> #'hidden' AND length(title) > #shortest",
                               "INSERT INTO site VALUES (:title)"],
            "person__edit.frame.ts": ["SELECT email FROM person"]}})

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + APP_DATABASE + " WITH (FORCE)")
            admin.execute("DROP ROLE IF EXISTS " + ANONYMOUS_ROLE)
            if cls.made_registered:
                admin.execute("DROP ROLE IF EXISTS registered")

    def grant(self):
        lines = []
        with psycopg.connect(self.app_uri) as db:
            with db.cursor() as cursor:
                granted = grant_public_frames(cursor, ANONYMOUS_ROLE, self.frames, log=lines.append)
            db.commit()
        return granted, lines

    def as_anonymous(self, sql):
        with psycopg.connect(self.app_uri) as db:
            db.execute("SET ROLE " + ANONYMOUS_ROLE)
            try:
                return db.execute(sql).fetchall()
            except psycopg.errors.InsufficientPrivilege as ex:
                return "refused: " + str(ex).splitlines()[0]

    def test_the_anonymous_account_reads_and_calls_exactly_what_its_public_frames_use(self):
        granted, lines = self.grant()
        self.assertEqual({"relations": 2, "functions": 2, "failed": 1, "skipped": False}, granted)
        self.assertEqual(1, len(lines), lines)
        self.assertEqual([("pen", "low")], self.as_anonymous("SELECT name, band FROM on_sale_product WHERE price < 10"))
        self.assertEqual([("Shop",)], self.as_anonymous("SELECT title FROM site"))
        self.assertEqual([(1,)], self.as_anonymous("SELECT \"demo.insert\"('a@b.c')"))
        for refused in ["SELECT * FROM product", "SELECT email FROM person", "SELECT \"person.update\"('a@b.c')", "SELECT price_band(1)"]:
            with self.subTest(refused=refused):
                result = self.as_anonymous(refused)
                if refused == "SELECT price_band(1)":
                    # A function a public frame's view calls may be called: the view runs it with the reader's rights
                    self.assertEqual([("low",)], result)
                else:
                    self.assertTrue(str(result).startswith("refused: permission denied"), result)

    def test_granting_again_changes_nothing(self):
        self.grant()
        def acl():
            with psycopg.connect(self.app_uri) as db:
                return db.execute("SELECT string_agg(relname || '=' || coalesce(relacl::text, ''), ' ' ORDER BY relname) FROM pg_class "
                                  "WHERE relnamespace = 'public'::regnamespace").fetchone()
        once = acl()
        self.grant()
        self.assertEqual(once, acl())

    def test_without_public_frames_the_anonymous_account_reads_nothing(self):
        with psycopg.connect(self.app_uri) as db:
            with db.cursor() as cursor:
                granted = grant_public_frames(cursor, ANONYMOUS_ROLE, PublicFrames({"queries": {}}), log=lambda line: None)
            db.commit()
        self.assertEqual({"relations": 0, "functions": 0, "failed": 0, "skipped": False}, granted)
        for refused in ["SELECT title FROM site", "SELECT name FROM on_sale_product", "SELECT \"demo.insert\"('a')", "SELECT email FROM person"]:
            with self.subTest(refused=refused):
                self.assertTrue(str(self.as_anonymous(refused)).startswith("refused: permission denied"))
        self.grant()


if __name__ == "__main__":
    unittest.main()
