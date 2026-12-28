"""
The post-quantum way from a box to its identity server (Keycloak), in which no step rests on RSA or an elliptic curve. A box is switched to
it, and back, with identity-mode (jaaql/utilities/identity_mode.py); until then nothing here is used.

- Every call to the identity server (jaaql/utilities/identity_provider.py, sent) goes to PORT__box on its host, over TLS 1.3 with the box's own
  certificate: ML-DSA, from our certificate authority, and only an identity server with a certificate of that authority is believed. The
  system's certificate authorities, the environment's proxies and CA settings play no part.
- The certificate says which application asks (Keycloak's client-x509), so a sign-in's pushed authorization request is not signed
  (FAPI 2.0 Security Profile): nobody but the box can send it, and nobody can change it on the way.
- The browser brings back the code, the state and the issuer in the address (RFC 9207), not a signed and encrypted answer (JARM).
- The ID token and the access token are HS512, whose key only Keycloak has. JAAQL takes them because of where they come from, the token
  endpoint over the connection above (OpenID Connect Core 3.1.3.7, rule 6), and checks their claims as ever. HS512 and nothing else: the
  algorithms the discovery document lists are not asked.
- The browser's pages of Keycloak, which the box passes on (/realms/ and /resources/), come from PORT__browser, whose certificate is checked
  against the same authority. That hop never carries the box's certificate: a browser could otherwise act as the box through it.

FOLDER is on the box's data, beside Certbot's folders:
  mode             MODE__post_quantum or MODE__classical; without the file the box is classical
  client.pem       the box's private key, its certificate and the certificate of the authority that issued it, in one file, so that a renewal
                   replaces all three at once
  identity-ca.pem  the root certificate the identity server's certificate must chain to

A mode that cannot be read, a certificate that cannot be used: no call is made. Nothing here ever falls back to the classical way
"""
import base64
import os
import re
import ssl
import threading
import time
import urllib.parse

import jwt
import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from requests.adapters import HTTPAdapter

from jaaql.constants import SECONDS__identity_clock_difference

FOLDER = "/etc/letsencrypt/relay-identity"
FILE__mode = "mode"
FILE__client = "client.pem"
FILE__identity_ca = "identity-ca.pem"
MODE__post_quantum = "post-quantum"
MODE__classical = "classical"
PORT__box = 8443
PORT__browser = 8444
ALGORITHM = "HS512"

ERR__mode = "%s holds neither \"" + MODE__post_quantum + "\" nor \"" + MODE__classical + "\""
ERR__not_https = "the identity server's address is not https"
ERR__certificate = "the box's post-quantum certificate cannot be used: %s"
ERR__switched = "the box was switched to the other way while this request was under way"
ERR__classical_certificate = "the certificate of %s in %s is not post-quantum"
ERR__proxy_to = "nginx's proxy to the identity server does not go to port %d: %s"
ERR__proxy_trust = "nginx's proxy to the identity server on port %d does not verify the identity server against our root alone (a site built by a BATON of before 2026-10-23: deploy it again)"
ERR__no_proxy = "nginx has no proxy to the identity server %s to switch"
SIGNATURES = {"2.16.840.1.101.3.4.3.17": "ML-DSA-44", "2.16.840.1.101.3.4.3.18": "ML-DSA-65", "2.16.840.1.101.3.4.3.19": "ML-DSA-87"}
SECONDS__between_lines = 60

_lock = threading.Lock()
_connection = [None]
_said = {}


class Unusable(Exception):
    """The box is switched to the post-quantum way and cannot use it, so the identity server is not asked"""


class _Adapter(HTTPAdapter):
    """requests with one TLS context, and nothing added to it but what it already trusts"""

    def __init__(self, context: ssl.SSLContext):
        self.context = context
        super().__init__()

    def init_poolmanager(self, *args, **kwargs):
        super().init_poolmanager(*args, ssl_context=self.context, **kwargs)


def path_of(file: str) -> str:
    return os.path.join(FOLDER, file)


def algorithm_of(certificate: x509.Certificate) -> str:
    """The ML-DSA of a certificate's key, or "" for any other key"""
    return SIGNATURES.get(certificate.public_key_algorithm_oid.dotted_string, "")


