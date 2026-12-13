"""
Whether a request was sent by a page on another site, or on another host of this one, for the routes that start or end a session and that
such a page must never reach without the person answering a question.

The browser says who sent a request in Sec-Fetch-Site (every current browser over HTTPS and on localhost: Chrome and Edge 76, Firefox 90,
Safari 16.4): "same-origin" is the application's own page, "none" a navigation the person started (an address typed, a bookmark), "same-site"
a page on another host or port of the same registrable domain (for a box under relay-systems.com: every other box, git, the drive),
"cross-site" any other page. Only the application's own pages are trusted: a host of the same domain is another site to the person, though
the browser sends it SameSite cookies.

- The routes that start or end a session by a cookie without a login, POST /oauth/cookie (from outside the box nginx makes every such request
  the anonymous account's log-in, which would replace the person's session) and POST /logout-cookie (which deletes it), refuse a request a
  page on another site or another host sent (sent_from_another_site): "cross-site", and "same-site" unless its Origin names the request's
  own host (another port of it). A browser that does not send Sec-Fetch-Site (an older one, or any browser on a plain-HTTP box) sends an Origin
  with every POST but a very old one: its Origin decides, refused when it names another host than the request's Host header, or is "null"
  (a sandboxed frame, a redirect across origins). BATON's own calls (a fetch of baseURL + /oauth/cookie or /logout-cookie on the application's
  origin, a public frame's anonymous log-in among them) are same-origin, and the box's own tools (the monitor of the microcompiler, migrate.sh
  and reset_app.sh, the deployment run, curl) send neither header, nor does a browser too old to send an Origin with its POST: they are
  served as before. A refused request is answered 403 with JAAQL's error body (RequestForbidden) before the route runs, so it sets and deletes
  no cookie, and it is the client's: no Sentinel report.
- The sign-out through the identity provider is a chain of GET navigations, which carry no Origin: /oidc/logout and /oidc/post-logout end the
  application's session, and /oidc/logout sends an ID token that makes the identity provider end its own without asking, only when the
  request started on the site (started_on_the_site): Sec-Fetch-Site "same-origin" or "none", or no Sec-Fetch-Site at all, where the
  SameSite=Strict cookies the routes need are the only test left. BS.logout() navigates on the application's origin, and the identity
  provider's question is answered on its page, which the realm's frontendUrl puts on that origin too (Chromium calls the return
  "same-origin", Firefox "none").
"""
from urllib.parse import urlsplit

from jaaql.exceptions.http_status_exception import client_fault
from jaaql.exceptions.jaaql_interpretable_handled_errors import RequestForbidden

HEADER__sec_fetch_site = "Sec-Fetch-Site"
HEADER__origin = "Origin"
HEADER__host = "Host"

FETCH_SITE__same_origin = "same-origin"
FETCH_SITE__none = "none"
FETCH_SITE__cross_site = "cross-site"
FETCH_SITES__on_the_site = (FETCH_SITE__same_origin, FETCH_SITE__none)
ORIGIN__opaque = "null"

ERR__cross_site_refused = "A page on another site may not sign anyone in or out here: this request came from one (its %s)"


def _hostname(url: str):
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


def _fetch_site(headers):
    value = headers.get(HEADER__sec_fetch_site)
    return value.strip().lower() if value is not None else None


def sent_from_another_site(headers):
    """
    What gave the request away as one a page on another site or another host sent ("Sec-Fetch-Site" or "Origin"), or None
    """
    fetch_site = _fetch_site(headers)
    if fetch_site in FETCH_SITES__on_the_site:
        return None
    if fetch_site == FETCH_SITE__cross_site:
        return HEADER__sec_fetch_site
    # "same-site", a value this does not know, or no Sec-Fetch-Site: the Origin decides, which a browser sends with every POST to another origin
    origin = headers.get(HEADER__origin)
    if origin is None:
        return HEADER__sec_fetch_site if fetch_site is not None else None
    if origin.strip().lower() == ORIGIN__opaque:
        return HEADER__origin
    host = _hostname("//" + (headers.get(HEADER__host) or "").strip())
    if not host:
        return HEADER__origin if fetch_site is not None else None
    return HEADER__origin if _hostname(origin.strip()) != host else None


def started_on_the_site(headers) -> bool:
    """
    Whether a navigation started on the application's own pages, or by the person, as far as the browser says: it does not say over plain
    HTTP or in a browser older than Sec-Fetch-Site, and then this is True
    """
    fetch_site = _fetch_site(headers)
    return fetch_site is None or fetch_site in FETCH_SITES__on_the_site


def refused(giveaway: str):
    return client_fault(RequestForbidden(ERR__cross_site_refused % giveaway))
