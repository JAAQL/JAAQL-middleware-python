"""
How JAAQL finds the :name arguments of a statement, and the encrypted #name ones (jaaql/interpreter/interpret_jaaql.py,
tokenize_statement): one left-to-right scan that skips, as PostgreSQL reads SQL, -- and /* */ comments, '...' and E'...'
literals, "..." identifiers and $$...$$ or $tag$...$tag$ bodies. A regular expression did this before: any :name followed by an
even number of apostrophes up to the end of the text. A time in a comment, or one apostrophe in a comment, then failed a whole
install with "Missing parameter! Expected to find '00'" (LesBij's Install/double_booking.dba, 2026-09-23), and LesBij's
migrations had to be reworded until their apostrophes came out even.

    python -m unittest jaaql.test.test_tokenize_statement

Needs no database. _tokenize_statement_by_regex is the old code, kept for a match_regex other than the two markers, so each
incident below also shows what the old code read
"""
import time
import unittest

from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.interpreter.interpret_jaaql import InterpretJAAQL, REGEX_enc_query_argument, REGEX_query_argument, TOKEN_CACHE__max_statement_len, \
    _tokenize_statement_by_regex, _tokenize_statement_uncached, tokenize_statement


def names(query, match_regex=REGEX_query_argument):
    return tokenize_statement(query, match_regex)[1]


def old_names(query, match_regex=REGEX_query_argument):
    return _tokenize_statement_by_regex(query, match_regex)[1]


def rejoin(query, match_regex=REGEX_query_argument):
    literals, found = tokenize_statement(query, match_regex)
    sigil = ":" if match_regex == REGEX_query_argument else "#"
    return "".join(literal + sigil + name for literal, name in zip(literals, found)) + literals[-1]


def prepare(query, parameters, **kwargs):
    return InterpretJAAQL(None).pre_prepare_statement(query, parameters, **kwargs)


class TestRecordedIncidents(unittest.TestCase):
    def test_a_time_in_a_comment(self):
        # LesBij Install/double_booking.dba, 2026-09-23: "Missing parameter! Expected to find '00'"
        dba = "-- van 15:00 tot 16:00\nSELECT to_char(now(), 'HH24:MI');\n"
        self.assertEqual(old_names(dba), ("00", "00"))
        self.assertEqual(names(dba), ())
        self.assertEqual(prepare(dba, {}), (dba, {}))

    def test_an_apostrophe_in_a_comment(self):
        # The same day: one apostrophe in a later comment made the quote count odd, and 'HH24:MI' inside a real literal was read
        # as the parameter MI
        dba = "SELECT to_char(now(), 'HH24:MI'), time '00:00';\n-- other people's lessons are not touched\n"
        self.assertEqual(old_names(dba), ("MI", "00"))
        self.assertEqual(names(dba), ())
        self.assertEqual(prepare(dba, {}), (dba, {}))

    def test_a_time_in_a_comment_of_a_migration(self):
        # A migration's comment naming the nightly purge at 03:17 (2026-11-17), with literals after it
        sql = "-- the purge runs at 03:17 every night\nINSERT INTO audit.retention_rule (reason) VALUES ('kept 180 days');\n"
        self.assertEqual(old_names(sql), ("17",))
        self.assertEqual(names(sql), ())

    def test_the_example_on_the_card(self):
        # Here the apostrophe happens to hide both comment times and the literal from the old code too; the scan finds nothing
        # because nothing is outside a comment or a literal
        dba = "-- open 15:00 to 16:00 (people's choice)\nSELECT to_char(now(), 'HH24:MI');\n"
        self.assertEqual(names(dba), ())
        self.assertEqual(prepare(dba, {}), (dba, {}))

    def test_a_parameter_after_such_a_comment_is_still_found(self):
        query = "-- open 15:00 to 16:00 (people's choice)\nSELECT to_char(:moment, 'HH24:MI') -- it's :not_this\nWHERE x = :y"
        self.assertEqual(names(query), ("moment", "y"))
        self.assertEqual(prepare(query, {"moment": "2026-12-10 15:00", "y": 1}),
                         ("-- open 15:00 to 16:00 (people's choice)\nSELECT to_char(%(moment)s, 'HH24:MI') -- it's :not_this\nWHERE x = %(y)s",
                          {"moment": "2026-12-10 15:00", "y": 1}))

    def test_a_missing_parameter_is_still_refused(self):
        with self.assertRaises(HttpStatusException) as raised:
            prepare("SELECT :b -- at 15:00\n", {})
        self.assertEqual(raised.exception.message, "Missing parameter! Expected to find 'b'")


