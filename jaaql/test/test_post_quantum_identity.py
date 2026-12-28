"""
The post-quantum way from a box to its identity server (jaaql/utilities/post_quantum_identity.py, identity_mode.py and the sign-in in
JAAQLModel), against a TLS 1.3 server with ML-DSA certificates of an authority made here.

    python -m unittest jaaql.test.test_post_quantum_identity

Needs the openssl program, 3.5 or later, and a Python whose ssl has ML-DSA, as the image has; skipped without them
"""
import base64
import contextlib
import hashlib
import http.server
import io
import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

import jwt
import requests

from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.response import JAAQLResponse
from jaaql.utilities import identity_mode, identity_provider
from jaaql.utilities import post_quantum_identity as way

APP = "https://app.example.test"
ISSUER = APP + "/realms/App"
CLIENT = "f7144911-54da-4c8d-b16d-28395444922c"
KEYCLOAKS_KEY = "only Keycloak has this key, " * 4
REALM = "/realms/App/protocol/openid-connect"
DISCOVERY = "/realms/App/.well-known/openid-configuration"


def openssl(folder, *arguments):
    done = subprocess.run(["openssl", *arguments], cwd=folder, capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError("openssl %s: %s" % (arguments[0], done.stderr))


def has_ml_dsa():
    try:
        listed = subprocess.run(["openssl", "list", "-signature-algorithms"], capture_output=True, text=True).stdout
    except OSError:
        return False
    return "ML-DSA-87" in listed and ssl.OPENSSL_VERSION_INFO >= (3, 5)


def make_certificates(folder):
    """root (ML-DSA-87) -> server-ca and client-ca -> the leaves; and another authority altogether"""
    def key(name, algorithm):
        openssl(folder, "genpkey", "-algorithm", algorithm, *(["-pkeyopt", "ec_paramgen_curve:P-384"] if algorithm == "EC" else []),
                "-out", name + ".key")

    def root(name, algorithm="ML-DSA-87"):
        key(name, algorithm)
        openssl(folder, "req", "-new", "-x509", "-key", name + ".key", "-subj", "/CN=" + name, "-days", "30", "-out", name + ".pem",
                "-addext", "basicConstraints=critical,CA:TRUE", "-addext", "keyUsage=critical,keyCertSign,cRLSign")

    def issued(name, subject, issuer, extensions, algorithm="ML-DSA-87", lifetime=("-days", "30")):
        key(name, algorithm)
        openssl(folder, "req", "-new", "-key", name + ".key", "-subj", "/CN=" + subject, "-out", name + ".csr")
        with open(os.path.join(folder, name + ".ext"), "w") as f:
            f.write("\n".join(extensions + ["authorityKeyIdentifier=keyid", "subjectKeyIdentifier=hash"]) + "\n")
        openssl(folder, "x509", "-req", "-in", name + ".csr", "-CA", issuer + ".pem", "-CAkey", issuer + ".key", "-set_serial",
                str(int.from_bytes(os.urandom(8), "big") + 1), *lifetime, "-extfile", name + ".ext", "-out", name + ".pem")

    authority = ["basicConstraints=critical,CA:TRUE,pathlen:0", "keyUsage=critical,keyCertSign,cRLSign"]
    server = ["subjectAltName=DNS:localhost", "extendedKeyUsage=serverAuth", "keyUsage=critical,digitalSignature"]
    client = ["extendedKeyUsage=clientAuth", "keyUsage=critical,digitalSignature"]
    root("root")
    root("other-root")
    root("classical-root", "EC")
    issued("server-ca", "server-ca", "root", authority)
    issued("client-ca", "client-ca", "root", authority)
    issued("identity", "localhost", "server-ca", server)
    issued("impostor", "localhost", "other-root", server)
    issued("box", "app.example.test", "client-ca", client)
    issued("renewed", "app.example.test", "client-ca", client)
    issued("another", "another.example.test", "client-ca", client)
    issued("expired", "app.example.test", "client-ca", client, lifetime=("-not_before", "20200101000000Z", "-not_after", "20200201000000Z"))
    issued("classical", "app.example.test", "client-ca", client, algorithm="EC")


def read(folder, *names):
    parts = []
    for name in names:
        with open(os.path.join(folder, name)) as f:
            parts.append(f.read())
    return "".join(parts)


def thumbprint_of(der):
    return base64.urlsafe_b64encode(hashlib.sha256(der).digest()).rstrip(b"=").decode()


class Identity:
    """An identity server: TLS 1.3 with a certificate of the test's authority, every request kept with the certificate it came with"""

    def __init__(self, folder, leaf="identity", chain=("server-ca",), asks_for_a_certificate=True):
        self.requests, self.answers = [], {}
        certificate = os.path.join(folder, "serving-%s.pem" % leaf)
        with open(certificate, "w") as f:
            f.write(read(folder, leaf + ".key", leaf + ".pem", *[name + ".pem" for name in chain]))
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_3
        context.load_cert_chain(certificate)
        if asks_for_a_certificate:
            context.verify_mode = ssl.CERT_REQUIRED
            context.load_verify_locations(os.path.join(folder, "root.pem"))
        outer = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def answer(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
                shown = self.connection.getpeercert(binary_form=True)
                path = urllib.parse.urlsplit(self.path).path
                outer.requests.append(SimpleNamespace(method=self.command, path=path, form=dict(urllib.parse.parse_qsl(body)),
                                                      thumbprint=thumbprint_of(shown) if shown else None))
                status, content = outer.answers.get(path, (404, {}))
                content = json.dumps(content).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(content)))
                self.end_headers()
                self.wfile.write(content)

            do_GET = do_POST = do_PUT = do_DELETE = answer

            def log_message(self, *args):
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.server.handle_error = lambda *args: None
        self.server.socket = context.wrap_socket(self.server.socket, server_side=True, do_handshake_on_connect=False)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PostQuantum(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not has_ml_dsa():
            raise unittest.SkipTest("needs OpenSSL 3.5 or later, the program and Python's")
        cls.certificates = tempfile.mkdtemp()
        cls.addClassCleanup(shutil.rmtree, cls.certificates, ignore_errors=True)
        make_certificates(cls.certificates)

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.identity = self.serve()
        environment = {"USE_FAPI_ADVANCED": "true", "USE_OIDC_BASIC": "", "KEYCLOAK_URL": "https://localhost", "KEYCLOAK_REALM": "App",
                       "OIDC_ISSUER": "", "SERVER_ADDRESS": "app.example.test"}
        self.patched(mock.patch.object(way, "FOLDER", self.folder), mock.patch.object(way, "PORT__box", self.identity.port),
                     mock.patch.object(way, "_connection", [None]), mock.patch.dict(os.environ, environment))
        self.install("box")
        self.mode(way.MODE__post_quantum)

    def patched(self, *patches):
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def serve(self, *args, **kwargs):
        identity = Identity(self.certificates, *args, **kwargs)
        self.addCleanup(identity.close)
        identity.answers[DISCOVERY] = (200, {
            "issuer": ISSUER, "authorization_endpoint": ISSUER + "/protocol/openid-connect/auth", "token_endpoint": APP + REALM + "/token",
            "pushed_authorization_request_endpoint": APP + REALM + "/ext/par/request", "jwks_uri": APP + REALM + "/certs",
            "id_token_signing_alg_values_supported": ["PS256", "RS256", "HS512"]})
        return identity

    def install(self, leaf, root="root"):
        self.put(way.FILE__client, read(self.certificates, leaf + ".key", leaf + ".pem", "client-ca.pem"))
        self.put(way.FILE__identity_ca, read(self.certificates, root + ".pem"))

    def put(self, file, content):
        with open(os.path.join(self.folder, file + ".new"), "w") as f:
            f.write(content)
        os.replace(os.path.join(self.folder, file + ".new"), os.path.join(self.folder, file))

    def mode(self, content):
        self.put(way.FILE__mode, content + "\n")

    def thumbprint(self, leaf):
        return thumbprint_of(ssl.PEM_cert_to_DER_cert(read(self.certificates, leaf + ".pem")))

    def quiet(self):
        return contextlib.redirect_stdout(io.StringIO())


class TestTheWay(PostQuantum):
    def get(self, url="https://localhost" + DISCOVERY, **kwargs):
        with self.quiet():
            return identity_provider.sent(requests.get, url, **kwargs)

    def test_a_box_without_a_mode_is_classical(self):
        os.remove(os.path.join(self.folder, way.FILE__mode))
        self.assertFalse(way.is_on())
        self.mode(way.MODE__classical)
        self.assertFalse(way.is_on())
        self.mode(way.MODE__post_quantum)
        self.assertTrue(way.is_on())

    def test_only_a_box_with_the_fapi_flow_can_be_switched(self):
        for changed in ({"USE_FAPI_ADVANCED": "false"}, {"USE_OIDC_BASIC": "true"}):
            with mock.patch.dict(os.environ, changed):
                self.assertFalse(way.is_on())

    def test_a_mode_that_says_neither_is_never_taken_for_classical(self):
        for content in ("", "pq", "post-quantum classical"):
            self.mode(content)
            with self.assertRaises(way.Unusable):
                way.is_on()
            with self.assertRaises(identity_provider.Unreachable):
                self.get()
        self.assertEqual([], self.identity.requests)

    def test_every_call_goes_to_the_boxes_port_with_the_boxes_certificate(self):
        for method in ("get", "post", "put", "delete"):
            for send in (getattr(requests, method), getattr(requests.Session(), method)):
                with self.quiet():
                    identity_provider.sent(send, "https://localhost/realms/App/x?a=b", verify=True,
                                           cert=("/nowhere/fullchain.pem", "/nowhere/privkey.pem"))
        self.assertEqual(8, len(self.identity.requests))
        self.assertEqual({self.thumbprint("box")}, {request.thumbprint for request in self.identity.requests})
        self.assertEqual({"GET", "POST", "PUT", "DELETE"}, {request.method for request in self.identity.requests})

    def test_a_classical_box_is_called_as_before(self):
        self.mode(way.MODE__classical)
        seen = []

        def get(url, **kwargs):
            seen.append((url, kwargs.get("cert"), kwargs.get("verify")))
            return SimpleNamespace(status_code=200)
        identity_provider.sent(get, "https://localhost/x", cert="c", verify=True)
        self.assertEqual([("https://localhost/x", "c", True)], seen)

    def test_an_identity_server_of_another_authority_is_not_believed(self):
        impostor = self.serve("impostor", ("other-root",), asks_for_a_certificate=False)
        with mock.patch.object(way, "PORT__box", impostor.port), self.assertRaises(identity_provider.Unreachable) as refused:
            self.get()
        self.assertEqual(identity_provider.KIND__certificate, refused.exception.kind)
        self.assertEqual([], impostor.requests)

    def test_the_environment_adds_no_authority_and_no_proxy(self):
        impostor = self.serve("impostor", ("other-root",), asks_for_a_certificate=False)
        trusted = os.path.join(self.certificates, "other-root.pem")
        with mock.patch.dict(os.environ, {"REQUESTS_CA_BUNDLE": trusted, "CURL_CA_BUNDLE": trusted, "SSL_CERT_FILE": trusted,
                                          "HTTPS_PROXY": "http://127.0.0.1:9", "https_proxy": "http://127.0.0.1:9"}):
            self.assertEqual(200, self.get().status_code)
            with mock.patch.object(way, "PORT__box", impostor.port), self.assertRaises(identity_provider.Unreachable):
                self.get()

    def test_an_address_that_is_not_https_is_not_asked(self):
        for url in ("http://localhost/realms/App", "localhost/realms/App", "ftp://localhost/"):
            with self.assertRaises(identity_provider.Unreachable):
                self.get(url)

    def test_a_certificate_that_cannot_be_used_makes_no_call(self):
        for content in ("", "no certificate", read(self.certificates, "box.pem"), read(self.certificates, "another.key", "box.pem")):
            self.put(way.FILE__client, content)
            with self.assertRaises(identity_provider.Unreachable):
                self.get()
        os.remove(os.path.join(self.folder, way.FILE__client))
        with self.assertRaises(identity_provider.Unreachable):
            self.get()
        self.assertEqual([], self.identity.requests)

    def test_a_renewed_certificate_is_used_from_the_next_call(self):
        self.get()
        self.install("renewed")
        self.get()
        self.assertEqual([self.thumbprint("box"), self.thumbprint("renewed")], [request.thumbprint for request in self.identity.requests])
        self.assertTrue(way.is_ours(self.thumbprint("renewed")))
        self.assertTrue(way.is_ours(self.thumbprint("box")), "a token asked for just before the renewal")
        for not_ours in (self.thumbprint("another"), "", None, 5):
            self.assertFalse(way.is_ours(not_ours))

    def test_a_classical_root_beside_ours_makes_no_call(self):
        self.put(way.FILE__identity_ca, read(self.certificates, "root.pem", "classical-root.pem"))
        with self.assertRaises(identity_provider.Unreachable) as refused:
            self.get()
        self.assertIn("is not post-quantum", str(refused.exception))
        self.assertEqual([], self.identity.requests)

    def test_a_renewal_that_brings_a_classical_root_is_not_used(self):
        self.get()
        self.put(way.FILE__identity_ca, read(self.certificates, "root.pem", "classical-root.pem"))
        with self.quiet() as said:
            for _ in range(2):
                identity_provider.sent(requests.get, "https://localhost" + DISCOVERY)
        self.assertEqual(1, said.getvalue().count("stays in use"), "said once, not at every call")
        self.assertEqual({self.thumbprint("box")}, {request.thumbprint for request in self.identity.requests})

    def test_a_call_of_a_request_that_decided_the_other_way_is_not_made(self):
        for decided, mode in ((True, way.MODE__classical), (False, way.MODE__post_quantum)):
            self.mode(mode)
            with self.assertRaises(identity_provider.Unreachable) as refused, self.quiet():
                identity_provider.sent(requests.get, "https://localhost" + DISCOVERY, post_quantum=decided)
            self.assertIn("switched", str(refused.exception))
        self.assertEqual([], self.identity.requests)

    def test_an_absent_thumbprint_is_not_ours(self):
        self.assertFalse(way.is_ours(None))

    def test_a_renewal_that_cannot_be_used_leaves_the_certificate_before_it(self):
        self.get()
        self.put(way.FILE__client, "half a file")
        with self.quiet() as said:
            identity_provider.sent(requests.get, "https://localhost/realms/App/x")
        self.assertEqual(self.thumbprint("box"), self.identity.requests[-1].thumbprint)
        self.assertIn("stays in use", said.getvalue())


class TestTheTokens(unittest.TestCase):
    def token(self, algorithm="HS512", key=KEYCLOAKS_KEY, **changed):
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": "person", "aud": CLIENT, "azp": CLIENT, "iat": now, "exp": now + 60, **changed}
        return jwt.encode({name: value for name, value in claims.items() if value is not None}, key, algorithm=algorithm)

    def test_a_token_as_it_should_be(self):
        self.assertEqual("person", way.claims_of(self.token(), CLIENT, ISSUER, audience=CLIENT)["sub"])
        self.assertEqual("person", way.claims_of(self.token(aud=None), CLIENT, ISSUER)["sub"])
        self.assertEqual("person", way.claims_of(self.token(aud="account"), CLIENT, ISSUER)["sub"], "an access token for another audience")

    def test_no_other_algorithm(self):
        for algorithm, key in (("HS256", KEYCLOAKS_KEY), ("HS384", KEYCLOAKS_KEY), ("none", None)):
            with self.assertRaises(jwt.InvalidTokenError, msg=algorithm):
                way.claims_of(self.token(algorithm, key), CLIENT, ISSUER, audience=CLIENT)

    def test_every_claim_is_checked(self):
        past, future = int(time.time()) - 100, int(time.time()) + 1000
        for what in ({"iss": "https://evil.example"}, {"iss": None}, {"aud": "another"}, {"aud": None}, {"azp": "another"}, {"azp": None},
                     {"exp": past}, {"exp": None}, {"iat": future}, {"iat": None}, {"nbf": future}, {"sub": None}):
            with self.assertRaises(jwt.InvalidTokenError, msg=str(what)):
                way.claims_of(self.token(**what), CLIENT, ISSUER, audience=CLIENT)

    def test_a_clock_a_few_seconds_apart(self):
        now = int(time.time())
        for what in ({"iat": now + 5}, {"nbf": now + 5}, {"exp": now - 5}):
            self.assertEqual("person", way.claims_of(self.token(**what), CLIENT, ISSUER, audience=CLIENT)["sub"], str(what))
        for what in ({"iat": now + 30}, {"nbf": now + 30}, {"exp": now - 30}):
            with self.assertRaises(jwt.InvalidTokenError, msg=str(what)):
                way.claims_of(self.token(**what), CLIENT, ISSUER, audience=CLIENT)

    def test_what_is_no_token(self):
        for token in ("", "a.b.c", "x"):
            with self.assertRaises(jwt.InvalidTokenError):
                way.claims_of(token, CLIENT, ISSUER)


class TestTheSignIn(PostQuantum):
    """JAAQLModel's two routes of a sign-in, with the lookups in JAAQL's database replaced and everything to the identity server real"""

    def setUp(self):
        super().setUp()
        made = self.model = JAAQLModel.__new__(JAAQLModel)
        made.use_easyauth = made.use_oidc_basic = False
        made.use_fapi_advanced = made.is_https = made.is_container = made.has_installed = True
        made.DISCOVERY_CACHE, made.JWKS_CACHE = {}, {}
        made.jaaql_lookup_connection = None
        made.oidc_login_expiry_ms = made.refresh_expiry_ms = 600000
        made.vault = SimpleNamespace(get_obj=lambda name: "k" * 64)
        made.get_db_crypt_key = lambda: b"k" * 32
        made.jwks = {"keys": [{"kid": "classical"}]}
        made.idp_session = requests.Session()
        self.federated = []
        made._federate_and_issue_jwt = lambda sub, *args, **kwargs: self.federated.append(sub) or ("account", "address")
        for name, value in (("application__select", {"default_schema": "default", "base_url": APP}), ("application_schema__select", {"database": "db"}),
                            ("user_registry__select", {"discovery_url": "https://localhost" + DISCOVERY}),
                            ("database_user_registry__select", {"client_id": CLIENT, "federation_procedure": "f"}),
                            ("fetch_parameters_for_federation_procedure", [])):
            self.patched(mock.patch.object(model, name, return_value=value))
        self.reported, self.descriptions = [], []
        self.patched(mock.patch.object(model.server_errors, "authorization_response_failed",
                                       side_effect=lambda *args: self.reported.append(args[0]) or self.descriptions.append(args[1])))
        self.identity.answers[REALM + "/ext/par/request"] = (201, {"request_uri": "urn:request:1", "expires_in": 60})

    def start(self):
        response = JAAQLResponse()
        with self.quiet():
            self.model.fetch_redirect_uri({"application": "app", "provider": "keycloak", "tenant": "default", "redirect_uri": "page.html"}, response)
        return response, [request for request in self.identity.requests if request.path.endswith("/par/request")][-1]

    @staticmethod
    def cookies(response):
        return {name: str(cookie).split("=", 1)[1].split(";")[0] for name, cookie in response.cookies.items()}

    def tokens(self, request, of="box", algorithm="HS512", identity=None, access=None):
        now = int(time.time())
        claims = {"iss": ISSUER, "sub": "person", "aud": CLIENT, "azp": CLIENT, "iat": now, "exp": now + 60}
        made = [{**claims, "nonce": request.form["nonce"], **(identity or {})},
                {**claims, "aud": "account", "cnf": {"x5t#S256": self.thumbprint(of)}, **(access or {})}]
        made = [jwt.encode(content, KEYCLOAKS_KEY, algorithm=algorithm) for content in made]
        self.identity.answers[REALM + "/token"] = (200, {"id_token": made[0], "access_token": made[1]})

    def finish(self, started, request, **inputs):
        response = JAAQLResponse()
        with self.quiet():
            self.model.exchange_auth_code({"code": "the-code", "state": request.form["state"], "iss": ISSUER, "session_state": "s", **inputs},
                                          self.cookies(started), "127.0.0.1", response)
        return response

    def asked_for_tokens(self):
        return [request for request in self.identity.requests if request.path.endswith("/token")]

    def assert_refused(self, *args, **kwargs):
        with self.assertRaises((model.UserUnauthorized, jwt.InvalidTokenError)):
            self.finish(*args, **kwargs)
        self.assertEqual([], self.federated)

    def test_the_request_is_unsigned_and_comes_with_the_certificate(self):
        response, request = self.start()
        self.assertEqual({"client_id", "response_type", "code_challenge_method", "code_challenge", "scope", "nonce", "state", "redirect_uri"},
                         set(request.form))
        self.assertEqual(("code", "S256", APP + "/api/exchange-auth-code"),
                         (request.form["response_type"], request.form["code_challenge_method"], request.form["redirect_uri"]))
        self.assertEqual(self.thumbprint("box"), request.thumbprint)
        address = urllib.parse.urlsplit(response.raw_headers["Location"])
        self.assertEqual(ISSUER + "/protocol/openid-connect/auth", address.scheme + "://" + address.netloc + address.path)
        self.assertEqual({"request_uri": "urn:request:1", "client_id": CLIENT}, dict(urllib.parse.parse_qsl(address.query)))

    def test_a_sign_in(self):
        started, request = self.start()
        self.tokens(request)
        response = self.finish(started, request)
        self.assertEqual(["person"], self.federated)
        self.assertEqual(APP + "/page.html", response.raw_headers["Location"])
        asked = self.asked_for_tokens()
        self.assertEqual(1, len(asked))
        self.assertEqual({"grant_type", "code", "redirect_uri", "client_id", "code_verifier"}, set(asked[0].form))
        challenge = base64.urlsafe_b64encode(hashlib.sha256(asked[0].form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(request.form["code_challenge"], challenge)
        self.assertEqual({self.thumbprint("box")}, {seen.thumbprint for seen in self.identity.requests})
        self.assertFalse([seen for seen in self.identity.requests if seen.path.endswith("/certs")], "no key of the realm's is asked for")

    def test_an_answer_that_is_not_this_sign_ins_or_this_identity_servers(self):
        started, request = self.start()
        self.tokens(request)
        for inputs in ({"iss": "https://evil.example/realms/App"}, {"iss": None}, {"state": "another"}, {"state": None}, {"code": None}, {"code": ""}):
            self.assert_refused(started, request, **inputs)
        self.assertEqual([], self.asked_for_tokens(), "no code was redeemed")

    def test_the_state_is_checked_also_for_a_cookie_not_named_by_it(self):
        started, request = self.start()
        self.tokens(request)
        older = {model.COOKIE_OIDC: self.cookies(started)[model.COOKIE_OIDC_LOGIN + request.form["state"]]}
        for state in ("another", None):
            for answer in ({"code": "c"}, {"error": "server_error"}):
                with self.assertRaises(model.UserUnauthorized), self.quiet():
                    self.model.exchange_auth_code({**answer, "state": state, "iss": ISSUER}, older, "127.0.0.1", JAAQLResponse())
        self.assertEqual(([], []), (self.asked_for_tokens(), self.reported))

    def test_the_classical_answer_is_not_taken(self):
        started, request = self.start()
        self.tokens(request)
        self.assert_refused(started, request, response="eyJ.a.b.c.d", code=None, iss=None, state=None)

    def test_an_error_answer_goes_back_to_the_page(self):
        started, request = self.start()
        response = self.finish(started, request, error="access_denied", error_description="no\nforged line", code=None)
        self.assertEqual(APP + "/page.html", response.raw_headers["Location"])
        self.assertEqual((["access_denied"], []), (self.reported, self.federated))
        self.assertEqual([None], self.descriptions, "the description is not reported: anyone signing in can write it")
        self.assert_refused(started, request, error="a failure of Keycloak's, I promise", code=None)
        self.assertEqual(["access_denied"], self.reported, "an error code OAuth does not have is not reported")
        self.assert_refused(started, request, error="access_denied", iss="https://evil.example", code=None)
        self.assertEqual(["access_denied"], self.reported, "an error another server sends is not reported")
        self.assert_refused(started, request, error="server_error", state="guessed", code=None)
        self.assertEqual(["access_denied"], self.reported, "an error without this sign-in's state is not reported")

    def test_tokens_that_are_refused(self):
        for what in ({"algorithm": "HS256"}, {"identity": {"nonce": "another"}}, {"identity": {"aud": "another"}},
                     {"identity": {"iss": "https://evil.example"}}, {"identity": {"azp": "another"}}, {"access": {"cnf": None}}, {"access": {"cnf": {}}},
                     {"access": {"cnf": {"x5t#S256": None}}}, {"access": {"iss": "https://evil.example"}}, {"access": {"azp": "another"}},
                     {"of": "another"}):
            with self.subTest(what):
                started, request = self.start()
                self.tokens(request, **what)
                self.assert_refused(started, request)

    def test_a_sign_in_begun_before_a_switch_begins_again(self):
        started, request = self.start()
        self.tokens(request)
        self.mode(way.MODE__classical)
        with mock.patch.object(self.model, "_state_the_identity_provider_returned", return_value=request.form["state"]):
            self.assert_refused(started, request)
        self.mode(way.MODE__post_quantum)
        cookie = model.crypt_utils.jwt_encode("k" * 64, {"state": request.form["state"], "redirect_uri": APP}, model.JWT_PURPOSE__oidc, expiry_ms=60000)
        with self.assertRaises(model.UserUnauthorized), self.quiet():
            self.model.exchange_auth_code({"code": "c", "state": request.form["state"], "iss": ISSUER},
                                          {model.COOKIE_OIDC_LOGIN + request.form["state"]: cookie}, "127.0.0.1", JAAQLResponse())
        self.assertEqual([], self.asked_for_tokens())

    def test_a_switch_during_the_code_exchange_ends_it(self):
        started, request = self.start()
        self.tokens(request)
        real = identity_provider.sent

        def switched_before_the_token_request(send, url, *args, **kwargs):
            if url.endswith("/token"):
                self.mode(way.MODE__classical)
            return real(send, url, *args, **kwargs)
        with mock.patch.object(identity_provider, "sent", switched_before_the_token_request), self.assertRaises(identity_provider.Unreachable):
            self.finish(started, request)
        self.assertEqual(([], []), (self.asked_for_tokens(), self.federated))

    def test_the_discovery_document_of_the_classical_way_is_not_used(self):
        self.model.DISCOVERY_CACHE["db:keycloak:default"] = {"issuer": "https://evil.example"}
        self.start()
        self.assertEqual(1, len([request for request in self.identity.requests if request.path == DISCOVERY]))

    def test_the_box_publishes_no_keys(self):
        self.assertEqual({"keys": []}, self.model.fetch_jwks())
        self.mode(way.MODE__classical)
        self.assertEqual({"keys": [{"kid": "classical"}]}, self.model.fetch_jwks())

    def test_a_box_that_cannot_use_its_certificate_says_the_identity_server_cannot_be_reached(self):
        self.put(way.FILE__client, "")
        with self.assertRaises(model.IdentityServerUnreachable):
            self.start()
        self.mode("nonsense")
        with self.assertRaises(model.IdentityServerUnreachable):
            self.start()


SITE = """
    location ^~ /realms/ {
        proxy_pass https://localhost;
        proxy_ssl_verify on;
        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;
        location ~ ^/realms/[^/]+/login-actions/ {
            proxy_pass https://localhost;
        }
    }
    location /other/ { proxy_pass https://localhost.example; }
    location /api/ { proxy_pass http://unix:/x/jaaql.sock:/; }
"""


class TestTheProxy(unittest.TestCase):
    def test_both_proxies_go_the_post_quantum_way_and_back(self):
        switched = way.proxied(SITE, "https://localhost", True)
        self.assertEqual(2, switched.count("proxy_pass https://localhost:8444;"))
        self.assertIn("proxy_ssl_trusted_certificate /etc/letsencrypt/relay-identity/identity-ca.pem; proxy_ssl_protocols TLSv1.3;", switched)
        self.assertNotIn("ca-certificates.crt", switched)
        self.assertIn("proxy_pass https://localhost.example;", switched)
        self.assertEqual(switched, way.proxied(switched, "https://localhost", True))
        self.assertEqual(SITE, way.proxied(switched, "https://localhost", False))
        self.assertEqual(SITE, way.proxied(SITE, "https://localhost", False))

    def test_what_the_switch_must_leave(self):
        switched = way.proxied(SITE, "https://localhost", True)
        self.assertIsNone(way.proxy_problem(switched, "https://localhost"))
        self.assertIn("proxy_ssl_conf_command Groups X25519MLKEM768:MLKEM1024;", switched)
        old_baton = "location ^~ /realms/ {\n    proxy_pass https://localhost;\n}\n"
        self.assertIn("does not verify", way.proxy_problem(way.proxied(old_baton, "https://localhost", True), "https://localhost"))
        unverified = switched.replace("proxy_ssl_verify on;", "proxy_ssl_verify off;")
        self.assertIn("does not verify", way.proxy_problem(unverified, "https://localhost"))
        both = switched.replace("proxy_ssl_verify on;", "proxy_ssl_verify on; proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;")
        self.assertIn("does not verify", way.proxy_problem(both, "https://localhost"))
        self.assertIn("does not go to port", way.proxy_problem(SITE, "https://localhost"))
        self.assertIn("does not go to port", way.proxy_problem(switched + "location /x { proxy_pass https://localhost:443/; }", "https://localhost"))
        self.assertIn("no proxy", way.proxy_problem(SITE, "https://another"))
        self.assertIsNone(way.proxy_problem(SITE, "https://another", without_one=False))

    def test_a_site_without_that_proxy_stays_as_it_is(self):
        for server in ("", None, "https://another"):
            self.assertEqual(SITE, way.proxied(SITE, server, True))


class TestTheSwitch(PostQuantum):
    def setUp(self):
        super().setUp()
        self.mode(way.MODE__classical)
        self.browsers = self.serve(asks_for_a_certificate=False)
        self.configuration = os.path.join(self.folder, "jaaql.conf")
        with open(self.configuration, "w") as f:
            f.write(SITE)
        self.nginx, self.nginx_refuses = [], False

        def nginx(*arguments):
            self.nginx.append(arguments)
            return SimpleNamespace(returncode=1 if self.nginx_refuses else 0, stderr="no")
        self.patched(mock.patch.object(way, "PORT__browser", self.browsers.port), mock.patch.object(identity_mode, "FILE__nginx", self.configuration),
                     mock.patch.object(identity_mode, "nginx", nginx))

    @staticmethod
    def run_it(*arguments):
        said, wrong = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(wrong):
            code = identity_mode.main(list(arguments))
        return code, said.getvalue(), wrong.getvalue()

    def site(self):
        with open(self.configuration) as f:
            return f.read()

    def assert_not_switched(self, why):
        code, _, wrong = self.run_it(way.MODE__post_quantum)
        self.assertEqual(1, code)
        self.assertIn(why, wrong)
        self.assertFalse(way.is_on())
        self.assertEqual(SITE, self.site())

    def test_there_and_back(self):
        code, said, _ = self.run_it()
        self.assertEqual((0, "classical"), (code, said.split("\n")[0]))
        code, said, _ = self.run_it(way.MODE__post_quantum)
        self.assertEqual(0, code)
        self.assertIn("post-quantum\ncertificate CN=app.example.test, ML-DSA-87, until", said)
        self.assertTrue(way.is_on())
        self.assertEqual(2, self.site().count("https://localhost:%d;" % self.browsers.port))
        self.assertEqual([("-t",), ("-s", "reload")], self.nginx)
        self.assertEqual((self.thumbprint("box"), None), (self.identity.requests[0].thumbprint, self.browsers.requests[0].thumbprint))
        self.assertEqual(0, self.run_it(way.MODE__classical)[0])
        self.assertFalse(way.is_on())
        self.assertEqual(SITE, self.site())

    def test_not_with_a_certificate_that_is_not_right(self):
        for leaf, why in (("classical", "is not post-quantum"), ("another", "Keycloak expects CN=app.example.test"), ("expired", "is valid from")):
            self.install(leaf)
            self.assert_not_switched(why)
        os.remove(os.path.join(self.folder, way.FILE__client))
        self.assert_not_switched("cannot be used")
        self.assertEqual([], self.nginx)

    def test_not_while_the_identity_server_does_not_answer_on_both_ports(self):
        del self.browsers.answers[DISCOVERY]
        self.assert_not_switched("answers 404")
        with mock.patch.object(way, "PORT__browser", 1):
            self.assert_not_switched("does not answer")
        self.install("box", root="other-root")
        self.assert_not_switched("does not answer")

    def test_nothing_is_switched_when_nginx_refuses(self):
        self.nginx_refuses = True
        self.assert_not_switched("nginx refuses the configuration")

    def test_not_without_the_fapi_flow(self):
        for changed in ({"USE_FAPI_ADVANCED": "false"}, {"USE_OIDC_BASIC": "true"}):
            with mock.patch.dict(os.environ, changed):
                self.assert_not_switched("USE_FAPI_ADVANCED")

    def test_not_when_nginx_would_still_pass_the_pages_on_the_classical_way(self):
        with open(self.configuration, "w") as f:
            f.write("location ^~ /realms/ {\n    proxy_pass https://localhost;\n}\n")
        code, _, wrong = self.run_it(way.MODE__post_quantum)
        self.assertEqual(1, code)
        self.assertIn("does not verify", wrong)
        self.assertFalse(way.is_on())
        with open(self.configuration, "w") as f:
            f.write("location /api/ { proxy_pass http://unix:/x/jaaql.sock:/; }\n")
        self.assertIn("no proxy", self.run_it(way.MODE__post_quantum)[2])
        self.assertEqual([], self.identity.requests)

    def test_a_reload_that_fails_puts_both_back(self):
        def nginx(*arguments):
            self.nginx.append(arguments)
            return SimpleNamespace(returncode=1 if arguments == ("-s", "reload") else 0, stderr="no")
        with mock.patch.object(identity_mode, "nginx", nginx):
            self.assert_not_switched("could not be reloaded")
        with open(way.path_of(way.FILE__mode)) as f:
            self.assertEqual(way.MODE__classical + "\n", f.read())

    def test_a_certificate_file_that_is_no_certificate_says_so(self):
        self.put(way.FILE__client, "nonsense")
        code, _, wrong = self.run_it()
        self.assertEqual((1, True), (code, "identity-mode:" in wrong and "Traceback" not in wrong))

    def test_the_usage(self):
        self.assertEqual(2, self.run_it("pq")[0])


if __name__ == "__main__":
    unittest.main()
