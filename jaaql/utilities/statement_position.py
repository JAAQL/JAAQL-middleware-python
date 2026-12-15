"""
Where a database error points in a query that JAAQL sent behind text of its own (the frame query check's PREPARE _jaaql_query_check_<id>
[(unknown, ...)] as <query>; ...): libpq writes the line the error is on, from the text it sent, with a caret under the error (its
reportErrorPosition), so line 1 began with JAAQL's statement name and, being longer than 60 columns, was shown as "LINE 1: ...<some of
JAAQL's text and the query>..." from 50 columns before the error. shown_for_the_query_alone writes that line and its caret again as libpq
writes them for the query sent alone, from the error's position (diag.statement_position) less the length of JAAQL's text, and keeps the
message on the error (ATTR__message), which the error JAAQL answers with takes (handled_error_from_database_error)
"""
import unicodedata

ATTR__message = "jaaql_message"

# libpq's (fe-protocol3.c)
DISPLAY_SIZE = 60
MIN_RIGHT_CUT = 10
LINE__prefix = "LINE %d: "
TRUNCATED = "..."


def _width(ch: str) -> int:
    # The screen columns of a character, as libpq counts them for UTF-8: two for an East Asian wide one, else one
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def error_position_lines(query: str, position: int) -> list | None:
    """
    The line libpq shows for an error at position (1-based, in characters) of query, and the caret line under it, as two strings; None
    when position is not in query
    """
    loc = position - 1
    if loc < 0:
        return None
    text = query.replace("\t", " ")
    columns = []
    scroffset, loc_line, ibeg, iend = 0, 1, 0, -1
    cno = 0
    while cno < len(text):
        ch = text[cno]
        columns.append(scroffset)
        if ch in "\r\n":
            if cno < loc:
                if ch == "\r" or cno == 0 or text[cno - 1] != "\r":
                    loc_line += 1
                ibeg = cno + 1
            else:
                iend = cno
                break
        scroffset += _width(ch)
        cno += 1
    if iend < 0:
        iend = cno
        columns.append(scroffset)
    if loc > cno:
        return None

    beg_trunc = end_trunc = False
    if columns[iend] - columns[ibeg] > DISPLAY_SIZE:
        if columns[ibeg] + DISPLAY_SIZE >= columns[loc] + MIN_RIGHT_CUT:
            while columns[iend] - columns[ibeg] > DISPLAY_SIZE:
                iend -= 1
            end_trunc = True
        else:
            while columns[loc] + MIN_RIGHT_CUT < columns[iend]:
                iend -= 1
                end_trunc = True
            while columns[iend] - columns[ibeg] > DISPLAY_SIZE:
                ibeg += 1
                beg_trunc = True

    head = LINE__prefix % loc_line + (TRUNCATED if beg_trunc else "")
    line = head + text[ibeg:iend] + (TRUNCATED if end_trunc else "")
    caret = " " * (sum(_width(ch) for ch in head) + columns[loc] - columns[ibeg]) + "^"
    return [line, caret]


def shown_for_the_query_alone(ex, sent_before: str, query: str):
    """
    Keeps on ex, a database error raised for sent_before + query (+ whatever followed it), its message with the line and caret libpq shows
    for query sent alone. Left as it is when the error points at no character of query or its message has no such line
    """
    try:
        position = int(ex.diag.statement_position)
    except (AttributeError, TypeError, ValueError):
        return
    shown = error_position_lines(query, position - len(sent_before))
    if shown is None:
        return
    lines = str(ex).split("\n")
    at = next((idx for idx in range(len(lines) - 1) if lines[idx].startswith("LINE ") and lines[idx + 1].strip() == "^"), None)
    if at is not None:
        setattr(ex, ATTR__message, "\n".join(lines[:at] + shown + lines[at + 2:]))


def message_of(ex) -> str:
    """The message of a database error as JAAQL answers it"""
    message = getattr(ex, ATTR__message, None)
    return message if isinstance(message, str) else str(ex)
