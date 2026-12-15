import string
import time
import random

from decimal import Decimal
from jaaql.exceptions.http_status_exception import *
from datetime import datetime
import re
from jaaql.utilities.crypt_utils import encrypt_raw, decrypt_raw_ex
import uuid
import queue
import subprocess
import json
from jaaql.db.db_interface import DBInterface, ECHO__none
from psycopg.errors import OperationalError, Error
from jaaql.utilities.statement_position import shown_for_the_query_alone
from jaaql.constants import KEY__position, KEY__file, KEY__application, KEY__error, KEY__error_row_number, KEY__error_query, \
    KEY__error_set, KEY__error_index, KEY__restrictions, REGEX__dmbs_object_name
from jaaql.exceptions.jaaql_interpretable_handled_errors import handled_error_from_database_error, database_error_descriptor, DatabaseOperationalError, \
    SingletonExpected
from typing import Union
from functools import lru_cache
from jaaql.utilities import slow_queries, server_errors


ERR_malformed_statement = "Malformed query, expecting string or dictionary"
ERR_unknown_assert = "Unknown assert type '%s'. Please use one of %s"
ERR_malformed_parameters = "Malformed parameters! Please send as dictionary"
ERR_malformed_decrypt = "Malformed decryption request! Please send as a list of columns"
ERR_missing_parameter = "Missing parameter! Expected to find '%s'"
ERR_missing_query = "Missing query key from input dictionary"
ERR_canned_queries_off = "Canned queries (application, file and position) are not served here: send the query's SQL as 'query'"
ERR_unused_parameter = "Unused parameter! Supplied with '%s' but was never used"
ERR_polluted_input = "Input polluted. If passing query, only pass parameters as well"
ERR_malformed_query = "Value of 'query' key malformed. Please use a string if you are passing a value to 'query'"
ERR_mistyped_parameter = "Type '%s', for parameter '%s' unexpected. Please provide either a date, string, float, list, Decimal or integer"
ERR_malformed_operation_type = "Operation malformed. Expecting either a list, string or dictionary input"
ERR_assert_expecting = "Assert expecting %s row(s) but received %d row(s)!"
ERR_malformed_join = "Joins only allowed as list or string input at the moment!"
ERR__missing_decrypt_column = "Decrypted column '%s' not found in the result set"
ERR_missing_store = "Missing parameter for store operation '%s'"
ERR_store_parameter_malformatted = "Parameter '%s' for store operation should be a list"
ERR__connection_lost_outcome_unknown = "The connection was lost during a request whose own SQL can commit part of its work (transaction control, or " \
                                       "several statements in one string), so what was persisted is unknown: "

KEY_parameters = "parameters"
KEY_decrypt = "decrypt"
KEY_select = "select"
KEY_where = "where"
KEY_echo = "echo"
KEY_query = "query"
KEY_autocommit = "autocommit"
KEY_order_by = "order by"
KEY_group_by = "group by"
KEY_assert = "assert"
KEY_join = "join"
KEY_join_left = "left join"
KEY_join_cross = "cross join"
KEY_join_inner = "inner join"
KEY_join_right = "right join"
KEY_join_full = "full join"
KEY_join_lateral = "lateral join"
KEY_store = "store"
KEY__state = "_state"
KEY_state = "state"
KEY__row_number = "_rowNumber"


class _NoCannedQueries:
    # The canned queries of a box that serves none (jaaql/services/cached_canned_query_service.py, off unless asked for), as the request's own
    # operation reads them: naming one is its malformed request
    @staticmethod
    def get_canned_query(application, file, position):
        raise HttpStatusException(ERR_canned_queries_off, HTTPStatus.BAD_REQUEST)


_NO_CANNED_QUERIES = _NoCannedQueries()

STATEMENT_as = "as"
STATEMENT_argument_begin = "%"
STATEMENT_paren_open = "("
STATEMENT_paren_close = ")"
STATEMENT_space = " "
STATEMENT_empty = ""
STATEMENT_comma = ","
STATEMENT_new_line = "\r\n"
STATEMENT_null = "NULL"

ASSERT_none = None
ASSERT_zero = 0
ASSERT_one = 1
ASSERT_one_plus = "1+"
ASSERT_one_plus_minimum_allowed = 2
ASSERT_one_plus_message = "more than 1"
ASSERT_zero_or_one = "0..1"
ASSERT_allowed = [ASSERT_zero, ASSERT_one, ASSERT_one_plus, ASSERT_zero_or_one]

REGEX_query_argument = r':([a-zA-Z0-9_.\-])+(?=[^\']*(?:\'[^\']*\'[^\']*)*$)'  # Match all :blah not in quotes
REGEX_enc_query_argument = r'#([a-zA-Z0-9_.\-])+(?=[^\']*(?:\'[^\']*\'[^\']*)*$)'  # Match all #blah not in quotes
REGEX_enc_literals = r"#'(?:[^']|'')*'"

PYFORMAT_str = "s"

OPERATOR_none = None
OPERATOR_separators = {
    KEY_select: STATEMENT_comma,
    KEY_where: STATEMENT_space,
    KEY_order_by: STATEMENT_comma,
    KEY_group_by: STATEMENT_comma
}
OPERATOR_joins = [
    KEY_join,
    KEY_join_left,
    KEY_join_cross,
    KEY_join_inner,
    KEY_join_right,
    KEY_join_full,
    KEY_join_lateral
]
SEPARATOR_none = ""
SEPARATOR_space = " "
SEPARATOR_spaces_per_tab = 4

MARKER_DEFAULT = "default"
MARKERS = [MARKER_DEFAULT]


class MarkerPrepare:
    def __init__(self, count):
        self.count = count


# Statements larger than this are tokenized on every call rather than cached, bounding the
# memory the cache can hold (canned/compiled queries are far below this)
TOKEN_CACHE__max_statement_len = 16384

# The two argument markers, :name and the encrypted #name, are found by one left-to-right scan of the statement, as PostgreSQL's
# own lexer reads it, which skips -- and /* */ comments (nested), '...' literals ('' inside, and \' too in an E'...' literal),
# "..." identifiers and $$...$$ or $tag$...$tag$ bodies. A marker straight after a ':' is no argument (a '::' cast), nor is one
# followed by no name character (':=' and the like). The regexes stay the names by which callers choose the marker; any other
# match_regex is tokenized by the regex itself, as before
SCAN__name = re.compile(r"[a-zA-Z0-9_.\-]+")
SCAN__next = {sigil: re.compile("[" + sigil + r"""'"$]|--|/\*""") for sigil in (":", "#")}
SCAN__line_end = re.compile(r"[\r\n]")
SCAN__comment_edge = re.compile(r"/\*|\*/")
SCAN__escape_literal_body = re.compile(r"(?:[^'\\]|\\.|'')*'", re.DOTALL)
SCAN__dollar_tag = re.compile(r"\$(?:[A-Za-z_\x80-\U0010ffff][A-Za-z_0-9\x80-\U0010ffff]*)?\$")
SCAN__sigils = {REGEX_query_argument: ":", REGEX_enc_query_argument: "#"}
# The encrypted literals, #'...' with '' inside for a quote, are found by the same scan: one inside a comment, a literal, a "..."
# identifier or a dollar-quoted body is none, and the text after a #' is read once, in time linear in its length. The nested
# repetition of the expression this replaced, #'(([^']*)('')*)+', tried every way of splitting the text after a #' that was never
# closed, so its time grew fourfold with every two characters (24 took 4.5 s, about 40 would take days)
SCAN__next_encrypted_literal = re.compile(r"""#'|['"$]|--|/\*""")


