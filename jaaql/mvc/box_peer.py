"""
Whether a request comes from the box itself is decided once, by the container's nginx, from the address of the connection
(docker/nginx_site.sh): 127.0.0.1 or ::1, one of the box's own addresses calling itself, or, on a developer's box, Docker's bridge gateway
172.17.0.1. nginx gives JAAQL its verdict in X-JAAQL-Peer from every location that proxies to JAAQL: "box <key>" for the box itself, with a
key made at every start of the container that only nginx's configuration and JAAQL know (docker/nginx_peer.sh, FILE__peer_key), or
"outside". set_web_config adds that line to the application's own locations (jaaql/mvc/model.py, _pass_the_peer), and nginx refuses a
request that sends the header itself. JAAQL reads the verdict and nothing else: not X-Real-IP, which is nginx's $remote_addr and so moves
with any real_ip setting of an application's nginx.config, nor X-Forwarded-For, Forwarded or Host.

The key is the proof that this boot's nginx wrote the verdict. A location that reaches JAAQL's socket without passing it (one an older JAAQL
wrote and the entrypoint did not write again, a hand-made one) passes on whatever its caller sent, and up to 5.3.40 a caller that sent
X-JAAQL-Peer: box through it was the box. Now such a location makes every caller outside, and the box's own tools go on through the box's own
servers, whose locations JAAQL writes. A request over gunicorn's socket with no verdict is outside too: JAAQL's own processes that call the
socket without nginx (the migrations manager and the monitor it runs, JAAQL's own migrations, Sentinel at "_") send the verdict nginx sends
for the box (send_the_box_verdict, installed by jaaql/patch.py), as a location without the verdict and without X-Real-IP used to be taken
for one of them.

The debugging server listens on TCP without nginx and takes no verdict without the key and no X-Real-IP from any other peer: a request with
neither header from its own machine's loopback is a tool on that machine, one with X-Real-IP came through an nginx location JAAQL did not
write, and is not the box.

The verdict gates the bypass keys, /flush-cache, /cron, /build-time, PREVENT_ARBITRARY_QUERIES on /submit and the address a session's
token is bound to (a request from the box may use a token issued to another address, as a remote procedure or a rendered document does).
nginx's password log-in rule follows the same verdict
"""
import hmac
import os
import urllib.parse

HEADER__peer = "X-JAAQL-Peer"
HEADER__real_ip = "X-Real-IP"
PEER__box = "box"
PEER__outside = "outside"
ADDRESSES__loopback = ("127.0.0.1", "::1")
# Written by docker/nginx_peer.sh at every start of the container, readable by root alone
FILE__peer_key = "/run/jaaql/peer.key"
FILE__jaaql_socket = "jaaql.sock"

_key = None


class PeerAddress(str):
    """
    The caller's address as JAAQL records it and binds a session to, X-Real-IP (the address nginx names the client), which knows whether
    the caller is the box itself. A string made from it (a slice, a split) is a plain one again, which is never the box
    """
    is_the_box: bool

    def __new__(cls, address: str, is_the_box: bool):
        peer = super().__new__(cls, address)
        peer.is_the_box = is_the_box
        return peer


def box_verdict() -> str | None:
    """
    The verdict nginx gives the box itself at this start of the container, "box <key>": None where there is no key (outside a container,
    where nobody is the box by a verdict). Read once per process, as the key changes only when the container starts again, and with it
    every process of JAAQL's
    """
    global _key
    if _key is None:
        try:
            with open(FILE__peer_key, "r", encoding="ascii") as key_file:
                key = key_file.read().strip()
        except (OSError, UnicodeDecodeError):
            return None
        if not key:
            return None
        _key = key
    return PEER__box + " " + _key


def holds_the_box_verdict(verdict: str | None) -> bool:
    expected = box_verdict()
    return verdict is not None and expected is not None and \
        hmac.compare_digest(verdict.encode("utf-8", "surrogateescape"), expected.encode("utf-8"))


def caller(headers, remote_addr) -> PeerAddress:
    real_ip = headers.get(HEADER__real_ip)
    verdict = headers.get(HEADER__peer)
    if remote_addr and remote_addr not in ADDRESSES__loopback:
        is_the_box = False
    elif verdict is not None:
        is_the_box = holds_the_box_verdict(verdict)
    elif remote_addr:
        # The debugging server, from its own machine
        is_the_box = real_ip is None
    else:
        # gunicorn's socket without a verdict: a location that does not pass it, or a process that does not say it is the box
        is_the_box = False

    address = (real_ip if real_ip is not None else remote_addr or "").split(",")[0]
    return PeerAddress(address or "127.0.0.1", is_the_box)


def is_the_box(address) -> bool:
    return isinstance(address, PeerAddress) and address.is_the_box is True


def is_the_jaaql_socket(url: str) -> bool:
    # An address of gunicorn's socket as JAAQL's own processes call it (jaaql/utilities/utils.py, get_base_url): http+unix://<socket>/...
    parts = urllib.parse.urlsplit(url or "")
    install_path = os.environ.get("INSTALL_PATH")
    return parts.scheme == "http+unix" and install_path is not None and \
        urllib.parse.unquote(parts.netloc) == install_path.rstrip("/") + "/" + FILE__jaaql_socket


def send_the_box_verdict(adapter_class):
    """
    Every request a process of JAAQL's own sends over gunicorn's socket through adapter_class (requests_unixsocket's UnixAdapter) carries the
    verdict nginx gives the box, with this start's key, and no request to anything else does
    """
    if getattr(adapter_class.add_headers, "sends_the_box_verdict", False):
        return
    add_headers = adapter_class.add_headers

    def add_headers_and_the_verdict(self, request, **kwargs):
        add_headers(self, request, **kwargs)
        if is_the_jaaql_socket(request.url):
            verdict = box_verdict()
            if verdict is not None:
                request.headers[HEADER__peer] = verdict

    add_headers_and_the_verdict.sends_the_box_verdict = True
    adapter_class.add_headers = add_headers_and_the_verdict
