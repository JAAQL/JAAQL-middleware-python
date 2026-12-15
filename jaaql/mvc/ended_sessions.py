"""
The end of a session, kept on the server, so that a copy of a session's token taken before its sign-out (on a shared computer, by a browser
extension, from a proxy's log) is refused from that moment on, on every route and in every worker, and after a restart of the container.

A session is one sign-in: every token JAAQL issues carries its id (KEY__session), a random uuid a sign-in mints (a password log-in through
/oauth/token or /oauth/cookie, a sign-in through the identity provider, EasyAuth's) and every refresh of one of its tokens carries over to
the token it issues. So every copy of every token of a session, refreshed or not, names the same session, and another sign-in of the same
person (another browser, a phone) is another session. The validated_ip_address row a token names (ip_id) is not a session: it is one per
account and address, shared by every browser of the person behind that address, so deleting it would end those too, and it is checked at a
refresh only.

A sign-out (POST /logout-cookie, and GET /oidc/logout or /oidc/post-logout where they end the application's session) writes the session of
the token it was sent with into the table ended_session of database jaaql (jaaql/scripts/ended_sessions.sql): its id and how long the row is
kept, nothing else. From then on the token check every request makes (JAAQLModel.verify_auth_token) refuses every token of that session,
in the same query that already reads the session's account, so the check costs no query of its own, and a refresh of any of them is refused
too. A row is kept as long as any token of the session could still be used or refreshed: every such token was issued before the sign-out
(a refresh after it is refused), and a token is accepted until its own expiry (token_expiry_ms) and refreshed until token_refresh_expiry_ms
after it was issued, so the row is kept for the longer of the two after the sign-out, plus an hour (a refresh racing the sign-out, a clock
change). Rows past that are deleted at the next sign-out, at a refresh (at most once a minute in each worker) and at every boot. The
table is JAAQL's own: owned by the jaaql role, which writes it, and nobody else may read or write it. It is made where it is missing in the
transaction that secures database jaaql (JAAQLModel.secure_jaaql_database), so a box that has not got it yet is still closed to everyone
outside it and keeps trying, rather than open with a token check that fails.

The anonymous account (BATON's public frames, a log-in anyone may take) is nobody: its sessions are never written and never looked up.

When ended_session cannot be read or written (the table missing, its rights taken away by hand, a lock held on it, the database out of
reach), no session of a person is served, as none can be told from a signed-out one: every request with one is answered 503, "temporarily
unavailable" (SessionsUnavailable), never with PostgreSQL's own text, and each worker notes why in gunicorn.log at most once a minute. A
visitor of a public page is served as ever. No read or write of the table waits longer than LOCK__wait behind another session's lock, as
the token check every signed-in request of a worker waits for asks one at a time. A sign-out deletes its cookies first, so it signs the
browser out whatever happens on the server: POST /logout-cookie answers 503 with the cookie deleted, so a tool that signed out with its
header learns that its token was not ended on the server; the sign-out through the identity provider goes on to it, and the log says the
session's copies stay usable until they expire.

A token issued before this existed carries no session id. It is still accepted until its own expiry (token_expiry_ms), and its sign-out
ends it, under an id made from its account and the moment it was issued, which every exact copy of it shares; but it is no longer
refreshed, so each person signed in at an upgrade signs in once more, at the latest token_expiry_ms after it.

A session the identity provider ends (an administrator signs the person out there, the account is disabled or deleted, the password is
reset or changed, or every session of the realm is signed out) ends in JAAQL at its next refresh, at the latest token_expiry_ms later: a
refresh of a session that began with a sign-in through Keycloak asks Keycloak's admin API about the account (identity_provider_verdict),
once the refresh's address check has passed. An identity provider that cannot be asked (unreachable, too slow, refusing JAAQL's admin
client, or already waited on by as many requests as a worker lets wait: jaaql/utilities/identity_provider.py) ends nothing: the refresh goes
on, at once when it is busy, and the next one asks again. Keycloak forgetting a session by itself (its own idle timeout, much
shorter than JAAQL's refresh period) ends nothing, and neither does an administrator ending one single Keycloak session (the admin API
cannot tell the two apart; OpenID Connect back-channel logout could, and needs every site's realm client set up for it). Likewise a refresh
of a session of an account made through /accounts whose password (api_key) was changed since is refused and ends that session, as the
token check already refuses its tokens.
"""
import base64
import copy
import hashlib
import hmac
import math
import threading
import time
import urllib.parse
import uuid
from http import HTTPStatus