def _continues_identifier(char: str):
    # What PostgreSQL lets follow the first character of an unquoted name. A '$' or a quote after one of these belongs to that
    # name (foo$bar$, time'12:00'), so it opens no dollar body and no E'...' literal
    return char.isalnum() or char in "_$" or char >= "\x80"


def _quoted_end(query: str, pos: int, quote: str):
    # Just after the quote that closes a '...' literal or a "..." identifier whose text starts at pos, two quotes inside standing
    # for one; -1 when it is never closed
    while True:
        close = query.find(quote, pos)
        if close == -1:
            return -1
        pos = close + 1
        if not query.startswith(quote, pos):
            return pos
        pos += 1


def _skipped_end(query: str, start: int, token: str, length: int):
    # Where the literal, "..." identifier, comment or dollar-quoted body that token opens at start ends, as PostgreSQL's lexer
    # reads it: the end of the text when it is never closed, and start + 1 when token opens none ($1, a$b$)
    if token == "'":
        if start >= 1 and query[start - 1] in "eE" and (start == 1 or not _continues_identifier(query[start - 2])):
            body = SCAN__escape_literal_body.match(query, start + 1)
            return length if body is None else body.end()
        end = _quoted_end(query, start + 1, "'")
        return length if end == -1 else end
    if token == '"':
        end = _quoted_end(query, start + 1, '"')
        return length if end == -1 else end
    if token == "--":
        line_end = SCAN__line_end.search(query, start + 2)
        return length if line_end is None else line_end.end()
    if token == "/*":
        depth = 1
        pos = start + 2
        while depth != 0:
            edge = SCAN__comment_edge.search(query, pos)
            if edge is None:
                return length
            depth += 1 if edge.group() == "/*" else -1
            pos = edge.end()
        return pos
    tag = None if start != 0 and _continues_identifier(query[start - 1]) else SCAN__dollar_tag.match(query, start)
    if tag is None:
        return start + 1
    close = query.find(tag.group(), tag.end())
    return length if close == -1 else close + len(tag.group())


def _scan_statement(query: str, sigil: str):
    literals = []
    names = []
    last_index = 0
    pos = 0
    length = len(query)
    search_next = SCAN__next[sigil].search
    while True:
        found = search_next(query, pos)
        if found is None:
            break
        start = found.start()
        token = found.group()
        if token == sigil:
            name = None if start != 0 and query[start - 1] == ":" else SCAN__name.match(query, start + 1)
            if name is None:
                pos = start + 1
            else:
                literals.append(query[last_index:start])
                names.append(name.group())
                last_index = pos = name.end()
        else:
            pos = _skipped_end(query, start, token, length)
    literals.append(query[last_index:])
    return tuple(literals), tuple(names)


def _scan_encrypted_literals(query: str):
    """
    Splits a statement around its encrypted literals: literals[i] comes before the encrypted literal whose text (between #' and
    the closing quote, '' left as written) is texts[i], and the last literal after the last one. A #' that is never closed is
    no encrypted literal: the text from it on stays as it is, and the database refuses the statement as an unterminated literal
    """
    literals = []
    texts = []
    last_index = 0
    pos = 0
    length = len(query)
    search_next = SCAN__next_encrypted_literal.search
    while True:
        found = search_next(query, pos)
        if found is None:
            break
        start = found.start()
        token = found.group()
        if token == "#'":
            end = _quoted_end(query, start + 2, "'")
            if end == -1:
                break
            literals.append(query[last_index:start])
            texts.append(query[start + 2:end - 1])
            last_index = pos = end
        else:
            pos = _skipped_end(query, start, token, length)
    literals.append(query[last_index:])
    return literals, texts


def _tokenize_statement_by_regex(query: str, match_regex: str):
    literals = []
    names = []
    last_index = 0
    for match in re.finditer(match_regex, query):
        start_pos = match.regs[0][0]
        if start_pos != 0 and query[start_pos - 1] == ":":
            continue
        end_pos = match.regs[0][1]
        literals.append(query[last_index:start_pos])
        names.append(query[start_pos + 1:end_pos])
        last_index = end_pos
    literals.append(query[last_index:])
    return tuple(literals), tuple(names)


def _tokenize_statement_uncached(query: str, match_regex: str):
    sigil = SCAN__sigils.get(match_regex)
    if sigil is None:
        return _tokenize_statement_by_regex(query, match_regex)
    return _scan_statement(query, sigil)


_tokenize_statement_cached = lru_cache(maxsize=1024)(_tokenize_statement_uncached)


def tokenize_statement(query: str, match_regex: str):
    """
    Splits a statement into literal SQL fragments and the argument names found between them: literals[i] comes before
    names[i] and the last literal after the last name, so joining them back with the marker before each name gives the
    statement again. The scan (see _scan_statement) runs once per distinct statement text instead of on every request;
    a statement over TOKEN_CACHE__max_statement_len is scanned on every call, in time linear in its length.
    """
    if len(query) <= TOKEN_CACHE__max_statement_len:
        return _tokenize_statement_cached(query, match_regex)
    return _tokenize_statement_uncached(query, match_regex)


