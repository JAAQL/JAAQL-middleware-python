import traceback
from abc import ABC, abstractmethod
from datetime import datetime
import logging
from jaaql.exceptions.http_status_exception import *
from typing import Optional
from jaaql.utilities.utils_no_project_imports import objectify
from jaaql.utilities import slow_queries
import queue

ERR__unknown_echo = "Unknown echo type '%s'. Please use either %s"

KEY_CONFIG__system = "SYSTEM"
KEY_CONFIG__logging = "logging"


RET__echo = "echo"
RET__columns = "columns"
RET__type_codes = "type_codes"
RET__rows = "rows"

DIVIDER__protocol = "://"
DIVIDER__db = "/"
DIVIDER__port = ":"
DIVIDER__password = ":"
DIVIDER__address = "@"

ECHO__none = False
ECHO__debug = "debug"
ECHO__execute = True
ECHO__allowed = [ECHO__none, ECHO__debug, ECHO__execute]

CHAR__newline = "\r\n"

FILE__read = "r"
FILE__query_separator = ";"

ERR__missing_database = "The database name was missing from the connection"


class DBInterface(ABC):

    @abstractmethod
    def __init__(self, config, address: str, username: str):
        self.config = config
        self.output_exceptions = self.config["DEBUG"]["output_query_exceptions"].lower() == "true"
        self.logging = config.get(KEY_CONFIG__system, {KEY_CONFIG__logging: True}).get(KEY_CONFIG__logging, True)
        self.username = username
        self.address = address

    @staticmethod
    def fracture_uri(uri: str, allow_missing_database: bool = False) -> (str, int, str, str, str):
        if DIVIDER__protocol in uri:
            uri = uri.split(DIVIDER__protocol)[1]

        db_split = uri.split(DIVIDER__address)[-1].split(DIVIDER__db)
        address = db_split[0]
        db_name = db_split[1] if len(db_split) > 1 else None

        if not allow_missing_database and db_name is None:
            raise HttpStatusException(ERR__missing_database)

        username, password = DIVIDER__address.join(uri.split(DIVIDER__address)[:-1]).split(DIVIDER__password)
        address, port = address.split(DIVIDER__port)

        return address, port, db_name, username, password

    @abstractmethod
    def get_conn(self):
        pass

    def is_connection_closed(self, conn) -> bool:
        # Overridden by the concrete interface. True when the connection/backend went away, taking any
        # uncommitted transaction with it (so that transaction persisted nothing)
        return False

    def statement_may_end_transaction(self, query: str) -> bool:
        # Overridden by the concrete interface. True when running the text may end the transaction it runs
        # in (a COMMIT of the request's own), so what ran before it may persist whatever happens after
        return True

    def has_ended_transaction(self, conn) -> bool:
        # Overridden by the concrete interface. True when a transactional connection is out of its
        # transaction after a statement succeeded: that statement ended it
        return False

    def log_warning(self, exc):
        # A database error without the values it refused (logged_errors), and without a sign-in's claims, which a procedure's RAISE can
        # quote (slow_queries.note_personal)
        if self.logging:
            logging.warning(slow_queries.loggable(exc), exc_info=False)

    def log_critical(self, exc):
        if self.logging:
            logging.warning(slow_queries.loggable(exc), exc_info=False)

    def __attempt_commit_rollback(self, conn, err, commit: bool = True):
        # Returns the commit failure rather than swallowing it. A failed commit means the transaction
        # did NOT persist, so the caller must not report success. Silently swallowing it turned lost
        # writes into a misleading downstream error - e.g. create_account's CREATE ROLE lost on a
        # connection killed by a \wipe dbms reboot, then "GRANT registered TO <role>" failing with
        # "role does not exist" on the very next statement.
        # commit False (a read_only request): nothing it did may persist, so it is rolled back like a
        # failed request, never left open for whoever handles the connection next to commit
        try:
            if err is None and commit:
                if self.is_connection_closed(conn):
                    # The COMMIT cannot reach the server, so nothing persisted: a caller that owns the
                    # request may re-run it on a fresh connection
                    return ConnectionLostError("the connection was closed before COMMIT")
                self.commit(conn)
            else:
                self.rollback(conn)
        except Exception as ex:
            if err is None and commit:
                self.log_warning(ex)  # commit failed - the transaction did not persist
                return ex
            else:
                self.log_critical(ex)  # error rolling back. It is serious
        return None

    def __err_to_exception(self, err, echo):
        if err is not None:
            if isinstance(err, HttpStatusException) or isinstance(err, JaaqlInterpretableHandledError):
                self.log_warning(err)
                raise err
            else:
                ex = self.handle_db_error(err, echo)
                if ex.response_code in [HTTPStatus.BAD_REQUEST, HTTPStatus.NOT_FOUND, HTTPStatus.UNAUTHORIZED]:
                    self.log_warning(ex)  # Minor error. User made a bad request (bad query, unauthorised etc.)
                else:
                    self.log_warning(ex)  # Serious error, connection failure to db or similar
                raise ex

    def __commit_failure(self, conn, commit_err, commit_error_set):
        # A failed commit persisted nothing (or, lost in flight, possibly did); surface it (instead of the
        # old silent swallow) so the caller cannot treat lost writes as success and hit a misleading error
        # further on. A COMMIT that never reached the server is the retriable marker, so a self-contained
        # caller can re-run on a fresh connection; any other commit failure is a genuine error.
        if isinstance(commit_err, ConnectionLostError):
            return commit_err
        try:
            translated = self.translate_commit_error(conn, commit_err, commit_error_set)
        except Exception as ex:
            # Translating reads what the database raised. Failing to must not cost the answer, nor (put_conn_handle_error) the
            # connection, so the failure is answered untranslated
            self.log_warning(ex)
            translated = None
        if translated is not None:
            # Kept for jaaql/utilities/server_errors.py, which tells a refusal of JAAQL's own COMMIT from the client's by it
            setattr(translated, ATTR__database_error, commit_err)
            return translated
        return HttpStatusException("Commit failed, transaction not persisted: " + str(commit_err),
                                   HTTPStatus.INTERNAL_SERVER_ERROR)

    def translate_commit_error(self, conn, commit_err, error_set: str = None):
        # A deferred constraint raises at COMMIT rather than during its statement. A subclass returns the
        # error the statement path would have handed back for it, attributed to error_set (the request's
        # query set, when it has only one), so the caller sees the same response either way; None keeps the 500
        return None

    def handle_error(self, conn, err, echo=ECHO__none, commit_error_set: str = None):
        commit_err = self.__attempt_commit_rollback(conn, err)
        if err is None and commit_err is not None:
            raise self.__commit_failure(conn, commit_err, commit_error_set)
        self.__err_to_exception(err, echo)

    def put_conn_handle_error(self, conn, err, echo=ECHO__none, skip_commit: bool = False, commit_error_set: str = None):
        commit_failure = None
        try:
            commit_err = self.__attempt_commit_rollback(conn, err, commit=not skip_commit)
            # Decided before the connection goes back: from then on the putback thread is working on it
            if err is None and commit_err is not None:
                commit_failure = self.__commit_failure(conn, commit_err, commit_error_set)
        finally:
            # Whatever ending the transaction or deciding the answer raised, the connection goes back to the pool
            try:
                self.put_conn(conn)
            except Exception as ex:
                self.log_warning(ex)

        if commit_failure is not None:
            raise commit_failure

        self.__err_to_exception(err, echo)

    @abstractmethod
    def put_conn(self, conn):
        pass

    @abstractmethod
    def rollback(self, conn):
        pass

    def execute_query_fetching_results(self, conn, query, parameters=None, echo=ECHO__none, as_objects=False, wait_hook: queue.Queue = None,
                                       requires_dba_check: bool = False, prepare: bool = False, capture_provenance: list = None,
                                       capture_timing: list = None):
        if echo not in ECHO__allowed:
            allowed_echoes = ", ".join([str(allowed_echo) for allowed_echo in ECHO__allowed])
            raise HttpStatusException(ERR__unknown_echo % (str(echo), allowed_echoes), HTTPStatus.BAD_REQUEST)

        if parameters is None:
            parameters = {}

        if echo == ECHO__debug:
            ret = {}
        else:
            new_parameters = {}
            for key, value in parameters.items():
                if value is not None:
                    if isinstance(value, datetime):
                        new_parameters[key] = str(value)
                    else:
                        new_parameters[key] = value

            if requires_dba_check:
                self.check_dba(conn, wait_hook=wait_hook)
                if wait_hook:
                    wait_hook = None

            columns, type_codes, rows = self.execute_query(conn, query, new_parameters, wait_hook, prepare=prepare,
                                                           capture_provenance=capture_provenance, capture_timing=capture_timing)

            ret = {
                RET__columns: columns,
                RET__rows: rows,
                RET__type_codes: type_codes
            }

        if echo != ECHO__none:
            ret[RET__echo] = query

        if as_objects:
            return objectify(ret)
        else:
            return ret

    def read_utf8(self, filename):
        with open(filename, 'rb') as file:
            # Read the first few bytes to check for BOM
            first_bytes = file.read(3)

            # Check for UTF-8-SIG (BOM)
            if first_bytes.startswith(b'\xef\xbb\xbf'):
                # Reopen with 'utf-8-sig' to properly handle BOM
                file = open(filename, FILE__read, encoding='utf-8-sig')
            else:
                # Reopen with 'utf-8' assuming no BOM
                file = open(filename, FILE__read, encoding='utf-8')

            return file

    def execute_script_file(self, conn, file_loc: str = None, as_content: str = None, as_individual=False, commit=True):
        ret = None
        err = None

        if as_individual:
            ret = []

        try:
            if as_content:
                queries = as_content
            else:
                with self.read_utf8(file_loc) as file:
                    queries = file.read()

            if as_individual:
                queries = queries.split(FILE__query_separator)
            else:
                queries = [queries]

            for query in queries:
                if len(query.strip()) != 0:
                    query = query.strip()
                    resp = self.execute_query_fetching_results(conn, query, {}, ECHO__execute)

                    if as_individual:
                        ret.append(resp)
                    else:
                        ret = resp

        except Exception as ex:
            if self.output_exceptions:
                slow_queries.print_exc()
            err = ex

        if commit:
            self.handle_error(conn, err)
            return ret
        else:
            return ret, err

    @abstractmethod
    def check_dba(self, conn, wait_hook: queue.Queue = None):
        pass

    @abstractmethod
    def execute_query(self, conn, query, parameters: Optional[dict] = None, wait_hook: queue.Queue = None, prepare: bool = False,
                      capture_provenance: list = None, capture_timing: list = None):
        # capture_timing, when given, is appended the seconds the statement took once the parallel verifier's verdict was in
        pass

    @abstractmethod
    def commit(self, conn):
        pass

    @abstractmethod
    def handle_db_error(self, err, echo) -> HttpStatusException:
        pass

    @abstractmethod
    def close(self):
        pass
