"""
Every call JAAQL makes to the identity provider (Keycloak) goes through here (sent, and KeySet for the realm's keys): its discovery
document, the realm's keys (JWKS), the pushed authorization request and the token exchange of a sign-in, the end of its session at a sign-out,
the session check at a refresh and its admin API (verification mail, security events, the admin client's own token).

- Each call has a timeout: TIMEOUT__connect to connect, and TIMEOUT__answer for the answer unless the call names its own (the admin API
  TIMEOUT__admin, and its mail-sending calls, which wait for Keycloak's SMTP transaction, TIMEOUT__admin_mail; a refresh's session check
  less, ended_sessions.TIMEOUT__identity_provider). Certificates are verified and redirects followed as each call did before.
- In each gunicorn worker at most WAITING__most calls wait on the identity provider at once. While it is answering (the last call of this
  worker that ended got an answer, or none has ended yet), the next call waits for a place, at most QUEUED__most of them, for at most
  SECONDS__wait_for_a_place, so that a burst of sign-ins or sign-outs to a slow identity server is served, not refused; but every waiting call
  gives up at once when a call fails meanwhile (no answer within its timeout, refused, a server error). While it is failing (the last call
  that ended failed), the next call is not made: it fails at once as Unreachable (KIND__busy, as Busy), as one that found the identity
  provider down does. Past those, a call is not made either (Busy), but whether the identity provider is answering is known: an answer came
  back since the oldest call waiting on it began, or else the call waits for the first answer or failure, at most VERDICT__most of them
  for at most SECONDS__verdict (a sign-out sends the browser to the identity server's own sign-out page when it answers,
  JAAQLModel.begin_oidc_logout). So an identity provider that hangs, whatever is asked of it (sign-outs, refreshes, sign-ins, a mail
  resent), holds at most WAITING__most calls of a worker for at most a timeout each, and QUEUED__most and VERDICT__most more only until the
  first of them fails, and every other request of the box is served meanwhile.
- A failure is printed as one line: the method, the address (scheme, host, port and path, an id in the path as {id}, never the query string,
  which can hold a person's e-mail address), what was asked and the kind of failure (connection refused, no answer within so many seconds, a
  certificate that failed verification, an error answer, busy), never a token, a cookie or a person's address. The same failure is printed at
  most once a minute in each worker, the next line counting the repeats.

On a box switched to the post-quantum way (jaaql/utilities/post_quantum_identity.py) sent makes every call that way, whatever way the caller
would have taken: the one place that decides it, so none is forgotten.

Unreachable is a requests ConnectionError, so whoever caught requests' own failures catches it too; the routes that cannot go on without the
identity provider answer it with IdentityServerUnreachable (503, error_code 1034), a sign-out ends the application's session all the same
(JAAQLModel.begin_oidc_logout) and a refresh goes on (ended_sessions.identity_provider_verdict)
"""
import contextlib
import re
import threading
import time
import urllib.error
import urllib.parse

import jwt
import requests
from jwt import PyJWKClient

from jaaql.utilities import post_quantum_identity

TIMEOUT__connect = 3.05
TIMEOUT__answer = 5
TIMEOUT__default = (TIMEOUT__connect, TIMEOUT__answer)
TIMEOUT__admin = (TIMEOUT__connect, 10)
TIMEOUT__admin_mail = (TIMEOUT__connect, 20)
WAITING__most = 10
QUEUED__most = 30
SECONDS__wait_for_a_place = 15
VERDICT__most = 50
SECONDS__verdict = TIMEOUT__connect + TIMEOUT__answer
SECONDS__between_lines = 60

KIND__busy = "not asked: %d calls already wait on it in this worker" % WAITING__most
KIND__refused = "connection refused"
KIND__not_resolved = "its host name could not be resolved"
KIND__certificate = "its certificate failed verification"
KIND__tls = "the TLS handshake failed"
KIND__closed = "the connection closed without an answer"
KIND__no_connection = "no connection within %s s"
KIND__no_answer = "no answer within %s s"
KIND__answered = "answered %d"

LINE__failed = "Identity server: %s %s (%s) failed: %s"
LINE__repeats = " (and %d more like it since the last line)"