class TestSkipped(unittest.TestCase):
    def test_line_comments(self):
        self.assertEqual(names("SELECT :a -- :no\n, :b"), ("a", "b"))
        self.assertEqual(names("SELECT :a -- :no\r\n, :b"), ("a", "b"))
        self.assertEqual(names("SELECT :a -- :no"), ("a",))
        self.assertEqual(names("SELECT 1--:no\n, :b"), ("b",))

    def test_block_comments_which_nest(self):
        self.assertEqual(names("SELECT :a /* :no /* :no */ :no */ :b"), ("a", "b"))
        self.assertEqual(names("SELECT /* it's */ :a, '/* :no */'"), ("a",))
        self.assertEqual(names("SELECT :a /* :no, never closed"), ("a",))
        self.assertEqual(names("SELECT :a /* -- */ :b"), ("a", "b"))
        self.assertEqual(names("SELECT :a -- /* \n :b */"), ("a", "b"))

    def test_quoted_literals(self):
        self.assertEqual(names("SELECT 'it''s :no', :a, '', :b"), ("a", "b"))
        self.assertEqual(names("SELECT ''':no''', :a"), ("a",))
        self.assertEqual(names("SELECT 'never closed :no"), ())
        self.assertEqual(names("SELECT '\\', :a"), ("a",))
        self.assertEqual(names("SELECT -- not a 'literal\n :a, 'x' -- nor this'\n, :b"), ("a", "b"))

    def test_escape_literals(self):
        self.assertEqual(names("SELECT E'it\\'s :no', :a"), ("a",))
        self.assertEqual(names("SELECT e'\\\\', :a"), ("a",))
        self.assertEqual(names("SELECT E'a''b :no\\\\', :a"), ("a",))
        self.assertEqual(names("SELECT time'\\', :a"), ("a",))
        self.assertEqual(names("E'\\' :no', :a"), ("a",))

    def test_quoted_identifiers(self):
        self.assertEqual(names('SELECT 1 AS "at 15:00", :a'), ("a",))
        self.assertEqual(names('SELECT 1 AS "a"":no", :a, "it\'s"'), ("a",))
        self.assertEqual(names('SELECT "never closed :no'), ())

    def test_dollar_quoted_bodies(self):
        self.assertEqual(names("DO $$ BEGIN PERFORM :no; END $$; SELECT :a"), ("a",))
        self.assertEqual(names("CREATE FUNCTION f() RETURNS int AS $body$ SELECT 1 $$ :no $$ :no $body$ LANGUAGE sql; SELECT :a"), ("a",))
        self.assertEqual(names("SELECT $_t1$ it's :no $_t1$, :a"), ("a",))
        self.assertEqual(names("SELECT $$ never closed :no"), ())

    def test_what_opens_no_dollar_body(self):
        self.assertEqual(names("SELECT $1, :a, $2"), ("a",))
        self.assertEqual(names("SELECT a$b$c, :a, x$$y, :b"), ("a", "b"))
        self.assertEqual(names("SELECT 'x'$1, :a"), ("a",))