import jwt
import requests

from jaaql.db.db_utils import execute_supplied_statement, execute_supplied_statement_singleton
from jaaql.exceptions.http_status_exception import HttpStatusException, HttpSingletonStatusException
from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized
from jaaql.utilities import crypt_utils, identity_provider

FILE__ended_sessions = "ended_sessions.sql"

# What a token carries about its session: its id, and for a sign-in through Keycloak the Keycloak user, the moment Keycloak issued the
# sign-in's ID token (its iat, on Keycloak's own clock, which is the clock of every time its admin API answers with) and that ID token's
# fingerprint (a SHA-256), by which the sign-out knows the token it posts to Keycloak is the one kept for this session (is_the_kept_id_token)
KEY__session = "session"
KEY__identity_provider_user = "idp_user"
KEY__identity_provider_issued_at = "idp_iat"
KEY__identity_provider_token = "idp_token"
CLAIMS__session = (KEY__session, KEY__identity_provider_user, KEY__identity_provider_issued_at, KEY__identity_provider_token)

# Tokens issued before sessions had an id: theirs is made from the account and the moment the token was issued
NAMESPACE__token_without_session = uuid.UUID("5d2b0c47-3f4e-4a8e-9a61-7c1f2e8b9d30")

MS__kept_beyond = 3600 * 1000
SECONDS__between_purges = 60
TIMEOUT__identity_provider = (2.05, 3)
SECONDS__between_unreachable_notes = 60

QUERY__session_account = """SELECT A.api_key, EXISTS (SELECT FROM ended_session E WHERE E.session = CAST(:session AS uuid)) AS session_ended
FROM account A WHERE A.id = :id"""
QUERY__session_ended = "SELECT EXISTS (SELECT FROM ended_session E WHERE E.session = CAST(:session AS uuid)) AS session_ended"
QUERY__end_session = """WITH purged AS (DELETE FROM ended_session WHERE kept_until < current_timestamp)
INSERT INTO ended_session (session, kept_until) VALUES (CAST(:session AS uuid), current_timestamp + CAST(:kept_for AS interval))
ON CONFLICT (session) DO UPDATE SET kept_until = greatest(ended_session.kept_until, EXCLUDED.kept_until)"""
QUERY__purge = "DELETE FROM ended_session WHERE kept_until < current_timestamp"

ERR__session_ended = "This session has ended: sign in again"
ERR__sessions_unavailable = ("JAAQL is temporarily unavailable: it cannot check at the moment whether a session was signed out. Please try "
                             "again in a minute")
LINE__sessions_unavailable = ("Table ended_session of database jaaql could not be %s (%s): every request with a person's session is answered "
                              "503 until it can be")
LINE__sign_out_not_kept = ("A sign-out deleted its cookie, but could not write its session into table ended_session of database jaaql (%s): "
                           "a copy of that session's tokens taken before stays usable until it expires, whenever the table can be read again")
# How long a read or write of ended_session may wait behind another session's lock (an ALTER TABLE, a LOCK TABLE, a securing that changes
# the table's owner) before it gives up and the request is answered 503
LOCK__wait = "1s"
SECONDS__between_unavailable_notes = 60
USER__transient_prefix = "lightweight-"

KEY__account_id = "account_id"
KEY__username = "username"
KEY__created = "created"
USERNAME__anonymous = "anonymous"

_last_purge = [0.0]
_purge_lock = threading.Lock()
_admin = {"token": None, "until": 0.0}
_admin_lock = threading.Lock()
_last_unreachable_note = [0.0]
_last_unavailable_note = [0.0]


