"""
A page on another site can no longer start or end a person's session with JAAQL without a question, through any of the three ways it could:

- POST /logout-cookie deleted the session cookie jaaql_auth for any request, and POST /oauth/cookie, which the container's nginx turns into the
  anonymous account's log-in for anyone outside the box, replaced it with that account's session: a form on any site posting to either did it,
  as a browser takes the Set-Cookie in the answer to a top-level navigation whichever site started it. Both now refuse a request a page on
  another site, or on another host of the same site, sent (jaaql/mvc/cross_site.py): Sec-Fetch-Site: cross-site, Sec-Fetch-Site: same-site
  with an Origin of another host, or, from a browser that does not send that header, an Origin that names another host than the request's
  Host, or null. They answer 403 with JAAQL's error body before the route runs, set and delete no cookie, and report nothing to Sentinel.
  Served as before: BATON's own calls on the application's origin (same-origin, a public frame's anonymous log-in among them), another port of
  the application's host, a navigation the person started (none), and the box's own tools (the monitor, migrate.sh, reset_app.sh, the
  deployment run), which log in through http://localhost with neither Sec-Fetch-Site nor Origin, as does a browser too old to send an Origin
  with its POST.
- /oidc/logout, linked from another site while the identity provider has no session: Keycloak then asks nothing and returns straight to
  /oidc/post-logout, which ended the application's session because the logout state cookie was Lax. That cookie (oidc_logout) is now
  SameSite=Strict, so the browser does not send it at the end of a chain another site started, and /oidc/post-logout ends the application's
  session only when it comes back holding the state Keycloak returned, on a return the browser does not call cross-site or same-site. A
  chain a page on another host of the same site starts carries the Strict cookies, oidc_id_token among them, so /oidc/logout and
  /oidc/post-logout use them only when Sec-Fetch-Site is same-origin or none (or absent: a browser that does not say), and /oidc/logout never
  sends a caller's id_token_hint, only the ID token kept for the request's own session (test_oidc_cookies). The routes are driven here as the browser drives them, the cookies and headers it sends in each case
  written out as Chromium and Firefox sent them on the test site (test_oidc_cookies covers the model's side of it).

    python -m unittest jaaql.test.test_cross_site_sign_in_out

Needs only the package's requirements: JAAQL's account lookups and the identity provider's registry and discovery are stood in, as in
jaaql.test.test_server_errors, so no database or identity provider is reached
"""
import os
import re
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import USERNAME__anonymous, PASSWORD__anonymous
from jaaql.db.db_utils import jaaql__encrypt
from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_server_errors import ServerErrorCase
from jaaql.test.test_slow_queries import PUBLIC_URL, CRYPT_KEY
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH, COOKIE_OIDC_LOGOUT, COOKIE_OIDC_ID_TOKEN, COOKIE_OIDC

HOST = urllib.parse.urlsplit(PUBLIC_URL).hostname
ANOTHER_SITE = "https://another-site.example"
CLIENT_ID = "lesbij-web-app"
END_SESSION = PUBLIC_URL + "/realms/r/protocol/openid-connect/logout"
LOGOUT_QUERY = "application=LesBij&tenant=default&provider=Relay+Systems&redirect_uri=index.html"
# The body nginx gives every POST /api/oauth/cookie from outside the box (docker/nginx_site.sh), and a person's own password log-in
ANONYMOUS_LOGIN = {"username": USERNAME__anonymous, "password": PASSWORD__anonymous, "remember_me": True}
PASSWORD = "Invented-Pa55word-for-tests"
PERSON_LOGIN = {"username": "planner.shared", "password": PASSWORD}
A_SESSION = "a.session-token.of-the-person"