WHAT__by_path = [
    ("/.well-known/openid-configuration", "its discovery document"),
    ("/protocol/openid-connect/certs", "the realm's keys"),
    ("/protocol/openid-connect/ext/par/request", "a sign-in's pushed authorization request"),
    ("/realms/master/protocol/openid-connect/token", "the admin client's token"),
    ("/protocol/openid-connect/token", "a sign-in's token exchange"),
    ("/protocol/openid-connect/logout", "the end of a session at a sign-out"),
    ("/admin/realms/", "its admin API"),
]
_ID_AFTER = {"users", "credentials", "clients", "groups", "sessions", "roles", "identity-provider"}
_ID_SEGMENT = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}|lightweight-.*")

_waiting = threading.BoundedSemaphore(WAITING__most)
_said = {}
_said_lock = threading.Lock()
_now = time.monotonic
# When a call of this worker last ended with an answer that was not a server error, and when one last failed (no answer, refused, a server
# error); _failures counts the failures, so that a call waiting for a place sees one that happened while it waited
_last_answer = [float("-inf")]
_last_failure = [float("-inf")]
_failures = [0]
_queued = [0]
_verdicts = [0]
# When each call that holds a place began
_flying = []
_place_freed = threading.Condition()


class Unreachable(requests.exceptions.ConnectionError):
    """The identity provider could not be asked: down, hanging, too slow, failing verification, answering with a server error, or busy"""

    def __init__(self, kind: str):
        super().__init__("The identity server cannot be reached: " + kind)
        self.kind = kind


class Busy(Unreachable):
    """
    Not asked: every place of this worker taken. answering: the identity provider was answering all the same (only this worker had no place
    within SECONDS__wait_for_a_place, or QUEUED__most calls already waited), so a sign-out can still send the browser to it
    """

    def __init__(self, answering: bool):
        super().__init__(KIND__busy)
        self.answering = answering


class RealmUnknown(Unreachable):
    """
    The identity provider answered that the discovery document asked for does not exist (404): it has no realm of the name the user registry's
    discovery address gives, or the address is wrong. Trying again does not help until the realm is made or the address put right, so the
    sign-in route says so instead of "try again in a moment" (JAAQLModel.fetch_redirect_uri); everywhere else it is Unreachable, as before
    """

    def __init__(self, discovery_url: str):
        super().__init__(KIND__answered % 404)
        self.realm = realm_of(discovery_url)
        self.address = loggable_address(discovery_url)


def realm_of(url: str) -> str | None:
    """The realm a Keycloak address names (/realms/<realm>/...), or None"""
    segments = urllib.parse.urlsplit(url or "").path.split("/")
    at = segments.index("realms") + 1 if "realms" in segments else len(segments)
    return urllib.parse.unquote(segments[at]) if at < len(segments) and segments[at] else None


def loggable_address(url: str) -> str:
    """The address of a call for a log line: scheme, host, port and path, an id in its path as {id}, never userinfo or the query string"""
    try:
        parts = urllib.parse.urlsplit(url or "")
        host = parts.hostname or ""
        if parts.port:
            host += ":%d" % parts.port
    except ValueError:
        return "(an address that cannot be read)"
    segments = parts.path.split("/")
    for at in range(len(segments)):
        if (at > 0 and segments[at - 1] in _ID_AFTER and segments[at]) or _ID_SEGMENT.fullmatch(segments[at]):
            segments[at] = "{id}"
    return "%s://%s%s" % (parts.scheme, host, "/".join(segments))


def what_of(url: str) -> str:
    path = urllib.parse.urlsplit(url or "").path
    return next((what for part, what in WHAT__by_path if part in path), "a call")


def _seconds(timeout, connect: bool):
    if isinstance(timeout, (tuple, list)):
        return timeout[0 if connect else 1]
    return timeout


def _causes(ex) -> list:
    # The exception and what it wraps: requests' ConnectionError holds urllib3's MaxRetryError, whose reason is the socket's failure
    causes, at = [], ex
    while isinstance(at, BaseException) and all(at is not cause for cause in causes) and len(causes) < 10:
        causes.append(at)
        reason = getattr(at, "reason", None)
        at = at.__cause__ or at.__context__ or (reason if isinstance(reason, BaseException) else None) or \
            (at.args[0] if at.args and isinstance(at.args[0], BaseException) else None)
    return causes


