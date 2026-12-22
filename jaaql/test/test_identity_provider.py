"""
Every call JAAQL makes to the identity provider (jaaql/utilities/identity_provider.py) has a timeout, waits only while fewer than WAITING__most
other calls wait on it in the worker, and a failure is printed as one line that names the address without its query string (an id in its path
as {id}) and the kind of failure, never a token, a cookie or an e-mail address, the same failure at most once a minute. So an identity
server that hangs holds at most WAITING__most of a worker's connections, each for at most a timeout, and the next calls fail at once, whatever
they are for (sign-outs, refreshes, sign-ins, a verification mail resent). A route that cannot go on without it answers 503 with error_code
1034 (IdentityServerUnreachable), a sign-in's start and return with the cookie that tells the page why; a sign-out ends the application's
session and goes back to the application (test_oidc_cookies); a refresh goes on without asking (test_ended_sessions). Every call site in
JAAQL goes through it: a call that does not, or keeps a default without a timeout, fails TestEveryCallGoesThroughIt.

    python -m unittest jaaql.test.test_identity_provider

Needs only the package's requirements: the identity server is a stub on 127.0.0.1 that answers, never answers, or is not there
"""
import contextlib
import io
import json
import os
import re
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import jwt
import requests

from jaaql.constants import ENDPOINT__oidc_get_token
from jaaql.exceptions.jaaql_interpretable_handled_errors import IdentityServerUnreachable
from jaaql.mvc import model, ended_sessions
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_server_errors import ServerErrorCase
from jaaql.test.test_slow_queries import closed_port, PUBLIC_URL
from jaaql.utilities import identity_provider
from jaaql.utilities.utils_no_project_imports import COOKIE_OIDC, COOKIE_OIDC_RETURN, COOKIE_IDENTITY_SERVER_UNREACHABLE

EMAIL = "a.person" + "@example.test"
USER = "5b0f0c2e-8d0a-4c1e-9a63-2f1e0d9c8b7a"
PACKAGE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class Hanging:
    """A server that takes every connection and never answers, as a paused Keycloak does; counts the connections it holds"""

    def __init__(self):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.url = "http://127.0.0.1:%d" % self.sock.getsockname()[1]
        self.held = []
        self.closed = False
        threading.Thread(target=self.take, daemon=True).start()

    def take(self):
        while not self.closed:
            try:
                connection, _ = self.sock.accept()
            except OSError:
                return
            self.held.append(connection)

    def close(self):
        self.closed = True
        for connection in self.held:
            connection.close()
        self.sock.close()


