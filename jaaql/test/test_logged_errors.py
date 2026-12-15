"""
A statement the database refuses leaves none of the values it refused in a log of the box: not in PostgreSQL's own log (the container's
output, a box's journal), which docker/entrypoint.sh starts with log_error_verbosity=terse, and not in JAAQL's own (gunicorn.log), which
writes such an error as one line (jaaql/utilities/logged_errors.py). The client still gets the whole error.

    python -m unittest jaaql.test.test_logged_errors

TestTheLineJAAQLWrites and TestTheAnswerAndTheLog run real failing statements in a scratch Postgres; they run only when
JAAQL_TEST_POSTGRES_URI is set to postgresql://<superuser>:<password>@<host>:<port>/<database> and create, then drop, the database
jaaql_test_logged_errors. TestThePostgresServerLog boots PostgreSQL as docker/entrypoint.sh does, with the settings of that line, on a new data
directory and on one an older image made, and reads what the server wrote; it needs PostgreSQL's server binaries (the image's,
/usr/lib/postgresql/<major>/bin) and runs them as postgres when run as root, as the image's test runner is
"""
import contextlib
import glob
import io
import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import unittest

import psycopg

from jaaql.db.db_interface import DBInterface
from jaaql.db.db_pg_interface import DBPGInterface
from jaaql.db.db_utils import create_interface
from jaaql.exceptions.http_status_exception import JaaqlInterpretableHandledError
from jaaql.exceptions.jaaql_interpretable_handled_errors import handled_error_from_database_error, UnhandledQueryError
from jaaql.interpreter.interpret_jaaql import InterpretJAAQL
from jaaql.utilities import logged_errors, slow_queries

ENVIRON__test_postgres_uri = "JAAQL_TEST_POSTGRES_URI"
TEST_DATABASE = "jaaql_test_logged_errors"
LOGGED_CONFIG = {"DEBUG": {"output_query_exceptions": "true"}, "DATABASE": {"interface": "postgres"}, "SYSTEM": {"logging": True}}

# Invented people: nothing of theirs may reach a log
EMAIL = "fenna.fictief@example.invalid"
NAME = "Fenna Fictief"
OTHER_EMAIL = "joost.verzonnen@example.invalid"
OTHER_NAME = "Joost Verzonnen"
THIRD_EMAIL = "tess.bedacht@example.invalid"
THIRD_NAME = "Tess Bedacht"
AGE = 4711
VALUES = [EMAIL, NAME, OTHER_EMAIL, OTHER_NAME, THIRD_EMAIL, THIRD_NAME, str(AGE), "fenna", "joost", "tess"]

SCHEMA = """
    CREATE TABLE team (id int PRIMARY KEY);
    CREATE TABLE person (id serial PRIMARY KEY, email text NOT NULL CONSTRAINT person_email_key UNIQUE, name text NOT NULL,
                         age int CONSTRAINT person_age_check CHECK (age BETWEEN 0 AND 150), team int CONSTRAINT person_team_fkey REFERENCES team (id));
    INSERT INTO team VALUES (1);
    CREATE FUNCTION book(p_email text, p_name text) RETURNS int LANGUAGE plpgsql AS $f$
    DECLARE
        new_id int;
    BEGIN
        IF p_name = '' THEN
            RAISE EXCEPTION 'A person needs a name' USING DETAIL = 'No name given for ' || p_email, HINT = 'Fill in the name of ' || p_email;
        END IF;
        INSERT INTO person (email, name) VALUES (p_email, p_name) RETURNING id INTO new_id;
        RETURN new_id;
    END $f$;
    CREATE FUNCTION rename(p_email text, p_name text) RETURNS void LANGUAGE plpgsql AS $f$
    BEGIN
        EXECUTE format('UPDATE person SET name = %L WHERE email = %L AND id = %L', p_name, p_email, 'none');
    END $f$;
    CREATE FUNCTION find(p_email text) RETURNS void LANGUAGE plpgsql AS $f$
    BEGIN
        RAISE EXCEPTION 'No person with the address %', p_email;
    END $f$;
    CREATE FUNCTION handled(p_email text) RETURNS void LANGUAGE plpgsql AS $f$
    BEGIN
        RAISE EXCEPTION '%', json_build_array(json_build_object('table_name', 'person', 'index', null, 'error_code', 'ALREADY_EXISTS',
            'message', 'There is already a Person registered with Email (' || p_email || ')', 'column_name', 'email')) USING ERRCODE = 'JQ000';
    END $f$;
"""