def kind_of(ex, timeout=TIMEOUT__default) -> str:
    """What failed, in words, from the exception's class and its causes, never its text, which names the address with its query string"""
    if isinstance(ex, Unreachable):
        return ex.kind
    if isinstance(ex, requests.exceptions.ConnectTimeout):
        return KIND__no_connection % _seconds(timeout, True)
    if isinstance(ex, requests.exceptions.Timeout):
        return KIND__no_answer % _seconds(timeout, False)
    causes = _causes(ex)
    answered = next((cause for cause in causes if isinstance(cause, urllib.error.HTTPError)), None)
    if answered is not None:
        return KIND__answered % answered.code
    names = " ".join(type(cause).__name__ for cause in causes)
    seen = " ".join(repr(cause) for cause in causes)
    if isinstance(ex, requests.exceptions.SSLError) or "SSL" in names:
        return KIND__certificate if "CERTIFICATE_VERIFY_FAILED" in seen else KIND__tls
    if "ConnectionRefused" in names or "Errno 111" in seen or "Connection refused" in seen:
        return KIND__refused
    if "NameResolution" in names or "gaierror" in names or "Name or service not known" in seen or "nodename nor servname" in seen:
        return KIND__not_resolved
    if "timed out" in seen or "Timeout" in names:
        return KIND__no_answer % _seconds(timeout, False)
    if "RemoteDisconnected" in names or "Connection aborted" in seen or "ConnectionReset" in names or "BrokenPipe" in names:
        return KIND__closed
    return type(ex).__name__


def say(method: str, url: str, what: str, kind: str):
    """One line for a failed call, at most once a minute in each worker for the same failure, the next line counting the repeats"""
    address = loggable_address(url)
    key = (method, address, what, kind)
    now = _now()
    with _said_lock:
        last = _said.get(key)
        if last is not None and now - last[0] < SECONDS__between_lines:
            last[1] += 1
            return
        repeats = last[1] if last is not None else 0
        if len(_said) > 1000:
            _said.clear()
        _said[key] = [now, 0]
    print(LINE__failed % (method, address, what, kind) + (LINE__repeats % repeats if repeats else ""))


def is_answering() -> bool:
    # The last call of this worker that ended got an answer, or none has ended yet
    return _last_answer[0] >= _last_failure[0]


def _answered_since_the_oldest_call_began() -> bool:
    # Whether the identity provider is answering now: an answer came back after the oldest call still waiting on it began, or none waits
    return not _flying or _last_answer[0] >= min(_flying)


def _place(method: str, url: str, what: str) -> float:
    """
    A place, or Busy. While the identity provider is answering, a call waits in turn for a place (at most QUEUED__most of them, each at most
    SECONDS__wait_for_a_place, none past a call that fails meanwhile). Past those it is not made, Busy: answering when an answer came back
    since the oldest call waiting on the identity provider began; when none has yet (a burst's first seconds, whether the identity provider
    is slow or hangs), it waits for the first verdict instead (at most VERDICT__most calls, each at most SECONDS__verdict): an answer, then
    answering, or a failure, then not. While the identity provider is failing, Busy at once, not answering. Returns when the place was taken
    """
    with _place_freed:
        if _waiting.acquire(blocking=False):
            return _fly()
        if not is_answering():
            answering = False
        elif _queued[0] < QUEUED__most:
            _queued[0] += 1
            failures, deadline = _failures[0], _now() + SECONDS__wait_for_a_place
            try:
                while _failures[0] == failures:
                    if _waiting.acquire(blocking=False):
                        return _fly()
                    left = deadline - _now()
                    if left <= 0:
                        break
                    _place_freed.wait(left)
            finally:
                _queued[0] -= 1
            answering = _failures[0] == failures
        elif _answered_since_the_oldest_call_began():
            answering = True
        elif _verdicts[0] < VERDICT__most:
            _verdicts[0] += 1
            failures, began, deadline = _failures[0], _now(), _now() + SECONDS__verdict
            try:
                while _failures[0] == failures and _last_answer[0] < began and _now() < deadline:
                    _place_freed.wait(deadline - _now())
            finally:
                _verdicts[0] -= 1
            answering = _failures[0] == failures and _last_answer[0] >= began
        else:
            answering = False
    say(method, url, what, KIND__busy)
    raise Busy(answering)