class Answering:
    """A server that answers every request with status (and a discovery document or the realm's keys when that is asked)"""

    def __init__(self, status=200, seconds=0.0):
        stub = self
        self.status = status
        self.asked = []

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                stub.asked.append(self.path)
                # A slow identity server that still answers: each answer takes so many seconds
                time.sleep(seconds)
                body = json.dumps({"keys": []} if self.path.endswith("/certs") else {"issuer": "x"}).encode()
                self.send_response(stub.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            do_POST = do_GET

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.server.server_address[1]

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LinesCase(unittest.TestCase):

    def setUp(self):
        self.printed = io.StringIO()
        self.quiet = contextlib.ExitStack()
        self.quiet.enter_context(contextlib.redirect_stdout(self.printed))
        self.quiet.enter_context(mock.patch.object(identity_provider, "_said", {}))
        self.quiet.enter_context(mock.patch.object(identity_provider, "_last_answer", [float("-inf")]))
        self.quiet.enter_context(mock.patch.object(identity_provider, "_last_failure", [float("-inf")]))
        self.addCleanup(self.quiet.close)

    def lines(self):
        return [line for line in self.printed.getvalue().splitlines() if line.startswith("Identity server: ")]

    def assertNothingPersonal(self, text):
        for value in (EMAIL, USER, "username=", "exact=true", "a.secret.token"):
            self.assertNotIn(value, text)


class TestEachCall(LinesCase):

    def test_a_call_without_a_timeout_gets_one_and_one_with_its_own_keeps_it(self):
        given = []
        send = lambda url, **kwargs: given.append(kwargs) or mock.Mock(status_code=200)
        identity_provider.sent(send, "http://kc/realms/r/.well-known/openid-configuration")
        identity_provider.sent(send, "http://kc/realms/r/.well-known/openid-configuration", timeout=None)
        identity_provider.sent(send, "http://kc/admin/realms/r/users", timeout=(1, 2), allow_redirects=False)
        self.assertEqual([{"timeout": (3.05, 5)}, {"timeout": (3.05, 5)}, {"timeout": (1, 2), "allow_redirects": False}], given)

    def test_each_failure_is_one_line_with_the_address_and_the_kind_of_failure(self):
        hanging, failing = Hanging(), Answering(status=502)
        self.addCleanup(hanging.close)
        self.addCleanup(failing.close)
        refused = "http://127.0.0.1:%d" % closed_port()
        path = "/admin/realms/LesBij/users/%s/credentials?username=%s&exact=true" % (USER, EMAIL)
        for name, base, kind in [("refused", refused, "connection refused"), ("hanging", hanging.url, "no answer within 1 s")]:
            with self.subTest(name):
                started = time.monotonic()
                with self.assertRaises(identity_provider.Unreachable) as raised:
                    identity_provider.sent(requests.get, base + path, headers={"Authorization": "Bearer a.secret.token"}, timeout=(1, 1))
                self.assertLess(time.monotonic() - started, 3)
                self.assertEqual(kind, raised.exception.kind)
                self.assertIsInstance(raised.exception, requests.exceptions.ConnectionError)
                self.assertEqual("Identity server: GET %s/admin/realms/LesBij/users/{id}/credentials (its admin API) failed: %s" % (base, kind),
                                 self.lines()[-1])
        answer = identity_provider.sent(requests.post, failing.url + "/realms/r/protocol/openid-connect/logout", data={"id_token_hint": "a.secret.token"})
        self.assertEqual(502, answer.status_code)
        self.assertEqual("Identity server: POST %s/realms/r/protocol/openid-connect/logout (the end of a session at a sign-out) failed: answered 502"
                         % failing.url, self.lines()[-1])
        self.assertEqual(3, len(self.lines()))
        self.assertNothingPersonal(self.printed.getvalue())

    def test_the_kinds_of_failure(self):
        for name, ex, kind in [
                ("no connection in time", requests.exceptions.ConnectTimeout("x"), "no connection within 3.05 s"),
                ("no answer in time", requests.exceptions.ReadTimeout("x"), "no answer within 5 s"),
                ("certificate", requests.exceptions.SSLError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
                 "its certificate failed verification"),
                ("another TLS failure", requests.exceptions.SSLError("[SSL: WRONG_VERSION_NUMBER]"), "the TLS handshake failed"),
                ("refused", requests.exceptions.ConnectionError(ConnectionRefusedError(111, "Connection refused")), "connection refused"),
                ("no such host", requests.exceptions.ConnectionError(socket.gaierror(-2, "Name or service not known")),
                 "its host name could not be resolved"),
                ("closed", requests.exceptions.ConnectionError(ConnectionResetError(104, "Connection reset by peer")),
                 "the connection closed without an answer"),
                ("the keys answered with an error", jwt.PyJWKClientConnectionError("x").with_traceback(None), "PyJWKClientConnectionError"),
                ("anything else", requests.exceptions.ChunkedEncodingError("x"), "ChunkedEncodingError")]:
            with self.subTest(name):
                self.assertEqual(kind, identity_provider.kind_of(ex))

    def test_the_kind_of_failure_of_the_realms_keys(self):
        # PyJWKClient raises PyJWKClientConnectionError from urllib's own error
        import urllib.error
        for cause, kind in [(urllib.error.HTTPError("http://kc/certs", 502, "Bad Gateway", {}, None), "answered 502"),
                            (urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")), "connection refused"),
                            (TimeoutError("timed out"), "no answer within 5 s")]:
            with self.subTest(kind):
                try:
                    try:
                        raise cause
                    except Exception as e:
                        raise jwt.PyJWKClientConnectionError('Fail to fetch data from the url, err: "%s"' % e) from e
                except jwt.PyJWKClientConnectionError as raised:
                    self.assertEqual(kind, identity_provider.kind_of(raised))

    def test_the_same_failure_is_said_at_most_once_a_minute_with_its_repeats(self):
        url = "http://127.0.0.1:%d/realms/r/protocol/openid-connect/token" % closed_port()
        clock = [1000.0]
        with mock.patch.object(identity_provider, "_now", lambda: clock[0]):
            for _ in range(4):
                with self.assertRaises(identity_provider.Unreachable):
                    identity_provider.sent(requests.post, url)
            self.assertEqual(1, len(self.lines()))
            clock[0] += identity_provider.SECONDS__between_lines
            with self.assertRaises(identity_provider.Unreachable):
                identity_provider.sent(requests.post, url)
        self.assertEqual(2, len(self.lines()))
        self.assertTrue(self.lines()[1].endswith("failed: connection refused (and 3 more like it since the last line)"), self.lines()[1])

    def test_the_address_said_has_no_query_userinfo_or_ids(self):
        for url, said in [
                ("https://admin:secret@identity.example/admin/realms/LesBij/users?username=%s&exact=true" % EMAIL,
                 "https://identity.example/admin/realms/LesBij/users"),
                ("http://kc:8080/admin/realms/LesBij/users/%s/send-verify-email" % USER, "http://kc:8080/admin/realms/LesBij/users/{id}/send-verify-email"),
                ("http://kc:8080/admin/realms/LesBij/users/lightweight-%s" % USER, "http://kc:8080/admin/realms/LesBij/users/{id}"),
                ("http://kc:8080/realms/LesBij/protocol/openid-connect/logout#x", "http://kc:8080/realms/LesBij/protocol/openid-connect/logout")]:
            with self.subTest(url=said):
                self.assertEqual(said, identity_provider.loggable_address(url))


class TestTheBound(LinesCase):

    def test_a_hanging_identity_server_holds_at_most_so_many_calls_and_the_next_fail_at_once(self):
        hanging, answering = Hanging(), Answering()
        self.addCleanup(hanging.close)
        self.addCleanup(answering.close)
        outcomes = []

        def wait_on_it():
            try:
                identity_provider.sent(requests.get, hanging.url + "/realms/r/.well-known/openid-configuration", timeout=(1, 3))
                outcomes.append("answered")
            except identity_provider.Unreachable as ex:
                outcomes.append(ex.kind)

        waiting = [threading.Thread(target=wait_on_it) for _ in range(identity_provider.WAITING__most)]
        for thread in waiting:
            thread.start()
        deadline = time.monotonic() + 5
        while len(hanging.held) < identity_provider.WAITING__most and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(identity_provider.WAITING__most, len(hanging.held))
        # Every place taken and nothing known yet: the next call waits for a place, and gives up the moment the first of them fails, about
        # 3 s after they started (until 5.3.41 it could take the place that failure freed and wait its own timeout too)
        started = time.monotonic()
        with self.assertRaises(identity_provider.Busy) as raised:
            identity_provider.sent(requests.post, hanging.url + "/realms/r/protocol/openid-connect/logout")
        self.assertLess(time.monotonic() - started, 3.5)
        self.assertEqual((identity_provider.KIND__busy, False), (raised.exception.kind, raised.exception.answering))
        for thread in waiting:
            thread.join(10)
        self.assertEqual(["no answer within 3 s"] * identity_provider.WAITING__most, outcomes)
        # Failing now: a call that finds every place taken is not made, whatever it is for and wherever it goes, and fails at once
        with taken(answered_lately=False):
            for url in [hanging.url + "/realms/r/protocol/openid-connect/logout", answering.url + "/admin/realms/r/users"]:
                started = time.monotonic()
                with self.assertRaises(identity_provider.Busy) as raised:
                    identity_provider.sent(requests.post, url)
                self.assertLess(time.monotonic() - started, 0.5)
                self.assertFalse(raised.exception.answering)
        self.assertEqual([], answering.asked)
        # Once they have timed out, calls are made again
        self.assertEqual(200, identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration").status_code)

    def test_while_the_identity_server_answers_a_call_waits_for_a_place(self):
        # A burst of calls to an identity server that answers (the last call that ended got an answer): a call that finds every place taken
        # waits up to SECONDS__wait_for_a_place for one, and goes when one is freed
        answering = Answering()
        self.addCleanup(answering.close)
        with taken(answered_lately=True), mock.patch.object(identity_provider, "SECONDS__wait_for_a_place", 1):
            started = time.monotonic()
            with self.assertRaises(identity_provider.Busy) as raised:
                identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration")
            self.assertGreaterEqual(time.monotonic() - started, 0.95)
            self.assertTrue(raised.exception.answering)

            def free_one():
                identity_provider._waiting.release()
                with identity_provider._place_freed:
                    identity_provider._place_freed.notify()
            threading.Timer(0.3, free_one).start()
            started = time.monotonic()
            self.assertEqual(200, identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration").status_code)
            self.assertLess(time.monotonic() - started, 1)
            identity_provider._waiting.acquire(blocking=False)
        self.assertEqual(["/realms/r/.well-known/openid-configuration"], answering.asked)

    def test_a_call_waiting_for_a_place_gives_up_the_moment_another_fails(self):
        answering = Answering()
        self.addCleanup(answering.close)
        with taken(answered_lately=True):
            threading.Timer(0.3, identity_provider.failed).start()
            started = time.monotonic()
            with self.assertRaises(identity_provider.Busy) as raised:
                identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration")
            self.assertLess(time.monotonic() - started, 1)
            self.assertFalse(raised.exception.answering)
        self.assertEqual([], answering.asked)

    def test_at_most_so_many_calls_wait_for_a_place(self):
        answering = Answering()
        self.addCleanup(answering.close)
        outcomes = []

        def wait_on_it():
            try:
                identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration")
                outcomes.append("answered")
            except identity_provider.Busy:
                outcomes.append("busy")
        with taken(answered_lately=True), mock.patch.object(identity_provider, "QUEUED__most", 2), \
                mock.patch.object(identity_provider, "SECONDS__wait_for_a_place", 2):
            waiting = [threading.Thread(target=wait_on_it) for _ in range(2)]
            for thread in waiting:
                thread.start()
            deadline = time.monotonic() + 2
            while identity_provider._queued[0] < 2 and time.monotonic() < deadline:
                time.sleep(0.02)
            started = time.monotonic()
            with self.assertRaises(identity_provider.Busy) as raised:
                identity_provider.sent(requests.get, answering.url + "/realms/r/.well-known/openid-configuration")
            self.assertLess(time.monotonic() - started, 0.5)
            self.assertTrue(raised.exception.answering)
            for thread in waiting:
                thread.join(5)
        self.assertEqual(["busy", "busy"], outcomes)

    def test_past_the_waiting_calls_a_call_waits_for_the_first_verdict_of_those_under_way(self):
        # A burst's first seconds: every place taken and no room to wait for one, and nothing has come back yet from the calls under way. A
        # sign-out must not send the browser to an identity server that hangs, nor tell it one that is only slow could not be reached: the call
        # waits for the first answer (answering) or failure (not), either after 1 s here: the calls' own limit, or the answer, whose calls
        # may take far longer, so that a busy machine does not make it a failure
        for server, answering, limit in [(Hanging(), False, 1.0), (Answering(seconds=1.0), True, 10.0)]:
            self.addCleanup(server.close)
            outcomes = []

            def under_way():
                try:
                    identity_provider.sent(requests.get, server.url + "/realms/r/.well-known/openid-configuration", timeout=(1, limit))
                    outcomes.append("answered")
                except identity_provider.Unreachable as ex:
                    outcomes.append(ex.kind)
            with self.subTest(answering=answering), mock.patch.object(identity_provider, "_waiting", threading.BoundedSemaphore(2)), \
                    mock.patch.object(identity_provider, "QUEUED__most", 0), \
                    mock.patch.object(identity_provider, "_last_answer", [time.monotonic() - 10]), \
                    mock.patch.object(identity_provider, "_last_failure", [float("-inf")]):
                calls = [threading.Thread(target=under_way) for _ in range(2)]
                started = time.monotonic()
                for thread in calls:
                    thread.start()
                while len(identity_provider._flying) < 2 and time.monotonic() < started + 2:
                    time.sleep(0.01)
                with self.assertRaises(identity_provider.Busy) as raised:
                    identity_provider.sent(requests.post, server.url + "/realms/r/protocol/openid-connect/logout")
                took = time.monotonic() - started
                for thread in calls:
                    thread.join(5)
            self.assertEqual(answering, raised.exception.answering)
            self.assertGreater(took, 0.9)
            self.assertLess(took, identity_provider.SECONDS__verdict / 2)

    def test_a_slow_identity_server_that_answers_gets_every_call_of_a_burst(self):
        # Each answer takes 0.4 s, longer than this worker's places (2 here) can take them all at once: every call of a burst of 12 waits its
        # turn and is answered, none is refused as busy. Until 5.3.41 a call waited only when an answer had come in the last 2 s, never true
        # while each took longer, so 230 of 250 sign-outs to an identity server answering in 4 s were told it could not be reached
        answering = Answering(seconds=0.4)
        self.addCleanup(answering.close)
        outcomes = []

        def ask():
            try:
                outcomes.append(identity_provider.sent(requests.post, answering.url + "/realms/r/protocol/openid-connect/logout").status_code)
            except identity_provider.Unreachable as ex:
                outcomes.append(ex.kind)
        with mock.patch.object(identity_provider, "_waiting", threading.BoundedSemaphore(2)):
            started = time.monotonic()
            burst = [threading.Thread(target=ask) for _ in range(12)]
            for thread in burst:
                thread.start()
            for thread in burst:
                thread.join(20)
            took = time.monotonic() - started
        self.assertEqual([200] * 12, outcomes)
        self.assertEqual(12, len(answering.asked))
        self.assertLess(took, 12 / 2 * 0.4 + 1.5)

    def test_the_realms_keys_are_fetched_under_the_same_bound_and_timeout(self):
        hanging = Hanging()
        self.addCleanup(hanging.close)
        with mock.patch.object(identity_provider, "TIMEOUT__answer", 1):
            keys = identity_provider.KeySet(hanging.url + "/realms/r/protocol/openid-connect/certs")
        started = time.monotonic()
        with self.assertRaises(jwt.PyJWKClientConnectionError):
            keys.fetch_data()
        self.assertLess(time.monotonic() - started, 3)
        self.assertIn("Identity server: GET %s/realms/r/protocol/openid-connect/certs (the realm's keys) failed: no answer within 1 s" % hanging.url,
                      self.lines())
        with taken():
            with self.assertRaises(identity_provider.Unreachable):
                keys.fetch_data()

    def test_a_refresh_does_not_wait_for_a_place(self):
        # Busy: the refresh goes on at once, as when Keycloak cannot be asked (ended_sessions.identity_provider_verdict)
        answering = Answering()
        self.addCleanup(answering.close)
        ended_sessions._forget_admin_token()
        ended_sessions._last_unreachable_note[0] = 0.0
        with taken():
            started = time.monotonic()
            self.assertIsNone(ended_sessions.identity_provider_verdict(answering.url, "r", USER, 1797100000, lambda: "admin-token"))
            self.assertLess(time.monotonic() - started, 0.5)
        self.assertEqual([], answering.asked)
        self.assertIn("goes on (and the next one asks again): " + identity_provider.KIND__busy, self.printed.getvalue())


@contextlib.contextmanager
def taken(answered_lately=False):
    # Every place in this worker taken, as by WAITING__most calls waiting on a hanging identity server, whose last call failed (or,
    # answered_lately, by a burst of calls to one that answers)
    count = 0
    while identity_provider._waiting.acquire(blocking=False):
        count += 1
    try:
        with mock.patch.object(identity_provider, "_last_answer", [time.monotonic() if answered_lately else float("-inf")]), \
                mock.patch.object(identity_provider, "_last_failure", [float("-inf") if answered_lately else time.monotonic()]):
            yield
    finally:
        for _ in range(count):
            identity_provider._waiting.release()


class TestTheRoutes(ServerErrorCase):

    def setUp(self):
        super().setUp()
        self.quiet.enter_context(mock.patch.object(identity_provider, "_said", {}))
        self.quiet.enter_context(mock.patch.object(identity_provider, "_last_answer", [float("-inf")]))
        self.quiet.enter_context(mock.patch.object(identity_provider, "_last_failure", [float("-inf")]))
        stub = self.model
        stub.oidc_login_expiry_ms = 1800000
        for name in ["fetch_redirect_uri", "_start_sign_in", "_oidc_login_cookie_attrs", "generate_code_challenge"]:
            self.quiet.enter_context(mock.patch.object(stub, name, getattr(JAAQLModel, name).__get__(stub), create=True))
        self.quiet.enter_context(mock.patch.object(stub, "get_db_crypt_key", lambda: b"k" * 32, create=True))
        self.quiet.enter_context(mock.patch.object(stub, "use_easyauth", False, create=True))
        for name, value in [("application__select", {"default_schema": "default", "base_url": PUBLIC_URL}),
                            ("application_schema__select", {"database": "lesbij"}),
                            ("user_registry__select", {"discovery_url": "http://127.0.0.1:9/realms/r/.well-known/openid-configuration"}),
                            ("database_user_registry__select", {"client_id": "lesbij", "federation_procedure": "_system.federate"}),
                            ("fetch_parameters_for_federation_procedure", [])]:
            self.quiet.enter_context(mock.patch.object(model, name, return_value=value))

    def start(self):
        return self.answers(lambda: self.client.get("/oidc-redirect-url?tenant=default&provider=Relay+Systems&redirect_uri=index.html&application=lesbij"))

    def assertToldTheIdentityServerCannotBeReached(self, answer, reports, what="sign-in"):
        status, headers, data = answer
        self.assertEqual((503, 1034), (status, json.loads(data)["error_code"]))
        self.assertEqual(IdentityServerUnreachable().message, json.loads(data)["message"])
        cookie = [value for name, value in headers if name == "Set-Cookie" and value.startswith(COOKIE_IDENTITY_SERVER_UNREACHABLE + "=")]
        self.assertEqual([COOKIE_IDENTITY_SERVER_UNREACHABLE + "=" + what + "; SameSite=Lax; Path=/; Max-Age=300"], cookie)
        # When to try again, which the 503 did not say until 5.3.41
        self.assertEqual([str(IdentityServerUnreachable.RETRY_AFTER)], [value for name, value in headers if name == "Retry-After"])
        self.assertEqual(1, len(reports))
        self.assertIn("\nAnswered: 503 (error_code 1034)\n", reports[0]["stacktrace"])

    def test_a_sign_in_that_cannot_reach_the_identity_server_answers_at_once(self):
        # Its discovery document cannot be had: refused, an error answer, or every place taken; never a hang or a server error
        def unreachable(kind):
            def fetch(*args):
                raise identity_provider.Unreachable(kind)
            return fetch
        for kind in [identity_provider.KIND__refused, identity_provider.KIND__answered % 502, identity_provider.KIND__busy]:
            with self.subTest(kind), mock.patch.object(self.model, "fetch_discovery_content", unreachable(kind)):
                answer, reports = self.start()
                self.assertToldTheIdentityServerCannotBeReached(answer, reports)

    def test_a_sign_in_while_every_place_is_taken_asks_nothing(self):
        answering = Answering()
        self.addCleanup(answering.close)
        self.quiet.enter_context(mock.patch.object(model, "user_registry__select", return_value={
            "discovery_url": answering.url + "/realms/r/.well-known/openid-configuration"}))
        self.quiet.enter_context(mock.patch.object(self.model, "fetch_discovery_content", JAAQLModel.fetch_discovery_content.__get__(self.model)))
        self.quiet.enter_context(mock.patch.object(self.model, "DISCOVERY_CACHE", {}, create=True))
        with taken():
            started = time.monotonic()
            answer, reports = self.start()
            self.assertLess(time.monotonic() - started, 2)
        self.assertToldTheIdentityServerCannotBeReached(answer, reports)
        self.assertEqual([], answering.asked)

    def test_a_sign_in_whose_realm_the_identity_server_does_not_know_says_so(self):
        # The discovery document answered 404: up to 5.3.40 answered and reported as an identity server that is down ("try again in a
        # moment", 503, the cookie that has BATON's card say it could not be reached). Now 500 with error_code 1035 naming the realm, no
        # such cookie, reported once as the server error it is: the box's configuration is at fault, and trying again will not help
        answering = Answering(404)
        self.addCleanup(answering.close)
        self.quiet.enter_context(mock.patch.object(model, "user_registry__select", return_value={
            "discovery_url": answering.url + "/realms/Library/.well-known/openid-configuration"}))
        self.quiet.enter_context(mock.patch.object(self.model, "fetch_discovery_content", JAAQLModel.fetch_discovery_content.__get__(self.model)))
        self.quiet.enter_context(mock.patch.object(self.model, "DISCOVERY_CACHE", {}, create=True))
        (status, headers, data), reports = self.start()
        self.assertEqual((500, 1035), (status, json.loads(data)["error_code"]), data)
        self.assertEqual("The identity server has no realm 'Library', which this application signs in with, so signing in is not possible "
                         "until that realm exists or the application's identity provider names the right one. Trying again will not help.",
                         json.loads(data)["message"])
        self.assertEqual([], [value for name, value in headers if name == "Set-Cookie" and COOKIE_IDENTITY_SERVER_UNREACHABLE in value])
        self.assertEqual(1, len(reports))
        self.assertIn("\nAnswered: 500 (error_code 1035)\n", reports[0]["stacktrace"])
        self.assertIn("The identity server has no realm 'Library'", reports[0]["stacktrace"])
        self.assertEqual(["/realms/Library/.well-known/openid-configuration"] * 3, answering.asked)
        # An identity server that answers 502 is still one that cannot be reached at the moment
        answering.status = 502
        self.model.DISCOVERY_CACHE.clear()
        answer, reports = self.start()
        self.assertToldTheIdentityServerCannotBeReached(answer, reports)

    def test_the_realm_of_a_discovery_address(self):
        for url, realm in [("http://kc:8080/realms/Library/.well-known/openid-configuration", "Library"),
                           ("https://id.example/auth/realms/Relay%20Systems/.well-known/openid-configuration", "Relay Systems"),
                           ("https://id.example/.well-known/openid-configuration", None), ("", None), (None, None)]:
            with self.subTest(url):
                self.assertEqual(realm, identity_provider.realm_of(url))

    def test_a_route_the_identity_server_is_needed_for_answers_503(self):
        # The verification mail resent while every place is taken: at once, 503 with error_code 1034, reported once
        with taken(), mock.patch.dict(os.environ, {"KEYCLOAK_URL": "http://127.0.0.1:%d" % closed_port(), "KEYCLOAK_REALM": "lesbij"}):
            started = time.monotonic()
            (status, _, data), reports = self.answers(lambda: self.client.post("/resend-verify-email", json={"email": EMAIL}))
            self.assertLess(time.monotonic() - started, 2)
        self.assertEqual((503, 1034), (status, json.loads(data)["error_code"]))
        self.assertEqual(1, len(reports))
        self.assertNotIn(EMAIL, json.dumps(reports[0]))

    def test_a_sign_in_whose_token_exchange_cannot_reach_the_identity_server_tells_the_page(self):
        self.model.idp_session = mock.Mock(post=mock.Mock(side_effect=requests.exceptions.ConnectionError(ConnectionRefusedError(111, "refused"))))
        oidc_state = {"application": "lesbij", "provider": "Relay Systems", "tenant": "default", "database": "db", "code_verifier": "v" * 50,
                      "state": "s1", "nonce": "n1", "redirect_uri": PUBLIC_URL + "/index.html", "schema": "default"}
        client = self.controller.app.test_client(use_cookies=False)
        with mock.patch.dict(os.environ, {"KEYCLOAK_URL": "", "OIDC_ISSUER": ""}), \
                mock.patch.object(model.crypt_utils, "jwt_decode", return_value=oidc_state), \
                mock.patch.object(model, "jaaql__decrypt", side_effect=lambda value, key: value):
            res = client.get(ENDPOINT__oidc_get_token + "?code=the-code&state=s1",
                             headers={"Cookie": "%s=oidc-cookie; %s=%s" % (COOKIE_OIDC, COOKIE_OIDC_RETURN, PUBLIC_URL + "/index.html")})
        self.assertEqual((302, PUBLIC_URL + "/index.html"), (res.status_code, res.headers["Location"]))
        self.assertIn(COOKIE_IDENTITY_SERVER_UNREACHABLE + "=sign-in; SameSite=Lax; Path=/; Max-Age=300", res.headers.getlist("Set-Cookie"))
        self.assertNotIn("jaaql_auth=ey", " ".join(res.headers.getlist("Set-Cookie")))


class TestEveryCallGoesThroughIt(unittest.TestCase):
    """
    Read from the source: every call JAAQL makes to the identity provider goes through identity_provider.sent (or KeySet for its keys), so
    none is made without a timeout, outside the bound, or failing without its line
    """

    def source(self, *path):
        with open(os.path.join(PACKAGE, *path), encoding="utf-8") as f:
            return f.read()

    def test_in_the_model(self):
        text = self.source("mvc", "model.py")
        # requests' own functions are never called directly: the model talks to nothing but the identity server over HTTP
        self.assertIsNone(re.search(r"(?<![\w.])requests\.(get|post|put|delete|request|head|patch)\(", text))
        # Every other use of requests' functions or of the requests session to the identity provider is what sent calls
        for call in re.finditer(r"requests\.(get|post|put|delete)\b(?!\()|self\.idp_session\.\w+", text):
            before = text[max(0, call.start() - 60):call.start()]
            self.assertRegex(before, r"identity_provider\.sent\(\s*$", text[call.start() - 80:call.end() + 40])
        self.assertNotIn("PyJWKClient(", text)
        self.assertIn("identity_provider.KeySet(", text)

    def test_in_the_refresh_s_session_check(self):
        text = self.source("mvc", "ended_sessions.py")
        for call in re.finditer(r"session\.(get|post|put|delete)\b", text):
            before = text[max(0, call.start() - 60):call.start()]
            self.assertRegex(before, r"identity_provider\.sent\(\s*$", text[call.start() - 80:call.end() + 40])

    def test_nowhere_else(self):
        for folder, _, files in os.walk(PACKAGE):
            if os.sep + "test" in folder:
                continue
            for name in files:
                if name.endswith(".py") and name != "identity_provider.py":
                    text = self.source(os.path.relpath(os.path.join(folder, name), PACKAGE))
                    self.assertNotIn("PyJWKClient(", text, name)
                    if name not in ("model.py", "ended_sessions.py"):
                        self.assertNotRegex(text, r"idp_session\.\w+\(", name)


if __name__ == "__main__":
    unittest.main()