class SessionsUnavailable(HttpStatusException):
    """
    ended_session could not be read or written: answered 503 with ERR__sessions_unavailable, never PostgreSQL's own text. cookies: the
    Set-Cookie values the answer carries all the same (a sign-out's deleted cookie)
    """

    def __init__(self):
        super().__init__(ERR__sessions_unavailable, HTTPStatus.SERVICE_UNAVAILABLE)
        self.cookies = []


def first_line(ex) -> str:
    # The first line of what failed, as JAAQL's own lines quote PostgreSQL: never what follows it (a DETAIL can hold a row's values)
    message = getattr(ex, "message", None)
    text = (message.get("error") if isinstance(message, dict) else message) if message is not None else str(ex)
    text = str(text or "").strip()
    return text.splitlines()[0][:300] if text else type(ex).__name__


def _note_unavailable(doing: str, ex):
    now = time.monotonic()
    if now - _last_unavailable_note[0] >= SECONDS__between_unavailable_notes:
        _last_unavailable_note[0] = now
        from jaaql.mvc.jaaql_database_rights import loggable
        print(loggable(LINE__sessions_unavailable % (doing, first_line(ex))), flush=True)


def bounded(connection):
    """
    The connection's interface with every transaction of it waiting at most LOCK__wait for a lock (lock_timeout, set transaction-locally
    before its first statement as an interface's session_settings are); the same pool
    """
    made = getattr(connection, "_ended_sessions_bounded", None)
    if made is not None:
        return made
    try:
        made = copy.copy(connection)
        made.session_settings = dict(getattr(connection, "session_settings", None) or {}, lock_timeout=LOCK__wait)
        connection._ended_sessions_bounded = made
    except Exception:
        return connection
    return made


def unavailable(doing: str, ex) -> SessionsUnavailable:
    _note_unavailable(doing, ex)
    return SessionsUnavailable()


def new_session(identity_provider_user: str = None, identity_provider_issued_at=None, id_token: str = None) -> dict:
    """The session claims of a sign-in's first token"""
    claims = {KEY__session: str(uuid.uuid4())}
    if identity_provider_user and isinstance(identity_provider_issued_at, (int, float)):
        claims[KEY__identity_provider_user] = identity_provider_user
        claims[KEY__identity_provider_issued_at] = int(identity_provider_issued_at)
    if id_token:
        claims[KEY__identity_provider_token] = fingerprint(id_token)
    return claims


def fingerprint(id_token: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(id_token.encode("utf-8")).digest()).rstrip(b"=").decode("ascii")


def is_the_kept_id_token(decoded: dict, id_token: str) -> bool:
    """
    Whether id_token is the ID token the sign-in of the session of decoded (a session token JAAQL signed) kept: the one whose fingerprint the
    session carries. A session of a sign-in from before the fingerprint was kept (JAAQL 5.3.39) carries the token's Keycloak user and its iat
    instead, which that token must have
    """
    if not isinstance(id_token, str) or not id_token:
        return False
    kept = decoded.get(KEY__identity_provider_token)
    if isinstance(kept, str):
        return hmac.compare_digest(kept.encode("ascii", "replace"), fingerprint(id_token).encode("ascii"))
    user, issued_at = decoded.get(KEY__identity_provider_user), decoded.get(KEY__identity_provider_issued_at)
    if not user or not isinstance(issued_at, int):
        return False
    try:
        claims = jwt.decode(id_token, options={"verify_signature": False})
    except Exception:
        return False
    return claims.get("sub") == user and claims.get("iat") == issued_at


def carried(decoded: dict) -> dict:
    """The session claims a refresh carries from the token it refreshes to the one it issues"""
    return {key: decoded[key] for key in CLAIMS__session if decoded.get(key) is not None}


