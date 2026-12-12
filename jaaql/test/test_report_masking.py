"""
How a Sentinel report masks the encrypted literals (#'...') of the SQL it shows (jaaql/utilities/slow_queries.py): the database only ever sees
them encrypted, so their text never goes into a report.

- A statement, as the request wrote it (a slow-query report's statements, a server-error report's statement and the request's SQL among its
  inputs), is masked by _masked_statement, which finds the literals with the scan InterpretJAAQL.encrypt_literals encrypts them by: exactly
  those, and nothing else of the statement changes.
- Free text (a message quoting the SQL, the request's other inputs) is masked by _masked. There is no SQL around it to tell which #' opens an
  encrypted literal, so every #' is taken to open one, also one inside another's text: it masks more than the literals, never less.

The expression both used before, #'(?:[^']|'')*', took the #' at the end of an ordinary literal such as '#' for an encrypted literal running
to the next quote: the opening quote of the real one, whose text was then left in the report as written.

    python -m unittest jaaql.test.test_report_masking

Needs no database
"""
import random
import re
import time
import unittest
from unittest import mock

from jaaql.interpreter import interpret_jaaql
from jaaql.interpreter.interpret_jaaql import InterpretJAAQL
from jaaql.utilities import slow_queries, server_errors

PLAINTEXT = "jan.jansen@example.com"
# The ticket's statement: an ordinary literal ending in # before an encrypted one
AFTER_A_HASH = "SELECT colour FROM t WHERE colour = '#' OR email = #'" + PLAINTEXT + "'"
OLD_EXPRESSION = r"#'(?:[^']|'')*'"


def old_masked(text):
    return re.sub(OLD_EXPRESSION, slow_queries.LITERAL__encrypted, text)


def encrypted(query):
    # What the database receives, with every encrypted literal's ciphertext shown as <encrypted>
    with mock.patch.object(interpret_jaaql, "encrypt_raw", lambda key, data: slow_queries.VALUE__encrypted):
        return InterpretJAAQL(None).encrypt_literals(query, b"key")


class Statements:
    """
    Random statements built from tokens, each lexed by PostgreSQL as written: ordinary, E'...' and encrypted literals, "..." identifiers, --
    and /* */ comments, dollar-quoted bodies and plain words. Every encrypted literal's text holds a marker, PLAINTEXT<n>, that appears
    nowhere else; #' appears inside every kind of token, and ordinary literals often end in #. Each statement comes with the statement as it
    should be masked
    """
    INSIDE = ["a", "b", " ", "#", "#'", "'", "''", "--", "/*", "*/", "$", "$$", '"', "\\", "x#", "\n"]

    def __init__(self, seed):
        self.random = random.Random(seed)
        self.count = 0

    def inside(self, forbidden=(), length=6):
        parts = [self.random.choice(self.INSIDE) for _ in range(self.random.randint(0, length))]
        text = "".join(parts)
        for bad in forbidden:
            text = text.replace(bad, "")
        return text

    def token(self):
        kind = self.random.choice(["literal", "literal", "hash_literal", "escape_literal", "identifier", "line_comment", "block_comment",
                                   "dollar", "tagged_dollar", "word", "encrypted", "encrypted"])
        if kind == "encrypted":
            self.count += 1
            text = self.inside(length=3).replace("'", "''") + "PLAINTEXT%d" % self.count + self.inside(length=3).replace("'", "''")
            return "#'" + text + "'", slow_queries.LITERAL__encrypted
        if kind == "literal":
            token = "'" + self.inside().replace("'", "''") + "'"
        elif kind == "hash_literal":
            token = "'" + self.inside().replace("'", "''") + "#'"
        elif kind == "escape_literal":
            token = "E'" + self.inside().replace("\\", "\\\\").replace("'", self.random.choice(["''", "\\'"])) + "'"
        elif kind == "identifier":
            token = '"' + self.inside().replace('"', '""') + '"'
        elif kind == "line_comment":
            token = "--" + self.inside(forbidden=("\n",)) + "\n"
        elif kind == "block_comment":
            token = "/*" + self.inside(forbidden=("/*", "*/", "/", "*")) + "*/"
        elif kind == "dollar":
            token = "$$" + self.inside(forbidden=("$",)) + "$$"
        elif kind == "tagged_dollar":
            token = "$t$" + self.inside(forbidden=("$",)) + "$t$"
        else:
            token = self.random.choice(["SELECT", "colour", "=", "OR", "1", "#", "##", "#>>", ":name", "#name", "::text", "(", ")"])
        return token, token

    def statement(self):
        written, masked = [], []
        for idx in range(self.random.randint(1, 8)):
            token, token_masked = self.token()
            # Straight after the token before it only where that cannot change how either is read: #' after a closing quote is the ticket's case
            separator = "" if idx > 0 and token.startswith("#'") and self.random.random() < 0.5 else self.random.choice([" ", "\n", ", ", " || "])
            written.append(separator + token)
            masked.append(separator + token_masked)
        return "".join(written), "".join(masked)


