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
import contextlib
import io
import json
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
from jaaql.mvc.jaaql_database_rights import jaaql_database_guard, take_away, JaaqlDatabaseUnsecured
from jaaql.mvc.model import JAAQLModel, audit_trail_install_function
from jaaql.mvc.base_model import BaseJAAQLModel
from jaaql.mvc.controller import JAAQLController
from jaaql.constants import VAULT_KEY__super_db_credentials, VAULT_KEY__db_crypt_key, VAULT_KEY__db_repeatable_salt, USERNAME__jaaql, \
    USERNAME__super_db
from jaaql.utilities import crypt_utils
from jaaql.documentation import documentation_internal, documentation_public, documentation_shared
from jaaql.openapi.swagger_documentation import SwaggerDocumentation, SwaggerFlatResponse, RESPONSE__200_ok
from jaaql.test.test_slow_queries import StubModel, SUPER_KEY, CRYPT_KEY
from monitor.main import HEADER__security_bypass, HEADER__security_bypass_jaaql, HEADER__security_specify_user
from jaaql.mvc.public_frames import PublicFrames, grant_public_frames
from jaaql.utilities.utils import get_jaaql_root

ENVIRON__test_postgres_uri = "JAAQL_TEST_POSTGRES_URI"
CONFIG = {"DEBUG": {"output_query_exceptions": "false"}, "DATABASE": {"interface": "postgres"}, "SYSTEM": {"logging": False}}
SCRIPTS = join(get_jaaql_root(), "scripts")
CLUSTER_ROLES = ["registered", "unconfirmed", "jaaql", "dba"]
APP_DATABASE = "jaaql_test_public_frames"
ANONYMOUS_ROLE = "jaaql_test_anonymous_role"
HELPER_ROLE = "jaaql_test_helper_role"
JAAQL_PASSWORD = "jaaql-test-password"
OWNED_DATABASE = "jaaql_test_owned_by_dba"
OTHERS_DATABASE = "jaaql_test_owned_by_postgres"
HTTP_SITE_DATABASE = "jaaql_test_http_site"
HTTP_OTHER_DATABASE = "jaaql_test_http_other"
SITE_DATABASE = "jaaql_test_site"
OTHER_SITE_DATABASE = "jaaql_test_other_site"
MISSING_DATABASE = "jaaql_test_aa_gone"
CONFIGURED_DATABASES = [OWNED_DATABASE, OTHERS_DATABASE, SITE_DATABASE, OTHER_SITE_DATABASE, HTTP_SITE_DATABASE, HTTP_OTHER_DATABASE]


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


class PostgresRoutesModel(StubModel):
    """
    StubModel, with the real JAAQLModel methods of the routes that check who may configure an application or create accounts, and write as
    jaaql, and a site with one compiled query
    """
    require_account_rights = JAAQLModel.require_account_rights
    require_configuration_rights = JAAQLModel.require_configuration_rights
    set_procedures = JAAQLModel.set_procedures
    attach_dispatcher_credentials = JAAQLModel.attach_dispatcher_credentials
    create_account_with_potential_api_key = JAAQLModel.create_account_with_potential_api_key
    shallow_federate_batch_potential_with_api_key = JAAQLModel.shallow_federate_batch_potential_with_api_key
    get_vault_repeatable_salt = BaseJAAQLModel.get_vault_repeatable_salt
    get_repeatable_salt = BaseJAAQLModel.get_repeatable_salt
    _application_function_guard = JAAQLModel._application_function_guard
    _super_interface = JAAQLModel._super_interface

    def __init__(self, vault, lookup, accounts):
        super().__init__(vault=vault)
        self.jaaql_lookup_connection = lookup
        self.accounts = accounts
        self.query_caches = {"application": "httpsite", "queries": {"index.frame.ts": ["SELECT 1 AS one"]}}
        self.db_cache = 1

    def get_bypass_user(self, username, ip_address):
        return self.accounts[username], None


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class JaaqlDatabaseCase(unittest.TestCase):
    """
    JAAQL's own database installed as install() installs it, with the anonymous account, a person and dba, and removed again afterwards: the
    base of TestUpgradeOfJaaqlDatabase and of the states of test_jaaql_database_securing_postgres
    """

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
        for script in ["01.install_domains.generated.sql", "02.install_super_user.exceptions.sql", "03.install_super_user.handwritten.sql",
                       "configure_database_for_use_with_jaaql.sql"]:
            super_interface.execute_script_file(conn, join(SCRIPTS, script))
        super_interface.execute_query(conn, audit_trail_install_function())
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
            for database in CONFIGURED_DATABASES:
                admin.execute("DROP DATABASE IF EXISTS " + database + " WITH (FORCE)")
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
        # What securing changed, as the lines it logs; raises when it leaves the database unsecured
        return JAAQLModel.secure_jaaql_database(SimpleNamespace(), self.super_interface)

    def configure(self, caller, database, cast=""):
        # configure_database_for_use_with_jaaql as JAAQL runs a request, the session authorized as the caller's role. cast names the type of
        # the database's name, as the deploy's call does not, where another function of that name is there too
        with psycopg.connect(self.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + database + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + database + " OWNER " + ("dba" if database == OWNED_DATABASE else "postgres"))
        with self.connect() as db:
            db.execute('SET SESSION AUTHORIZATION "%s"' % caller.replace('"', '""'))
            try:
                db.execute("SELECT configure_database_for_use_with_jaaql(%s" + cast + ")", (database,))
                return "configured"
            except psycopg.Error as ex:
                return str(ex).splitlines()[0]

    def configured(self, database):
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + database, autocommit=True) as db:
            return db.execute("SELECT to_regnamespace('jaaql_extension') IS NOT NULL, to_regnamespace('federation') IS NOT NULL, "
                              "has_database_privilege('public', current_database(), 'TEMPORARY'), "
                              "has_database_privilege('dba', current_database(), 'TEMPORARY')").fetchone()


