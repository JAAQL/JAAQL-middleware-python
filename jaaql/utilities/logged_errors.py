"""
What JAAQL's own log (gunicorn.log on a box, the container's output with LOG_TO_OUTPUT=TRUE) says about a statement the database refused:
never the values it refused. PostgreSQL's text of an error, str() of a psycopg error, which JAAQL's answer carries to the client as its
message, quotes them: in its DETAIL (Key (email)=(...) already exists, Failing row contains (...)), its HINT, its QUERY (a statement a
procedure EXECUTEd, its values written into it) and its CONTEXT (that statement again, JSON or COPY data). The image starts PostgreSQL with
log_error_verbosity=terse, so that its own log leaves those out too (docker/entrypoint.sh).

A line here keeps what tells an operator what failed and where: PostgreSQL's primary message as its own log writes it, the SQLSTATE, the
schema, table, column, data type and constraint the error names, where in a procedure it was raised (the PL/pgSQL and SQL function frames of
its CONTEXT, which name a function, its argument types and a line), and which fields the client got that the line leaves out. A JAAQL handled
error (SQLSTATE JQ000: the error records of a generated or handwritten procedure, a JSON array in the primary message) is named by its
records' tables, columns and error codes, without their messages, which can quote a record's key. A data exception (SQLSTATE class 22)
quotes in its primary message itself the input it could not read (invalid input syntax for type integer: "...", value "..." is out of range,
invalid input value for enum ...: "..."), so its quoted text is shown as "<redacted>". An error without a SQLSTATE was raised in the client
library, not by the server, refused no value, and is shown as it is. Only the log changes: the client's answer is built from the exception
itself
"""
import json
import re
import sys
import traceback

import psycopg

from jaaql.constants import SQLStateJaaql
from jaaql.exceptions.http_status_exception import JaaqlInterpretableHandledError

CONTEXT__frame = re.compile(r'(PL/pgSQL function .+ line \d+ at .+|SQL function ".+" (statement \d+|during startup|during inlining))')
RECORD__max_shown = 10
# PostgreSQL quotes an input it could not read as "%s", without escaping a quote inside it: from the first quote to the last is the input
QUOTED__input = re.compile(r'".*"', re.DOTALL)
SQLSTATE__class_data_exception = "22"
VALUE__redacted = "<redacted>"


def _records(records) -> str:
    shown = []
    for record in records[:RECORD__max_shown]:
        if not isinstance(record, dict):
            continue
        where = ".".join(str(record[key]) for key in ("table_name", "column_name") if record.get(key) is not None)
        what = " ".join(part for part in (where, str(record["error_code"]) if record.get("error_code") is not None else None) if part)
        if record.get("index") is not None:
            what += " (row " + str(record["index"]) + ")"
        shown.append(what or "an error record")
    more = len(records) - RECORD__max_shown
    return "JAAQL handled error: " + ("; ".join(shown) or "no error records") + ("; " + str(more) + " more" if more > 0 else "")


def _handled_records(sqlstate, primary):
    # The error records of a JQ000 raise, or None when its primary message is not the JSON array JAAQL raises
    if sqlstate != SQLStateJaaql or not isinstance(primary, str):
        return None
    try:
        records = json.loads(primary)
    except Exception:
        return None
    return records if isinstance(records, list) else None


def without_input(sqlstate, primary: str) -> str:
    """PostgreSQL's primary message without the input a data exception quotes in it"""
    if str(sqlstate or "").startswith(SQLSTATE__class_data_exception) and isinstance(primary, str):
        return QUOTED__input.sub('"' + VALUE__redacted + '"', primary)
    return primary


def line(sqlstate, primary, schema=None, table=None, column=None, datatype=None, constraint=None, context=None, detail=None,
         hint=None, query=None) -> str:
    """One line for an error the server raised, from its fields: none of the values it refused"""
    records = _handled_records(sqlstate, primary)
    first = _records(records) if records is not None else without_input(sqlstate, (primary or "").split("\n")[0])
    names = [label + " " + str(value) for label, value in (("schema", schema), ("table", table), ("column", column), ("data type", datatype),
                                                           ("constraint", constraint)) if value]
    frames, left_out = [], []
    if context:
        context_lines = context.split("\n")
        frames = [context_line for context_line in context_lines if CONTEXT__frame.fullmatch(context_line)]
        if len(frames) != len(context_lines):
            left_out.append("the rest of CONTEXT")
    if records is not None and any(isinstance(record, dict) and record.get("message") for record in records):
        left_out.insert(0, "the records' messages")
    elif records is None and primary and "\n" in primary:
        left_out.insert(0, "the rest of the message")
    left_out[0:0] = [name for name, value in (("DETAIL", detail), ("HINT", hint), ("QUERY", query)) if value]
    parts = ["SQLSTATE " + str(sqlstate)]
    if names:
        parts.append(", ".join(names))
    if frames:
        parts.append("in " + ", called from ".join(frames))
    if left_out:
        parts.append("not logged: " + ", ".join(left_out))
    return first + " (" + "; ".join(parts) + ")"