# (name, statement, parameters, what the client's text of the error shows, what the line JAAQL writes says)
CASES = [
    ("unique violation", "INSERT INTO person (email, name) VALUES (%s, %s)", [EMAIL, OTHER_NAME], EMAIL,
     ['duplicate key value violates unique constraint "person_email_key" (SQLSTATE 23505; schema public, table person, '
      'constraint person_email_key; not logged: DETAIL)']),
    ("foreign key violation", "INSERT INTO person (email, name, team) VALUES (%s, %s, %s)", [OTHER_EMAIL, OTHER_NAME, AGE], str(AGE),
     ['violates foreign key constraint "person_team_fkey" (SQLSTATE 23503; schema public, table person, constraint person_team_fkey; '
      'not logged: DETAIL)']),
    ("not-null violation", "INSERT INTO person (email, name) VALUES (%s, NULL)", [OTHER_EMAIL], OTHER_EMAIL,
     ['null value in column "name" of relation "person" violates not-null constraint (SQLSTATE 23502; schema public, table person, '
      'column name', 'not logged: DETAIL)']),
    ("check violation", "INSERT INTO person (email, name, age) VALUES (%s, %s, %s)", [OTHER_EMAIL, OTHER_NAME, -AGE], OTHER_NAME,
     ['violates check constraint "person_age_check" (SQLSTATE 23514; schema public, table person, constraint person_age_check; '
      'not logged: DETAIL)']),
    ("RAISE in a handwritten procedure", "SELECT book(%s, %s)", [OTHER_EMAIL, ""], OTHER_EMAIL,
     ['A person needs a name (SQLSTATE P0001; in PL/pgSQL function book(text,text) line 6 at RAISE; not logged: DETAIL, HINT)']),
    ("unique violation in a procedure", "SELECT book(%s, %s)", [EMAIL, OTHER_NAME], EMAIL,
     ['(SQLSTATE 23505; schema public, table person, constraint person_email_key; in PL/pgSQL function book(text,text) line 8 at SQL '
      'statement; not logged: DETAIL, the rest of CONTEXT)']),
    ("dynamic SQL in a procedure", "SELECT rename(%s, %s)", [EMAIL, OTHER_NAME], OTHER_NAME,
     ['invalid input syntax for type integer: "<redacted>"', '(SQLSTATE 22P02; in PL/pgSQL function rename(text,text) line 3 at EXECUTE; '
      'not logged: QUERY)']),
    ("a parameter the server cannot cast", "SELECT %s::integer", [EMAIL], EMAIL,
     ['invalid input syntax for type integer: "<redacted>" (SQLSTATE 22P02']),
    ("a number out of range", "SELECT %s::smallint", ["%d" % (AGE * 100)], str(AGE * 100),
     ['value "<redacted>" is out of range for type smallint (SQLSTATE 22003']),
    ("JSON the server cannot read", "SELECT %s::json", ['{"email": "' + EMAIL + '", "name": ' + OTHER_NAME + '}'], EMAIL,
     ['invalid input syntax for type json (SQLSTATE 22P02; not logged: DETAIL, the rest of CONTEXT)']),
    ("a procedure's JAAQL handled error", "SELECT handled(%s)", [EMAIL], EMAIL,
     ["JAAQL handled error: person.email ALREADY_EXISTS (SQLSTATE JQ000; in PL/pgSQL function handled(text) line 3 at RAISE; "
      "not logged: the records' messages)"]),
]


# What PostgreSQL's log keeps of each: its primary message, a data exception's without the input it quotes (the entrypoint's sed). Left out
# here, a JAAQL handled error, whose primary message is the procedure's own JSON: a generated procedure's ALREADY_EXISTS quotes the key it
# refused there, which no setting of the server's log can leave out
SERVER_LOG_CASES = [case for case in CASES if not case[4][0].startswith("JAAQL handled error")]
SERVER_LOG_ERRORS = ['duplicate key value violates unique constraint "person_email_key"',
                     'insert or update on table "person" violates foreign key constraint "person_team_fkey"',
                     'null value in column "name" of relation "person" violates not-null constraint',
                     'new row for relation "person" violates check constraint "person_age_check"', "A person needs a name",
                     'invalid input syntax for type integer: "<redacted>"', "invalid input syntax for type json",
                     'value "<redacted>" is out of range for type smallint']


def admin_uri():
    return os.environ[ENVIRON__test_postgres_uri]