def post_quantum_certificates(file: str) -> list:
    """Every certificate in a file of FOLDER, or Unusable when one of them has a key that is not post-quantum (or there is none)"""
    with open(path_of(file), "rb") as f:
        certificates = x509.load_pem_x509_certificates(f.read())
    for certificate in certificates:
        if not algorithm_of(certificate):
            raise Unusable(ERR__classical_certificate % (certificate.subject.rfc4514_string(), path_of(file)))
    return certificates


def thumbprint(certificate: x509.Certificate) -> str:
    """The x5t#S256 of RFC 8705, as Keycloak writes it in an access token bound to a certificate"""
    return base64.urlsafe_b64encode(certificate.fingerprint(hashes.SHA256())).rstrip(b"=").decode("ascii")


def trusting_our_authority(ca_file: str) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_verify_locations(ca_file)
    return context


class Connection:
    """The session to the identity server's PORT__box and the certificate it shows there, as the files were when it was made"""

    def __init__(self, before: "Connection" = None):
        self.files = self.files_now()
        client, ca = path_of(FILE__client), path_of(FILE__identity_ca)
        # Unsigned tokens are taken from the identity server only because nothing classical can stand in for it or for the box: so every
        # certificate is checked at every load, a renewal and a new root too, not only when the box was switched
        self.certificate = post_quantum_certificates(FILE__client)[0]
        post_quantum_certificates(FILE__identity_ca)
        context = trusting_our_authority(ca)
        context.load_cert_chain(client)
        self.thumbprint = thumbprint(self.certificate)
        # A token asked for with the certificate before a renewal names that one
        self.thumbprint_before = before.thumbprint if before else None
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.verify = ca
        self.session.adapters.clear()
        self.session.mount("https://", _Adapter(context))

    @staticmethod
    def files_now() -> tuple:
        stats = [os.stat(path_of(file)) for file in (FILE__client, FILE__identity_ca)]
        return tuple((stat.st_mtime_ns, stat.st_ino, stat.st_size) for stat in stats)


def can_be_on() -> bool:
    """Only a box that signs in with the FAPI flow can go the post-quantum way: USE_FAPI_ADVANCED, and not USE_OIDC_BASIC"""
    return os.environ.get("USE_FAPI_ADVANCED", "").lower() == "true" and os.environ.get("USE_OIDC_BASIC", "").lower() != "true"


def is_on() -> bool:
    """
    Whether this box uses the post-quantum way. Read at every call, so a switch takes effect at once in every worker. A request decides once
    and holds every call to that (identity_provider.sent's post_quantum)
    """
    if not can_be_on():
        return False
    try:
        with open(path_of(FILE__mode)) as f:
            mode = f.read().strip()
    except FileNotFoundError:
        return False
    except OSError as ex:
        raise Unusable(str(ex)) from ex
    if mode not in (MODE__post_quantum, MODE__classical):
        raise Unusable(ERR__mode % path_of(FILE__mode))
    return mode == MODE__post_quantum


def connection() -> Connection:
    """
    This worker's connection, made again when a file has changed (a renewed certificate). A renewal that cannot be used leaves the one before in
    use, which is valid for weeks still, and says so
    """
    with _lock:
        current = _connection[0]
        try:
            if current is None or current.files != Connection.files_now():
                _connection[0] = Connection(current)
        except Exception as ex:
            problem = ERR__certificate % (type(ex).__name__ + ": " + str(ex))
            if current is None:
                raise Unusable(problem) from ex
            # At most once a minute in a worker: every call comes here while the renewal cannot be used
            if _said.get(problem, float("-inf")) + SECONDS__between_lines <= time.monotonic():
                _said[problem] = time.monotonic()
                print("Identity server: " + problem + ". The one before it stays in use", flush=True)
        return _connection[0]


def address(url: str, port: int = None) -> str:
    """The same address at a post-quantum port of the identity server, PORT__box unless told otherwise"""
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise Unusable(ERR__not_https)
    return urllib.parse.urlunsplit(("https", "%s:%d" % (parsed.hostname, port or PORT__box), parsed.path, parsed.query, ""))


