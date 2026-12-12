"""
How JAAQL encrypts the #'...' literals of a statement (jaaql/interpreter/interpret_jaaql.py, InterpretJAAQL.encrypt_literals):
the same left-to-right scan that finds the :name and #name arguments (test_tokenize_statement.py), so a #' inside a comment, a
literal, a "..." identifier or a dollar-quoted body is none, and the text after a #' is read once. The expression this replaced,
#'(([^']*)('')*)+', had a repetition inside a repetition: after a #' that was never closed it tried every way of splitting the rest
of the text, four times longer for every two more characters (24 characters took 4.5 s in the 5.3.32 image, so about 40 would hold
a worker for days), and it took a #' wherever it stood, so '#' in an ordinary literal opened an encrypted one.

    python -m unittest jaaql.test.test_encrypt_literals

Needs no database. OLD_REGEX is that expression, which encrypt_literals still uses when it is given as match_regex, so each case
below also shows what the old code did; it is only ever run here on short texts
"""
import base64
import os
import re
import time
import unittest
from unittest import mock

from jaaql.interpreter import interpret_jaaql
from jaaql.interpreter.interpret_jaaql import InterpretJAAQL, REGEX_enc_literals, _scan_encrypted_literals
from jaaql.utilities.crypt_utils import AES__key_length, decrypt_raw

OLD_REGEX = r'#\'(([^\']*)(\'\')*)+\''


def shown(text):
    return "<" + text + ">"


def encrypted(query, match_regex=REGEX_enc_literals):
    # encrypt_literals with every encrypted text shown as <text> instead of its ciphertext
    with mock.patch.object(interpret_jaaql, "encrypt_raw", lambda key, data: shown(data)):
        return InterpretJAAQL(None).encrypt_literals(query, b"key", match_regex=match_regex)


def old_encrypted(query):
    return encrypted(query, OLD_REGEX)


class TestCost(unittest.TestCase):
    def test_a_literal_never_closed_is_read_in_linear_time(self):
        # The card's measurement: 24 characters after an unclosed #' took the old expression 4.5 s
        started = time.perf_counter()
        for query in ["SELECT #'" + "a" * 24, "SELECT #'" + "a" * 1000000, "SELECT #'" + "a''" * 300000,
                      "SELECT #'" + "-- /* $$ \"" * 100000, "SELECT 1 -- " + "#'" * 300000 + "\n, #'" + "a" * 300000]:
            self.assertEqual(encrypted(query), query)
        self.assertLess(time.perf_counter() - started, 5)

    def test_the_expression_is_linear_too(self):
        # REGEX_enc_literals is still the name by which callers choose these literals; its value no longer nests a repetition
        started = time.perf_counter()
        self.assertIsNone(re.search(REGEX_enc_literals, "SELECT #'" + "a" * 1000000))
        self.assertLess(time.perf_counter() - started, 5)

    def test_many_literals_in_a_large_statement(self):
        # As a generated data file has them (Sentinel's reset.data.jsql), with a comment and a literal on every line
        line = "('x{i}', #'value {i}', 'it''s', $$y$$), -- row {i}, #'not encrypted'\n"
        statement = "INSERT INTO t VALUES\n" + "".join(line.format(i=i) for i in range(20000))
        started = time.perf_counter()
        result = encrypted(statement)
        self.assertLess(time.perf_counter() - started, 5)
        self.assertEqual(result, statement.replace("#'value ", "'<value ").replace("', 'it", ">', 'it"))