class TestUnchanged(unittest.TestCase):
    def test_casts_assignments_and_names(self):
        self.assertEqual(names("SELECT :a::text, x::date, :b :: int"), ("a", "b"))
        self.assertEqual(names("DO $$ BEGIN v := 1; END $$; SELECT :c"), ("c",))
        self.assertEqual(names("v := :p"), ("p",))
        self.assertEqual(names("SELECT :a.b, :a-b, :store.key, (:x,:y), :x||:y, a[1:2]"), ("a.b", "a-b", "store.key", "x", "y", "x", "y", "2"))
        self.assertEqual(names("SELECT :default"), ("default",))

    def test_encrypted_markers(self):
        enc = REGEX_enc_query_argument
        self.assertEqual(names("SELECT #a, %(b)s, :#no, #'literal', '#no', \"#no\", x # y, j #>> '{k}' -- #no\n, #c", enc), ("a", "c"))
        self.assertEqual(names("SELECT #a /* #no */ $$ #no $$", enc), ("a",))
        self.assertEqual(old_names("SELECT #a, x::#no", enc), names("SELECT #a, x::#no", enc))

    def test_the_fragments_rejoin_into_the_statement(self):
        for query in ["SELECT :a, b::text -- :c\n/* :d */ FROM t WHERE e = :e AND f = 'g:h' AND $$:i$$ = :j",
                      "", ":a", "SELECT 1", "x::y:z", "':a", "$$", "--", "/*", "E'"]:
            self.assertEqual(rejoin(query), query)
        query = "SELECT #a, #b -- #c\n"
        self.assertEqual(rejoin(query, REGEX_enc_query_argument), query)

    def test_ordinary_statements_read_as_before(self):
        # Statements without comments, double quotes or dollar bodies, whose literals have no backslash: what the old code read
        for query in [
            "SELECT * FROM person WHERE id = :id AND name LIKE '%' || :name || '%'",
            "SELECT to_char(:at, 'HH24:MI'), :x::date, 'a''b', :y",
            "INSERT INTO t (a, b) VALUES (:a, :b) RETURNING a::text AS c",
            "SELECT :row.number, :store.name FROM x WHERE y IN (:a, :b, :a)",
            "UPDATE w SET v = :v WHERE k = 'k:k' AND l = '' AND m = :m",
        ]:
            self.assertEqual(tokenize_statement(query, REGEX_query_argument), _tokenize_statement_by_regex(query, REGEX_query_argument), query)

    def test_another_match_regex_is_used_as_before(self):
        self.assertEqual(tokenize_statement("SELECT @a, '@b' -- @c\n", r"@([a-z])+"), (("SELECT ", ", '", "' -- ", "\n"), ("a", "b", "c")))

    def test_encrypted_parameters_after_the_plain_ones(self):
        query, found = prepare("SELECT :a, #b -- :c #d at 15:00\n", {"a": 1}, require_presence=False)
        self.assertEqual((query, found), ("SELECT %(a)s, #b -- :c #d at 15:00\n", {"a": 1}))
        query, found = prepare(query, {"b": "x"}, match_regex=REGEX_enc_query_argument, require_presence=False)
        self.assertEqual((query, found), ("SELECT %(a)s, %(b)s -- :c #d at 15:00\n", {"b": "x"}))


class TestCost(unittest.TestCase):
    def test_a_large_statement_is_read_in_linear_time(self):
        # A migration file of about 2 MB with a cast, a parameter, a comment and a literal on every line. The old expression
        # looked from every match to the end of the text, so its time grew with the square of the length: 9 s for the first 4,000
        # of these lines, so about 6 minutes for all of them. The scan reads the text once, in well under a second
        line = "INSERT INTO t (a, b, c) VALUES (:a{i}::int, 'it''s 15:00', $$x$$); -- row {i} at 16:00\n"
        statement = "".join(line.format(i=i) for i in range(25000))
        self.assertGreater(len(statement), TOKEN_CACHE__max_statement_len)
        started = time.perf_counter()
        found = names(statement)
        elapsed = time.perf_counter() - started
        self.assertEqual(found, tuple("a" + str(i) for i in range(25000)))
        self.assertLess(elapsed, 5)

    def test_cached_and_uncached_agree(self):
        unit = "SELECT :a, 'b:c' -- :d\n"
        query = unit * 10
        self.assertEqual(tokenize_statement(query, REGEX_query_argument), _tokenize_statement_uncached(query, REGEX_query_argument))
        copies = TOKEN_CACHE__max_statement_len // len(unit) + 1
        self.assertEqual(names(unit * copies), ("a",) * copies)


if __name__ == "__main__":
    unittest.main()