def _fly() -> float:
    began = _now()
    _flying.append(began)
    return began


@contextlib.contextmanager
def waiting(method: str, url: str, what: str):
    """
    A place among the WAITING__most calls that may wait on the identity provider in this worker, or Busy (_place)
    """
    began = _place(method, url, what)
    try:
        yield
    finally:
        with _place_freed:
            _flying.remove(began)
            _waiting.release()
            _place_freed.notify_all()


def answered(answer):
    # An answer that is no server error: the identity provider is answering. A server error is a failure
    if is_server_error(answer):
        failed()
    else:
        with _place_freed:
            _last_answer[0] = _now()
            _place_freed.notify_all()


def failed():
    # A call that got no answer, was refused or answered with a server error: the calls waiting for a place or a verdict give up
    with _place_freed:
        _last_failure[0] = _now()
        _failures[0] += 1
        _place_freed.notify_all()


def is_server_error(answer) -> bool:
    status = getattr(answer, "status_code", None)
    return isinstance(status, int) and status >= 500


def answered_with_server_error(answer) -> Unreachable:
    """For a caller that cannot go on with an error answer (5xx), which sent has printed: the Unreachable to raise"""
    return Unreachable(KIND__answered % answer.status_code)


def sent(send, url: str, *args, what: str = None, post_quantum: bool = None, **kwargs):
    """
    A call to the identity provider: send is requests' get, post, put or delete, or that of JAAQL's requests session to it
    (JAAQLModel.idp_session), called with the url and the call's own arguments, as before. The call waits for a place (waiting), has a timeout
    (TIMEOUT__default unless it gives one), and is printed as one line when it fails, raising Unreachable, or is answered with a server error
    (5xx), whose answer it returns. what names what is asked, for that line; without it the path says. post_quantum is the way the request
    decided on (JAAQLModel's sign-in and code exchange): a call that finds the box switched since is not made, so one request never mixes the
    two; without it the way is the box's at this moment
    """
    what = what or what_of(url)
    if kwargs.get("timeout") is None:
        kwargs["timeout"] = TIMEOUT__default
    method = getattr(send, "__name__", "").upper() if getattr(send, "__name__", "") in ("get", "post", "put", "delete") else "CALL"
    try:
        now = post_quantum_identity.is_on()
        if post_quantum is not None and post_quantum != now:
            raise post_quantum_identity.Unusable(post_quantum_identity.ERR__switched)
        if now:
            # The box's certificate and our authority are the connection's own; those of the classical way the caller names are not used
            kwargs.pop("cert", None)
            kwargs.pop("verify", None)
            url = post_quantum_identity.address(url)
            send = getattr(post_quantum_identity.connection().session, method.lower())
    except post_quantum_identity.Unusable as ex:
        say(method, url, what, str(ex))
        raise Unreachable(str(ex)) from ex
    with waiting(method, url, what):
        try:
            answer = send(url, *args, **kwargs)
        except Unreachable:
            raise
        except requests.exceptions.RequestException as ex:
            failed()
            kind = kind_of(ex, kwargs["timeout"])
            say(method, url, what, kind)
            raise Unreachable(kind) from ex
        answered(answer)
    if is_server_error(answer):
        say(method, url, what, KIND__answered % answer.status_code)
    return answer


class KeySet(PyJWKClient):
    """The realm's keys (JWKS), fetched as every other call to the identity provider: a place, a timeout, one line when it fails"""

    def __init__(self, uri: str):
        super().__init__(uri, timeout=TIMEOUT__answer)

    def fetch_data(self):
        what = what_of(self.uri)
        with waiting("GET", self.uri, what):
            try:
                keys = super().fetch_data()
            except jwt.PyJWKClientConnectionError as ex:
                failed()
                say("GET", self.uri, what, kind_of(ex, self.timeout))
                raise
            answered(None)
            return keys