def session_of(decoded: dict) -> str:
    # A token without a session id (issued before there were any) is its own session, named by its account and the moment it was issued. A
    # session id JAAQL did not mint (not a uuid) is named likewise, so that it is looked up and written as any other rather than failing the
    # cast
    session = decoded.get(KEY__session)
    if session:
        try:
            return str(uuid.UUID(str(session)))
        except ValueError:
            return str(uuid.uuid5(NAMESPACE__token_without_session, "session|%s" % session))
    return str(uuid.uuid5(NAMESPACE__token_without_session, "%s|%s" % (decoded.get(KEY__account_id), decoded.get(KEY__created))))


def is_anonymous(decoded: dict) -> bool:
    return decoded.get(KEY__username) == USERNAME__anonymous


def session_account(connection, decoded: dict, invalid_token_message: str) -> dict:
    """
    The api_key of the session's account, in the one query the token check makes: UserUnauthorized when the account no longer exists or the
    session has ended
    """
    try:
        row = execute_supplied_statement_singleton(bounded(connection), QUERY__session_account,
                                                   {"id": decoded[KEY__account_id], "session": session_of(decoded)}, as_objects=True,
                                                   singleton_code=HTTPStatus.UNAUTHORIZED, singleton_message=invalid_token_message)
    except HttpSingletonStatusException:
        raise
    except Exception as ex:
        raise unavailable("read", ex) from ex
    if row["session_ended"]:
        raise UserUnauthorized(message=ERR__session_ended)
    return row


def has_ended(connection, decoded: dict) -> bool:
    try:
        return bool(execute_supplied_statement_singleton(bounded(connection), QUERY__session_ended, {"session": session_of(decoded)},
                                                         as_objects=True)["session_ended"])
    except Exception as ex:
        raise unavailable("read", ex) from ex


def kept_for_ms(token_expiry_ms: int, refresh_expiry_ms: int) -> int:
    return max(token_expiry_ms, refresh_expiry_ms) + MS__kept_beyond


def end_decoded(connection, decoded: dict, kept_ms: int) -> bool:
    if not decoded or is_anonymous(decoded) or not decoded.get(KEY__account_id):
        return False
    try:
        execute_supplied_statement(bounded(connection), QUERY__end_session, {"session": session_of(decoded), "kept_for": "%d milliseconds" %
                                                                                                                   kept_ms})
    except Exception as ex:
        raise unavailable("written", ex) from ex
    _last_purge[0] = time.monotonic()
    return True


def end(connection, jwt_key: bytes, purpose: str, tokens, kept_ms: int) -> int:
    """
    Ends the session of each token given (the session cookie, the Authentication-Token header) that JAAQL signed, also one past its expiry:
    such a token can still be refreshed. A token that is not JAAQL's, or the anonymous account's, ends nothing. Returns how many ended
    """
    ended = 0
    for token in dict.fromkeys(token for token in tokens if token):
        ended += 1 if end_decoded(connection, crypt_utils.jwt_decode(jwt_key, token, purpose, allow_expired=True), kept_ms) else 0
    return ended


def purge(connection, force: bool = False):
    # Rows no token can use any more: at most once a minute in each worker, unless forced. Housekeeping, which never fails a request
    now = time.monotonic()
    with _purge_lock:
        if not force and now - _last_purge[0] < SECONDS__between_purges:
            return
        _last_purge[0] = now
    try:
        execute_supplied_statement(bounded(connection), QUERY__purge)
    except Exception:
        # A read of the table, which every signed-in request makes, notes why it fails; a purge that fails waits for the next
        pass


def realm_of(discovery_url: str):
    """The Keycloak realm a registry's discovery address names (.../realms/<realm>/.well-known/openid-configuration), or None"""
    try:
        parts = urllib.parse.urlsplit(discovery_url or "").path.split("/")
    except ValueError:
        return None
    if "realms" in parts and parts.index("realms") + 1 < len(parts) and parts[parts.index("realms") + 1]:
        return urllib.parse.unquote(parts[parts.index("realms") + 1])
    return None


def _admin_token(fetch_token) -> str:
    with _admin_lock:
        if _admin["token"] and time.time() < _admin["until"]:
            return _admin["token"]
    token = fetch_token()
    try:
        until = float(jwt.decode(token, options={"verify_signature": False})["exp"]) - 15
    except Exception:
        until = 0.0
    with _admin_lock:
        _admin["token"], _admin["until"] = token, until
    return token