class TestStatements(unittest.TestCase):
    def test_a_literal_ending_in_a_hash_before_an_encrypted_one(self):
        self.assertEqual(slow_queries._masked_statement(AFTER_A_HASH), "SELECT colour FROM t WHERE colour = '#' OR email = #'<encrypted>'")
        # As the expression used before left it
        self.assertEqual(old_masked(AFTER_A_HASH), "SELECT colour FROM t WHERE colour = '#'<encrypted>'" + PLAINTEXT + "'")

    def test_only_the_literals_that_are_encrypted(self):
        statement = ("SELECT #'a''b' AS x, 'c#' || #'d' -- #'comment'\n, $$#'body'$$, $t$ #'tagged $t$, \"#'id\" AS y, E'\\'#', #'e' "
                     "/* #'block' /* #'nested' */ */")
        self.assertEqual(slow_queries._masked_statement(statement),
                         "SELECT #'<encrypted>' AS x, 'c#' || #'<encrypted>' -- #'comment'\n, $$#'body'$$, $t$ #'tagged $t$, \"#'id\" AS y, "
                         "E'\\'#', #'<encrypted>' /* #'block' /* #'nested' */ */")

    def test_one_never_closed_is_left_as_written(self):
        # JAAQL sends it to the database as written, which refuses the statement as an unterminated literal
        for statement in ["SELECT #'never closed", "SELECT #'", "SELECT #'a', #'b"]:
            self.assertEqual(slow_queries._masked_statement(statement), statement.replace("#'a'", "#'<encrypted>'"))

    def test_a_statement_without_one_is_unchanged(self):
        for statement in ["SELECT 1", "SELECT '#'", "SELECT x # y, j #>> '{k}' -- it's #'s\n"]:
            self.assertEqual(slow_queries._masked_statement(statement), statement)

    def test_random_statements(self):
        statements = Statements(20261212)
        for _ in range(3000):
            statement, expected = statements.statement()
            with self.subTest(statement=statement):
                self.assertEqual(slow_queries._masked_statement(statement), expected)
                # Exactly the literals the database receives encrypted
                self.assertEqual(encrypted(statement), expected.replace(slow_queries.LITERAL__encrypted, "'<encrypted>'"))
                self.assertNotIn("PLAINTEXT", slow_queries._masked(statement))


class TestFreeText(unittest.TestCase):
    def test_a_literal_ending_in_a_hash_before_an_encrypted_one(self):
        # Every #' is taken to open one: the one ending '#' masks the text up to the quote of the real one, which is masked too
        self.assertEqual(slow_queries._masked(AFTER_A_HASH), "SELECT colour FROM t WHERE colour = '#'<encrypted>'<encrypted>'")
        self.assertEqual(server_errors.scrub("ValueError: cannot run SELECT '#', #'" + PLAINTEXT + "' AS e", set()),
                         "ValueError: cannot run SELECT '#'<encrypted>'<encrypted>' AS e")

    def test_as_before_where_no_hash_ends_an_ordinary_literal(self):
        for text in ["cannot run SELECT #'" + PLAINTEXT + "' AS e", "SELECT #'a', #'it''s', #'', x # y", "SELECT #'never closed", "no literal",
                     '{"query": "SELECT #\'a\' AS \\"e\\"", "parameters": {"p": "#\'b\'"}}']:
            self.assertEqual(slow_queries._masked(text), old_masked(text), text)

    def test_one_inside_another(self):
        self.assertEqual(slow_queries._masked("SELECT #'x#''y' AS a, #'#''#' AS b"), "SELECT #'<encrypted>' AS a, #'<encrypted>' AS b")

    def test_linear_time(self):
        started = time.perf_counter()
        for text in ["#'" * 300000, "'#" * 300000 + "#'a'", "#'" + "''" * 300000, "#'#''" * 100000, "'#'" * 200000 + PLAINTEXT,
                     "#'" + "a" * 1000000, "x#'" * 200000 + "'"]:
            slow_queries._masked(text)
            slow_queries._masked_statement(text)
        self.assertLess(time.perf_counter() - started, 5)


class TestOutcome(unittest.TestCase):
    def test_a_failure_quoting_the_statement(self):
        self.assertEqual(slow_queries._outcome(ValueError("cannot run SELECT '#', #'" + PLAINTEXT + "' AS e"), set()),
                         "failed - ValueError: cannot run SELECT '#'<encrypted>'<encrypted>' AS e")


if __name__ == "__main__":
    unittest.main()