class LogCase(unittest.TestCase):
    def assertNoValue(self, text, where):
        for value in VALUES:
            self.assertNotIn(value, text, where + " holds " + value + ":\n" + text)


@unittest.skipUnless(os.environ.get(ENVIRON__test_postgres_uri), "set " + ENVIRON__test_postgres_uri + " to run against a scratch Postgres")
class PostgresCase(LogCase):
    @classmethod
    def setUpClass(cls):
        uri = admin_uri()
        cls.test_uri = uri.rsplit("/", 1)[0] + "/" + TEST_DATABASE
        with psycopg.connect(uri, autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")
            admin.execute("CREATE DATABASE " + TEST_DATABASE)
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            conn.execute(SCHEMA)
            conn.execute("INSERT INTO person (email, name) VALUES (%s, %s)", [EMAIL, NAME])

    @classmethod
    def tearDownClass(cls):
        with psycopg.connect(admin_uri(), autocommit=True) as admin:
            admin.execute("DROP DATABASE IF EXISTS " + TEST_DATABASE + " WITH (FORCE)")

    def refused(self, statement, parameters):
        with psycopg.connect(self.test_uri, autocommit=True) as conn:
            try:
                conn.execute(statement, parameters)
            except psycopg.Error as ex:
                return ex
        self.fail("the statement was not refused: " + statement)


class TestTheLineJAAQLWrites(PostgresCase):
    def test_each_kind_of_refusal(self):
        for name, statement, parameters, client_sees, says in CASES:
            with self.subTest(name):
                ex = self.refused(statement, parameters)
                self.assertIn(client_sees, str(ex), "the client's text of the error is PostgreSQL's whole message, as before")
                line = logged_errors.loggable(ex)
                self.assertNoValue(line, "the line")
                for said in says:
                    self.assertIn(said, line)

    def test_a_traceback_shows_each_database_error_of_the_chain_by_its_line(self):
        ex = self.refused(*CASES[0][1:3])
        try:
            try:
                raise ex
            except psycopg.Error as raised:
                raise handled_error_from_database_error(raised, "query")
        except UnhandledQueryError as handled:
            self.assertIn(EMAIL, handled.message, "the client's answer carries the whole error")
            self.assertIn(EMAIL, handled.descriptor["message_detail"])
            printed = logged_errors.format_exc()
        self.assertNoValue(printed, "the traceback")
        self.assertIn("Traceback (most recent call last):", printed)
        self.assertIn("During handling of the above exception, another exception occurred:", printed)
        self.assertIn('psycopg.errors.UniqueViolation: duplicate key value violates unique constraint "person_email_key" (SQLSTATE 23505', printed)
        self.assertIn('jaaql.exceptions.jaaql_interpretable_handled_errors.UnhandledQueryError: duplicate key value violates unique constraint '
                      '"person_email_key" (SQLSTATE 23505; schema public, table person, constraint person_email_key; not logged: DETAIL)', printed)

    def test_the_warning_the_interface_logs(self):
        handled = handled_error_from_database_error(self.refused(*CASES[3][1:3]), "query")
        with self.assertLogs(level=logging.WARNING) as logs:
            DBPGInterface.log_warning(type("Logging", (), {"logging": True})(), handled)
        self.assertNoValue("\n".join(logs.output), "the warning")
        self.assertIn('violates check constraint "person_age_check" (SQLSTATE 23514', logs.output[0])


class TestWhatIsShownAsItIs(unittest.TestCase):
    """An error the server did not raise, and one whose fields cannot all be read, never make JAAQL's logging fail"""

    def test_an_error_of_the_client_library(self):
        error = psycopg.OperationalError("consuming input failed: server closed the connection unexpectedly")
        self.assertIsNone(logged_errors.database_error_line(error))
        self.assertEqual(str(error), logged_errors.loggable(error))
        self.assertEqual("'no route'", logged_errors.loggable(KeyError("no route")))

    def test_an_error_with_some_of_its_fields(self):
        class Raised(psycopg.errors.DiskFull):
            diag = type("Diag", (), {"sqlstate": "53100"})()

        self.assertEqual("x (SQLSTATE 53100)", logged_errors.loggable(Raised("x\nDETAIL:  " + EMAIL)))
        try:
            raise Raised("x")
        except Raised:
            printed = logged_errors.format_exc()
        self.assertTrue(printed.startswith("Traceback (most recent call last):\n"), printed)
        self.assertTrue(printed.endswith("Raised: x (SQLSTATE 53100)\n"), printed)


class TestTheAnswerAndTheLog(PostgresCase):
    """
    A request's statement refused by the database, through InterpretJAAQL and DBPGInterface as /submit runs it, logging as a box logs: the
    error it raises, from which the client's answer is made, carries every field; what JAAQL printed and logged carries none of the values
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        address, port, _, cls.pool_user, password = DBInterface.fracture_uri(admin_uri())
        with psycopg.connect(cls.test_uri, autocommit=True) as conn:
            try:
                conn.execute("CREATE SCHEMA jaaql_extension")
                conn.execute("GRANT USAGE ON SCHEMA jaaql_extension TO PUBLIC")
                conn.execute("CREATE EXTENSION jaaql")
            except psycopg.Error as ex:
                raise unittest.SkipTest("the jaaql extension is not available: " + str(ex))
        cls.interface = create_interface(LOGGED_CONFIG, address, port, TEST_DATABASE, cls.pool_user, password)

    @classmethod
    def tearDownClass(cls):
        pool = DBPGInterface.HOST_POOLS.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        DBPGInterface.HOST_POOLS_QUEUES.get(cls.pool_user, {}).pop(TEST_DATABASE, None)
        if pool is not None:
            pool.close()
        super().tearDownClass()

    def test_a_request_refused_by_the_database(self):
        requests = [
            ("INSERT INTO person (email, name) VALUES (:email, :name)", {"email": EMAIL, "name": OTHER_NAME}, "Key (email)=(" + EMAIL + ")"),
            ("SELECT book(:email, :name)", {"email": OTHER_EMAIL, "name": ""}, "No name given for " + OTHER_EMAIL),
            ("SELECT book(:email, :name)", {"email": EMAIL, "name": OTHER_NAME}, "Key (email)=(" + EMAIL + ")"),
        ]
        for query, parameters, detail in requests:
            with self.subTest(query=query, parameters=parameters):
                printed = io.StringIO()
                with self.assertLogs(level=logging.WARNING) as logs, contextlib.redirect_stderr(printed):
                    with self.assertRaises(JaaqlInterpretableHandledError) as raised:
                        InterpretJAAQL(self.interface).transform({"query": query, "parameters": parameters})
                answer = raised.exception
                self.assertEqual(422, answer.response_code)
                self.assertIn("\nDETAIL:  " + detail, answer.message)
                self.assertEqual(detail, answer.descriptor["message_detail"][:len(detail)])
                logged = printed.getvalue() + "\n".join(logs.output)
                self.assertNoValue(logged, "what JAAQL printed and logged")
                self.assertIn("Traceback (most recent call last):", logged)
                self.assertIn("not logged: DETAIL", logged)
                self.assertNotIn("DETAIL:", logged)

    def test_a_raise_that_names_a_value_of_the_request(self):
        # A procedure's own message quoting a parameter: the request's values are left out of the line, as a report leaves them out
        inputs = {"query": "SELECT find(:email)", "parameters": {"email": OTHER_EMAIL}}
        printed = io.StringIO()
        with slow_queries.request_scope("/submit", "POST", "/api/submit"), self.assertLogs(level=logging.WARNING) as logs, \
                contextlib.redirect_stderr(printed):
            slow_queries.note_application(inputs)
            with self.assertRaises(JaaqlInterpretableHandledError) as raised:
                InterpretJAAQL(self.interface).transform(json.loads(json.dumps(inputs)))
        self.assertIn("No person with the address " + OTHER_EMAIL, raised.exception.message)
        logged = printed.getvalue() + "\n".join(logs.output)
        self.assertNoValue(logged, "what JAAQL printed and logged")
        self.assertIn("No person with the address <redacted> (SQLSTATE P0001", logged)


def _postgres_binaries():
    for directory in sorted(glob.glob("/usr/lib/postgresql/*/bin"), key=lambda path: int(re.sub(r"\D", "", path) or 0), reverse=True):
        if all(os.access(os.path.join(directory, tool), os.X_OK) for tool in ("postgres", "initdb")):
            return directory
    return None


def _entrypoint_line():
    here = os.path.dirname(os.path.abspath(__file__))
    for path in (os.path.join(here, "..", "..", "docker", "entrypoint.sh"), "/entrypoint.sh"):
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as script:
                for script_line in script:
                    started = re.fullmatch(r"\s*docker-entrypoint\.sh postgres (.*?)(\$\(.*)?&\s*", script_line.rstrip("\n"))
                    if started:
                        return started
    return None


def entrypoint_settings():
    """The -c settings docker/entrypoint.sh starts PostgreSQL with (the image keeps the script as /entrypoint.sh)"""
    started = _entrypoint_line()
    if started is None:
        return None
    tokens = shlex.split(started.group(1))
    # Not listen_addresses, which the entrypoint takes from a variable (the loopback, or every address on a developer's box): the server
    # here listens on its socket only
    return [tokens[i + 1] for i in range(len(tokens) - 1) if tokens[i] == "-c" and not tokens[i + 1].startswith("listen_addresses=")]


def entrypoint_filter():
    """The command docker/entrypoint.sh pipes PostgreSQL's log through, as sh runs it"""
    started = _entrypoint_line()
    piped = re.search(r"\|\s*(.*?)\s*(>&2\s*)?$", started.group(2) or "") if started is not None else None
    return piped.group(1) if piped else None


PG_BIN = _postgres_binaries()
RUN_AS = None
if PG_BIN is not None and hasattr(os, "geteuid") and os.geteuid() == 0:
    RUN_AS = "postgres"


@unittest.skipUnless(PG_BIN and hasattr(os, "geteuid"), "PostgreSQL's server binaries are not here (/usr/lib/postgresql/<major>/bin)")
class TestThePostgresServerLog(LogCase):
    """
    PostgreSQL started with the entrypoint's settings writes no value of a refused statement, parameterised as JAAQL sends them, on a data
    directory this image makes and on one an older image made, whose postgresql.conf and postgresql.auto.conf the image never rewrites:
    here they even ask for the verbose log. The same older directory started as its files say writes the values, as the boxes' servers did
    """

    @classmethod
    def setUpClass(cls):
        cls.settings = entrypoint_settings()
        cls.filter = entrypoint_filter()
        if cls.settings is None:
            raise unittest.SkipTest("docker/entrypoint.sh is not here")
        cls.root = tempfile.mkdtemp(prefix="jaaql-test-server-log-")
        cls.give(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, ignore_errors=True)

    @classmethod
    def give(cls, path):
        if RUN_AS is not None:
            shutil.chown(path, RUN_AS, RUN_AS)

    def run_as(self, command, **kwargs):
        return subprocess.run(command, user=RUN_AS, check=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **kwargs)

    def data_directory(self, name, older):
        data = os.path.join(self.root, name)
        self.run_as([os.path.join(PG_BIN, "initdb"), "-D", data, "-A", "trust", "-U", "postgres", "--no-sync"])
        if older:
            # As an older image's first boot left it (docker/jaaql.sql's ALTER SYSTEM), with an operator's verbose log on top
            with open(os.path.join(data, "postgresql.conf"), "a", encoding="utf-8") as conf:
                conf.write("log_error_verbosity = verbose\nlog_lock_waits = off\n")
            with open(os.path.join(data, "postgresql.auto.conf"), "a", encoding="utf-8") as conf:
                conf.write("max_connections = '300'\njit = 'off'\nlog_error_verbosity = 'verbose'\nlog_lock_waits = 'off'\n")
        return data

    @contextlib.contextmanager
    def server(self, data, settings):
        sockets = tempfile.mkdtemp(prefix="sock-", dir=self.root)
        self.give(sockets)
        log_path = os.path.join(self.root, os.path.basename(data) + ("-entrypoint" if settings else "-files") + ".log")
        command = [os.path.join(PG_BIN, "postgres"), "-D", data, "-k", sockets, "-c", "listen_addresses="]
        for setting in settings:
            command += ["-c", setting]
        with open(log_path, "wb") as log:
            server = subprocess.Popen(command, user=RUN_AS, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                try:
                    psycopg.connect(host=sockets, user="postgres", dbname="postgres", connect_timeout=2).close()
                    break
                except psycopg.OperationalError:
                    if server.poll() is not None:
                        self.fail("PostgreSQL did not start:\n" + open(log_path, encoding="utf-8").read())
                    time.sleep(0.05)
            yield lambda: psycopg.connect(host=sockets, user="postgres", dbname="postgres", autocommit=True), log_path
        finally:
            server.send_signal(2)
            server.wait(30)

    def refuse_everything(self, connect):
        with connect() as conn:
            conn.execute(SCHEMA)
            conn.execute("INSERT INTO person (email, name, age) VALUES (%s, %s, 30), (%s, %s, 40)", [EMAIL, NAME, THIRD_EMAIL, THIRD_NAME])
        for _, statement, parameters, _, _ in SERVER_LOG_CASES:
            with connect() as conn, self.assertRaises(psycopg.Error):
                conn.execute(statement, parameters)
        # A deadlock: each holds the row the other updates next. The first waits more than deadlock_timeout (1 s) before the second
        # closes the circle, so both waits are in the log; PostgreSQL fails the second, and the first goes on
        first, second = connect(), connect()
        first.autocommit = second.autocommit = False
        update = "UPDATE person SET age = %s WHERE email = %s"
        first.execute(update, [31, EMAIL])
        second.execute(update, [41, THIRD_EMAIL])
        failures = []

        def then(conn, parameters):
            try:
                conn.execute(update, parameters)
                conn.commit()
            except psycopg.errors.DeadlockDetected:
                failures.append(parameters)
                conn.rollback()

        waiting = threading.Thread(target=then, args=(first, [32, THIRD_EMAIL]))
        waiting.start()
        time.sleep(1.3)
        then(second, [42, EMAIL])
        waiting.join(30)
        first.close()
        second.close()
        self.assertEqual([[42, EMAIL]], failures)

    def read(self, log_path, filtered=False):
        # filtered: as the container's output shows it, through the entrypoint's filter
        with open(log_path, encoding="utf-8") as log:
            if not filtered:
                return log.read()
            return subprocess.run(["sh", "-c", self.filter], stdin=log, stdout=subprocess.PIPE, check=True).stdout.decode("utf-8")

    def test_the_entrypoint_starts_postgres_with_a_terse_log(self):
        self.assertIn("log_error_verbosity=terse", self.settings)
        self.assertIn("log_lock_waits=on", self.settings)
        self.assertIn("log_line_prefix=%m [%p] %e ", self.settings)
        self.assertTrue(self.filter and self.filter.startswith("sed -u "), self.filter)

    def test_on_a_new_and_on_an_older_data_directory(self):
        for name, older in (("new", False), ("older", True)):
            with self.subTest(name):
                data = self.data_directory(name, older)
                with self.server(data, self.settings) as (connect, log_path):
                    with connect() as conn:
                        shown = conn.execute("SELECT name, setting, source FROM pg_settings WHERE name IN ('log_error_verbosity', "
                                             "'log_lock_waits') ORDER BY name").fetchall()
                    self.assertEqual([("log_error_verbosity", "terse", "command line"), ("log_lock_waits", "on", "command line")], shown)
                    self.refuse_everything(connect)
                self.assertIn("ERROR:  invalid input syntax for type integer: \"" + EMAIL + "\"", self.read(log_path),
                              "the server itself writes the input it could not read")
                written = self.read(log_path, filtered=True)
                self.assertNoValue(written, "PostgreSQL's log")
                self.assertRegex(written, r"\[\d+\] 22P02 ERROR:  invalid input syntax for type integer: \"<redacted>\"")
                self.assertRegex(written, r"\[\d+\] 00000 LOG:  ")
                for field in ("DETAIL:", "HINT:", "QUERY:", "CONTEXT:"):
                    self.assertNotIn(field, written)
                for refused in SERVER_LOG_ERRORS:
                    self.assertRegex(written, re.escape("ERROR:  " + refused) + r"( at character \d+)?\n")
                self.assertIn("ERROR:  deadlock detected\n", written)
                # The deadlock's statements, which its DETAIL named, in the lock waits' lines
                self.assertRegex(written, r"LOG:  process \d+ detected deadlock while waiting for ShareLock on transaction \d+ after [\d.]+ ms\n"
                                          r".*STATEMENT:  UPDATE person SET age = \$1 WHERE email = \$2")
                self.assertRegex(written, r"LOG:  process \d+ (still waiting for|acquired) ShareLock on transaction \d+ after [\d.]+ ms\n"
                                          r".*STATEMENT:  UPDATE person SET age = \$1 WHERE email = \$2")

    def test_the_older_data_directory_as_its_files_say(self):
        data = self.data_directory("older-files", True)
        with self.server(data, []) as (connect, log_path):
            self.refuse_everything(connect)
        written = self.read(log_path)
        self.assertIn("DETAIL:  Key (email)=(" + EMAIL + ") already exists.", written)
        self.assertIn("Failing row contains", written)


if __name__ == "__main__":
    unittest.main()
