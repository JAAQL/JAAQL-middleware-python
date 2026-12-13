"""
Whether a request comes from the box itself is decided once, by the container's nginx, from the address of the connection
(docker/nginx_site.sh): 127.0.0.1 or ::1, one of the box's own addresses calling itself, or, on a developer's box, Docker's bridge gateway
172.17.0.1. nginx gives JAAQL its verdict in X-JAAQL-Peer (box or outside) from every location that proxies to JAAQL, set_web_config adds
that line to the application's own locations (jaaql/mvc/model.py, _merge_web_config), and nginx refuses a request that sends the header
itself. JAAQL reads the verdict and nothing else: not X-Real-IP, which is nginx's $remote_addr and so moves with any real_ip setting of an
application's nginx.config, nor X-Forwarded-For, Forwarded or Host.

Only a request that came over gunicorn's unix socket (no peer address), or over the loopback, can be the box at all: the debugging server,
which listens on TCP without nginx, takes no verdict and no X-Real-IP from any other peer. On that side, a request with neither header
reached gunicorn without nginx, a process inside the box, as JAAQL's own services and its migration manager are (http+unix://.../jaaql.sock),
or a tool on the debugging server's own machine; one with X-Real-IP and no verdict came through an nginx location JAAQL did not write, and
is not the box.

The verdict gates the bypass keys, /flush-cache, /cron, /build-time, PREVENT_ARBITRARY_QUERIES on /submit and the address a session's
token is bound to (a request from the box may use a token issued to another address, as a remote procedure or a rendered document does).
nginx's password log-in rule follows the same verdict
"""
HEADER__peer = "X-JAAQL-Peer"
HEADER__real_ip = "X-Real-IP"
PEER__box = "box"
PEER__outside = "outside"
ADDRESSES__loopback = ("127.0.0.1", "::1")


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


def caller(headers, remote_addr) -> PeerAddress:
    real_ip = headers.get(HEADER__real_ip)
    verdict = headers.get(HEADER__peer)
    if remote_addr and remote_addr not in ADDRESSES__loopback:
        is_the_box = False
    elif verdict is not None:
        is_the_box = verdict == PEER__box
    else:
        is_the_box = real_ip is None

    address = (real_ip if real_ip is not None else remote_addr or "").split(",")[0]
    return PeerAddress(address or "127.0.0.1", is_the_box)


def is_the_box(address) -> bool:
    return isinstance(address, PeerAddress) and address.is_the_box is True
