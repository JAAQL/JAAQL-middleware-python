"""
The message of an error in a frame query, as /api/prepare's check answers it: the query's own line where the error is, with the caret
under the error, exactly as libpq shows it for the query sent alone. Up to 5.3.40 line 1 was shown as sent, beginning with JAAQL's own
PREPARE _jaaql_query_check_<id>[(unknown, ...)] as, and so, longer than libpq's 60 columns, from 50 columns before the error: for example
"LINE 1: ...39_5fbb_4bea_b1a4_926bd95a20e7(unknown) as SELECT S.numbr AS...", which prepare_queries' replace could not take apart.

    python -m unittest jaaql.test.test_prepare_errors

TestPrepareErrorsAgainstPostgres runs only when JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database>
and creates, then drops, the database jaaql_test_prepare
"""
import os
import unittest
import uuid

import psycopg

from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface, execute_supplied_statement
from jaaql.exceptions.http_status_exception import JaaqlInterpretableHandledError
from jaaql.utilities.statement_position import error_position_lines

CONFIG = {"DEBUG": {"output_query_exceptions": "false"}, "DATABASE": {"interface": "postgres"}, "SYSTEM": {"logging": False}}
ENVIRON__test_postgres_uri = "JAAQL_TEST_POSTGRES_URI"
TEST_DATABASE = "jaaql_test_prepare"

# Queries without parameters, each with an error, as a frame's queries are written: the error on line 1 near its start (the card's), far along
# a long line 1, after a tab, after a character outside ASCII, on a later line, at the end of the input, and in a query of one line
QUERIES = [
    "SELECT S.numbr AS x,\n\tS.number\nFROM series S",
    "SELECT S.number AS the_series_number, S.start AS the_start_of_it, S.finish AS the_end_of_it, S.nam\nFROM series S",
    "SELECT\tS.number,\tS.nam\nFROM series S",
    "SELECT 'Renée' AS name, S.nam FROM series S",
    "SELECT S.number,\n\tS.start\nFROM series S\nWHERE S.finsh > S.start",
    "SELECT S.number FROM series S WHERE",
    "SELECT nam FROM series",
]


class TestTheLineShown(unittest.TestCase):
    """libpq's display of an error's position, by its own rules (fe-protocol3.c, reportErrorPosition)"""

    def test_a_short_line(self):
        self.assertEqual(["LINE 1: SELECT nam FROM series", " " * 15 + "^"], error_position_lines("SELECT nam FROM series", 8))

    def test_a_long_line_is_shown_from_50_columns_before_the_error(self):
        line = "SELECT " + ", ".join("S.column_%d" % n for n in range(20))
        shown, caret = error_position_lines(line, line.index("column_15") + 1)
        self.assertTrue(shown.startswith("LINE 1: ...") and shown.endswith("..."), shown)
        self.assertEqual("column_15", shown[caret.index("^"):][:9])

    def test_a_later_line_and_the_lines_it_counts(self):
        self.assertEqual(["LINE 3: x", " " * 8 + "^"], error_position_lines("a\r\nb\nx", 6))

    def test_a_position_outside_the_query(self):
        self.assertIsNone(error_position_lines("SELECT 1", 0))
        self.assertIsNone(error_position_lines("SELECT 1", 10))


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestPrepareErrorsAgainstPostgres(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        uri = os.environ[ENVIRON__test_postgres_uri]
        cls.admin_uri = uri
        cls.address, cls.port, _, cls.pool_user, cls.password = DBInterface.fracture_uri(uri)
        cls.test_uri = uri.rsplit("/", 1)[0] + "/" + TEST_DATABASE
        with psycopg.connect(uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + TEST_DATABASE)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            conn.execute("CREATE TABLE series (number int, start date, finish date)")
        cls.interface = create_interface(CONFIG, cls.address, cls.port, TEST_DATABASE, cls.pool_user, cls.password)

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")

    def checked(self, query, parameters=None) -> str:
        # The message of the query's check, as prepare_queries' PREPARE pass gets it
        with self.assertRaises(JaaqlInterpretableHandledError) as raised:
            execute_supplied_statement(self.interface, query, parameters, do_prepare_only=str(uuid.uuid4()).replace("-", "_"), client_sql=True)
        return raised.exception.message

    def alone(self, query) -> str:
        # libpq's message for the query sent alone
        with psycopg.connect(self.test_uri) as conn:
            with self.assertRaises(psycopg.Error) as raised:
                conn.execute(query)
        return str(raised.exception)

    def test_the_message_is_libpqs_for_the_query_alone(self):
        for query in QUERIES:
            with self.subTest(query):
                message, alone = self.checked(query), self.alone(query)
                self.assertNotIn("_jaaql_query_check_", message)
                if query.endswith("WHERE"):
                    # Checked, the input does not end there: the check's own ";" follows it, which PostgreSQL names instead
                    self.assertEqual(('syntax error at or near ";"', alone.split("\n")[1:]), (message.split("\n")[0], message.split("\n")[1:]))
                else:
                    self.assertEqual(alone, message)

    def test_a_query_with_parameters(self):
        # The parameter as PostgreSQL is given it, $1, in the line shown, and the caret under the error
        message = self.checked("SELECT S.numbr AS x FROM series S WHERE S.number = :number")
        self.assertEqual("column s.numbr does not exist\nLINE 1: SELECT S.numbr AS x FROM series S WHERE S.number = $1\n" + " " * 15 + "^\n"
                         "HINT:  Perhaps you meant to reference the column \"s.number\".", message)
        message = self.checked("SELECT S.number FROM series S\nWHERE S.number = :number AND S.finsh > :start")
        self.assertEqual("column s.finsh does not exist\nLINE 2: WHERE S.number = $1 AND S.finsh > $2\n" + " " * 32 + "^\n"
                         "HINT:  Perhaps you meant to reference the column \"s.finish\".", message)


if __name__ == "__main__":
    unittest.main()