def database_error_line(ex):
    """
    The line for ex when it is an error the server raised: a psycopg error with a SQLSTATE, or one of JAAQL's own errors made from one
    (jaaql/exceptions/jaaql_interpretable_handled_errors.py: its descriptor holds the error's fields, its message the error's whole text).
    None for any other exception
    """
    if isinstance(ex, psycopg.Error):
        diag = getattr(ex, "diag", None)
        fields = {name: getattr(diag, name, None) for name in ("sqlstate", "message_primary", "schema_name", "table_name", "column_name",
                                                               "datatype_name", "constraint_name", "context", "message_detail",
                                                               "message_hint", "internal_query")}
        if fields["sqlstate"] is None:
            return None
        if fields["message_primary"] is None:
            fields["message_primary"] = str(ex).split("\n")[0]
        return line(*fields.values())
    if isinstance(ex, JaaqlInterpretableHandledError):
        descriptor = ex.descriptor
        if isinstance(descriptor, dict) and descriptor.get("sqlstate") and "message_primary" in descriptor:
            return line(descriptor["sqlstate"], descriptor.get("message_primary"), descriptor.get("schema_name"), ex.table_name,
                        ex.column_name, descriptor.get("datatype_name"), descriptor.get("constraint_name"), descriptor.get("context"),
                        descriptor.get("message_detail"), descriptor.get("message_hint"))
        if isinstance(descriptor, list) and ex.message is None:
            return _records(descriptor)
    return None


def described(ex):
    """database_error_line(ex), and None where describing it raises: never an exception out of describing one, whatever it carries"""
    try:
        return database_error_line(ex)
    except Exception:
        return None


_described = described


def _shown(described_line, hide):
    return described_line if hide is None or described_line is None else hide(described_line)


def loggable(ex, hide=None) -> str:
    """str(ex) as JAAQL's log may show it. hide: what else a database error's line leaves out (the request's own values)"""
    described_line = _shown(_described(ex), hide)
    return str(ex) if described_line is None else described_line


def _type_name(ex) -> str:
    kind = type(ex)
    return kind.__qualname__ if kind.__module__ in ("builtins", "__main__") else kind.__module__ + "." + kind.__qualname__


def _format(ex, seen, outer=None, hide=None) -> list:
    seen.add(id(ex))
    lines = []
    if ex.__cause__ is not None and id(ex.__cause__) not in seen:
        lines += _format(ex.__cause__, seen, hide=hide)
        lines.append("\nThe above exception was the direct cause of the following exception:\n\n")
    elif ex.__context__ is not None and not ex.__suppress_context__ and id(ex.__context__) not in seen:
        lines += _format(ex.__context__, seen, hide=hide)
        lines.append("\nDuring handling of the above exception, another exception occurred:\n\n")
    described_line = _shown(_described(ex), hide)
    if described_line is None and not outer:
        lines += traceback.format_exception(type(ex), ex, ex.__traceback__, chain=False)
    else:
        frames = list(outer or []) + list(traceback.extract_tb(ex.__traceback__))
        if frames:
            lines.append("Traceback (most recent call last):\n")
            lines += traceback.StackSummary.from_list(frames).format()
        if described_line is None:
            lines += traceback.format_exception_only(type(ex), ex)
        else:
            lines.append(_type_name(ex) + ": " + described_line + "\n")
    return lines


def format_exc(ex=None, outer=None, hide=None) -> str:
    """
    traceback.format_exc() (of ex, or of the exception being handled), with every exception of its chain that database_error_line knows
    shown by its line instead of its text. outer: the frames above where ex was caught, shown before its own (a report's, which starts its
    traceback where the request entered JAAQL). hide: what else those lines leave out
    """
    ex = sys.exception() if ex is None else ex
    if ex is None:
        return "NoneType: None\n"
    return "".join(_format(ex, set(), outer, hide))
