"""
A bytea value (FIESTA's blob) in an answer: written as psql shows it, \\x and its bytes in hex, which PostgreSQL reads back as the same bytes
where the text is given for a bytea, as a generated form's save gives it. Up to 5.3.40 the answer's JSON could not be written ("Object of type
bytes is not JSON serializable"), so every query that read a filled blob, and every generated page of its table, answered 500.

    python -m unittest jaaql.test.test_bytea_values

TestByteaAgainstPostgres runs /submit against a scratch Postgres; it runs only when JAAQL_TEST_POSTGRES_URI is set to
postgresql://<superuser>:<password>@<host>:<port>/<database> and creates, then drops, the database jaaql_test_bytea
"""
import json
import os
import unittest

import psycopg

from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.mvc import base_controller
from jaaql.test.test_server_errors import ServerErrorCase, CONFIG, ENVIRON__test_postgres_uri

TEST_DATABASE = "jaaql_test_bytea"
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
PNG_SIGNATURE_AS_TEXT = "\\x89504e470d0a1a0a"


class TestTheJsonOfABytea(unittest.TestCase):

    def test_bytes_are_written_as_psql_shows_a_bytea(self):
        for value in (PNG_SIGNATURE, bytearray(PNG_SIGNATURE), memoryview(PNG_SIGNATURE)):
            with self.subTest(type(value).__name__):
                self.assertEqual(PNG_SIGNATURE_AS_TEXT, base_controller.json_serial(value))
        self.assertEqual("\\x", base_controller.json_serial(b""))

    def test_in_an_answer(self):
        provider = base_controller.JAAQLJSONProvider(base_controller.Flask(__name__))
        self.assertEqual({"columns": ["photo"], "rows": [[PNG_SIGNATURE_AS_TEXT], [None]]},
                         json.loads(provider.dumps({"columns": ["photo"], "rows": [[PNG_SIGNATURE], [None]]})))


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class TestByteaAgainstPostgres(ServerErrorCase):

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
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            # FIESTA's blob is a bytea; the generated update takes each column as a named argument
            conn.execute("CREATE DOMAIN blob AS bytea")
            conn.execute("CREATE TABLE student (id int PRIMARY KEY, name text, photo blob)")
            conn.execute("""CREATE FUNCTION "student.update"(id int, photo blob) RETURNS TABLE (updated int) LANGUAGE sql AS
                $f$ UPDATE student SET photo = "student.update".photo WHERE student.id = "student.update".id RETURNING student.id $f$""")

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        with psycopg.connect(cls.admin_uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
        super().tearDownClass()

    def setUp(self):
        super().setUp()
        self.admin("DELETE FROM student")
        self.admin("INSERT INTO student VALUES (1, 'Sanne', %s), (2, 'Daan', NULL)", (PNG_SIGNATURE,))
        self.quiet.enter_context(self.interface(create_interface(CONFIG, self.address, self.port, TEST_DATABASE, self.pool_user,
                                                                 self.password)))

    def admin(self, sql, params=None):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            cursor = conn.execute(sql, params)
            return cursor.fetchall() if cursor.description is not None else None

    def test_a_filled_blob_is_read_as_its_hex_text(self):
        (status, _, data), reports = self.answers(lambda: self.submit("SELECT id, name, photo FROM student ORDER BY id"))
        self.assertEqual((200, []), (status, reports), data)
        self.assertEqual([[1, "Sanne", PNG_SIGNATURE_AS_TEXT], [2, "Daan", None]], json.loads(data)["rows"])

    def test_the_text_read_is_saved_back_as_the_same_bytes(self):
        # As a generated form saves its fields: the text it read, given for the blob argument of the table's update
        read = json.loads(self.submit("SELECT photo FROM student WHERE id = 1").data)["rows"][0][0]
        for query in ['SELECT * FROM "student.update"(id => :id, photo => :photo)', "UPDATE student SET photo = :photo WHERE id = :id"]:
            with self.subTest(query):
                self.admin("UPDATE student SET photo = NULL WHERE id = 1")
                res = self.submit(query, {"id": 1, "photo": read})
                self.assertEqual(200, res.status_code, res.data)
                self.assertEqual([(PNG_SIGNATURE,)], self.admin("SELECT photo FROM student WHERE id = 1"))
        self.assertEqual([], self.lines())


if __name__ == "__main__":
    unittest.main()