class TestAsBefore(unittest.TestCase):
    def test_ordinary_statements_encrypt_the_same_literals(self):
        # Without comments, "..." identifiers, dollar bodies, backslashes or a #' inside an ordinary literal: what the old code did
        for query in [
            "INSERT INTO database_user_registry(provider, tenant, database, federation_procedure, client_id, client_secret) VALUES "
            "('Relay Systems', 'default', 'database', '_system.federate', #'{{CLIENT_ID}}', #'{{CLIENT_SECRET}}');",
            "INSERT INTO error (file, user_agent, ip_address) VALUES ('BATON.library.ts', #'Mozilla/5.0 (Windows NT 10.0; Win64; x64)', "
            "#'203.128.56.44'), ('index$docent.html?docent=123456', #'it''s', #'')",
            "SELECT #'a', #'it''s', #'', '#no', x # y, j #>> '{k}', #'a'#'b', ##'c', %(p)s",
            "SELECT 'a''b', #'''quoted''', #'c' || 'd', #'''', 'e'",
            "SELECT 1",
        ]:
            self.assertEqual(encrypted(query), old_encrypted(query), query)

    def test_the_text_is_encrypted_as_written(self):
        # A doubled quote stays doubled in the text that is encrypted, as before
        self.assertEqual(encrypted("SELECT #'it''s', #''"), "SELECT '<it''s>', '<>'")

    def test_a_real_key(self):
        key = base64.urlsafe_b64encode(os.urandom(AES__key_length))
        query = InterpretJAAQL(None).encrypt_literals("INSERT INTO t VALUES (#'jan.jansen@example.com', 'kept') -- #'not this'\n", key)
        self.assertRegex(query, r"^INSERT INTO t VALUES \('[A-Za-z0-9_=-]+\.[A-Za-z0-9_=-]+', 'kept'\) -- #'not this'\n$")
        self.assertEqual(decrypt_raw(key, query.split("'")[1]), "jan.jansen@example.com")

    def test_the_scan_splits_the_statement(self):
        self.assertEqual(_scan_encrypted_literals("A #'b' C #'d''e' F"), (["A ", " C ", " F"], ["b", "d''e"]))
        self.assertEqual(_scan_encrypted_literals("no literal"), (["no literal"], []))

    def test_another_match_regex_is_used_as_before(self):
        self.assertEqual(encrypted("SELECT @'a', '@b' -- @'c'\n", r"@'[a-z]*'"), "SELECT '<a>', '@b' -- '<c>'\n")


class TestSkipped(unittest.TestCase):
    def test_comments(self):
        query = "SELECT 1 -- it's #'not this'\n, #'this' /* #'nor this' /* #'nested' */ */"
        self.assertEqual(encrypted(query), "SELECT 1 -- it's #'not this'\n, '<this>' /* #'nor this' /* #'nested' */ */")
        self.assertEqual(old_encrypted(query), "SELECT 1 -- it's '<not this>'\n, '<this>' /* '<nor this>' /* '<nested>' */ */")

    def test_a_literal_that_ends_in_a_hash(self):
        # The old expression took the #' at the end of '#' as an encrypted literal running to the next quote
        query = "SELECT * FROM t WHERE colour = '#' OR name = 'y'"
        self.assertEqual(encrypted(query), query)
        self.assertEqual(old_encrypted(query), "SELECT * FROM t WHERE colour = ''< OR name = >'y'")

    def test_quoted_identifiers_escape_literals_and_dollar_bodies(self):
        self.assertEqual(encrypted('SELECT 1 AS "#\'no", #\'yes\''), 'SELECT 1 AS "#\'no", \'<yes>\'')
        self.assertEqual(old_encrypted('SELECT 1 AS "#\'no", #\'yes\''), 'SELECT 1 AS "\'<no", #>\'yes\'')
        self.assertEqual(encrypted("SELECT E'it\\'s #', #'yes'"), "SELECT E'it\\'s #', '<yes>'")
        self.assertEqual(encrypted("DO $$ BEGIN PERFORM #'no'; END $$; SELECT $t$ #'no $t$, #'yes'"),
                         "DO $$ BEGIN PERFORM #'no'; END $$; SELECT $t$ #'no $t$, '<yes>'")


class TestNeverClosed(unittest.TestCase):
    def test_the_text_stays_as_it_is(self):
        # The database refuses it as an unterminated literal; the old expression encrypted up to a doubled quote inside it, if any
        for query in ["SELECT #'never closed", "SELECT #'", "SELECT #'it''s never closed"]:
            self.assertEqual(encrypted(query), query)
        self.assertEqual(old_encrypted("SELECT #'it''s never closed"), "SELECT '<it>''s never closed")

    def test_literals_before_it_are_still_encrypted(self):
        self.assertEqual(encrypted("SELECT #'a', #'b"), "SELECT '<a>', #'b")

    def test_one_in_a_comment(self):
        query = "SELECT 1 -- #'\n, #'yes'"
        self.assertEqual(encrypted(query), "SELECT 1 -- #'\n, '<yes>'")
        self.assertEqual(old_encrypted(query), "SELECT 1 -- '<\n, #>'yes'")


if __name__ == "__main__":
    unittest.main()