def _forget_admin_token():
    with _admin_lock:
        _admin["token"], _admin["until"] = None, 0.0


def _note_unreachable(why: str):
    now = time.monotonic()
    if now - _last_unreachable_note[0] >= SECONDS__between_unreachable_notes:
        _last_unreachable_note[0] = now
        print("A refresh could not ask the identity provider whether the session still stands, so it goes on (and the next one asks "
              "again): " + why)


def identity_provider_verdict(admin_base: str, realm: str, user_id: str, issued_at: int, fetch_token, session=None):
    """
    Why Keycloak says the session that began when it issued the sign-in's ID token (issued_at, its iat) has ended since, or None when it
    has not or Keycloak cannot be asked. Asked with JAAQL's realm admin client (fetch_token), on the backchannel host (admin_base):
    - the account is gone (404 "User not found") or disabled;
    - the account was signed out (users/{id}/logout, which JAAQL's own reset does too, sets its notBefore) after the sign-in;
    - its password was reset or changed after the sign-in (the password credential's createdDate);
    - every session of the realm was signed out (logout-all sets the realm's notBefore) after the sign-in.
    A session Keycloak forgot by itself (its own idle timeout) is none of these, and ends nothing here
    """
    if not admin_base or not realm or not user_id or not isinstance(issued_at, int):
        return None
    if user_id.startswith(USER__transient_prefix):
        # A transient user of a brokered sign-in lives only as long as Keycloak's own session, so its absence says nothing
        return None
    session = session or requests
    base = "%s/admin/realms/%s" % (admin_base.rstrip("/"), urllib.parse.quote(realm, safe=""))
    user_path = "%s/users/%s" % (base, urllib.parse.quote(user_id, safe=""))
    try:
        headers = {"Authorization": "Bearer " + _admin_token(fetch_token)}
        user = identity_provider.sent(session.get, user_path, headers=headers, timeout=TIMEOUT__identity_provider)
        if user.status_code == HTTPStatus.NOT_FOUND:
            try:
                error = user.json().get("error", "")
            except Exception:
                error = ""
            if error == "User not found":
                return "the account no longer exists at the identity provider"
            _note_unreachable("it answered %d %s for the account" % (user.status_code, error or ""))
            return None
        if user.status_code != HTTPStatus.OK:
            if user.status_code == HTTPStatus.UNAUTHORIZED:
                _forget_admin_token()
            _note_unreachable("it answered %d for the account" % user.status_code)
            return None
        user = user.json()
        if user.get("enabled") is False:
            return "the account is disabled at the identity provider"
        if isinstance(user.get("notBefore"), int) and issued_at < user["notBefore"]:
            return "the identity provider signed the account out"
        credentials = identity_provider.sent(session.get, user_path + "/credentials", headers=headers, timeout=TIMEOUT__identity_provider)
        if credentials.status_code != HTTPStatus.OK:
            _note_unreachable("it answered %d for the account's credentials" % credentials.status_code)
            return None
        for credential in credentials.json():
            created = credential.get("createdDate")
            if credential.get("type") == "password" and isinstance(created, (int, float)) and math.floor(created / 1000) > issued_at:
                return "the account's password was changed at the identity provider"
        realm_answer = identity_provider.sent(session.get, base, headers=headers, timeout=TIMEOUT__identity_provider)
        if realm_answer.status_code != HTTPStatus.OK:
            _note_unreachable("it answered %d for the realm" % realm_answer.status_code)
            return None
        not_before = realm_answer.json().get("notBefore")
        if isinstance(not_before, int) and issued_at < not_before:
            return "the identity provider signed every session of the realm out"
    except Exception as ex:
        # The exception's type only, or the kind of failure identity_provider.sent found: its text names the address asked, which holds the
        # Keycloak user's id
        _note_unreachable(ex.kind if isinstance(ex, identity_provider.Unreachable) else type(ex).__name__)
        return None
    return None
