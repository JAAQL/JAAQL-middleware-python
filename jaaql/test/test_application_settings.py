"""
application.federation_refusal_ends_sign_in, off by default: whether a refusal by the application's federation procedure ends the sign-in of
an account JAAQL knows already (what the sign-in does with it is in jaaql.test.test_sign_in_log). An install has the column, and migration
4.33.14 adds it to every older database jaaql at the upgrade.

    python -m unittest jaaql.test.test_application_settings

TestApplicationSettingAgainstPostgres runs only when JAAQL_TEST_POSTGRES_URI is set to
postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database jaaql_test_application_settings
"""
import os
import re
import unittest
from os.path import join

import psycopg

from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.migrations.migrations import compare_versions
from jaaql.mvc.generated_queries import application__insert, application__select, application__update, \
    KG__application__federation_refusal_ends_sign_in
from jaaql.utilities.utils import get_jaaql_root

ENVIRON__test_postgres_uri = "JAAQL_TEST_POSTGRES_URI"
TEST_DATABASE = "jaaql_test_application_settings"
CONFIG = {"DEBUG": {"output_query_exceptions": "false"}, "DATABASE": {"interface": "postgres"}, "SYSTEM": {"logging": False}}
SETTING = KG__application__federation_refusal_ends_sign_in


def read(*path):
    with open(join(get_jaaql_root(), *path), encoding="utf-8") as file:
        return file.read()


class TestMigrationVersion(unittest.TestCase):

    def test_an_install_is_at_the_version_of_the_last_migration(self):
        installed = re.search(r"values \('([0-9.]+)', 0\)", read("scripts", "05.install_static_data.generated.sql")).group(1)
        for script in os.listdir(join(get_jaaql_root(), "migrations", "scripts")):
            self.assertLessEqual(compare_versions(script.removesuffix(".jaaql"), installed), 0, script)


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), ENVIRON__test_postgres_uri + " is not set")
class TestApplicationSettingAgainstPostgres(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.admin_uri = os.environ[ENVIRON__test_postgres_uri]
        address, port, _, cls.pool_user, password = DBInterface.fracture_uri(cls.admin_uri)
        cls.test_uri = cls.admin_uri.rsplit("/", 1)[0] + "/" + TEST_DATABASE
        cls.table = re.search(r"^create table application \(.*?\);$", read("scripts", "04.install_jaaql_data_structures.generated.sql"),
                              re.S | re.M).group(0)
        cls.migration = read("migrations", "scripts", "4.33.14.jaaql").replace("\\g", "")
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + TEST_DATABASE)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            conn.execute(read("scripts", "01.install_domains.generated.sql"))
        cls.lookup = create_interface(CONFIG, address, int(port), TEST_DATABASE, cls.pool_user, password=password)

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")

    def install(self, *statements):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            conn.execute("DROP TABLE IF EXISTS application")
            for statement in statements:
                conn.execute(statement)

    def test_an_installed_application_has_it_off_and_keeps_what_it_is_set_to(self):
        self.install(self.table)
        self.assertIs(False, application__insert(self.lookup, "chargehorn", "https://chargehorn.example")[SETTING])
        application__update(self.lookup, "chargehorn", federation_refusal_ends_sign_in=True)
        application__update(self.lookup, "chargehorn", is_live=True)
        self.assertIs(True, application__select(self.lookup, "chargehorn")[SETTING])

    def test_the_migration_adds_it_off_to_an_older_table_and_can_run_again(self):
        older = self.table.replace("\tfederation_refusal_ends_sign_in bool not null default FALSE,\n", "")
        self.assertNotEqual(self.table, older)
        self.install(older, "INSERT INTO application (name, base_url) VALUES ('lesbij', 'https://lesbij.example')")
        # Until the migration has run the sign-in reads it as off
        self.assertIsNone(application__select(self.lookup, "lesbij").get(SETTING))
        self.migrate()
        self.assertIs(False, application__select(self.lookup, "lesbij")[SETTING])
        application__update(self.lookup, "lesbij", federation_refusal_ends_sign_in=True)
        self.migrate()
        self.assertIs(True, application__select(self.lookup, "lesbij")[SETTING])

    def migrate(self):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            conn.execute(self.migration)


if __name__ == "__main__":
    unittest.main()