class InterpretJAAQL:

    def __init__(self, db_interface: DBInterface, jaaql_db_interface: DBInterface = None):
        self.db_interface = db_interface
        self.jaaql_db_interface = jaaql_db_interface

    def transform(self, operation: Union[dict, str], *args, slow_query_label: slow_queries.Label = None, **kwargs):
        # One JAAQL query request: its statements' time and its COMMIT's are added up and, over the threshold, reported as a slow query
        # (jaaql/utilities/slow_queries.py). Outside a request or background scope, or with the reports off, nothing is timed.
        # client_sql (passed on to _transform): the SQL is the request's own, supplied or named by it, so nothing it raises is ever a
        # server fault of JAAQL's; otherwise it is JAAQL's own, whose failures may be (jaaql/utilities/server_errors.py)
        measurement = slow_queries.start(slow_query_label, operation, self.db_interface)
        if measurement is None:
            return self._transform(operation, *args, **kwargs)
        try:
            return self._transform(operation, *args, measurement=measurement, **kwargs)
        except BaseException as ex:
            measurement.failure = ex
            raise
        finally:
            measurement.finish()

    def _transform(self, operation: Union[dict, str], conn=None, skip_commit: bool = False, wait_hook: queue.Queue = None,
                   encryption_key: bytes = None, autocommit: bool = False, canned_query_service=None, prevent_unused_parameters: bool = True,
                   do_prepare_only: str = False, and_return_connection_mid_transaction: bool = False, attempt_fetch_domain_types: bool = False,
                   psql: list = None, pre_psql: str = None, prepare_statements: bool = False, measurement: slow_queries.Measurement = None,
                   client_sql: bool = False):
        if (not isinstance(operation, dict)) and (not isinstance(operation, str)):
            raise HttpStatusException(ERR_malformed_operation_type, HTTPStatus.BAD_REQUEST)

        is_dict_operation = isinstance(operation, dict)
        query = {"query": {KEY_query: operation, KEY_assert: None, KEY_decrypt: None, KEY_parameters: {}}}
        is_dict_query = False
        parameters = {}
        past_parameters = {}
        restrictions = {}
        skip_as_restricted = []
        checked_roles_permit = set()
        checked_roles_restrict = set()
        check_required = True
        ret = {}
        err = None
        query_key = None
        # Whether the request's own SQL may have ended its transaction (a COMMIT in it, or one of several statements in one
        # string), so that part of its work may persist even if its connection is lost afterwards: such a request is never re-run
        may_have_committed = False
        # Keys whose statements are server-authored (canned) and single: safe and worthwhile to
        # execute as postgres prepared statements so parse/plan is skipped on hot connections
        canned_keys = set()

        # Reading the operation: what a key missing or a value of another type raises here is the client's malformed request when the
        # operation is (client_sql), answered 400, and JAAQL's own server error otherwise (jaaql/utilities/server_errors.py)
        canned_query_lookups = _NO_CANNED_QUERIES if client_sql and canned_query_service is None else canned_query_service
        with server_errors.reading_request(client_sql):
            if is_dict_operation:
                restrictions = operation.get(KEY__restrictions, {})
                if not isinstance(restrictions, dict):
                    raise HttpStatusException("Malformatted restriction dictionary", HTTPStatus.BAD_REQUEST)
                else:
                    for key, val in restrictions.items():
                        if not isinstance(key, str) or not isinstance(val, str) or not re.match(REGEX__dmbs_object_name, val):
                            raise HttpStatusException("Malformatted restriction dictionary around " + key, HTTPStatus.BAD_REQUEST)

                if len(restrictions) != 0 and do_prepare_only:
                    raise HttpStatusException("Supplying restrictions makes no sense when preparing! Choose one or the other")

                if len(restrictions) != 0 and self.jaaql_db_interface is None:
                    raise Exception("You must provide the jaaql db interface if you plan to check for restrictions")

                query = operation.get(KEY_query)

                if query is None:
                    if client_sql and not all(key in operation for key in (KEY__application, KEY__file, KEY__position)):
                        # Neither SQL nor a canned query named: the client's request, answered as one
                        raise HttpStatusException(ERR_missing_query, HTTPStatus.BAD_REQUEST)
                    canned_query = canned_query_lookups.get_canned_query(operation[KEY__application],
                                                                         operation[KEY__file], operation[KEY__position])
                    query = {"query": {KEY_query: canned_query, KEY_assert: operation.get(KEY_assert), KEY_decrypt: operation.get(KEY_decrypt),
                                       KEY_parameters: {}}}
                    check_required = False
                    canned_keys.add("query")
                else:
                    is_dict_query = isinstance(query, dict)
                    if not is_dict_query:
                        query = {"query": {"query": query, KEY_assert: operation.get(KEY_assert), KEY_decrypt: operation.get(KEY_decrypt),
                                           KEY_parameters: {}}}
                    else:
                        all_replaced = True
                        for key, val in query.items():
                            if isinstance(val, str):
                                all_replaced = False
                                query[key] = {KEY_query: val, KEY_assert: None, KEY_decrypt: None, KEY_parameters: {}}
                            else:
                                if KEY_store in val:
                                    store_all_canned = True
                                    for sub_key, sub_val in val.items():
                                        if sub_key in [KEY_parameters, KEY_decrypt, KEY_store]:
                                            continue
                                        if isinstance(sub_val, str):
                                            all_replaced = False
                                            store_all_canned = False
                                        else:
                                            canned_query = canned_query_lookups.get_canned_query(operation[KEY__application],
                                                                                                 sub_val[KEY__file], sub_val[KEY__position])
                                            val[sub_key] = canned_query
                                    if store_all_canned:
                                        canned_keys.add(key)
                                    if KEY_parameters not in val:
                                        val[KEY_parameters] = {}
                                    if KEY_decrypt not in val:
                                        val[KEY_decrypt] = None
                                else:
                                    fetched_query = None
                                    if isinstance(val[KEY_query], str):
                                        all_replaced = False
                                        fetched_query = val[KEY_query]
                                    else:
                                        fetched_query = canned_query_lookups.get_canned_query(operation[KEY__application],
                                                                                              val[KEY_query][KEY__file], val[KEY_query][KEY__position])
                                        canned_keys.add(key)
                                    query[key] = {KEY_query: fetched_query, KEY_assert: val.get(KEY_assert), KEY_decrypt: val.get(KEY_decrypt),
                                                  KEY_parameters: val.get(KEY_parameters, {})}
                        check_required = not all_replaced

                parameters = operation.get(KEY_parameters, {})
                if client_sql and not isinstance(parameters, dict):
                    raise HttpStatusException(ERR_malformed_parameters, HTTPStatus.BAD_REQUEST)

            unused_orig_parameters = set(parameters.keys())

        # Checked out only once the request has been read: whatever above rejects it raises with no connection to give
        # back (a rejection there used to keep its connection from the pool for good)
        was_conn_none = False
        if conn is None:
            conn = self.db_interface.get_conn()
            was_conn_none = True
        if autocommit:
            conn.autocommit = autocommit
        if is_dict_operation and KEY_autocommit in operation:
            if conn.autocommit != operation[KEY_autocommit]:
                conn.commit()
            conn.autocommit = operation[KEY_autocommit]

        was_store = None
        exc_query_key = None
        exc_row_idx = None
        exc_parameters = None
        exc_query = None
        exc_row_number = None
        exc_state = None

        try:
            if prevent_unused_parameters:
                check_unused = unused_orig_parameters.copy()

                for query_key, query_obj in query.items():
                    was_store = is_dict_query and KEY_store in query_obj
                    if was_store:
                        check_unused -= {query_obj[KEY_store]}
                    else:
                        cur_query = query_obj[KEY_query]

                        last_query, found_parameter_dictionary = self.pre_prepare_statement(cur_query, parameters, require_presence=False)
                        enc_parameter_dictionary = {}
                        encrypt_parameters = {key: val for key, val in parameters.items() if key not in found_parameter_dictionary}
                        if len(encrypt_parameters) != 0:
                            last_query, enc_parameter_dictionary = self.pre_prepare_statement(last_query, encrypt_parameters,
                                                                                              match_regex=REGEX_enc_query_argument,
                                                                                              encryption_key=encryption_key,
                                                                                              require_presence=False)

                        found_params = {**found_parameter_dictionary, **enc_parameter_dictionary}
                        check_unused -= set(found_params.keys())

                if len(check_unused):
                    raise HttpStatusException(ERR_unused_parameter % list(check_unused)[0], HTTPStatus.BAD_REQUEST)

            for query_key, query_obj in query.items():
                exc_query_key = query_key
                replacement_parameters = {**past_parameters, **parameters, **query_obj[KEY_parameters]}

                to_exec = []
                states = []
                was_store = is_dict_query and KEY_store in query_obj
                if was_store:
                    if query_obj[KEY_store] not in replacement_parameters:
                        raise HttpStatusException(ERR_missing_store % query_obj[KEY_store])
                    if not isinstance(replacement_parameters[query_obj[KEY_store]], list):
                        raise HttpStatusException(ERR_store_parameter_malformatted % query_obj[KEY_store])
                    unused_orig_parameters -= {query_obj[KEY_store]}
                    to_exec = [query_obj[obj[KEY__state]] for obj in replacement_parameters[query_obj[KEY_store]]]
                    states = [obj[KEY__state] for obj in replacement_parameters[query_obj[KEY_store]]]
                    iterate_params = replacement_parameters.pop(query_obj[KEY_store])
                    replacement_parameters = [{**replacement_parameters, **{query_obj[KEY_store] + "." + key: val for key, val in cur.items()}}
                                              for cur in iterate_params]
                else:
                    to_exec = [query_obj[KEY_query]]
                    replacement_parameters = [replacement_parameters]
                    states = [None] * len(to_exec)

                if was_store:
                    ret[query_key] = []

                if query_key in restrictions:
                    the_role = restrictions[query_key]
                    if the_role in checked_roles_permit:
                        pass  # We allow!
                    elif the_role in checked_roles_restrict:
                        skip_as_restricted.append(query_key)
                    else:
                        check_query = "SELECT T.has_role FROM check_user_role(%(test_role)s, %(interface_role)s) T;"
                        check_parameters = {
                            "test_role": the_role,
                            "interface_role": self.db_interface.role
                        }
                        check_conn = self.jaaql_db_interface.get_conn()
                        try:
                            permitted = self.jaaql_db_interface.execute_query_fetching_results(check_conn, check_query, check_parameters)["rows"][0][0]
                            if permitted:
                                checked_roles_permit.add(the_role)
                            else:
                                checked_roles_restrict.add(the_role)
                                skip_as_restricted.append(query_key)
                            self.jaaql_db_interface.put_conn(check_conn)
                        except Exception as ex:
                            try:
                                self.jaaql_db_interface.put_conn(check_conn)
                            except:
                                pass
                            raise ex

                skipped_singletons = []

                for cur_query, cur_parameters, cur_row_idx, cur_state in zip(to_exec, replacement_parameters, range(len(to_exec)), states):
                    exc_query = cur_query
                    exc_state = cur_state
                    exc_row_idx = cur_row_idx
                    exc_parameters = cur_parameters
                    exc_row_number = cur_parameters.get(KEY__row_number)
                    last_query, found_parameter_dictionary = self.pre_prepare_statement(
                        cur_query, cur_parameters, for_prepare=do_prepare_only is not False and do_prepare_only is not None,
                        skipped_singletons=skipped_singletons, replace_with_nulls=attempt_fetch_domain_types)

                    enc_parameter_dictionary = {}

                    encrypt_parameters = {key: val for key, val in cur_parameters.items() if key not in found_parameter_dictionary}

                    if len(encrypt_parameters) != 0:
                        last_query, enc_parameter_dictionary = self.pre_prepare_statement(
                            last_query, encrypt_parameters, match_regex=REGEX_enc_query_argument,
                            encryption_key=encryption_key, for_prepare=do_prepare_only is not False and do_prepare_only is not None,
                            skipped_singletons=skipped_singletons, replace_with_nulls=attempt_fetch_domain_types)

                    last_query = self.encrypt_literals(last_query, encryption_key)
                    found_params = {**found_parameter_dictionary, **enc_parameter_dictionary}
                    # Decided before the statement is sent: once it is, a COMMIT in it may take effect even if the connection
                    # is lost before the answer comes back
                    may_have_committed = may_have_committed or self.db_interface.statement_may_end_transaction(last_query)

                    temp_view_name = None
                    provenance_res = None

                    if attempt_fetch_domain_types:
                        described, provenance = self.describe_query_provenance(
                            conn, last_query, found_params, wait_hook=wait_hook,
                            requires_dba_check=check_required and canned_query_service is not None)
                        wait_hook = None
                        check_required = False
                        # In autocommit mode a failed statement cannot poison a transaction, and
                        # SAVEPOINT itself is rejected outside a transaction block
                        provenance_savepoint = False
                        try:
                            if not getattr(conn, "autocommit", False):
                                self.db_interface.execute_query_fetching_results(conn, "SAVEPOINT __jaaql_provenance")
                                provenance_savepoint = True
                            provenance_res = self.fetch_domain_types_via_provenance(conn, last_query, described, provenance)
                            if provenance_savepoint:
                                self.db_interface.execute_query_fetching_results(conn, "RELEASE SAVEPOINT __jaaql_provenance")
                        except Exception:
                            slow_queries.print_exc()
                            provenance_res = None
                            if provenance_savepoint:
                                self.db_interface.execute_query_fetching_results(conn, "ROLLBACK TO SAVEPOINT __jaaql_provenance")

                    if attempt_fetch_domain_types and provenance_res is None:
                        temp_view_name = ''.join(random.choices(string.ascii_letters + string.digits, k=10))
                        last_query = "CREATE TEMP VIEW \"temp_view__" + temp_view_name + "\" AS (" + last_query + ")"
                        self.db_interface.execute_query_fetching_results(conn, last_query, found_params, wait_hook=wait_hook,
                                                                         requires_dba_check=check_required and canned_query_service is not None)
                        last_query = """
WITH RECURSIVE column_hierarchy AS (
	SELECT
		c.column_name,
		c.data_type,
		c.udt_name,
		c.domain_name,
		c.table_catalog,
		c.table_schema,
		c.table_name,
		true AS is_nullable,
		1 AS level
	FROM information_schema.columns c
	WHERE c.table_name =  'temp_view__""" + temp_view_name + """'
		AND c.table_schema = (
			SELECT n.nspname
			FROM pg_namespace n
			WHERE n.oid = pg_my_temp_schema()
		)

	UNION ALL

	SELECT
		ch.column_name,
		ref.data_type,
		ref.udt_name,
		ref.domain_name,
		ref.table_catalog,
		ref.table_schema,
		ref.table_name,
		(ref.is_nullable = 'YES') AS is_nullable,
		ch.level + 1 AS level
	FROM column_hierarchy ch
	JOIN information_schema.views v
		ON v.table_catalog = ch.table_catalog
		AND v.table_schema = ch.table_schema
		AND v.table_name = ch.table_name
	JOIN LATERAL (
		SELECT
			c2.data_type,
			c2.udt_name,
			c2.domain_name,
			c2.table_catalog,
			c2.table_schema,
			c2.table_name,
			c2.is_nullable
		FROM information_schema.view_column_usage u
		JOIN information_schema.columns c2
			ON c2.table_catalog = u.table_catalog
			AND c2.table_schema = u.table_schema
			AND c2.table_name = u.table_name
			AND c2.column_name = u.column_name
		WHERE u.view_catalog = ch.table_catalog
			AND u.view_schema = ch.table_schema
			AND u.view_name = ch.table_name
			AND u.column_name = ch.column_name
			AND c2.udt_name = ch.udt_name
			AND c2.domain_name IS NOT DISTINCT FROM ch.domain_name
		ORDER BY
			c2.table_schema,
			c2.table_name
		LIMIT 1
	) ref ON true
),
deep AS (
	SELECT
		column_name,
		data_type,
		udt_name,
		domain_name
	FROM column_hierarchy
	WHERE level = 1
),
nul AS (
	SELECT
		column_name,
		NOT(bool_or(NOT is_nullable)) AS is_nullable
	FROM column_hierarchy
	GROUP BY column_name
)
SELECT
	d.column_name,
	d.data_type,
	d.udt_name,
	d.domain_name,
	n.is_nullable
FROM deep d
JOIN nul n USING (column_name)
ORDER BY d.column_name;
"""
                        found_params = {}
                    elif do_prepare_only and not attempt_fetch_domain_types and not psql:
                        arg_open = "(" if len(found_params) != 0 else ""
                        arg_close = ")" if len(found_params) != 0 else ""
                        sent_before = "PREPARE _jaaql_query_check_" + do_prepare_only + arg_open + ", ".join(
                            ["unknown" for _ in found_params.keys()]) + arg_close + " as "
                        prepared_query = last_query
                        last_query = sent_before + last_query + "; SET plan_cache_mode = force_generic_plan; "
                        try:
                            self.db_interface.execute_query_fetching_results(conn, last_query, found_params, wait_hook=wait_hook,
                                                                             requires_dba_check=check_required and canned_query_service is not None)
                        except Error as ex:
                            # Its message shows the query's own line and caret, not line 1 as sent, which began with the statement's name
                            shown_for_the_query_alone(ex, sent_before, prepared_query)
                            raise
                        last_query = "EXPLAIN EXECUTE _jaaql_query_check_" + do_prepare_only + arg_open + ", ".join(
                            ["NULL" for _ in found_params.keys()]) + arg_close
                        found_params = {}

                    cur_assert = query_obj.get(KEY_assert)

                    if query_key in skip_as_restricted:
                        res = {
                            "columns": [],
                            "rows": [],
                            "type_codes": []
                        }
                        if cur_assert in (ASSERT_one, ASSERT_zero_or_one):
                            skipped_singletons.append(query_key)

                    elif psql is not None:
                        result = subprocess.run(
                            psql,
                            input=f"{pre_psql}\n{last_query}\n\\gdesc\n",
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            check=True
                        )
                        res = {
                            "columns": ["result"],
                            "rows": [result.stdout],
                            "type_codes": [""]
                        }
                    elif provenance_res is not None:
                        res = provenance_res
                    else:
                        timing = None if measurement is None else []
                        try:
                            res = self.db_interface.execute_query_fetching_results(conn, last_query, found_params, wait_hook=wait_hook,
                                                                                   requires_dba_check=check_required and canned_query_service is not None,
                                                                                   prepare=prepare_statements or query_key in canned_keys,
                                                                                   capture_timing=timing)
                        finally:
                            if measurement is not None:
                                # The #parameters by their values as sent, which the report shows by kind and size as it shows the others
                                measurement.statement(query_key, cur_query, found_parameter_dictionary,
                                                      {key: cur_parameters.get(key) for key in enc_parameter_dictionary}, timing)
                        # Should a statement end the transaction without statement_may_end_transaction foreseeing it
                        may_have_committed = may_have_committed or self.db_interface.has_ended_transaction(conn)

                    if do_prepare_only and not attempt_fetch_domain_types and not psql:
                        self.db_interface.execute_query_fetching_results(conn, "DEALLOCATE _jaaql_query_check_" + do_prepare_only, found_params,
                                                                         wait_hook=wait_hook,
                                                                         requires_dba_check=check_required and canned_query_service is not None)
                    elif attempt_fetch_domain_types and temp_view_name is not None:
                        self.db_interface.execute_query_fetching_results(conn, "DROP VIEW IF EXISTS \"temp_view__" + temp_view_name + "\"", found_params,
                                                                         wait_hook=wait_hook,
                                                                         requires_dba_check=check_required and canned_query_service is not None)

                    wait_hook = None  # We've already checked authentication, we don't need to do it again
                    check_required = False  # We've done the first check, if we have reached here without an exception, user does not need a DBA check

                    if len(res['rows']) == 1 and not was_store:
                        for column, row in zip(res['columns'], res['rows'][0]):
                            past_parameters[query_key + "." + column] = row
                    elif cur_assert == ASSERT_zero_or_one and len(res['rows']) == 0 and not was_store and query_key not in skip_as_restricted:
                        for column in res['columns']:
                            past_parameters[query_key + "." + column] = None

                    if is_dict_query:
                        if was_store:
                            ret[query_key].append(res)
                        else:
                            ret[query_key] = res
                    else:
                        ret = res

                    if cur_assert != ASSERT_none and query_key not in skip_as_restricted:
                        if cur_assert == ASSERT_zero and len(res["rows"]) != ASSERT_zero:
                            raise HttpStatusException(ERR_assert_expecting % (str(ASSERT_zero), len(res["rows"])), HTTPStatus.BAD_REQUEST)
                        elif (cur_assert == ASSERT_one and len(res["rows"]) != ASSERT_one) or (cur_assert == ASSERT_zero_or_one and len(res["rows"]) > ASSERT_one):
                            raise SingletonExpected(exc_query_key, descriptor={
                                "row_count": len(res["rows"]),
                                "columns": res["rows"],
                                "rows": res["columns"],
                                "type_codes": res["type_codes"]
                            })
                        elif cur_assert == ASSERT_one_plus and len(res["rows"]) < ASSERT_one_plus_minimum_allowed:
                            raise HttpStatusException(ERR_assert_expecting % (str(ASSERT_one_plus_message), len(res["rows"])), HTTPStatus.BAD_REQUEST)

                    if query_obj[KEY_decrypt] is not None and query_key not in skip_as_restricted:
                        missing = [param for param in query_obj[KEY_decrypt] if param not in res["columns"]]
                        if len(missing) != 0:
                            raise HttpStatusException(ERR__missing_decrypt_column % missing)

                        if len(query_obj[KEY_decrypt]) != 0:
                            res["rows"] = [
                                [decrypt_raw_ex(encryption_key, val) if col in query_obj[KEY_decrypt] and val is not None else val for val, col in
                                 zip(row, res["columns"])] for row in res["rows"]]
        except Exception as ex:
            slow_queries.print_exc()
            raised = ex
            try:
                if isinstance(ex, OperationalError) and was_conn_none and not conn.autocommit and self.db_interface.is_connection_closed(conn):
                    if may_have_committed:
                        # Its own SQL may have committed part of the request before the connection went, and a re-run would
                        # apply that part again: answered as it stands, like a COMMIT lost in flight
                        err = outcome_unknown(DatabaseOperationalError(message=ERR__connection_lost_outcome_unknown + str(ex),
                                                                       descriptor=database_error_descriptor(ex)))
                    else:
                        # The connection was lost mid-request and its uncommitted transaction with it, so nothing persisted: the
                        # request is re-run from the start on a fresh connection by the caller that owns it (submit,
                        # execute_supplied_statement). Not under autocommit, where earlier statements have committed and the
                        # failing one may have, and not on a connection the caller lent, whose transaction is the caller's
                        err = ConnectionLostError(str(ex))
                elif isinstance(ex, Error):
                    err = handled_error_from_database_error(ex, query_key)
                elif is_dict_query:
                    if isinstance(ex, JaaqlInterpretableHandledError):
                        err = ex
                        err.set = exc_query_key
                    else:
                        new_ex = HttpStatusException(str(ex))
                        if isinstance(ex, HttpStatusException):
                            new_ex.response_code = ex.response_code
                        if getattr(ex, ATTR__reported_by_the_verifier, False):
                            setattr(new_ex, ATTR__reported_by_the_verifier, True)
                        ex = new_ex

                        ex.message = {
                            KEY__error: ex.message,
                            KEY__error_set: exc_query_key,
                            KEY__error_query: exc_query,
                            KEY_parameters: exc_parameters
                        }
                        if was_store:
                            ex.message[KEY__error_row_number] = exc_row_number
                            ex.message[KEY__error_index] = exc_row_idx
                            ex.message[KEY_state] = exc_state

                        err = ex
                else:
                    err = ex
            except Exception:
                # Working out the answer reads what the database raised. Failing to must not skip handing the connection back
                # below, so the error is answered as raised
                slow_queries.print_exc()
                err = ex
            # Answered as a client error whatever caused it, so a server fault behind it is noted here, where its cause is still known
            server_errors.transform_failed(raised, err, client_sql, self.db_interface, exc_query_key, exc_query)

        #
        # and_return_connection_mid_transaction
        # err

        # An error raised at COMMIT (a deferred constraint) belongs to no one statement. It is attributed to the request's
        # query set when there is only one, as the same error raised by that set's statement would be
        commit_error_set = next(iter(query)) if len(query) == 1 else None
        if err is None and may_have_committed and was_conn_none and not conn.autocommit and self.db_interface.is_connection_closed(conn):
            # Closed before JAAQL's COMMIT is sent, which put_conn_handle_error would answer as retriable (ConnectionLostError): not
            # when the request's own SQL may already have committed
            err = outcome_unknown(DatabaseOperationalError(message=ERR__connection_lost_outcome_unknown + "the connection was closed before COMMIT"))
            # Noted as the server's whoever wrote the SQL: nothing was raised here for transform_failed to see
            server_errors.transform_failed(err, err, client_sql, self.db_interface)
        ending = None
        if measurement is not None and (was_conn_none or not and_return_connection_mid_transaction):
            # A deferred constraint trigger runs at COMMIT, so the COMMIT's time is the query's too
            measurement.ended_with = "COMMIT" if err is None and not (was_conn_none and skip_commit) else "ROLLBACK"
            ending = time.perf_counter()
        try:
            if was_conn_none:
                self.db_interface.put_conn_handle_error(conn, err, skip_commit=skip_commit, commit_error_set=commit_error_set)
            elif not and_return_connection_mid_transaction:
                self.db_interface.handle_error(conn, err, commit_error_set=commit_error_set)
            elif err is not None:
                raise err
        except Exception as ending_failure:
            if err is None:
                # The COMMIT was refused, and is answered as the statement's error would be
                server_errors.commit_failed(ending_failure, client_sql, self.db_interface, commit_error_set)
            raise
        finally:
            if ending is not None:
                measurement.end_seconds = time.perf_counter() - ending

        if is_dict_query:
            ret["_restrictions"] = skip_as_restricted

        return ret

    def render_cur_operation(self, operation):
        if isinstance(operation, dict):
            echo = ECHO__none
            assert_ = ASSERT_none
            parameters = {}
            decrypt_columns = {}

            if KEY_query not in operation:
                raise HttpStatusException(ERR_missing_query, HTTPStatus.BAD_REQUEST)

            if KEY_parameters in operation:
                if not isinstance(operation[KEY_parameters], dict):
                    raise HttpStatusException(ERR_malformed_parameters, HTTPStatus.BAD_REQUEST)
                parameters = operation[KEY_parameters]

            if KEY_decrypt in operation:
                if not isinstance(operation[KEY_decrypt], list):
                    raise HttpStatusException(ERR_malformed_parameters, HTTPStatus.BAD_REQUEST)
                decrypt_columns = operation[KEY_decrypt]

            if KEY_assert in operation:
                assert_ = operation[KEY_assert]
                if KEY_assert not in ASSERT_allowed:
                    raise HttpStatusException(ERR_unknown_assert % (assert_, ", ".join(ASSERT_allowed)),
                                              HTTPStatus.BAD_REQUEST)

            if KEY_echo in operation:
                echo = operation[KEY_echo]

            query = self.render_dict_operation(operation[KEY_query])
            return query, parameters, decrypt_columns, echo, assert_
        elif isinstance(operation, str):
            return operation, {}, ECHO__none, ASSERT_none
        else:
            raise HttpStatusException(ERR_malformed_statement, HTTPStatus.BAD_REQUEST)

    def render_dict_operation(self, query):
        if isinstance(query, dict):
            return self.render_statement_from_dict(query)
        elif isinstance(query, str):
            return query
        else:
            raise HttpStatusException(ERR_malformed_statement, HTTPStatus.BAD_REQUEST)

    def get_format_type(self, key, value):
        # There is not an error below. psycopg2 _requires_ that the format is always string
        if isinstance(value, str):
            return PYFORMAT_str
        elif isinstance(value, bytes):
            return PYFORMAT_str
        elif isinstance(value, int):
            return PYFORMAT_str
        elif isinstance(value, float):
            return PYFORMAT_str
        elif isinstance(value, datetime):
            return PYFORMAT_str
        elif isinstance(value, uuid.UUID):
            return PYFORMAT_str
        elif isinstance(value, list):
            return PYFORMAT_str
        elif type(value).__name__ == "date":
            return PYFORMAT_str
        elif isinstance(value, Decimal):
            return PYFORMAT_str
        else:
            raise HttpStatusException(ERR_mistyped_parameter % (type(value).__name__, key), HTTPStatus.BAD_REQUEST)

    def render_statement(self, statement):
        parameters = {}

        if isinstance(statement, str):
            query = statement
        elif isinstance(statement, dict):
            query, parameters = self.render_statement_from_dict(statement)
        else:
            raise HttpStatusException(ERR_malformed_statement, HTTPStatus.BAD_REQUEST)

        return query, parameters

    def render_statement_from_dict(self, statement, depth=0):
        query = ""

        custom_operators = {
            KEY_select: self.render_select
        }

        i = 0
        for key, val in statement.items():
            trans_key = key.lower()

            if i != 0:
                query += STATEMENT_new_line

            query += trans_key.upper()

            render_function = custom_operators.get(trans_key, self.render_element)
            if trans_key in OPERATOR_joins:
                render_function = self.render_join

            unjoined = render_function(val, trans_key, depth)
            query += self.join_line_with_separator(trans_key, 1, unjoined, trans_key in OPERATOR_joins)

            i += 1

        return query

    def get_spaces_depth(self, depth):
        spaces = [SEPARATOR_space] * depth * SEPARATOR_spaces_per_tab
        return SEPARATOR_none.join(spaces)

    def join_line_with_separator(self, operator, depth, elements, is_join=False):
        spaces = self.get_spaces_depth(depth)

        joiner = OPERATOR_separators.get(operator, SEPARATOR_none) + STATEMENT_new_line
        if not is_join:
            joiner += spaces
        joined = joiner.join([str(element) for element in elements])

        return STATEMENT_new_line + spaces + joined

    def render_join(self, element, operator, depth=0, do_join=False):
        spaces = self.get_spaces_depth(depth + 1)

        if isinstance(element, str):
            return element
        elif isinstance(element, list):
            return [cur if ix == 0 else operator.upper() + STATEMENT_new_line + spaces + cur for ix, cur in zip(
                range(len(element)), element)]
        else:
            raise HttpStatusException(ERR_malformed_join, HTTPStatus.BAD_REQUEST)

    def render_select(self, element, operator, depth=0, do_join=False):
        if isinstance(element, dict):
            return [
                self.join_line_with_separator(KEY_select, depth, self.render_element(val, OPERATOR_none, depth))
                + " " + STATEMENT_as + " \"" + key + "\"" for key, val in element.items()]
        else:
            return self.render_element(element, KEY_select, depth)

    def render_element(self, element, operator, depth=0, do_join=False):
        if isinstance(element, list):
            unjoined = [
                self.render_element(sub_element, operator, depth + 1)
                if isinstance(sub_element, list) or isinstance(sub_element, dict) else sub_element
                for sub_element in element
            ]
            return unjoined
        elif isinstance(element, dict):
            opener = STATEMENT_paren_open if depth != 0 else ""
            closer = STATEMENT_paren_close if depth != 0 else ""
            unjoined = [
                opener + self.render_element(operands, " " + new_operator + " ", depth + 1) + closer
                for new_operator, operands in element.items()
            ]
            return unjoined
        else:
            return [element]

    def encrypt_literals(self, query, encryption_key: bytes = None, match_regex: str = REGEX_enc_literals):
        # Every encrypted literal #'...' of the statement becomes '<its text encrypted>', found by _scan_encrypted_literals; any
        # other match_regex is still used as the expression for the literals, as before
        if match_regex == REGEX_enc_literals:
            # The substring check is C-speed and skips the scan for the common case of no encrypted literals
            if "#'" not in query:
                return query
            literals, texts = _scan_encrypted_literals(query)
            parts = []
            for literal, text in zip(literals, texts):
                parts.append(literal)
                parts.append("'" + encrypt_raw(encryption_key, text) + "'")
            parts.append(literals[-1])
            return STATEMENT_empty.join(parts)

        new_query = ""
        last_end_match = 0

        for match in re.finditer(match_regex, query):
            start_pos = match.regs[0][0]
            end_pos = match.regs[0][1]
            match_str = query[start_pos + 2:end_pos - 1]
            new_query += query[last_end_match:start_pos] + "'" + encrypt_raw(encryption_key, match_str) + "'"
            last_end_match = end_pos

        return new_query + query[last_end_match:]

    PROVENANCE__max_view_depth = 8

    def describe_query_provenance(self, conn, query, parameters, wait_hook: queue.Queue = None, requires_dba_check: bool = False):
        provenance = []
        described = self.db_interface.execute_query_fetching_results(
            conn, "SELECT * FROM (" + query + "\n) __jaaql_provenance LIMIT 0", parameters, wait_hook=wait_hook,
            requires_dba_check=requires_dba_check, capture_provenance=provenance)
        return described, provenance

    def fetch_domain_types_via_provenance(self, conn, query, described, provenance):
        null_extended, plan_cost = self.fetch_null_extended_relations(conn, query)
        result_types = self.fetch_result_types_via_temp_view(conn, query)
        if len(result_types) != len(provenance):
            raise Exception("Temp view column count does not match the described result")
        sources = self.resolve_column_provenance_batch(conn, [(table_oid, table_column) for _, table_oid, table_column in provenance])

        rows = []
        for column_name, (data_type, udt_name, domain_name), (type_oid, table_oid, table_column) in zip(
                described["columns"], result_types, provenance):
            source = sources.get((table_oid, table_column))
            if source is None:
                is_nullable = True
            else:
                nspname, relname, attnotnull = source
                is_nullable = not attnotnull or (nspname, relname) in null_extended
            rows.append([column_name, data_type, udt_name, domain_name, is_nullable])

        rows.sort(key=lambda row: row[0])
        return {
            "columns": ["column_name", "data_type", "udt_name", "domain_name", "is_nullable"],
            "rows": rows,
            "type_codes": [],
            "plan_cost": plan_cost
        }

    def fetch_result_types_via_temp_view(self, conn, query):
        temp_view_name = "temp_view__" + ''.join(random.choices(string.ascii_lowercase + string.digits, k=10))
        self.db_interface.execute_query_fetching_results(conn, "CREATE TEMP VIEW \"" + temp_view_name + "\" AS (" + query + ")")
        try:
            res = self.db_interface.execute_query_fetching_results(conn, """
SELECT format_type(COALESCE(bt.oid, t.oid), a.atttypmod) AS data_type,
	COALESCE(bt.typname, t.typname) AS udt_name,
	CASE WHEN t.typtype = 'd' THEN t.typname END AS domain_name
FROM pg_attribute a
JOIN pg_type t ON t.oid = a.atttypid
LEFT JOIN pg_type bt ON t.typtype = 'd' AND bt.oid = t.typbasetype
WHERE a.attrelid = '""" + temp_view_name + """'::regclass
	AND a.attnum > 0
ORDER BY a.attnum""")
        finally:
            try:
                self.db_interface.execute_query_fetching_results(conn, "DROP VIEW IF EXISTS \"" + temp_view_name + "\"")
            except Exception:
                pass
        return res["rows"]

    def resolve_column_provenance_batch(self, conn, pairs):
        view_cache = {}
        current = {}
        results = {}
        for table_oid, table_column in pairs:
            if table_oid and table_column > 0:
                current[(table_oid, table_column)] = (table_oid, table_column)
            else:
                results[(table_oid, table_column)] = None

        for _ in range(self.PROVENANCE__max_view_depth + 1):
            pending = {}
            for origin, cursor in current.items():
                if origin not in results:
                    pending.setdefault(cursor, []).append(origin)
            if len(pending) == 0:
                break
            attributes = self.batch_attribute_lookup(conn, pending.keys())
            for cursor, origins in pending.items():
                attribute = attributes.get(cursor)
                if attribute is None or attribute[4]:
                    for origin in origins:
                        results[origin] = None
                    continue
                relkind, nspname, relname, attnotnull, attisdropped = attribute
                if relkind != "v":
                    for origin in origins:
                        results[origin] = (nspname, relname, attnotnull)
                    continue
                if cursor[0] not in view_cache:
                    viewdef = self.db_interface.execute_query_fetching_results(
                        conn, "SELECT pg_get_viewdef(" + str(int(cursor[0])) + ")")["rows"][0][0].strip().rstrip(";")
                    inner_provenance = []
                    self.db_interface.execute_query_fetching_results(
                        conn, "SELECT * FROM (" + viewdef + "\n) __jaaql_provenance LIMIT 0", capture_provenance=inner_provenance)
                    view_cache[cursor[0]] = inner_provenance
                inner = view_cache[cursor[0]]
                if cursor[1] > len(inner):
                    for origin in origins:
                        results[origin] = None
                    continue
                _, inner_oid, inner_column = inner[cursor[1] - 1]
                if inner_oid and inner_column > 0:
                    for origin in origins:
                        current[origin] = (inner_oid, inner_column)
                else:
                    # The view column is an expression: its type is known but base nullability is not recoverable
                    for origin in origins:
                        results[origin] = (nspname, relname, False)

        for origin in current:
            results.setdefault(origin, None)
        return results

    def batch_attribute_lookup(self, conn, pairs):
        values = ", ".join("(" + str(int(table_oid)) + ", " + str(int(table_column)) + ")" for table_oid, table_column in pairs)
        res = self.db_interface.execute_query_fetching_results(conn, """
SELECT c.oid, a.attnum, c.relkind, n.nspname, c.relname, a.attnotnull, a.attisdropped
FROM pg_class c
JOIN pg_namespace n ON n.oid = c.relnamespace
JOIN pg_attribute a ON a.attrelid = c.oid
WHERE (c.oid, a.attnum) IN (""" + values + ")")
        return {(row[0], row[1]): tuple(row[2:]) for row in res["rows"]}

    def fetch_null_extended_relations(self, conn, query):
        plan_payload = self.db_interface.execute_query_fetching_results(
            conn, "EXPLAIN (VERBOSE, FORMAT JSON) " + query)["rows"][0][0]
        if isinstance(plan_payload, str):
            plan_payload = json.loads(plan_payload)
        null_extended = set()

        def walk(node, is_null_extended):
            if node.get("Parent Relationship") in ("InitPlan", "SubPlan"):
                return
            if is_null_extended and "Relation Name" in node:
                null_extended.add((node.get("Schema"), node["Relation Name"]))
            join_type = node.get("Join Type")
            for child in node.get("Plans", []):
                relationship = child.get("Parent Relationship")
                walk(child, is_null_extended
                     or (join_type == "Left" and relationship == "Inner")
                     or (join_type == "Right" and relationship == "Outer")
                     or join_type == "Full")

        walk(plan_payload[0]["Plan"], False)
        return null_extended, plan_payload[0]["Plan"].get("Total Cost")

    def pre_prepare_statement(self, query, parameters, match_regex: str = REGEX_query_argument, encryption_key: bytes = None,
                              require_presence: bool = True, for_prepare: bool = False, skipped_singletons: list[str] = None,
                              replace_with_nulls: bool = False):
        literals, names = tokenize_statement(query, match_regex)
        prepared_parts = []
        found_parameters = []
        found_parameter_dictionary = {}

        for token_idx, match_str in enumerate(names):
            is_skipped_default = False

            prepared_parts.append(literals[token_idx])

            if match_str not in parameters and for_prepare:
                parameters[match_str] = MarkerPrepare(len(parameters))

            if match_str not in found_parameters:
                if match_str not in parameters and match_str not in MARKERS:
                    if require_presence:
                        missing_str = ERR_missing_parameter % match_str
                        if skipped_singletons is not None and len(skipped_singletons) != 0:
                            missing_str += ". Is it possible the parameter exists in one of the following restricted singletons: " + ", ".join(
                                missing_str) + "?"
                        raise HttpStatusException(missing_str, HTTPStatus.BAD_REQUEST)
                    else:
                        continue
                elif match_str not in parameters and match_str in MARKERS:
                    is_skipped_default = True
                else:
                    found_parameters.append(match_str)
                    param = parameters[match_str]
                    if encryption_key is not None:
                        param = encrypt_raw(encryption_key, param)
                    found_parameter_dictionary[match_str] = param

            if parameters[match_str] is None and not isinstance(parameters[match_str], MarkerPrepare):
                prepared_parts.append(STATEMENT_null)
            else:
                if isinstance(parameters[match_str], MarkerPrepare):
                    if replace_with_nulls:
                        prepared_parts.append("NULL")
                    else:
                        prepared_parts.append("$" + str(int(parameters[match_str].count) + 1))
                else:
                    the_type = self.get_format_type(match_str, parameters[match_str])
                    if is_skipped_default:
                        prepared_parts.append(MARKER_DEFAULT)
                    else:
                        prepared_parts.append(STATEMENT_argument_begin + STATEMENT_paren_open + match_str + STATEMENT_paren_close + the_type)

        prepared_parts.append(literals[-1])

        return STATEMENT_empty.join(prepared_parts), found_parameter_dictionary