# What each sender puts in the request: a browser says who sent it in Sec-Fetch-Site, and sends an Origin with every POST but a very old one
BOX_TOOL = {"User-Agent": "python-requests/2.32.3"}
BATON_ON_ITS_ORIGIN = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors", "Origin": PUBLIC_URL}
ANOTHER_PORT = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors", "Origin": PUBLIC_URL + ":8443"}
PERSON_STARTED = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"}
FORM_ON_ANOTHER_SITE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Origin": ANOTHER_SITE}
FETCH_FROM_ANOTHER_SITE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}
# Another host of the same registrable domain (on a box under relay-systems.com: every other box, git, the drive)
SIBLING_HOST = "https://drive." + HOST.split(".", 1)[1]
FORM_ON_A_SIBLING_HOST = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document", "Origin": SIBLING_HOST}
SAME_SITE_WITHOUT_ORIGIN = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate"}
# The return from Keycloak after its question was answered on its page (on the application's origin): Chromium calls it same-origin, Firefox
# none. Navigations carry no Origin
CHROMIUM_ANSWERED = {"Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "navigate"}
FIREFOX_ANSWERED = {"Sec-Fetch-Site": "none", "Sec-Fetch-Mode": "navigate"}
LINK_ON_ANOTHER_SITE = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
LINK_ON_A_SIBLING_HOST = {"Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}
OLD_BROWSER_NAVIGATION = {}
OLD_BROWSER_ON_ITS_ORIGIN = {"Origin": PUBLIC_URL}
OLD_BROWSER_OTHER_PORT = {"Origin": PUBLIC_URL + ":8443"}
OLD_BROWSER_ON_ANOTHER_SITE = {"Origin": ANOTHER_SITE}
OLD_BROWSER_OPAQUE_ORIGIN = {"Origin": "null"}
SERVED = [("the box's own tools (no Sec-Fetch-Site, no Origin)", BOX_TOOL), ("BATON on the application's origin", BATON_ON_ITS_ORIGIN),
          ("another port of the application's host", ANOTHER_PORT), ("a navigation the person started", PERSON_STARTED),
          ("a browser without Sec-Fetch-Site, on the application's origin", OLD_BROWSER_ON_ITS_ORIGIN),
          ("a browser without Sec-Fetch-Site, on another port of the application's host", OLD_BROWSER_OTHER_PORT)]
REFUSED = [("a form on another site", FORM_ON_ANOTHER_SITE), ("a fetch from another site", FETCH_FROM_ANOTHER_SITE),
           ("a form on another host of the same site", FORM_ON_A_SIBLING_HOST), ("same-site without an Origin", SAME_SITE_WITHOUT_ORIGIN),
           ("a browser without Sec-Fetch-Site, on another site", OLD_BROWSER_ON_ANOTHER_SITE),
           ("a browser without Sec-Fetch-Site, from an opaque origin", OLD_BROWSER_OPAQUE_ORIGIN)]


def set_cookies(res):
    # name -> (value, attributes) of each Set-Cookie of an answer
    cookies = {}
    for header in res.headers.getlist("Set-Cookie"):
        name_value, *rest = header.split("; ")
        name, value = name_value.split("=", 1)
        cookies[name] = (value, rest)
    return cookies


def cookie_header(**cookies):
    return {"Cookie": "; ".join("%s=%s" % (name, value) for name, value in cookies.items())}


class CrossSiteCase(ServerErrorCase):
    """
    The routes with the real JAAQLModel methods: the log-in, the deletion and the OIDC sign-out
    """

    def setUp(self):
        super().setUp()
        stub = self.model
        stub.vigilant_sessions = False
        stub.token_expiry_ms = 1800000
        stub.oidc_login_expiry_ms = 1800000
        stub.refresh_expiry_ms = 604800000
        stub.use_oidc_basic = True
        for name in ["get_auth_token", "logout_cookie", "begin_oidc_logout", "finish_oidc_logout", "_end_oidc_application_session",
                     "_oidc_logout_path", "_oidc_logout_state_cookie_attrs", "_kept_id_token_of_the_session", "_end_identity_provider_session",
                     "_signed_out_without_the_identity_provider", "identity_server_unreachable_cookie", "end_sessions", "ended_session_kept_for_ms"]:
            self.quiet.enter_context(mock.patch.object(stub, name, getattr(JAAQLModel, name).__get__(stub), create=True))
        # What the sign-out posts to the identity provider itself (the hint, in the body of a request to its end-session endpoint)
        self.posted = []
        self.quiet.enter_context(mock.patch.object(stub, "idp_session", SimpleNamespace(
            post=lambda url, data=None, **kwargs: self.posted.append((url, data)) or SimpleNamespace(status_code=200)), create=True))
        self.quiet.enter_context(mock.patch.dict(os.environ, {"KEYCLOAK_URL": ""}))
        self.quiet.enter_context(mock.patch.object(stub, "get_db_crypt_key", lambda: CRYPT_KEY, create=True))
        self.quiet.enter_context(mock.patch.object(stub, "get_repeatable_salt", lambda addition=None: b"salt" * 4, create=True))
        self.quiet.enter_context(mock.patch.object(stub, "_check_email_confirmation_grace_period", lambda account, email=None: None, create=True))
        self.quiet.enter_context(mock.patch.object(stub, "fetch_discovery_content", lambda *args: {"issuer": PUBLIC_URL + "/realms/r",
                                                                                                   "end_session_endpoint": END_SESSION}))
        self.logins = []
        self.quiet.enter_context(mock.patch.object(model, "fetch_account_from_username", side_effect=self.account))
        self.quiet.enter_context(mock.patch.object(model, "execute_supplied_statement_singleton", return_value={"uuid": "ip-uuid"}))
        self.quiet.enter_context(mock.patch.object(model, "application__select", return_value={"default_schema": "default", "base_url": PUBLIC_URL}))
        self.quiet.enter_context(mock.patch.object(model, "application_schema__select", return_value={"database": "lesbij"}))
        self.quiet.enter_context(mock.patch.object(model, "user_registry__select", return_value={"discovery_url": PUBLIC_URL + "/realms/r"}))
        self.quiet.enter_context(mock.patch.object(model, "database_user_registry__select", return_value={"client_id": CLIENT_ID}))
        # The browser's cookies are written out per request, as a browser would send them in each case
        self.browser = self.controller.app.test_client(use_cookies=False)

    def account(self, connection, username, singleton_code=None, singleton_message=None):
        self.logins.append(username)
        password = PASSWORD__anonymous if username == USERNAME__anonymous else PASSWORD
        return {"id": "account-of-" + username, "username": username, "api_key": jaaql__encrypt(password, CRYPT_KEY), "email_verified": True}

    def send(self, method, route, headers, body=None, cookies=None, query=None):
        self.clear_log()
        return self.browser.open(route + ("?" + query if query else ""), method=method, base_url=PUBLIC_URL, json=body,
                                 headers={**headers, **(cookie_header(**cookies) if cookies else {})})

    def clear_log(self):
        self.printed.truncate(0)
        self.printed.seek(0)

    def assertRefused(self, make_request):
        # 403 with JAAQL's error body, the same with Sentinel reporting on, unconfigured and off, and no report: the client's
        (status, headers, body), reports = self.answers(make_request)
        self.assertEqual(403, status)
        self.assertEqual([], [value for name, value in headers if name.lower() == "set-cookie"])
        self.assertIn(b'"error_code":1028', body.replace(b" ", b""))
        self.assertIn(b"A page on another site may not sign anyone in or out here", body)
        self.assertEqual([], reports)


class TestTheLogInByCookie(CrossSiteCase):

    def test_served_to_baton_its_box_and_browsers_on_the_site(self):
        for name, headers in SERVED:
            for body in [ANONYMOUS_LOGIN, PERSON_LOGIN]:
                with self.subTest(name, account=body["username"]):
                    res = self.send("POST", "/oauth/cookie", headers, body=body)
                    self.assertEqual(200, res.status_code, res.get_data())
                    value, attributes = set_cookies(res)[COOKIE_JAAQL_AUTH]
                    self.assertNotEqual("", value)
                    self.assertIn("Path=/api", attributes)

    def test_refused_to_a_page_on_another_site_before_anything_is_looked_up(self):
        # From outside the box nginx gives every such request the anonymous account's log-in, which would replace the person's session
        for name, headers in REFUSED:
            for body in [ANONYMOUS_LOGIN, PERSON_LOGIN]:
                with self.subTest(name, account=body["username"]):
                    self.logins.clear()
                    self.assertRefused(lambda: self.send("POST", "/oauth/cookie", headers, body=body, cookies={COOKIE_JAAQL_AUTH: A_SESSION}))
                    self.assertEqual([], self.logins)

    def test_the_header_names_are_case_insensitive_and_the_value_is_read_without_case(self):
        self.assertRefused(lambda: self.send("POST", "/oauth/cookie", {"sec-fetch-site": "Cross-Site"}, body=ANONYMOUS_LOGIN))
        self.assertRefused(lambda: self.send("POST", "/oauth/cookie", {"origin": "HTTPS://ANOTHER-SITE.EXAMPLE"}, body=ANONYMOUS_LOGIN))
        self.assertEqual(200, self.send("POST", "/oauth/cookie", {"origin": PUBLIC_URL.upper()}, body=ANONYMOUS_LOGIN).status_code)

    def test_the_token_route_answers_as_before(self):
        # /oauth/token sets no cookie, so a page on another site that posts to it changes nothing: it is left as it is
        res = self.send("POST", "/oauth/token", FORM_ON_ANOTHER_SITE, body={"username": "planner.shared", "password": PASSWORD})
        self.assertEqual(200, res.status_code, res.get_data())
        self.assertEqual({}, set_cookies(res))


class TestTheSignOutByCookie(CrossSiteCase):

    def test_served_to_baton_its_box_and_browsers_on_the_site(self):
        for name, headers in SERVED:
            with self.subTest(name):
                res = self.send("POST", "/logout-cookie", headers, cookies={COOKIE_JAAQL_AUTH: A_SESSION})
                self.assertEqual(200, res.status_code, res.get_data())
                value, attributes = set_cookies(res)[COOKIE_JAAQL_AUTH]
                self.assertEqual("", value)
                self.assertIn("Expires=Thu, 01 Jan 1970 00:00:00 GMT", attributes)

    def test_refused_to_a_page_on_another_site_and_the_session_stays(self):
        for name, headers in REFUSED:
            with self.subTest(name):
                self.assertRefused(lambda: self.send("POST", "/logout-cookie", headers, cookies={COOKIE_JAAQL_AUTH: A_SESSION}))


class TestTheSignOutThroughTheIdentityProvider(CrossSiteCase):

    def begin(self, headers, cookies):
        self.posted.clear()
        res = self.send("GET", "/oidc/logout", headers, cookies=cookies, query=LOGOUT_QUERY)
        self.assertEqual(302, res.status_code, res.get_data())
        location = urllib.parse.urlsplit(res.headers["Location"])
        self.assertEqual(END_SESSION, urllib.parse.urlunsplit((location.scheme, location.netloc, location.path, "", "")))
        query = dict(urllib.parse.parse_qsl(location.query))
        # The browser is sent there with the client_id, never with an ID token
        self.assertEqual(CLIENT_ID, query["client_id"])
        self.assertNotIn("id_token_hint", query)
        return res, query

    def back(self, state, cookies, headers):
        # Keycloak's redirect to /oidc/post-logout, with the cookies and Sec-Fetch-Site the browser sends there
        res = self.send("GET", "/oidc/post-logout", headers, cookies=cookies, query=urllib.parse.urlencode({"state": state}))
        self.assertEqual(302, res.status_code, res.get_data())
        self.assertEqual(PUBLIC_URL + "/index.html", res.headers["Location"])
        return set_cookies(res)

    def assertSessionKept(self, cookies):
        # The session cookie is not deleted: base_controller hands it back as it came, as on every answer
        self.assertEqual((A_SESSION, ["HttpOnly", "SameSite=Lax", "Path=/api"]), cookies[COOKIE_JAAQL_AUTH])
        self.assertNotIn(COOKIE_OIDC_ID_TOKEN, cookies)

    def assertSessionEnded(self, cookies):
        self.assertEqual(("", ["HttpOnly", "Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Path=/api"]), cookies[COOKIE_JAAQL_AUTH])
        self.assertEqual(("", ["HttpOnly", "Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Path=/api/oidc/logout"]), cookies[COOKIE_OIDC_ID_TOKEN])

    def test_a_link_on_another_site_ends_nothing_when_the_identity_provider_has_no_session(self):
        # The link: no oidc_id_token (Strict), so nothing is deleted, the client_id goes to Keycloak, and the Strict logout state cookie is set
        # (a browser takes it in the answer to a top-level navigation). Keycloak, without a session, asks nothing and returns at once: at
        # the end of that chain the browser sends jaaql_auth (Lax) but not the logout state cookie, so the person lands in the application
        # still signed in
        res, query = self.begin(LINK_ON_ANOTHER_SITE, {COOKIE_JAAQL_AUTH: A_SESSION})
        cookies = set_cookies(res)
        self.assertEqual(CLIENT_ID, query["client_id"])
        self.assertNotIn("id_token_hint", query)
        self.assertSessionKept(cookies)
        state, attributes = cookies[COOKIE_OIDC_LOGOUT]
        self.assertEqual(query["state"], state)
        self.assertEqual(["HttpOnly", "SameSite=Strict", "Path=/api/oidc/post-logout", "Max-Age=1800"], attributes)
        self.assertNotIn(COOKIE_OIDC, cookies)
        back = self.back(query["state"], {COOKIE_JAAQL_AUTH: A_SESSION}, LINK_ON_ANOTHER_SITE)
        self.assertSessionKept(back)
        self.assertNotIn(COOKIE_OIDC_LOGOUT, back)

    def test_a_link_on_another_host_of_the_same_site_ends_nothing_either(self):
        # Such a page gets the Strict cookies sent, the kept ID token to /oidc/logout and the logout state cookie to /oidc/post-logout, but
        # Sec-Fetch-Site says same-site: /oidc/logout neither ends the session nor sends the token (Keycloak asks, when it has a session),
        # and /oidc/post-logout does not end it on the way back
        id_token = "a.kept-id-token.of-the-person"
        res, query = self.begin(LINK_ON_A_SIBLING_HOST, {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_ID_TOKEN: id_token})
        cookies = set_cookies(res)
        self.assertEqual(CLIENT_ID, query["client_id"])
        self.assertNotIn("id_token_hint", query)
        self.assertSessionKept(cookies)
        state = cookies[COOKIE_OIDC_LOGOUT][0]
        back = self.back(query["state"], {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_LOGOUT: state}, LINK_ON_A_SIBLING_HOST)
        self.assertSessionKept(back)
        self.assertNotIn(COOKIE_OIDC_LOGOUT, back)

    def test_a_caller_s_id_token_hint_is_never_sent(self):
        # With a token of a session of its own choosing, a page elsewhere would have Keycloak end that session without asking, and a client of
        # it with front-channel logout would return from a page on the application's origin, which carries the logout state cookie; and any
        # client could have JAAQL post a token of its choosing and wait on the identity server for it. The browser goes on with the client_id
        hint = "an.id-token.of-a-session-the-caller-chose"
        for name, headers, sent in [("a link on another site", LINK_ON_ANOTHER_SITE, False), ("a link on another host", LINK_ON_A_SIBLING_HOST, False),
                                    ("the application's own page", CHROMIUM_ANSWERED, False), ("a browser that does not say", OLD_BROWSER_NAVIGATION, False),
                                    ("a client that is no browser", BOX_TOOL, False)]:
            with self.subTest(name):
                self.posted.clear()
                res = self.send("GET", "/oidc/logout", headers, cookies={COOKIE_JAAQL_AUTH: A_SESSION},
                                query=LOGOUT_QUERY + "&" + urllib.parse.urlencode({"id_token_hint": hint}))
                query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(res.headers["Location"]).query))
                self.assertNotIn("id_token_hint", query)
                self.assertNotIn(hint, urllib.parse.unquote(res.headers["Location"]))
                self.assertEqual(CLIENT_ID, query.get("client_id"))
                self.assertEqual([(END_SESSION, {"id_token_hint": hint, "client_id": CLIENT_ID})] if sent else [], self.posted)

    def test_the_question_answered_on_the_site_ends_the_application_session(self):
        # Keycloak had a session and asked; the person answered on its page, on the application's origin, so the browser sends the logout
        # state cookie with the return
        for browser, answered in [("Chromium", CHROMIUM_ANSWERED), ("Firefox", FIREFOX_ANSWERED), ("a browser that does not say", OLD_BROWSER_NAVIGATION)]:
            with self.subTest(browser):
                res, query = self.begin(LINK_ON_ANOTHER_SITE, {COOKIE_JAAQL_AUTH: A_SESSION})
                state = set_cookies(res)[COOKIE_OIDC_LOGOUT][0]
                back = self.back(query["state"], {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_LOGOUT: state}, answered)
                self.assertSessionEnded(back)
                self.assertEqual(("", ["HttpOnly", "Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Path=/api/oidc/post-logout"]), back[COOKIE_OIDC_LOGOUT])

    def test_the_applications_own_sign_out_without_a_kept_token_still_takes_one_click(self):
        # BS.logout() of a sign-in from before the ID token was kept: the client_id goes to Keycloak, whose session has already ended, so it
        # returns at once, and the chain started on the site, so the logout state cookie comes back and the session ends
        res, query = self.begin(CHROMIUM_ANSWERED, {COOKIE_JAAQL_AUTH: A_SESSION})
        self.assertEqual(CLIENT_ID, query["client_id"])
        state = set_cookies(res)[COOKIE_OIDC_LOGOUT][0]
        self.assertSessionEnded(self.back(query["state"], {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_LOGOUT: state}, CHROMIUM_ANSWERED))

    def test_the_applications_own_sign_out_with_the_kept_token_ends_the_session_at_once(self):
        id_token = "a.kept-id-token.of-the-person"
        for name, headers in [("a current browser", CHROMIUM_ANSWERED), ("a browser that does not say", OLD_BROWSER_NAVIGATION)]:
            with self.subTest(name):
                # The token is the one kept for that session (test_oidc_cookies drives _kept_id_token_of_the_session itself)
                with mock.patch.object(self.model, "_kept_id_token_of_the_session", lambda session, token: token if session == A_SESSION else None):
                    res, query = self.begin(headers, {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_ID_TOKEN: id_token})
                self.assertEqual([(END_SESSION, {"id_token_hint": id_token, "client_id": CLIENT_ID})], self.posted)
                self.assertNotIn(id_token, urllib.parse.unquote(res.headers["Location"]))
                self.assertSessionEnded(set_cookies(res))
                # Keycloak, its session ended by that post, asks nothing and returns at once; the chain started on the site, so the logout
                # state cookie comes back
                state = set_cookies(res)[COOKIE_OIDC_LOGOUT][0]
                self.assertSessionEnded(self.back(query["state"], {COOKIE_OIDC_LOGOUT: state}, headers))

    def test_a_leftover_logout_state_cookie_of_another_sign_out_ends_nothing(self):
        _, first = self.begin(LINK_ON_ANOTHER_SITE, {COOKIE_JAAQL_AUTH: A_SESSION})
        res, _ = self.begin(LINK_ON_ANOTHER_SITE, {COOKIE_JAAQL_AUTH: A_SESSION})
        other = set_cookies(res)[COOKIE_OIDC_LOGOUT][0]
        self.assertSessionKept(self.back(first["state"], {COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_LOGOUT: other}, CHROMIUM_ANSWERED))

    def test_a_state_jaaql_did_not_sign_is_refused(self):
        res = self.send("GET", "/oidc/post-logout", CHROMIUM_ANSWERED, cookies={COOKIE_JAAQL_AUTH: A_SESSION, COOKIE_OIDC_LOGOUT: "x"},
                        query="state=x")
        self.assertEqual(400, res.status_code)
        self.assertNotIn(COOKIE_OIDC_LOGOUT, set_cookies(res))
        self.assertEqual(A_SESSION, set_cookies(res).get(COOKIE_JAAQL_AUTH, (A_SESSION,))[0])

    def test_the_sign_out_route_itself_is_not_refused_to_another_site(self):
        # A link from elsewhere (a mail, another application) still reaches Keycloak's question when it has a session
        for name, headers in [("a link on another site", LINK_ON_ANOTHER_SITE), ("a link on another host", LINK_ON_A_SIBLING_HOST),
                              ("the application's own page", CHROMIUM_ANSWERED)]:
            with self.subTest(name):
                self.begin(headers, {COOKIE_JAAQL_AUTH: A_SESSION})


class TestNginxPassesTheBrowsersHeaders(unittest.TestCase):

    def test_the_anonymous_log_in_location_passes_origin_and_sec_fetch_site_through(self):
        # From outside the box nginx sends every POST /api/oauth/cookie to an internal location with a body of its own: the guard of
        # /oauth/cookie reads the browser's Sec-Fetch-Site and Origin there, so that location must not drop or replace them (nor Host)
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docker", "nginx_site.sh")
        if not os.path.exists(path):
            self.skipTest("docker/nginx_site.sh is not beside the package")
        with open(path, encoding="utf-8") as f:
            script = f.read()
        rule = re.search(r"write_password_login_rule\(\) \{(.*?)\n\}", script, re.S)
        self.assertIsNotNone(rule)
        location = rule.group(1)
        self.assertIn("proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/oauth/cookie;", location)
        self.assertNotRegex(location.lower(), r"proxy_pass_request_headers\s+off|proxy_set_header\s+(origin|sec-fetch-site)\b")
        self.assertIn("proxy_set_header Host              \\$http_host;", location)


if __name__ == "__main__":
    unittest.main()