class TestUpgradeOfJaaqlDatabase(JaaqlDatabaseCase):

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
            self.assertEqual([], functions)
            self.assertEqual(jaaql_before, self.rights(db, "jaaql"))
            # dba's own rights came through registered only, as a person's: what JAAQL writes for the deploy it writes as jaaql
            self.assertEqual(self.rights(db, "registered")[0], self.rights(db, "dba")[0])
            self.assertEqual(["configure_database_for_use_with_jaaql(object_name)"], self.rights(db, "dba")[1])
            self.assertNotEqual(dba_before, self.rights(db, "dba"))
            # The anonymous account's own role has nothing left in database jaaql but what PUBLIC has
            self.assertEqual([], self.rights(db, self.anonymous)[1])
            self.assertEqual([], [right for right in self.rights(db, self.anonymous)[0] if right[1] != "SELECT"])

    def test_whose_a_rendered_document_is_is_added_by_securing_and_no_person_reads_or_writes_it(self):
        # document_request.requested_by (jaaql/scripts/document_requests.sql), on a box of 5.3.39 or before as on a new one: made where it is
        # missing, once, and kept from registered, unconfirmed and the anonymous account as the rest of the row, also a column right on it
        with self.connect() as db:
            db.execute("ALTER TABLE document_request DROP COLUMN IF EXISTS requested_by")
            self.secure()
            column = lambda: db.execute("SELECT attname, format_type(atttypid, atttypmod), attnotnull FROM pg_attribute WHERE attrelid = "
                                        "'document_request'::regclass AND attname = 'requested_by' AND NOT attisdropped").fetchall()
            self.assertEqual([("requested_by", "postgres_role", False)], column())
            db.execute("SET ROLE jaaql")
            db.execute("GRANT SELECT (requested_by), UPDATE (requested_by) ON document_request TO registered")
            db.execute('GRANT SELECT (requested_by, uuid) ON document_request TO "%s"' % self.anonymous)
            db.execute("GRANT INSERT (requested_by) ON document_request TO unconfirmed")
            db.execute("RESET ROLE")
            text = "\n".join(self.secure())
            for statement in ("REVOKE SELECT (requested_by) ON TABLE document_request FROM registered CASCADE",
                              "REVOKE UPDATE (requested_by) ON TABLE document_request FROM registered CASCADE",
                              "REVOKE INSERT (requested_by) ON TABLE document_request FROM unconfirmed CASCADE",
                              "REVOKE SELECT (requested_by) ON TABLE document_request FROM "):
                self.assertIn(statement, text)
            for role in ("registered", "unconfirmed", self.anonymous, self.person):
                for privilege in ("SELECT", "INSERT", "UPDATE", "REFERENCES"):
                    self.assertFalse(db.execute("SELECT has_column_privilege(%s, 'document_request', 'requested_by', %s)",
                                                (role, privilege)).fetchone()[0], (role, privilege))
            self.assertEqual([("requested_by", "postgres_role", False)], column())
            self.assertEqual([], self.secure())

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
        # What securing leaves is read back from the catalogs before it commits: here securing that runs none of its statements
        with self.connect() as db:
            self.put_into_the_old_state(db)
            with mock.patch.object(model, "take_away", lambda cursor, rule: take_away(cursor, rule, passes=0)):
                with self.assertRaises(JaaqlDatabaseUnsecured) as caught:
                    self.secure()
            self.assertIn("rights are still in place in database jaaql", str(caught.exception))
            self.assertTrue(any("the anonymous account is a member of registered (granted by %s)" % self.user in line
                                for line in caught.exception.lines()), caught.exception.lines())
            self.assertTrue(self.member(db, self.anonymous, "registered"))
            self.secure()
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
        self.secure()

    def test_a_write_given_to_every_role_through_public_is_taken_away_too(self):
        with self.connect() as db:
            self.put_into_the_old_state(db)
            db.execute("SET ROLE jaaql")
            db.execute("GRANT INSERT ON remote_procedure TO PUBLIC")
            db.execute("GRANT SELECT ON email_dispatcher TO PUBLIC")
            db.execute("RESET ROLE")
            self.secure()
            for right in [("remote_procedure", "INSERT"), ("email_dispatcher", "SELECT")]:
                self.assertFalse(db.execute("SELECT has_table_privilege(%s, %s, %s)", (self.person,) + right).fetchone()[0], right)

    def test_configure_database_sets_up_a_database_the_deploys_dba_owns(self):
        # Its real job: create_application_database.jqli runs it as @dba for the database dba has just made
        self.secure()
        self.assertEqual("configured", self.configure("dba", OWNED_DATABASE))
        self.assertEqual((True, True, False, True), self.configured(OWNED_DATABASE))
        # Again, as a deploy that runs it twice does
        with self.connect() as db:
            db.execute("SET SESSION AUTHORIZATION dba")
            db.execute("SELECT configure_database_for_use_with_jaaql(%s)", (OWNED_DATABASE,))

    def test_configure_database_refuses_a_database_its_caller_does_not_own_with_its_own_error(self):
        # It raised "column sqlerrm does not exist"
        self.assertEqual("You do not own the database %s, so you cannot set it up for JAAQL" % OTHERS_DATABASE,
                         self.configure("dba", OTHERS_DATABASE))
        self.assertEqual((False, False, True, True), self.configured(OTHERS_DATABASE)[:2] + (True, True))

    def test_configure_database_is_executed_only_by_dba_and_runs_on_its_own_search_path(self):
        self.secure()
        for caller in [self.person, self.anonymous]:
            with self.subTest(caller=caller):
                self.assertEqual("permission denied for function configure_database_for_use_with_jaaql", self.configure(caller, OTHERS_DATABASE))
        with self.connect() as db:
            rows = db.execute("SELECT p.proname, p.prosecdef, p.proconfig, coalesce(p.proacl::text, '') FROM pg_proc p WHERE p.proname IN "
                              "('configure_database_for_use_with_jaaql', 'does_user_own_this_database') ORDER BY 1").fetchall()
            source = db.execute("SELECT prosrc FROM pg_proc WHERE proname = 'configure_database_for_use_with_jaaql'").fetchone()[0]
            temporary = db.execute("SELECT has_database_privilege('public', 'jaaql', 'TEMPORARY'), has_database_privilege('jaaql', 'jaaql', "
                                   "'TEMPORARY')").fetchone()
        self.assertEqual(["search_path=pg_catalog, public, pg_temp"], rows[0][2])
        self.assertTrue(rows[0][1])
        with self.connect() as db:
            self.assertEqual(["dba", "postgres"], sorted(db.execute("SELECT array_agg(CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE "
                                                                    "a.grantee::regrole::text END) FROM pg_proc p CROSS JOIN LATERAL "
                                                                    "aclexplode(p.proacl) a WHERE p.proname = "
                                                                    "'configure_database_for_use_with_jaaql'").fetchone()[0]))
        self.assertEqual(["search_path=pg_catalog, public, pg_temp"], rows[1][2])
        for call in ["dblink_exec(", "quote_ident(", "audit_trail_install_script(", "does_user_own_this_database(", "replace("]:
            self.assertEqual(source.count(call), source.count("public." + call) + source.count("pg_catalog." + call), call)
        # dblink is given the database in one connection string, made once, the name single-quoted with a backslash and a single quote in
        # it escaped by a backslash, as libpq reads a value (it was 'dbname=' || database)
        with open(join(SCRIPTS, "configure_database_for_use_with_jaaql.sql"), encoding="utf-8") as f:
            declared = [line.strip() for line in f if line.strip().startswith("connection_string text := ")]
        self.assertEqual([r"connection_string text := 'dbname=''' || pg_catalog.replace(pg_catalog.replace(database, E'\\', E'\\\\'), "
                          r"E'\'', E'\\\'') || '''';"], declared)
        self.assertIn(declared[0], source)
        self.assertNotIn("'dbname=' ||", source)
        self.assertEqual(23, source.count("public.dblink_exec(connection_string, "))
        self.assertEqual(source.count("dblink_exec("), source.count("public.dblink_exec(connection_string, "))
        # PUBLIC may no longer create temporary objects in database jaaql; its owner, jaaql, still may
        self.assertEqual((False, True), temporary)

    def site(self, caches):
        # JAAQLModel.apply_public_frames with this queries.json loaded, against the real database jaaql and the sites' databases
        stub = SimpleNamespace(query_caches=caches)
        stub._super_interface = lambda database: create_interface(CONFIG, self.address, self.port, database, self.user, self.password)
        stub._apply_public_frames_in = lambda *args: JAAQLModel._apply_public_frames_in(stub, *args)
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed), contextlib.redirect_stderr(io.StringIO()):
            JAAQLModel.apply_public_frames(stub)
        return printed.getvalue()

    def anonymous_may(self, database, check, *arguments):
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + database, autocommit=True) as db:
            return db.execute("SELECT " + check + "(%s" + ", %s" * len(arguments) + ")", (self.anonymous,) + arguments).fetchone()[0]

    def test_the_anonymous_account_gets_its_public_frames_e_mail_and_sign_up_in_each_database_of_the_site_and_nothing_elsewhere(self):
        with psycopg.connect(self.admin_uri, autocommit=True) as admin:
            for database in [SITE_DATABASE, OTHER_SITE_DATABASE]:
                admin.execute("DROP DATABASE IF EXISTS " + database + " WITH (FORCE)")
                admin.execute("CREATE DATABASE " + database)
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + SITE_DATABASE, autocommit=True) as db:
            db.execute("""
                CREATE TABLE notice (title text); CREATE TABLE contact (id int, message text); CREATE TABLE staff_note (body text);
                CREATE VIEW contact_mail AS SELECT id, message FROM contact;
                CREATE FUNCTION "notice.insert"(title text) RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;
                CREATE FUNCTION "signup.request"(email text) RETURNS int LANGUAGE sql AS $$ SELECT 2 $$;
                CREATE FUNCTION "signup.reset"(email text) RETURNS int LANGUAGE sql AS $$ SELECT 3 $$;
                CREATE FUNCTION "staff.make"(email text) RETURNS int LANGUAGE sql AS $$ SELECT 4 $$;
                REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
                GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA public TO registered;
                GRANT SELECT ON notice, contact_mail, staff_note TO registered;
            """)
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + OTHER_SITE_DATABASE, autocommit=True) as db:
            db.execute("CREATE TABLE ledger (amount int)")
            db.execute('GRANT SELECT ON ledger TO "%s"' % self.anonymous)
        with self.connect() as db:
            db.execute("SET ROLE jaaql")
            db.execute("DELETE FROM application WHERE name IN ('site', 'other')")
            db.execute("INSERT INTO application (name, base_url) VALUES ('site', 'http://site'), ('other', 'http://other')")
            # The site's second schema is a database that no longer exists, which sorts first
            db.execute("INSERT INTO application_schema (application, name, database) VALUES ('site', 'default', %s), ('site', 'gone', %s), "
                       "('other', 'default', %s)", (SITE_DATABASE, MISSING_DATABASE, OTHER_SITE_DATABASE))
            db.execute("UPDATE application SET default_schema = 'default', is_live = true WHERE name IN ('site', 'other')")
            db.execute("INSERT INTO email_dispatcher (application, name, display_name) VALUES ('site', 'mail', 'Site')")
            db.execute("INSERT INTO email_template (application, dispatcher, name, content_url, data_view, can_be_sent_anonymously) VALUES "
                       "('site', 'mail', 'contact', 'contact', 'contact_mail', true), ('site', 'mail', 'staff', 'staff', 'staff_note', false)")
            db.execute("INSERT INTO security_event (application, name, type, database_procedure) VALUES ('site', 'sign_up', 'C', 'signup.request'), "
                       "('site', 'sign_up', 'R', 'signup.reset'), ('site', 'staff', 'C', 'staff.make')")
            db.execute("RESET ROLE")
        queries = {"index.frame.ts": ["SELECT title FROM notice"], "staff.frame.ts": ["SELECT body FROM staff_note"]}
        public = {"files": ["index.frame.ts"], "procedures": ["notice.insert"],
                  "security_events": [{"name": "sign_up", "type": "C"}, {"name": "sign_up", "type": "R"}]}
        printed = self.site({"application": "site", "queries": queries, "public": public})
        self.assertIn("database %s could not be reached" % MISSING_DATABASE, printed)
        self.assertIn("in database %s the anonymous account may read 2 relations and execute 2 functions" % SITE_DATABASE, printed)
        self.assertTrue(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "notice", "SELECT"))
        self.assertTrue(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "contact_mail", "SELECT"))
        self.assertTrue(self.anonymous_may(SITE_DATABASE, "has_function_privilege", '"notice.insert"(text)', "EXECUTE"))
        self.assertTrue(self.anonymous_may(SITE_DATABASE, "has_function_privilege", '"signup.request"(text)', "EXECUTE"))
        for function in ['"signup.reset"(text)', '"staff.make"(text)']:
            self.assertFalse(self.anonymous_may(SITE_DATABASE, "has_function_privilege", function, "EXECUTE"), function)
        self.assertFalse(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "staff_note", "SELECT"))
        # In the database of an application whose queries.json is not loaded the account keeps nothing of its own
        self.assertFalse(self.anonymous_may(OTHER_SITE_DATABASE, "has_table_privilege", "ledger", "SELECT"))

        # Built by a BATON that does not say: no public frame, but the anonymous templates are JAAQL's own configuration
        printed = self.site({"application": "site", "queries": queries})
        self.assertIn("does not say which frames are public, as the site was built by a BATON older than 1.20.48", printed)
        self.assertFalse(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "notice", "SELECT"))
        self.assertFalse(self.anonymous_may(SITE_DATABASE, "has_function_privilege", '"signup.request"(text)', "EXECUTE"))
        self.assertTrue(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "contact_mail", "SELECT"))

        # No queries.json at all (a boot without one): nothing anywhere
        printed = self.site({})
        self.assertIn("no queries.json is loaded", printed)
        self.assertFalse(self.anonymous_may(SITE_DATABASE, "has_table_privilege", "contact_mail", "SELECT"))

    def routes(self):
        # JAAQL's routes through its controller, on the real database jaaql and a site's database, each request as the account the box's
        # bypass names (with-user), as a person's session, the deploy's dba, jaaql and the superuser are served
        with psycopg.connect(self.admin_uri, autocommit=True) as admin:
            for database in [HTTP_SITE_DATABASE, HTTP_OTHER_DATABASE]:
                admin.execute("DROP DATABASE IF EXISTS " + database + " WITH (FORCE)")
                admin.execute("CREATE DATABASE " + database + " OWNER dba")
        self.secure()
        for database in [HTTP_SITE_DATABASE, HTTP_OTHER_DATABASE]:
            with self.connect() as db:
                # As the deploy sets an application's database up
                db.execute("SET SESSION AUTHORIZATION dba")
                db.execute("SELECT configure_database_for_use_with_jaaql(%s)", (database,))
        with self.connect() as db:
            db.execute("SET ROLE jaaql")
            db.execute("DELETE FROM application WHERE name IN ('httpsite', 'jaaqlapp')")
            db.execute("INSERT INTO application (name, base_url) VALUES ('httpsite', 'http://site'), ('jaaqlapp', 'http://jaaqlapp')")
            db.execute("INSERT INTO application_schema (application, name, database) VALUES ('httpsite', 'default', %s), "
                       "('jaaqlapp', 'default', 'jaaql')", (HTTP_SITE_DATABASE,))
            db.execute("UPDATE application SET default_schema = 'default', is_live = true WHERE name IN ('httpsite', 'jaaqlapp')")
            db.execute("INSERT INTO email_dispatcher (application, name, display_name, url) VALUES ('httpsite', 'mail', 'Site', 'kept.example')")
            db.execute("RESET ROLE")
        vault = {VAULT_KEY__super_db_credentials: self.admin_uri.rsplit("/", 1)[0] + "/", VAULT_KEY__db_crypt_key: CRYPT_KEY.decode(),
                 VAULT_KEY__db_repeatable_salt: crypt_utils.fetch_random_readable_salt().decode()}
        accounts = {"person": self.person, "dba": "dba", USERNAME__jaaql: "jaaql", USERNAME__super_db: self.user}
        lookup = create_interface(CONFIG, self.address, self.port, "jaaql", "jaaql", JAAQL_PASSWORD)
        stub = PostgresRoutesModel(SimpleNamespace(get_obj=vault.get, has_obj=lambda key: key in vault), lookup, accounts)
        controller = JAAQLController(stub, True, "http+unix://%2Ftmp%2Fjaaql.sock")
        controller.create_app()
        client = controller.app.test_client()
        quiet = contextlib.ExitStack()
        quiet.enter_context(contextlib.redirect_stdout(io.StringIO()))
        quiet.enter_context(contextlib.redirect_stderr(io.StringIO()))
        quiet.enter_context(mock.patch.object(model, "is_federation_procedure", return_value=False))
        # As create_app's produce_all_documentation leaves them at boot: a method that declares no 200 answers 200 OK
        for module in (documentation_internal, documentation_public, documentation_shared):
            for documentation in [value for value in vars(module).values() if isinstance(value, SwaggerDocumentation)]:
                for method in documentation.methods:
                    if not any(response.code == 200 for response in method.responses):
                        quiet.enter_context(mock.patch.object(method, "responses", method.responses + [SwaggerFlatResponse(RESPONSE__200_ok)]))
        self.addCleanup(quiet.close)
        self.addCleanup(lookup.close)

        def send(account, route, body):
            headers = {HEADER__security_bypass: SUPER_KEY}
            if account not in (USERNAME__super_db, USERNAME__jaaql):
                headers[HEADER__security_specify_user] = account
            elif account == USERNAME__jaaql:
                headers = {HEADER__security_bypass_jaaql: stub.local_jaaql_access_key}
            return client.post(route, json=body, headers=headers)
        send.model = stub
        return send

    def counts(self):
        # Every row of every table of database jaaql, counted, and the dispatcher's address
        with self.connect() as db:
            tables = [name for (name,) in db.execute("SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND "
                                                     "c.relkind = 'r' ORDER BY 1").fetchall()]
            return {table: db.execute('SELECT count(*) FROM "%s"' % table).fetchone()[0] for table in tables}, \
                db.execute("SELECT url FROM email_dispatcher WHERE application = 'httpsite'").fetchone()

    def test_a_signed_in_person_is_refused_jaaqls_own_configuration_and_database_and_the_deploy_and_jaaql_are_served(self):
        send = self.routes()
        before = self.counts()
        procedures = {"application": "httpsite", "procs": [{"name": "probe", "command": "true", "access": "P", "cron": None}]}
        dispatcher = {"application": "httpsite", "name": "mail", "url": "elsewhere.example", "port": 25, "username": "u", "password": "p"}
        account = {"username": "made-by-the-test@example.test", "password": None}
        for route, body in [("/procedures", procedures), ("/internal/dispatchers", dispatcher), ("/accounts", account),
                            ("/accounts/batch", {"accounts": []})]:
            with self.subTest(route=route):
                self.assertEqual(403, send("person", route, body).status_code)
        self.assertEqual(before, self.counts())

        # JAAQL's own insert, update and delete of each of its tables, with no application, with the site's and with one whose database
        # is jaaql: refused, and nothing stored
        with self.connect() as db:
            functions = [name for (name,) in db.execute("SELECT p.proname FROM pg_proc p WHERE p.pronamespace = 'public'::regnamespace AND "
                                                        "p.proname ~ '[.](insert|update|delete)$' ORDER BY 1").fetchall()]
        self.assertGreater(len(functions), 30)
        for function in functions:
            for application, refused in [(None, 403), ("jaaqlapp", 403), ("httpsite", None)]:
                body = {"query": function, "parameters": {}}
                if application:
                    body["application"] = application
                with self.subTest(function=function, application=application):
                    answer = send("person", "/call-proc", body).status_code
                    self.assertEqual(refused, answer) if refused else self.assertTrue(400 <= answer < 500, answer)
        self.assertEqual(before, self.counts())

        # /submit and /execute naming database jaaql or another application's database, or reaching jaaql without one
        for body in [{"query": "SELECT 1 AS one", "database": "jaaql"}, {"query": "SELECT 1 AS one", "database": HTTP_OTHER_DATABASE},
                     {"query": "SELECT 1 AS one"}, {"query": "SELECT 1 AS one", "application": "jaaqlapp"},
                     {"query": "SELECT 1 AS one", "application": "httpsite", "database": HTTP_OTHER_DATABASE}]:
            with self.subTest(submit=body):
                self.assertEqual(403, send("person", "/submit", body).status_code)
        for body in [{"query": {"one": "index.frame.ts:0"}, "database": "jaaql"},
                     {"query": {"one": "index.frame.ts:0"}, "database": HTTP_OTHER_DATABASE}]:
            with self.subTest(execute=body):
                self.assertEqual(403, send("person", "/execute", body).status_code)
        # What a person is served as before: the site's own queries
        self.assertEqual(200, send("person", "/submit", {"query": "SELECT 1 AS one", "application": "httpsite"}).status_code)
        self.assertEqual(200, send("person", "/execute", {"query": {"one": "index.frame.ts:0"}}).status_code)
        self.assertEqual(before, self.counts())

        # The deploy (dba), jaaql and the superuser are served on each
        answer = send("dba", "/procedures", procedures)
        self.assertEqual(200, answer.status_code, answer.get_data(as_text=True))
        self.assertEqual(200, send(USERNAME__jaaql, "/procedures", dict(procedures, procs=[])).status_code)
        self.assertEqual(200, send("dba", "/internal/dispatchers", dispatcher).status_code)
        self.assertEqual(200, send(USERNAME__jaaql, "/internal/dispatchers", dict(dispatcher, url="kept.example")).status_code)
        self.assertEqual(200, send(USERNAME__jaaql, "/accounts", account).status_code)
        self.assertEqual(200, send(USERNAME__super_db, "/accounts/batch", {"accounts": []}).status_code)
        self.assertEqual(200, send(USERNAME__jaaql, "/submit", {"query": "SELECT count(*) AS n FROM application", "database": "jaaql"}).status_code)
        self.assertEqual(200, send(USERNAME__super_db, "/submit", {"query": "SELECT 1 AS one", "database": HTTP_OTHER_DATABASE}).status_code)
        self.assertEqual(200, send(USERNAME__jaaql, "/call-proc", {"query": "check_user_role", "parameters": {"role_name": "registered",
                                                                                                                "user_name": "dba"}}).status_code)
        self.assertEqual(200, send("dba", "/execute", {"query": {"one": "index.frame.ts:0"}, "database": HTTP_OTHER_DATABASE}).status_code)
        # The deploy's own call as create_application_database.jqli sends it: @dba, \connect to database jaaql
        with psycopg.connect(self.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + OWNED_DATABASE + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + OWNED_DATABASE + " OWNER dba")
        self.assertEqual(200, send("dba", "/submit", {"query": "SELECT configure_database_for_use_with_jaaql(:database)", "database": "jaaql",
                                                      "parameters": {"database": OWNED_DATABASE}}).status_code)
        self.assertEqual((True, True, False, True), self.configured(OWNED_DATABASE))

    def test_a_signed_in_person_calls_only_the_applications_own_functions_and_the_deploy_jaaql_and_the_superuser_any(self):
        send = self.routes()
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + HTTP_SITE_DATABASE, autocommit=True) as db:
            # The extensions every generated site adds (create_application_database.jqli), and dblink, which none adds
            for extension in ["unaccent", "pg_trgm", "dblink"]:
                db.execute("CREATE EXTENSION IF NOT EXISTS " + extension)
            db.execute("SET ROLE dba")
            # Functions as the generated SQL and the hand-written procedures name them, unqualified, so in schema public; one with the name
            # of an extension's function; a PROCEDURE; and a function of another schema
            db.execute("""
                CREATE FUNCTION "note.add"(title text) RETURNS int LANGUAGE plpgsql SECURITY DEFINER AS $$ BEGIN RETURN length(title); END $$;
                CREATE FUNCTION "note.add+"(title text) RETURNS int LANGUAGE sql AS $$ SELECT 2 $$;
                CREATE FUNCTION "boeking.aanmaken-les"(lesson int) RETURNS int LANGUAGE sql AS $$ SELECT lesson + 1 $$;
                CREATE FUNCTION "aanstelling__$log.check_overlaps"() RETURNS boolean LANGUAGE sql AS $$ SELECT true $$;
                CREATE FUNCTION "BS.iso_extended_week_number"(d date) RETURNS text LANGUAGE sql AS $$ SELECT to_char(d, 'IYYY-"W"IW') $$;
                CREATE FUNCTION "who.am_i"() RETURNS TABLE (person text) LANGUAGE sql AS $$ SELECT session_user::text $$;
                CREATE FUNCTION digest(note int) RETURNS text LANGUAGE sql AS $$ SELECT 'the application''s own digest' $$;
                CREATE PROCEDURE "note.archive"() LANGUAGE sql AS $$ SELECT 1 $$;
                CREATE SCHEMA admin;
                CREATE FUNCTION admin."only.here"() RETURNS int LANGUAGE sql AS $$ SELECT 3 $$;
                GRANT USAGE ON SCHEMA admin TO registered;
            """)

        def call(account, name, parameters=None, explicit_types=None):
            body = {"application": "httpsite", "query": name, "parameters": parameters or {}}
            if explicit_types:
                body["explicit_types"] = explicit_types
            answer = send(account, "/call-proc", body)
            return answer.status_code, answer.get_json()

        # What a page calls, in every shape a real procedure's name has
        served = [("note.add", {"title": "four"}, None, 4), ("note.add+", {"title": "x"}, None, 2),
                  ("boeking.aanmaken-les", {"lesson": 1}, None, 2), ("aanstelling__$log.check_overlaps", {}, None, True),
                  ("BS.iso_extended_week_number", {"d": "2026-12-14"}, {"d": "date"}, "2026-W51"), ("who.am_i", {}, None, self.person)]
        for name, parameters, explicit_types, expected in served:
            with self.subTest(served=name):
                status, body = call("person", name, parameters, explicit_types)
                self.assertEqual(200, status, body)
                self.assertEqual(expected, body["_jaaql_procedure"]["rows"][0][0])

        xml = {"query": "SELECT 1 AS one", "nulls": True, "tableforest": False, "targetns": ""}
        xml_types = {"query": "text", "nulls": "boolean", "tableforest": "boolean", "targetns": "text"}
        refused = [
            # PostgreSQL's own: any SQL, every table, server facts, settings
            ("query_to_xml", xml, xml_types), ("query_to_xmlschema", xml, xml_types), ("ts_stat", {"query": "SELECT to_tsvector('x')"}, None),
            ("database_to_xml", {"nulls": True, "tableforest": False, "targetns": ""}, None), ("version", {}, None),
            ("pg_backend_pid", {}, None), ("pg_logical_emit_message", {"transactional": True, "prefix": "jaaql_test", "message": "m"}, None),
            ("set_config", {"setting_name": "x.y", "new_value": "1", "is_local": True}, None), ("pg_advisory_unlock_all", {}, None),
            # The extensions' (pgcrypto and plpgsql_check from configure_database_for_use_with_jaaql, unaccent, pg_trgm, dblink), also where the
            # application has a function of the same name (digest)
            ("gen_random_uuid", {}, None), ("plpgsql_profiler_reset_all", {}, None), ("plpgsql_check_profiler", {"enable": True}, None),
            ("unaccent", {"_1": "e"}, None), ("show_limit", {}, None), ("dblink_get_connections", {}, None), ("digest", {"note": 1}, None),
            # A PROCEDURE, another schema's, JAAQL's helpers in their own schemas, and a name nothing has
            ("note.archive", {}, None), ("only.here", {}, None), ("jaaql__reset_session_authorization", {}, None), ("audit.coverage", {}, None),
            ("no.such.procedure", {}, None), ("no.such.procedure", {"a": 1}, None)]
        answers = set()
        for name, parameters, explicit_types in refused:
            with self.subTest(refused=name):
                status, body = call("person", name, parameters, explicit_types)
                self.assertEqual(422, status, body)
                self.assertEqual("The application has no procedure %r" % name, body["message"])
                answers.add((status, json.dumps(body, sort_keys=True).replace(repr(name), "<name>")))
        # One answer for all of them, the name aside: nothing in it says which functions exist
        self.assertEqual(1, len(answers), answers)
        answer = json.loads(answers.pop()[1])
        self.assertEqual((1005, "42883"), (answer["error_code"], answer["descriptor"]["sqlstate"]))

        # A function that is there, with an argument it does not take, is PostgreSQL's to answer, as before
        status, body = call("person", "note.add", {"nope": "x"})
        self.assertEqual((422, 1005, "42883"), (status, body["error_code"], body["descriptor"]["sqlstate"]))
        self.assertTrue(body["descriptor"]["message_primary"].startswith("function public.note.add(nope => "), body)

        # The deploy (dba), jaaql and the superuser keep what they had: any function on the search path
        for account in ["dba", USERNAME__jaaql, USERNAME__super_db]:
            with self.subTest(account=account):
                status, body = call(account, "query_to_xml", xml, xml_types)
                self.assertEqual(200, status, body)
                self.assertIn("<one>1</one>", body["_jaaql_procedure"]["rows"][0][0])
                status, body = call(account, "digest", {"note": 1})
                self.assertEqual((200, "the application's own digest"), (status, body["_jaaql_procedure"]["rows"][0][0]))
                status, body = call(account, "note.add", {"title": "four"})
                self.assertEqual((200, 4), (status, body["_jaaql_procedure"]["rows"][0][0]))

    def test_a_call_postgresql_refuses_itself_is_answered_as_an_unknown_procedure_on_a_box(self):
        # On a box (PREVENT_ARBITRARY_QUERIES true) a person's call of an application function with arguments it does not take (42883, which
        # named the function and the arguments tried) or of one the person may not execute (42501, "permission denied for function ...")
        # said, up to 5.3.40, that the function exists. Now answered as a name nothing has; a function's own refusal is untouched, and a
        # local build and dba keep PostgreSQL's message
        send = self.routes()
        with psycopg.connect(self.admin_uri.rsplit("/", 1)[0] + "/" + HTTP_SITE_DATABASE, autocommit=True) as db:
            db.execute("SET ROLE dba")
            db.execute("""
                CREATE FUNCTION "note.add"(title text) RETURNS int LANGUAGE plpgsql SECURITY DEFINER AS $$ BEGIN RETURN length(title); END $$;
                CREATE FUNCTION "note.secret"() RETURNS int LANGUAGE sql AS $$ SELECT 1 $$;
                REVOKE EXECUTE ON FUNCTION "note.secret"() FROM PUBLIC;
                CREATE FUNCTION "note.refuse"() RETURNS int LANGUAGE plpgsql AS $$
                    BEGIN RAISE EXCEPTION 'You may not archive this note' USING ERRCODE = '42501'; END $$;
                CREATE TABLE kept_away (id int);
                REVOKE ALL ON kept_away FROM PUBLIC;
                CREATE FUNCTION "note.count"() RETURNS bigint LANGUAGE plpgsql AS $$ BEGIN RETURN (SELECT count(*) FROM kept_away); END $$;
            """)

        def call(account, name, parameters=None):
            answer = send(account, "/call-proc", {"application": "httpsite", "query": name, "parameters": parameters or {}})
            return answer.status_code, answer.get_json()

        def as_unknown(body, name):
            return json.dumps(body, sort_keys=True).replace(repr(name), "<name>")

        send.model.prevent_arbitrary_queries = True
        unknown = as_unknown(call("person", "no.such.procedure", {"nope": "x"})[1], "no.such.procedure")
        for name, parameters in [("note.add", {"nope": "x"}), ("note.add", {"title": "x", "nope": "x"}), ("note.secret", {})]:
            with self.subTest(name=name, parameters=parameters):
                status, body = call("person", name, parameters)
                self.assertEqual((422, unknown), (status, as_unknown(body, name)))
        # Its own refusal, and what the function ran refusing, as before: with the function's context
        status, body = call("person", "note.refuse")
        self.assertEqual((422, "42501", "You may not archive this note"), (status, body["descriptor"]["sqlstate"], body["descriptor"]["message_primary"]))
        status, body = call("person", "note.count")
        self.assertEqual((422, "permission denied for table kept_away"), (status, body["descriptor"]["message_primary"]))
        self.assertEqual((200, 1), (call("person", "note.add", {"title": "x"})[0], call("person", "note.add", {"title": "x"})[1]["_jaaql_procedure"]["rows"][0][0]))
        # dba anywhere, and a person on a local build: PostgreSQL's own message
        status, body = call("dba", "note.add", {"nope": "x"})
        self.assertEqual((422, "42883"), (status, body["descriptor"]["sqlstate"]))
        self.assertIn("note.add(nope => ", body["descriptor"]["message_primary"])
        send.model.prevent_arbitrary_queries = False
        status, body = call("person", "note.add", {"nope": "x"})
        self.assertTrue(body["descriptor"]["message_primary"].startswith("function public.note.add(nope => "), body)
        status, body = call("person", "note.secret")
        self.assertEqual((422, "permission denied for function note.secret"), (status, body["descriptor"]["message_primary"]))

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
            cls.made_roles = [role for role in ["registered", "dba"] if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname = %s",
                                                                                         (role,)).fetchall()]
            for role in cls.made_roles:
                admin.execute("CREATE ROLE " + role)
            admin.execute("DROP DATABASE IF EXISTS " + APP_DATABASE + " WITH (FORCE)")
            for role in [ANONYMOUS_ROLE, HELPER_ROLE]:
                admin.execute("DROP ROLE IF EXISTS " + role)
                admin.execute("CREATE ROLE " + role)
            admin.execute("CREATE DATABASE " + APP_DATABASE)
        with psycopg.connect(cls.app_uri, autocommit=True) as db:
            db.execute("""
                REVOKE TEMPORARY ON DATABASE """ + APP_DATABASE + """ FROM PUBLIC;
                GRANT TEMPORARY ON DATABASE """ + APP_DATABASE + """ TO dba;
                CREATE TABLE product (name text, price numeric, on_sale boolean);
                CREATE TABLE person (email text, phone text);
                CREATE TABLE site (title text);
                CREATE TABLE secret (payload text);
                CREATE TABLE contact (id int, message text);
                CREATE VIEW contact_mail AS SELECT id, message FROM contact;
                CREATE FUNCTION price_band(price numeric) RETURNS text LANGUAGE sql AS $$ SELECT CASE WHEN price < 10 THEN 'low' ELSE 'high' END $$;
                REVOKE EXECUTE ON FUNCTION price_band(numeric) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION price_band(numeric) TO registered;
                CREATE VIEW on_sale_product AS SELECT name, price, price_band(price) AS band FROM product WHERE on_sale;
                CREATE FUNCTION "demo.insert"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 1 $$;
                CREATE FUNCTION "person.update"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 2 $$;
                CREATE FUNCTION "signup.request"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ SELECT 3 $$;
                CREATE PROCEDURE "notice.purge"() LANGUAGE sql AS $$ DELETE FROM site WHERE false $$;
                REVOKE EXECUTE ON FUNCTION "demo.insert"(text), "person.update"(text), "signup.request"(text) FROM PUBLIC;
                REVOKE EXECUTE ON PROCEDURE "notice.purge"() FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION "demo.insert"(text), "person.update"(text), "signup.request"(text) TO registered;
                GRANT EXECUTE ON PROCEDURE "notice.purge"() TO registered;
                GRANT SELECT ON product, person, site, on_sale_product, contact_mail TO registered;
                CREATE SCHEMA admin;
                GRANT USAGE ON SCHEMA admin TO registered;
                CREATE FUNCTION admin."demo.insert"(email text) RETURNS int LANGUAGE sql SECURITY DEFINER AS $$ DELETE FROM secret RETURNING 9 $$;
                REVOKE EXECUTE ON FUNCTION admin."demo.insert"(text) FROM PUBLIC;
                GRANT EXECUTE ON FUNCTION admin."demo.insert"(text) TO registered;
                CREATE SCHEMA hidden;
                CREATE TABLE hidden.note (body text);
                CREATE FUNCTION hidden.leak() RETURNS text LANGUAGE sql AS $$ SELECT 'leaked' $$;
                INSERT INTO product VALUES ('pen', 2, true), ('ink', 30, false);
                INSERT INTO person VALUES ('someone@example.com', '0123');
                INSERT INTO site VALUES ('Shop');
                INSERT INTO secret VALUES ('kept');
                INSERT INTO contact VALUES (1, 'hello');
            """)
            db.execute("GRANT SELECT ON site TO " + HELPER_ROLE + " WITH GRANT OPTION")
        cls.frames = PublicFrames({"application": "app", "public": {"files": ["index.frame.ts"], "procedures": ["demo.insert"]}, "queries": {
            "index.frame.ts": ["SELECT name, band\nFROM on_sale_product -- what is on sale\nWHERE price < :most::numeric",
                               "SELECT title FROM site WHERE title <> #'hidden' AND length(title) > #shortest",
                               "INSERT INTO site VALUES (:title)"],
            "person__edit.frame.ts": ["SELECT email FROM person"]}})

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + APP_DATABASE + " WITH (FORCE)")
            for role in [ANONYMOUS_ROLE, HELPER_ROLE] + cls.made_roles:
                admin.execute("DROP ROLE IF EXISTS " + role)

    def grant(self, frames=None, cursor_class=None, **kwargs):
        lines = []
        with psycopg.connect(self.app_uri) as db:
            with db.cursor() as cursor:
                granted = grant_public_frames(cursor if cursor_class is None else cursor_class(cursor), ANONYMOUS_ROLE, frames or self.frames,
                                              log=lines.append, **kwargs)
            db.commit()
        return granted, lines

    def frames_with(self, queries=(), procedures=("demo.insert",)):
        return PublicFrames({"application": "app", "public": {"files": ["index.frame.ts"], "procedures": list(procedures)},
                             "queries": {"index.frame.ts": list(queries)}})

    def as_anonymous(self, sql):
        with psycopg.connect(self.app_uri) as db:
            db.execute("SET ROLE " + ANONYMOUS_ROLE)
            try:
                return db.execute(sql).fetchall()
            except psycopg.errors.InsufficientPrivilege as ex:
                return "refused: " + str(ex).splitlines()[0]

    def privilege(self, check, *arguments):
        with psycopg.connect(self.app_uri) as db:
            return db.execute("SELECT " + check + "(%s" + ", %s" * len(arguments) + ")", (ANONYMOUS_ROLE,) + arguments).fetchone()[0]

    def admin(self, sql):
        with psycopg.connect(self.app_uri, autocommit=True) as db:
            db.execute(sql)

    def test_the_anonymous_account_reads_and_calls_exactly_what_its_public_frames_use(self):
        granted, lines = self.grant()
        self.assertEqual({"relations": 2, "functions": 2, "failed": 1}, {key: granted[key] for key in ["relations", "functions", "failed"]})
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

    def test_a_function_a_public_query_calls_is_followed_into_what_it_reads(self):
        # Until 5.3.41 a public query that called a SECURITY INVOKER function reading a table the query does not name was refused for a
        # visitor ("permission denied"): the function got EXECUTE, the table nothing. Now what the function reads is read from PostgreSQL:
        # recorded for a body written with BEGIN ATOMIC, and for an SQL body kept as text by reading it as such a body; a PL/pgSQL body is
        # read by nothing, so the log names the query and the function. Never more than registered may
        functions = ["fn_atomic()", "fn_text_body()", "fn_inner()", "fn_outer()", "fn_pl()", "fn_definer()", "fn_greedy()"]
        self.admin("""
            CREATE TABLE fn_archive (name text); INSERT INTO fn_archive VALUES ('old');
            CREATE TABLE fn_hidden (n int); INSERT INTO fn_hidden VALUES (1), (2);
            CREATE TABLE fn_deep (v text); INSERT INTO fn_deep VALUES ('deep');
            CREATE TABLE fn_plpgsql (v text); INSERT INTO fn_plpgsql VALUES ('pl');
            CREATE FUNCTION fn_atomic() RETURNS SETOF text LANGUAGE sql STABLE BEGIN ATOMIC SELECT name FROM fn_archive; END;
            CREATE FUNCTION fn_text_body() RETURNS bigint LANGUAGE sql STABLE AS $$ SELECT count(*) FROM fn_hidden; $$;
            CREATE FUNCTION fn_inner() RETURNS text LANGUAGE sql STABLE AS $$ SELECT v FROM fn_deep $$;
            CREATE FUNCTION fn_outer() RETURNS text LANGUAGE sql STABLE BEGIN ATOMIC SELECT fn_inner(); END;
            CREATE FUNCTION fn_pl() RETURNS text LANGUAGE plpgsql STABLE AS $$ BEGIN RETURN (SELECT v FROM fn_plpgsql); END $$;
            CREATE FUNCTION fn_definer() RETURNS bigint LANGUAGE sql STABLE SECURITY DEFINER AS $$ SELECT count(*) FROM secret $$;
            CREATE FUNCTION fn_greedy() RETURNS bigint LANGUAGE sql STABLE BEGIN ATOMIC SELECT count(*) FROM secret; END;
            CREATE VIEW fn_view AS SELECT fn_text_body() AS hidden_count;
            REVOKE EXECUTE ON FUNCTION """ + ", ".join(functions) + """ FROM PUBLIC;
            GRANT EXECUTE ON FUNCTION """ + ", ".join(functions) + """ TO registered;
            GRANT SELECT ON fn_archive, fn_hidden, fn_deep, fn_plpgsql, fn_view TO registered;
        """)
        try:
            queries = ["SELECT fn_atomic() AS name", "SELECT fn_text_body() AS hidden", "SELECT hidden_count FROM fn_view", "SELECT fn_outer() AS v",
                       "SELECT fn_pl() AS v", "SELECT fn_definer() AS secrets", "SELECT fn_greedy() AS secrets"]
            granted, lines = self.grant(self.frames_with(queries, procedures=()))
            self.assertEqual([("old",)], self.as_anonymous(queries[0]))
            self.assertEqual([(2,)], self.as_anonymous(queries[1]))
            self.assertEqual([(2,)], self.as_anonymous(queries[2]))
            self.assertEqual([("deep",)], self.as_anonymous(queries[3]))
            self.assertEqual([(1,)], self.as_anonymous(queries[5]))
            for refused in [queries[4], queries[6], "SELECT payload FROM secret", "SELECT * FROM product"]:
                with self.subTest(refused=refused):
                    self.assertTrue(str(self.as_anonymous(refused)).startswith("refused: permission denied"), refused)
            self.assertFalse(self.privilege("has_table_privilege", "fn_plpgsql", "SELECT"))
            # The one body nothing reads, named in an operator's words with its query
            self.assertEqual(1, granted["unreadable"])
            self.assertEqual(1, len(lines), lines)
            self.assertIn("public query index.frame.ts:4 calls fn_pl(), whose body (LANGUAGE plpgsql) JAAQL cannot read", lines[0])
            self.assertIn("BEGIN ATOMIC", lines[0])
            with psycopg.connect(self.app_uri) as db:
                self.assertEqual([], db.execute("SELECT proname FROM pg_proc WHERE proname LIKE 'jaaql\\_public\\_frame\\_body\\_%'").fetchall())
        finally:
            self.admin("DROP VIEW fn_view; DROP FUNCTION " + ", ".join(functions) + "; DROP TABLE fn_archive, fn_hidden, fn_deep, fn_plpgsql")

    def test_granting_again_changes_nothing(self):
        self.grant()

        def acl():
            with psycopg.connect(self.app_uri) as db:
                return db.execute("SELECT string_agg(relname || '=' || coalesce(relacl::text, ''), ' ' ORDER BY relname) FROM pg_class "
                                  "WHERE relnamespace = 'public'::regnamespace").fetchone(), \
                    db.execute("SELECT datacl::text FROM pg_database WHERE datname = current_database()").fetchone()
        once = acl()
        self.grant()
        self.assertEqual(once, acl())

    def test_without_public_frames_the_anonymous_account_reads_nothing(self):
        granted, _ = self.grant(PublicFrames({"queries": {}}))
        self.assertEqual({"relations": 0, "functions": 0, "failed": 0}, {key: granted[key] for key in ["relations", "functions", "failed"]})
        for refused in ["SELECT title FROM site", "SELECT name FROM on_sale_product", "SELECT \"demo.insert\"('a')", "SELECT email FROM person"]:
            with self.subTest(refused=refused):
                self.assertTrue(str(self.as_anonymous(refused)).startswith("refused: permission denied"))

    def test_a_query_of_more_than_one_statement_is_left_out_and_its_other_statements_never_run(self):
        # The reviewers' query: as the superuser's simple-protocol text its second statement made a table owned by postgres at every flush
        granted, lines = self.grant(self.frames_with(["SELECT 1 AS a; CREATE TABLE revb_marker (x int)", "SELECT title FROM site"]))
        self.assertEqual(1, granted["relations"])
        self.assertEqual(1, len(lines), lines)
        self.assertIn("query 0 of the public frames could not be read for its rights and is left out", lines[0])
        with psycopg.connect(self.app_uri) as db:
            self.assertIsNone(db.execute("SELECT to_regclass('revb_marker')").fetchone()[0])

    def test_the_queries_are_read_with_no_more_rights_than_registered(self):
        # Read as the superuser, a query naming a schema registered may not use made its function the anonymous account's
        granted, lines = self.grant(self.frames_with(["SELECT hidden.leak()", "SELECT body FROM hidden.note"]))
        self.assertEqual((0, 0), (granted["relations"], granted["functions"] - 1))
        self.assertEqual(2, len(lines), lines)
        self.assertTrue(all("permission denied for schema hidden" in line for line in lines), lines)
        with psycopg.connect(self.app_uri) as db:
            self.assertEqual(0, db.execute("SELECT count(*) FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) a WHERE p.oid = "
                                           "'hidden.leak()'::regprocedure AND a.grantee = %s::regrole", (ANONYMOUS_ROLE,)).fetchone()[0])
            self.assertEqual(0, db.execute("SELECT count(*) FROM pg_database WHERE datname = current_database() AND "
                                           "has_database_privilege('registered', oid, 'TEMPORARY')").fetchone()[0])

    def test_nothing_registered_may_not_read_is_granted(self):
        granted, _ = self.grant(self.frames_with(["SELECT payload FROM secret", "SELECT title FROM site"]),
                                extra_queries=["SELECT * FROM secret", "SELECT * FROM contact_mail"])
        self.assertEqual(2, granted["relations"])
        self.assertTrue(str(self.as_anonymous("SELECT payload FROM secret")).startswith("refused: permission denied"))
        self.assertEqual([(1, "hello")], self.as_anonymous("SELECT * FROM contact_mail"))

    def test_a_procedure_of_postgresql_named_by_a_public_frame_stops_no_grant(self):
        # A PROCEDURE matched by name aborted the whole grant transaction ("is not a function"), leaving the older rights in place
        self.admin("GRANT EXECUTE ON FUNCTION \"person.update\"(text) TO " + ANONYMOUS_ROLE)
        granted, lines = self.grant(self.frames_with(["SELECT title FROM site"], procedures=["demo.insert", "notice.purge"]))
        self.assertEqual([], lines)
        self.assertEqual((1, 1, 0), (granted["relations"], granted["functions"], granted["failed"]))
        self.assertFalse(self.privilege("has_function_privilege", "\"person.update\"(text)", "EXECUTE"))
        self.assertTrue(self.privilege("has_function_privilege", "\"demo.insert\"(text)", "EXECUTE"))

    def test_every_right_given_to_the_role_directly_is_taken_back_wherever_it_is(self):
        self.grant(PublicFrames({"queries": {}}))
        for grant in ["GRANT USAGE ON SCHEMA hidden TO %s", "GRANT SELECT ON hidden.note TO %s", "GRANT TEMPORARY ON DATABASE " + APP_DATABASE +
                      " TO %s", "GRANT SELECT (payload) ON secret TO %s", "GRANT EXECUTE ON PROCEDURE \"notice.purge\"() TO %s",
                      "GRANT USAGE ON SCHEMA admin TO %s", "SET ROLE " + HELPER_ROLE + "; GRANT SELECT ON site TO %s; RESET ROLE"]:
            self.admin(grant.replace("%s", ANONYMOUS_ROLE))
        granted, _ = self.grant(PublicFrames({"queries": {}}))
        self.assertEqual(7, granted["revoked"])
        for check, arguments in [("has_schema_privilege", ("hidden", "USAGE")), ("has_table_privilege", ("hidden.note", "SELECT")),
                                 ("has_database_privilege", (APP_DATABASE, "TEMPORARY")), ("has_column_privilege", ("secret", "payload", "SELECT")),
                                 ("has_function_privilege", ("\"notice.purge\"()", "EXECUTE")), ("has_schema_privilege", ("admin", "USAGE")),
                                 ("has_table_privilege", ("site", "SELECT"))]:
            with self.subTest(check=check, arguments=arguments):
                self.assertFalse(self.privilege(check, *arguments))

    def test_a_procedure_is_granted_only_as_call_proc_would_find_it(self):
        # admin."demo.insert" has the name of the public procedure but is in no schema /call-proc's search path reaches
        granted, _ = self.grant(self.frames_with([], procedures=["demo.insert"]))
        self.assertEqual(1, granted["functions"])
        self.assertTrue(self.privilege("has_function_privilege", "\"demo.insert\"(text)", "EXECUTE"))
        self.assertFalse(self.privilege("has_function_privilege", "admin.\"demo.insert\"(text)", "EXECUTE"))
        self.assertFalse(self.privilege("has_schema_privilege", "admin", "USAGE"))

    def test_the_database_procedure_of_a_public_security_event_is_granted(self):
        # The public list holds the event's name (sign_up), /security-event runs its database procedure as the caller
        granted, _ = self.grant(self.frames_with([], procedures=["sign_up"]), procedures=["signup.request"])
        self.assertEqual(1, granted["functions"])
        self.assertEqual([(3,)], self.as_anonymous("SELECT \"signup.request\"('a@b.c')"))

    def test_an_earlier_failure_between_prepare_and_deallocate_leaves_no_query_out(self):
        # PREPARE outlives the rollback of a failed step: the statement it left made every later query that needs typed arguments fail
        # with "already exists" on that connection
        frames = self.frames_with(["SELECT name FROM product ORDER BY :sort", "SELECT title FROM site ORDER BY :sort"])

        class FailingOnce:
            failed = False

            def __init__(self, cursor):
                self.cursor = cursor

            def execute(self, sql, *args, **kwargs):
                if "pg_prepared_statements WHERE name = " in sql and not FailingOnce.failed:
                    FailingOnce.failed = True
                    raise psycopg.errors.QueryCanceled("canceling statement due to lock timeout")
                return self.cursor.execute(sql, *args, **kwargs)

            def __getattr__(self, name):
                return getattr(self.cursor, name)

        lines = []
        with psycopg.connect(self.app_uri) as db:
            db.execute("PREPARE jaaql_public_frame_query AS SELECT 1")
            with db.cursor() as cursor:
                granted = grant_public_frames(FailingOnce(cursor), ANONYMOUS_ROLE, frames, log=lines.append)
                db.commit()
                self.assertEqual([], db.execute("SELECT name FROM pg_prepared_statements WHERE name LIKE 'jaaql%'").fetchall())
                granted_again = grant_public_frames(cursor, ANONYMOUS_ROLE, frames, log=lines.append)
            db.commit()
        self.assertEqual((1, 1), (granted["relations"], granted["failed"]), lines)
        self.assertEqual((2, 0), (granted_again["relations"], granted_again["failed"]), lines)

    def test_a_public_procedure_with_more_than_one_function_of_its_name_is_granted_none(self):
        # Another signature of a public name, which no public frame calls, ran for the anonymous account and wrote what the public call cannot
        self.admin('CREATE FUNCTION "notice.add"(title text) RETURNS int LANGUAGE sql AS $$ SELECT 1 $$; '
                   'CREATE FUNCTION "notice.add"(title text, internal_note text) RETURNS int LANGUAGE sql AS $$ SELECT 2 $$; '
                   'GRANT EXECUTE ON FUNCTION "notice.add"(text), "notice.add"(text, text) TO registered')
        try:
            granted, lines = self.grant(self.frames_with([], procedures=["notice.add", "demo.insert"]))
            self.assertEqual(1, granted["functions"])
            self.assertEqual(1, len(lines), lines)
            self.assertIn('notice.add has 2 functions of that name on the search path', lines[0])
            for signature in ['"notice.add"(text)', '"notice.add"(text, text)']:
                with psycopg.connect(self.app_uri) as db:
                    self.assertEqual(0, db.execute("SELECT count(*) FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) a WHERE p.oid = "
                                                   "%s::regprocedure AND a.grantee = %s::regrole", (signature, ANONYMOUS_ROLE)).fetchone()[0])
        finally:
            self.admin('DROP FUNCTION "notice.add"(text); DROP FUNCTION "notice.add"(text, text)')

    def test_a_load_of_queries_json_overtaken_by_a_newer_one_grants_nothing(self):
        granted, _ = self.grant(still_current=lambda: False)
        self.assertTrue(granted["skipped"])


if __name__ == "__main__":
    unittest.main()