def is_ours(token_thumbprint) -> bool:
    """Whether an access token is bound to this box's certificate"""
    current = connection()
    return isinstance(token_thumbprint, str) and token_thumbprint in (current.thumbprint, current.thumbprint_before)


def claims_of(token: str, client_id: str, issuer: str, audience: str = None) -> dict:
    """
    The claims of a token Keycloak's token endpoint answered with over the connection above, and only of such a token: its signature is not
    checked, as only Keycloak has the key. The algorithm must be ALGORITHM, and issuer, audience, lifetime and authorised party as expected;
    anything else is a jwt.InvalidTokenError
    """
    if jwt.get_unverified_header(token).get("alg") != ALGORITHM:
        raise jwt.InvalidAlgorithmError("The token is not " + ALGORITHM)
    claims = jwt.decode(token, issuer=issuer, audience=audience, leeway=SECONDS__identity_clock_difference, options={
        "verify_signature": False, "verify_exp": True, "verify_nbf": True, "verify_iat": True, "verify_iss": True,
        "verify_aud": audience is not None, "require": ["exp", "iat", "iss", "sub"] + (["aud"] if audience is not None else [])
    })
    if claims.get("azp") != client_id:
        raise jwt.InvalidTokenError("The token was issued to another client")
    return claims


def proxied(config: str, identity_server: str, on: bool) -> str:
    """
    An nginx configuration (a site's, BATON's nginx.pattern.ts, or the running one) whose proxies to the identity server go to its PORT__browser
    and believe only our authority, or, switched off, to its ordinary port and the system's authorities again. What is as it should be stays,
    so it can be applied any number of times
    """
    host = urllib.parse.urlsplit(identity_server or "").hostname
    if not host:
        return config
    passes = re.compile(r"(\bproxy_pass\s+https://" + re.escape(host) + r")(?::%d)?(?=[;/])" % PORT__browser)
    if not passes.search(config):
        return config
    ours = ("proxy_ssl_trusted_certificate " + path_of(FILE__identity_ca) + "; proxy_ssl_protocols TLSv1.3; "
            "proxy_ssl_conf_command Groups X25519MLKEM768:MLKEM1024;")
    systems = "proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;"
    config = passes.sub(r"\g<1>" + (":%d" % PORT__browser if on else ""), config)
    return config.replace(systems, ours) if on else config.replace(ours, systems)


def _blocks(config: str) -> list:
    """The spans (start, end) of the location blocks of an nginx configuration, nested ones too"""
    spans, opened = [], []
    for match in re.finditer(r"\blocation\b[^{;]*\{|[{}]", config):
        if match.group(0) == "}":
            if opened:
                start = opened.pop()
                if start is not None:
                    spans.append((start, match.end()))
        else:
            opened.append(match.start() if match.group(0) != "{" else None)
    return spans


def proxy_problem(config: str, identity_server: str, without_one: bool = True) -> str | None:
    """
    For a configuration switched on (proxied): why its proxies to the identity server do not all go the post-quantum way, or None when they do.
    Every proxy_pass to its host goes to PORT__browser, and the outermost location around it verifies the identity server against our root
    alone. A configuration with no such proxy is a problem too unless without_one is False: there would be nothing to switch
    """
    host = urllib.parse.urlsplit(identity_server or "").hostname
    passes = list(re.finditer(r"\bproxy_pass\s+https://" + re.escape(host or "") + r"(:\d+)?(?=[;/])", config)) if host else []
    if not passes:
        return ERR__no_proxy % (host or identity_server) if without_one else None
    spans = _blocks(config)
    ours = "proxy_ssl_trusted_certificate " + path_of(FILE__identity_ca) + ";"
    for found in passes:
        if found.group(1) != ":%d" % PORT__browser:
            return ERR__proxy_to % (PORT__browser, found.group(0))
        around = [span for span in spans if span[0] <= found.start() < span[1]]
        outer = config[min(around)[0]:min(around)[1]] if around else ""
        if ours not in outer or not re.search(r"\bproxy_ssl_verify\s+on\s*;", outer) or "/etc/ssl/certs/ca-certificates.crt" in outer:
            return ERR__proxy_trust % PORT__browser
    return None
