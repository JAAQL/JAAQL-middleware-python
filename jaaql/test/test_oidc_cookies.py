"""
The oidc and oidc_return cookies that /oidc-redirect-url (fetch_redirect_uri) sets to carry a login through the identity provider live as
long as the OIDC session token they carry (oidc_login_expiry_ms, 1800 s with the shipped configuration), not the 900 s of an inactivity
cookie; their other attributes are unchanged.

The code exchange (/exchange-auth-code, exchange_auth_code) keeps the verified ID token of the login in the oidc_id_token cookie: HttpOnly,
sent only to the logout route (/api/oidc/logout behind the container's nginx), with the Secure of the other OIDC cookies, SameSite=Strict
(the others are Lax) and for as long as the login can be refreshed (token_refresh_expiry_ms). The sign-out (/oidc/logout,
begin_oidc_logout) posts it to the identity provider's end-session endpoint itself, as id_token_hint in the body of a request to the
backchannel host (KEYCLOAK_URL, or the discovery document's host), so Keycloak ends the session without asking "Do you want to log out?",
and deletes it; the browser is sent to the end-session page with the client_id, never with the token, so the token is in no address and so in
no nginx log. Keycloak, its session ended, then asks nothing there either. Only the ID token kept for the session whose cookie (jaaql_auth)
the request carries is posted: the session's token names its fingerprint (or, for a sign-in before it did, the token's Keycloak user and
iat), the session must not have ended and must still be one that can be refreshed. A caller's id_token_hint is never posted, a request
without a session posts nothing, and another token in the cookie (not the session's, no JWT) is not posted either: Keycloak then asks, as it
always did. An ID token past its expiry is still posted: Keycloak takes it. When Keycloak refuses the posted hint (400) the browser is sent
on all the same and Keycloak asks if it still has the session. When the identity server cannot be used (refused, timed out, a certificate that
fails verification, a server error, busy: too many calls already wait on it in this worker), or its discovery document cannot be had (as
after a restart, before any is kept), the application's session has ended all the same: the browser is not sent to the identity server but
back to the application at once, with the cookie that tells the page why (jaaql_identity_server_unreachable, readable by the page) and
Keycloak's own session cookies deleted, so that the next sign-in in that browser asks for the password; the line JAAQL prints names no token.
With the cookie, the sign-out also deletes the application's own session cookie, jaaql_auth, under the Path it was set with (/api in the
container). Without the cookie, as when a page on another site sends the browser to the sign-out (a Strict cookie does not come with that), it
posts nothing, so Keycloak asks when it has a session, and deletes neither cookie; when the identity server cannot be used then, the browser
goes back to the application and nothing ends.

The sign-out's state goes to Keycloak signed (JWT purpose oidc_logout: where the application lands, and a nonce) and the same value into the
logout state cookie, oidc_logout: HttpOnly, SameSite=Strict, sent only to /oidc/post-logout, as long as a login's state. The login's own state
cookie (oidc, Lax) is left alone. When Keycloak returns to /oidc/post-logout (finish_oidc_logout) it lands the person where the state says;
only when the logout state cookie came back holding the same state (the sign-out started on the site, or Keycloak's question was answered
there: a browser sends a Strict cookie at the end of no chain a page on another site started) does it delete that cookie, jaaql_auth and
oidc_id_token, each under its Path. One holding another sign-out's state is left for that sign-out's return. So a page on another site that sends the browser to the sign-out while Keycloak has no
session, and so asks nothing, ends nothing either. A state JAAQL did not sign, or one past its expiry, is refused (400) and deletes nothing.

    python -m unittest jaaql.test.test_oidc_cookies

Needs only the package's requirements: the jaaql lookups, the discovery document, the realm's keys and the identity provider are replaced,
so no database or identity provider is reached
"""
import contextlib
import datetime
import io
import os
import time
import unittest
import urllib.parse
from types import SimpleNamespace
from unittest import mock

import jwt
import requests
from cryptography.hazmat.primitives.asymmetric import rsa

from jaaql.utilities import identity_provider as identity_provider_module

from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized, IdentityServerUnreachable
from jaaql.mvc import model, ended_sessions
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.response import JAAQLResponse
from jaaql.utilities import crypt_utils, identity_provider
from jaaql.utilities.utils_no_project_imports import COOKIE_OIDC, COOKIE_OIDC_RETURN, COOKIE_OIDC_ID_TOKEN, COOKIE_JAAQL_AUTH, \
    COOKIE_OIDC_LOGOUT, COOKIE_IDENTITY_SERVER_UNREACHABLE, COOKIE_OIDC_LOGIN

JWT_KEY = "jwt-secret-of-thirty-two-bytes!!"
BASE_URL = "http://localhost"
ISSUER = BASE_URL + "/realms/MfaTest"
END_SESSION = ISSUER + "/protocol/openid-connect/logout"
# Where JAAQL posts the hint: the end-session endpoint on the discovery document's host (user_registry's discovery_url) without KEYCLOAK_URL
BACKCHANNEL_END_SESSION = "http://localhost:8080/realms/MfaTest/protocol/openid-connect/logout"
CLIENT_ID = "mfatest"
REFRESH_EXPIRY_MS = 604800000
REALM_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
DISCOVERY = {"issuer": ISSUER, "token_endpoint": ISSUER + "/protocol/openid-connect/token", "end_session_endpoint": END_SESSION,
             "jwks_uri": ISSUER + "/protocol/openid-connect/certs", "id_token_signing_alg_values_supported": ["PS256", "RS256"],
             "authorization_endpoint": "http://localhost:8080/realms/MfaTest/protocol/openid-connect/auth"}


def attributes(cookie):
    name_value, *rest = cookie.split("; ")
    return name_value.split("=", 1), rest


def login_cookie(response):
    # The login state cookie a sign-in's start sets, named by its state (COOKIE_OIDC_LOGIN + state)
    names = [name for name in response.cookies if name.startswith(COOKIE_OIDC_LOGIN) and not attributes(response.cookies[name])[0][1] == ""]
    assert len(names) == 1, names
    return response.cookies[names[0]]


def id_token(key=REALM_KEY, kid="realm-key", audience=CLIENT_ID, expires_in=300, nonce="n1", issued_at=None):
    now = int(time.time())
    return jwt.encode({"iss": ISSUER, "aud": audience, "sub": "a-sub", "typ": "ID", "azp": audience, "nonce": nonce, "sid": "a-session",
                       "iat": issued_at if issued_at is not None else now + min(expires_in, 0) - 300, "exp": now + expires_in}, key,
                      algorithm="RS256", headers={"kid": kid})


def session_of_the_sign_in_that_kept(token, username="a-sub", created=None, fingerprint=True, **claims):
    # The session cookie (jaaql_auth) of the sign-in that kept the ID token: its fingerprint, as the code exchange writes it, or for a sign-in
    # before that (fingerprint False) its Keycloak user and iat only
    session = ended_sessions.new_session("a-sub", jwt.decode(token, options={"verify_signature": False})["iat"], token if fingerprint else None) \
        if token and token.count(".") == 2 else ended_sessions.new_session()
    return crypt_utils.jwt_encode(JWT_KEY, {"account_id": "an-account", "username": username, "password": None, "ip_address": "127.0.0.1",
                                            "ip_id": "an-address", "created": (created or datetime.datetime.now()).isoformat(),
                                            "is_the_anonymous_user": username == "anonymous", "remember_me": True, **session, **claims},
                                  model.JWT_PURPOSE__oauth, expiry_ms=1800000)


A_SESSION = object()


class RealmKeys:
    # The realm's JWKS as PyJWKClient serves it: a token signed under a kid the realm does not publish is refused
    def get_signing_key_from_jwt(self, token):
        kid = jwt.get_unverified_header(token).get("kid")
        if kid != "realm-key":
            raise jwt.PyJWKClientError('Unable to find a signing key that matches: "%s"' % kid)
        return SimpleNamespace(key=REALM_KEY.public_key())


class IdentityProvider:
    # JAAQL's requests session to the identity provider (idp_session): records each post, and answers with a status or raises
    def __init__(self, status=200, raises=None):
        self.status = status
        self.raises = raises
        self.posts = []

    def post(self, url, data=None, **kwargs):
        self.posts.append({"url": url, "data": data, **kwargs})
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(status_code=self.status, headers={}, text="")


def a_model(is_container=True, is_https=False):
    jaaql_model = JAAQLModel.__new__(JAAQLModel)
    jaaql_model.use_easyauth = False
    jaaql_model.use_oidc_basic = True
    jaaql_model.use_fapi_advanced = False
    jaaql_model.jaaql_lookup_connection = None
    jaaql_model.vault = SimpleNamespace(get_obj=lambda key: JWT_KEY if key == model.VAULT_KEY__jwt_crypt_key else "k" * 32)
    jaaql_model.get_db_crypt_key = lambda: b"k" * 32
    jaaql_model.oidc_login_expiry_ms = 1800000
    jaaql_model.refresh_expiry_ms = REFRESH_EXPIRY_MS
    jaaql_model.is_container = is_container
    jaaql_model.is_https = is_https
    jaaql_model.vigilant_sessions = False
    jaaql_model.fetch_discovery_content = lambda *args: DISCOVERY
    jaaql_model.fetch_jwks_client = lambda *args: RealmKeys()
    jaaql_model.idp_session = IdentityProvider()
    return jaaql_model


def registry_lookups():
    return [mock.patch.object(model, "application__select", return_value={"default_schema": "default", "base_url": BASE_URL}),
            mock.patch.object(model, "application_schema__select", return_value={"database": "mfatest_db"}),
            mock.patch.object(model, "user_registry__select", return_value={"discovery_url": "http://localhost:8080/realms/MfaTest"}),
            mock.patch.object(model, "database_user_registry__select", return_value={"client_id": CLIENT_ID, "federation_procedure": "_system.federate"}),
            mock.patch.object(model, "fetch_parameters_for_federation_procedure", return_value=[])]


class Patched:
    def __init__(self, patches):
        self.patches = patches

    def __enter__(self):
        for patch in self.patches:
            patch.start()

    def __exit__(self, *args):
        for patch in reversed(self.patches):
            patch.stop()


def redirect(oidc_login_expiry_ms=1800000, is_container=True, is_https=False, login_cookies=None):
    jaaql_model = a_model(is_container, is_https)
    jaaql_model.oidc_login_expiry_ms = oidc_login_expiry_ms
    response = JAAQLResponse()
    with Patched(registry_lookups()):
        jaaql_model.fetch_redirect_uri({"application": "mfatest", "provider": "Relay Systems", "tenant": "default", "redirect_uri": "person__browse.html"},
                                       response, login_cookies=login_cookies)
    return response


class FederationRefused(Exception):
    pass


class TestOidcCookies(unittest.TestCase):

    def redirect(self, **kwargs):
        return redirect(**kwargs)

    def test_both_cookies_live_as_long_as_the_oidc_login(self):
        response = self.redirect()
        for cookie in [login_cookie(response), response.cookies[COOKIE_OIDC_RETURN]]:
            with self.subTest(cookie=cookie.split("=")[0]):
                (cookie_name, _), rest = attributes(cookie)
                self.assertTrue(cookie_name.startswith(COOKIE_OIDC_LOGIN) or cookie_name == COOKIE_OIDC_RETURN)
                self.assertEqual(["HttpOnly", "SameSite=Lax", "Path=/api", "Max-Age=1800"], rest)
        self.assertNotIn(COOKIE_OIDC, response.cookies)
        self.assertEqual(302, response.response_code)
        self.assertTrue(response.raw_headers["Location"].startswith(BASE_URL + "/realms/MfaTest/protocol/openid-connect/auth?"))

    def test_the_max_age_follows_oidc_login_expiry_ms_and_matches_the_token_in_the_cookie(self):
        response = self.redirect(oidc_login_expiry_ms=600000)
        (_, token), rest = attributes(login_cookie(response))
        self.assertIn("Max-Age=600", rest)
        self.assertEqual(BASE_URL + "/person__browse.html", crypt_utils.jwt_decode(JWT_KEY, token, model.JWT_PURPOSE__oidc)["redirect_uri"])
        expires_at = jwt.decode(token, JWT_KEY, algorithms=[crypt_utils.JWT__algo])[crypt_utils.JWT__exp]
        self.assertAlmostEqual(600000, expires_at - crypt_utils.fetch_epoch_ms(), delta=5000)
        (_, return_url), rest = attributes(response.cookies[COOKIE_OIDC_RETURN])
        self.assertEqual(BASE_URL + "/person__browse.html", return_url)
        self.assertIn("Max-Age=600", rest)

    def test_the_other_attributes_are_unchanged(self):
        response = self.redirect(is_container=False, is_https=True)
        for cookie in [login_cookie(response), response.cookies[COOKIE_OIDC_RETURN]]:
            with self.subTest(cookie=cookie.split("=")[0]):
                self.assertEqual(["HttpOnly", "Secure", "SameSite=Lax", "Path=/", "Max-Age=1800"], attributes(cookie)[1])

    def test_each_sign_in_keeps_its_own_login_state_and_the_exchange_takes_only_its_own(self):
        # Two tabs of one browser sign in at the same time: until 5.3.41 the second start overwrote the one login cookie (oidc), so the
        # first tab's exchange found the other's state and was refused, and deleted the cookie, so the second's was refused too
        jar = {}
        states = []
        for _ in range(2):
            response = self.redirect(login_cookies=dict(jar))
            (name, value), _ = attributes(login_cookie(response))
            jar[name] = value
            states.append(name[len(COOKIE_OIDC_LOGIN):])
            self.assertEqual(1, len([cookie for cookie in response.cookies if cookie.startswith(COOKIE_OIDC_LOGIN)]))
        self.assertEqual(2, len(jar))
        self.assertNotEqual(states[0], states[1])
        for state in [states[0], states[1]]:
            with self.subTest(state=state):
                given = []
                jaaql_model = a_model()
                response = JAAQLResponse()
                with mock.patch.object(model.crypt_utils, "jwt_decode", side_effect=lambda key, token, purpose: given.append(token) and False):
                    with self.assertRaises(model.UserUnauthorized):
                        jaaql_model.exchange_auth_code({"code": "the-code", "state": state}, dict(jar), "127.0.0.1", response)
                # The cookie of this sign-in was the one read, and only it goes: the other tab's stays
                self.assertEqual([jar[COOKIE_OIDC_LOGIN + state]], given)
                self.assertEqual([COOKIE_OIDC_LOGIN + state], list(response.cookies))
                self.assertIn("Path=/api", response.cookies[COOKIE_OIDC_LOGIN + state])
                self.assertIn("Expires=Thu, 01 Jan 1970 00:00:00 GMT", response.cookies[COOKIE_OIDC_LOGIN + state])

    def test_a_sign_in_started_before_the_upgrade_still_comes_back(self):
        # Its one login cookie (oidc) is read when no cookie of the returned state is there, and deleted as before
        given = []
        response = JAAQLResponse()
        with mock.patch.object(model.crypt_utils, "jwt_decode", side_effect=lambda key, token, purpose: given.append(token) and False):
            with self.assertRaises(model.UserUnauthorized):
                a_model().exchange_auth_code({"code": "the-code", "state": "x" * 43}, {COOKIE_OIDC: "the-old-cookie"}, "127.0.0.1", response)
        self.assertEqual(["the-old-cookie"], given)
        self.assertEqual([COOKIE_OIDC], list(response.cookies))
        # Without any, refused as before, deleting nothing
        response = JAAQLResponse()
        with self.assertRaises(model.UserUnauthorized):
            a_model().exchange_auth_code({"code": "the-code", "state": "x" * 43}, {}, "127.0.0.1", response)
        self.assertEqual({}, response.cookies)

    def test_at_most_so_many_sign_ins_are_kept_in_one_browser(self):
        # A card opened time after time: the oldest login cookies go, so the request's headers stay within what nginx takes
        jar = {}
        for _ in range(model.OIDC__open_sign_ins + 3):
            response = self.redirect(login_cookies=dict(jar))
            for name, cookie in response.cookies.items():
                if not name.startswith(COOKIE_OIDC_LOGIN):
                    continue
                (_, value), rest = attributes(cookie)
                if "Expires=Thu, 01 Jan 1970 00:00:00 GMT" in rest:
                    jar.pop(name)
                else:
                    jar[name] = value
            time.sleep(0.01)
        self.assertEqual(model.OIDC__open_sign_ins, len(jar))
        # The newest are kept
        self.assertIn(attributes(login_cookie(response))[0][0], jar)


class TestIdTokenCookie(unittest.TestCase):

    def exchange(self, token, is_container=True, is_https=False, federate=None, response=None):
        jaaql_model = a_model(is_container, is_https)
        jaaql_model.idp_session = SimpleNamespace(post=lambda url, data=None, **kwargs: SimpleNamespace(json=lambda: {"id_token": token, "access_token": "at"}))
        jaaql_model._federate_and_issue_jwt = federate or (lambda *args, **kwargs: ({"id": "an-account"}, "an-address"))
        oidc_state = {"application": "mfatest", "provider": "Relay Systems", "tenant": "default", "database": "mfatest_db", "code_verifier": "v" * 50,
                      "state": "s1", "nonce": "n1", "schema": "default", "redirect_uri": BASE_URL + "/person__browse.html"}
        response = response or JAAQLResponse()
        with Patched(registry_lookups() + [mock.patch.dict(os.environ, {"OIDC_ISSUER": "", "KEYCLOAK_URL": ""}),
                                           mock.patch.object(model.crypt_utils, "jwt_decode", return_value=oidc_state),
                                           mock.patch.object(model, "jaaql__decrypt", side_effect=lambda value, key: value)]):
            jaaql_model.exchange_auth_code({"code": "the-code", "state": "s1"}, {COOKIE_OIDC: "oidc-cookie"}, "127.0.0.1", response)
        return response

    def logout(self, cookie=None, inputs=None, is_container=True, is_https=False, started_on_the_site=True, identity_provider=None,
               keycloak_url="", session=A_SESSION, ended=False, discovery=None, to=END_SESSION):
        # /oidc/logout; what JAAQL posted to the identity provider is left in self.posted, what it printed in self.printed, the sessions it
        # ended in self.ended. session: the session cookie, by default the one of the sign-in that kept the cookie's token; ended: whether
        # that session has ended already; discovery: what fetching the discovery document does instead of answering DISCOVERY
        response = JAAQLResponse()
        jaaql_model = a_model(is_container, is_https)
        jaaql_model.idp_session = identity_provider or IdentityProvider()
        self.ended = []
        jaaql_model.end_sessions = lambda *tokens: self.ended.extend(token for token in tokens if token)
        if discovery is not None:
            jaaql_model.fetch_discovery_content = discovery
        if session is A_SESSION:
            session = session_of_the_sign_in_that_kept(cookie) if cookie else None
        self.session = session
        identity_provider_lines = mock.patch.object(identity_provider_module, "_said", {})
        printed = io.StringIO()
        with Patched(registry_lookups() + [mock.patch.dict(os.environ, {"KEYCLOAK_URL": keycloak_url}), identity_provider_lines,
                                           mock.patch.object(ended_sessions, "has_ended", lambda connection, decoded: ended)]), \
                contextlib.redirect_stdout(printed):
            jaaql_model.begin_oidc_logout(
                {"application": "mfatest", "provider": "Relay Systems", "tenant": "default", "redirect_uri": "index.html", **(inputs or {})},
                response, cookie, started_on_the_site=started_on_the_site, session_token=session)
        self.posted, self.printed = jaaql_model.idp_session.posts, printed.getvalue()
        location = urllib.parse.urlsplit(response.raw_headers["Location"])
        self.assertEqual(302, response.response_code)
        self.assertEqual(to, urllib.parse.urlunsplit((location.scheme, location.netloc, location.path, "", "")))
        # Whatever the case, no token is ever in the address the browser is sent to, nor in what JAAQL printed
        for token in [cookie, (inputs or {}).get("id_token_hint"), session]:
            if token:
                for written in [response.raw_headers["Location"], urllib.parse.unquote(response.raw_headers["Location"]), self.printed]:
                    self.assertNotIn(token, written)
                    self.assertNotIn(token.split(".")[1] if "." in token else token, written)
        return response, dict(urllib.parse.parse_qsl(location.query))

    def assertPosted(self, token, url=BACKCHANNEL_END_SESSION):
        # One post of the token to the end-session endpoint, in the body, not followed, with a timeout
        self.assertEqual([{"url": url, "data": {"id_token_hint": token, "client_id": CLIENT_ID}, "allow_redirects": False,
                           "timeout": model.TIMEOUT__end_identity_provider_session}], self.posted)

    def assertSentWithTheClientIdOnly(self, query):
        self.assertEqual(CLIENT_ID, query["client_id"])
        self.assertNotIn("id_token_hint", query)
        self.assertEqual({"post_logout_redirect_uri", "state", "client_id"}, set(query))

    def assertDeleted(self, response, path="/api/oidc/logout", secure=False, name=COOKIE_OIDC_ID_TOKEN):
        (cookie_name, value), rest = attributes(response.cookies[name])
        self.assertEqual((name, ""), (cookie_name, value))
        self.assertEqual(["HttpOnly"] + (["Secure"] if secure else []) + ["Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Path=" + path], rest)

    def round_trip(self, cookie=None, inputs=None, is_container=True, is_https=False, cookie_comes_back=True):
        # /oidc/logout, then the return from Keycloak to /oidc/post-logout with the state it was handed and, when the browser sends it, the
        # logout state cookie: it does when the sign-out started on the site or Keycloak's question was answered there, not at the end of a
        # chain of redirects a page on another site started
        response, query = self.logout(cookie=cookie, inputs=inputs, is_container=is_container, is_https=is_https)
        (_, state_cookie), _ = attributes(response.cookies[COOKIE_OIDC_LOGOUT])
        back = JAAQLResponse()
        a_model(is_container, is_https).finish_oidc_logout(
            {"state": query["state"], "logout_cookie": state_cookie if cookie_comes_back else None}, back)
        return response, query, back

    # The code exchange

    def test_the_exchange_keeps_the_id_token_for_the_logout_route_only(self):
        token = id_token()
        response = self.exchange(token)
        (name, value), rest = attributes(response.cookies[COOKIE_OIDC_ID_TOKEN])
        self.assertEqual((COOKIE_OIDC_ID_TOKEN, token), (name, value))
        self.assertEqual(["HttpOnly", "SameSite=Strict", "Path=/api/oidc/logout", "Max-Age=604800"], rest)
        self.assertEqual(302, response.response_code)
        self.assertEqual(BASE_URL + "/person__browse.html", response.raw_headers["Location"])

    def test_the_id_token_cookie_has_the_secure_of_the_other_oidc_cookies_and_is_samesite_strict(self):
        # Strict, where the others are Lax: a page on another site that sends the browser to the sign-out does not send it along
        response = self.exchange(id_token(), is_container=False, is_https=True)
        self.assertEqual(["HttpOnly", "Secure", "SameSite=Strict", "Path=/oidc/logout", "Max-Age=604800"],
                         attributes(response.cookies[COOKIE_OIDC_ID_TOKEN])[1])
        login = redirect(is_container=False, is_https=True)
        self.assertEqual(attributes(login_cookie(login))[1][:2], attributes(response.cookies[COOKIE_OIDC_ID_TOKEN])[1][:2])
        self.assertEqual("SameSite=Lax", attributes(login_cookie(login))[1][2])

    def test_a_refused_login_keeps_no_id_token(self):
        # The exchange raises before it sets the cookie, and the route answers with its own redirect (controller.exchange_auth_code)
        response = JAAQLResponse()
        with self.assertRaises(UserUnauthorized):
            self.exchange(id_token(nonce="another-login"), response=response)
        self.assertNotIn(COOKIE_OIDC_ID_TOKEN, response.cookies)

        def refused(*args, **kwargs):
            raise FederationRefused()
        response = JAAQLResponse()
        with self.assertRaises(FederationRefused):
            self.exchange(id_token(), federate=refused, response=response)
        self.assertNotIn(COOKIE_OIDC_ID_TOKEN, response.cookies)

    # The sign-out, with the cookie

    def test_the_logout_posts_the_kept_id_token_to_the_identity_provider_and_deletes_it(self):
        token = id_token()
        response, query = self.logout(cookie=token)
        self.assertPosted(token)
        self.assertSentWithTheClientIdOnly(query)
        self.assertEqual(BASE_URL + "/api/oidc/post-logout", query["post_logout_redirect_uri"])
        self.assertDeleted(response)
        self.assertEqual("", self.printed)

    def test_the_post_goes_to_the_backchannel_host_with_keycloak_url(self):
        # As the token request does (_keycloak_backchannel_origin): KEYCLOAK_URL's scheme and host, the end-session endpoint's path
        token = id_token()
        self.logout(cookie=token, keycloak_url="https://identity.relay-systems.com/")
        self.assertPosted(token, url="https://identity.relay-systems.com/realms/MfaTest/protocol/openid-connect/logout")

    def test_an_id_token_past_its_expiry_is_still_posted(self):
        token = id_token(expires_in=-3600)
        response, query = self.logout(cookie=token)
        self.assertPosted(token)
        self.assertDeleted(response)

    def test_the_deletion_names_the_path_the_cookie_was_set_with(self):
        token = id_token()
        response, query = self.logout(cookie=token, is_container=False, is_https=True)
        self.assertPosted(token)
        self.assertDeleted(response, path="/oidc/logout", secure=True)

    def assertBackInTheApplication(self, response, session_ended=True, is_https=False):
        # The browser goes back to the application at once, not to the identity server's sign-out page; when the application's session ended,
        # the page is told why and the browser forgets Keycloak's session, so that the next sign-in asks for the password
        self.assertEqual(BASE_URL + "/index.html", response.raw_headers["Location"])
        self.assertNotIn(COOKIE_OIDC_LOGOUT, response.cookies)
        if not session_ended:
            for name in [COOKIE_IDENTITY_SERVER_UNREACHABLE, COOKIE_JAAQL_AUTH, COOKIE_OIDC_ID_TOKEN, "KEYCLOAK_IDENTITY", "KEYCLOAK_SESSION"]:
                self.assertNotIn(name, response.cookies)
            return
        self.assertDeleted(response, path="/api", name=COOKIE_JAAQL_AUTH, secure=is_https)
        self.assertDeleted(response, secure=is_https)
        (name, value), rest = attributes(response.cookies[COOKIE_IDENTITY_SERVER_UNREACHABLE])
        self.assertEqual((COOKIE_IDENTITY_SERVER_UNREACHABLE, "sign-out"), (name, value))
        self.assertEqual((["Secure"] if is_https else []) + ["SameSite=Lax", "Path=/", "Max-Age=300"], rest)
        for name in ["KEYCLOAK_IDENTITY", "KEYCLOAK_SESSION"]:
            self.assertEqual(([name, ""], ["HttpOnly", "Secure", "Path=/realms/MfaTest/", "Max-Age=0", "Expires=Thu, 01 Jan 1970 00:00:00 GMT",
                                            "SameSite=None"]), attributes(response.cookies[name]))

    def test_when_the_identity_server_cannot_be_used_the_session_ends_and_the_browser_goes_back_to_the_application(self):
        # The identity server refuses the connection, does not answer in time, presents a certificate that fails verification, or answers with
        # a server error (the identity server's nginx's 502 while Keycloak is down): the application's session has ended at once, before
        # anything was asked, and the browser is not sent to the end-session page, which would answer nginx's 502 or 504, but back to the
        # application. The printed line names the address and the kind of failure, never the token
        for name, failing, kind in [
                ("connection refused", lambda: IdentityProvider(raises=requests.exceptions.ConnectionError("[Errno 111] Connection refused")),
                 "connection refused"),
                ("no connection in time", lambda: IdentityProvider(raises=requests.exceptions.ConnectTimeout("timed out")),
                 "no connection within 3.05 s"),
                ("no answer in time", lambda: IdentityProvider(raises=requests.exceptions.ReadTimeout("read timed out")), "no answer within 5 s"),
                ("certificate verification failed", lambda: IdentityProvider(raises=requests.exceptions.SSLError("CERTIFICATE_VERIFY_FAILED")),
                 "its certificate failed verification"),
                ("Keycloak down behind the identity server's nginx", lambda: IdentityProvider(status=502), "answered 502")]:
            for is_https in [False, True]:
                with self.subTest(name, is_https=is_https):
                    token = id_token()
                    response, _ = self.logout(cookie=token, identity_provider=failing(), to=BASE_URL + "/index.html", is_https=is_https)
                    self.assertPosted(token)
                    self.assertEqual([self.session], self.ended)
                    self.assertBackInTheApplication(response, is_https=is_https)
                    self.assertIn("Identity server: POST http://localhost:8080/realms/MfaTest/protocol/openid-connect/logout (the end of a "
                                  "session at a sign-out) failed: " + kind, self.printed)

    def test_when_keycloak_refuses_the_posted_token_the_browser_goes_on_and_keycloak_asks(self):
        # Keycloak's 400 for a hint it cannot verify (the realm made again since the sign-in): it is there, so the browser is sent to its
        # end-session page with the client_id, where it asks if it still has the session
        token = id_token(key=OTHER_KEY, kid="old-realm-key")
        response, query = self.logout(cookie=token, identity_provider=IdentityProvider(status=400))
        self.assertPosted(token)
        self.assertSentWithTheClientIdOnly(query)
        self.assertDeleted(response)
        self.assertDeleted(response, path="/api", name=COOKIE_JAAQL_AUTH)
        self.assertIn(COOKIE_OIDC_LOGOUT, response.cookies)
        self.assertNotIn(COOKIE_IDENTITY_SERVER_UNREACHABLE, response.cookies)
        self.assertIn("The identity provider's session was not ended from the server", self.printed)
        self.assertIn("answered 400", self.printed)

    def test_without_the_discovery_document_the_session_ends_all_the_same(self):
        # Right after a restart no worker keeps the discovery document: with the identity server down, hanging or busy, the sign-out once
        # answered 500 before it ended anything. Now the application's session ends first, nothing is posted, and the browser goes back
        for kind in [identity_provider.KIND__refused, identity_provider.KIND__no_answer % 5, identity_provider.KIND__busy,
                     identity_provider.KIND__answered % 503]:
            with self.subTest(kind):
                def unreachable(*args):
                    raise identity_provider.Unreachable(kind)
                token = id_token()
                response, _ = self.logout(cookie=token, discovery=unreachable, to=BASE_URL + "/index.html")
                self.assertEqual([], self.posted)
                self.assertEqual([self.session], self.ended)
                self.assertBackInTheApplication(response)

    def test_a_sign_out_from_elsewhere_while_the_identity_server_cannot_be_used_ends_nothing(self):
        # A page on another site (no Strict cookie) or another host (Sec-Fetch-Site gives it away): nothing ends, nothing is said, no cookie
        # of Keycloak's is touched; the browser goes back to the application, where the person is still signed in
        def unreachable(*args):
            raise identity_provider.Unreachable(identity_provider.KIND__refused)
        for name, cookie, started_on_the_site in [("another site", None, True), ("another host", id_token(), False)]:
            with self.subTest(name):
                response, _ = self.logout(cookie=cookie, session=session_of_the_sign_in_that_kept(id_token()), started_on_the_site=started_on_the_site,
                                          discovery=unreachable, to=BASE_URL + "/index.html")
                self.assertEqual([], self.posted)
                self.assertEqual([], self.ended)
                self.assertBackInTheApplication(response, session_ended=False)

    def test_when_as_many_calls_already_wait_on_the_identity_server_the_sign_out_does_not_wait(self):
        # Every place in this worker taken (identity_provider.WAITING__most calls waiting on a hanging identity server): nothing is posted,
        # nothing waits, and the sign-out ends as when the identity server cannot be reached
        taken = 0
        while identity_provider._waiting.acquire(blocking=False):
            taken += 1
        try:
            with mock.patch.object(identity_provider, "_last_answer", [float("-inf")]), \
                    mock.patch.object(identity_provider, "_last_failure", [time.monotonic()]):
                self.assertEqual(identity_provider.WAITING__most, taken)
                token = id_token()
                started = time.monotonic()
                response, _ = self.logout(cookie=token, to=BASE_URL + "/index.html")
                self.assertLess(time.monotonic() - started, 1)
            self.assertEqual([], self.posted)
            self.assertEqual([self.session], self.ended)
            self.assertBackInTheApplication(response)
            self.assertIn("failed: " + identity_provider.KIND__busy, self.printed)
        finally:
            for _ in range(taken):
                identity_provider._waiting.release()

    def test_the_answer_that_sends_the_browser_straight_back_says_so(self):
        # Until 5.3.41 its body was the route's "You are being redirected to the identity server for logout..."
        for discovery in [lambda *args: (_ for _ in ()).throw(identity_provider.Unreachable(identity_provider.KIND__refused))]:
            jaaql_model = a_model()
            jaaql_model.fetch_discovery_content = discovery
            response = JAAQLResponse()
            with Patched(registry_lookups()), contextlib.redirect_stdout(io.StringIO()):
                body = jaaql_model.begin_oidc_logout({"application": "mfatest", "provider": "Relay Systems", "tenant": "default",
                                                      "redirect_uri": "index.html"}, response, None)
            self.assertEqual(BASE_URL + "/index.html", response.raw_headers["Location"])
            self.assertEqual("You are being redirected back to your place in the app...", body)

    def test_when_every_place_is_taken_but_the_identity_server_answers_the_browser_goes_to_its_sign_out_page(self):
        # A burst of sign-outs to a slow identity server that still answers: one that finds no place in time is no longer told the identity
        # server could not be reached (until 5.3.41, 230 of 250 sign-outs to one answering in 4 s were, and their sessions lived on): the
        # browser goes to its sign-out page, which asks "Do you want to log out?" and ends the session there
        taken = 0
        while identity_provider._waiting.acquire(blocking=False):
            taken += 1
        try:
            with mock.patch.object(identity_provider, "_last_answer", [time.monotonic()]), \
                    mock.patch.object(identity_provider, "_last_failure", [float("-inf")]), \
                    mock.patch.object(identity_provider, "SECONDS__wait_for_a_place", 0.3):
                response, query = self.logout(cookie=id_token())
            self.assertEqual([], self.posted)
            self.assertEqual([self.session], self.ended)
            self.assertSentWithTheClientIdOnly(query)
            self.assertNotIn(COOKIE_IDENTITY_SERVER_UNREACHABLE, response.cookies)
            self.assertIn(COOKIE_OIDC_LOGOUT, response.cookies)
            self.assertIn("its sign-out page asks instead", self.printed)
        finally:
            for _ in range(taken):
                identity_provider._waiting.release()

    # The sign-out, without a usable cookie: the client_id, as before

    def test_without_the_cookie_the_logout_sends_the_client_id_as_before(self):
        response, query = self.logout()
        self.assertSentWithTheClientIdOnly(query)
        self.assertEqual(BASE_URL + "/api/oidc/post-logout", query["post_logout_redirect_uri"])
        self.assertEqual([], self.posted)

    def test_without_the_cookie_the_logout_ends_neither_session_before_keycloak_asked(self):
        # As when a page on another site sends the browser to the sign-out: the Strict cookie does not come with it, so the application's
        # session cookie stays until Keycloak's question is answered, and so does the kept token, for the person's own next sign-out
        for inputs in [None, {"id_token_hint": id_token(audience="as-a-page-on-another-site-sends-it")}]:
            with self.subTest(caller_hint=inputs is not None):
                response, query = self.logout(inputs=inputs)
                self.assertNotIn(COOKIE_JAAQL_AUTH, response.cookies)
                self.assertNotIn(COOKIE_OIDC_ID_TOKEN, response.cookies)
                self.assertIn(COOKIE_OIDC_LOGOUT, response.cookies)
                self.assertIn("state", query)

    def test_only_the_id_token_kept_for_the_requests_session_is_posted(self):
        # The cookie must hold the ID token the sign-in of the session in jaaql_auth kept; any other (another sign-in's, one issued to another
        # client, one signed with another key, no JWT) is not posted, and Keycloak asks if it has a session, as it always did. The
        # application's session still ends: the Strict cookie came with a sign-out started on the site
        kept = id_token()
        for name, cookie in [("another sign-in's token", id_token(nonce="another-sign-in", issued_at=int(time.time()) - 60)),
                             ("issued to another client", id_token(audience="another-client")),
                             ("signed with another key", id_token(key=OTHER_KEY, kid="old-realm-key")),
                             ("no JWT", "not-a-token")]:
            with self.subTest(name):
                response, query = self.logout(cookie=cookie, session=session_of_the_sign_in_that_kept(kept))
                self.assertSentWithTheClientIdOnly(query)
                self.assertEqual([], self.posted)
                self.assertEqual([self.session], self.ended)
                self.assertDeleted(response)
                self.assertIn("The sign-out posts no ID token to the identity provider, as the ID token that came with it is not the one kept "
                              "for its session", self.printed)

    def test_without_a_session_of_a_person_nothing_is_posted(self):
        # Anyone can send the cookie by hand: without the session it was kept for, nothing is posted (and nothing waits on the identity server)
        token = id_token()
        for name, session, reason in [
                ("no session cookie", None, None),
                ("not a token JAAQL signed", "a.session-token.of-the-caller", "the request carries no session of a person's sign-in"),
                ("the anonymous account's", session_of_the_sign_in_that_kept(token, username="anonymous"),
                 "the request carries no session of a person's sign-in"),
                ("a session that can no longer be refreshed", session_of_the_sign_in_that_kept(
                    token, created=datetime.datetime.now() - datetime.timedelta(milliseconds=REFRESH_EXPIRY_MS + 60000)),
                 "the session can no longer be refreshed")]:
            with self.subTest(name):
                response, query = self.logout(cookie=token, session=session)
                self.assertSentWithTheClientIdOnly(query)
                self.assertEqual([], self.posted)
                if reason:
                    self.assertIn(reason, self.printed)

    def test_a_session_that_has_ended_already_posts_nothing(self):
        response, query = self.logout(cookie=id_token(), ended=True)
        self.assertSentWithTheClientIdOnly(query)
        self.assertEqual([], self.posted)
        self.assertIn("its session has ended already", self.printed)

    def test_a_session_of_a_sign_in_before_the_fingerprint_was_kept_posts_its_own_token(self):
        # A session of JAAQL 5.3.39 names the ID token's Keycloak user and iat, not its fingerprint: the token that has both is posted
        token = id_token()
        self.logout(cookie=token, session=session_of_the_sign_in_that_kept(token, fingerprint=False))
        self.assertPosted(token)
        other = id_token(issued_at=int(time.time()) - 1000)
        _, query = self.logout(cookie=other, session=session_of_the_sign_in_that_kept(token, fingerprint=False))
        self.assertEqual([], self.posted)
        self.assertSentWithTheClientIdOnly(query)

    # The application's own session

    def test_the_logout_deletes_the_session_cookie_where_it_lives(self):
        # jaaql_auth has Path=/api in the container and / outside it (get_cookie_attrs); a deletion without a Path, answered at
        # /api/oidc/logout, would be filed under /api/oidc and leave it
        for is_container, is_https, path in [(True, False, "/api"), (False, True, "/")]:
            with self.subTest(is_container=is_container):
                response, _ = self.logout(cookie=id_token(), is_container=is_container, is_https=is_https)
                (name, value), rest = attributes(response.cookies[COOKIE_JAAQL_AUTH])
                self.assertEqual((COOKIE_JAAQL_AUTH, ""), (name, value))
                self.assertEqual(["HttpOnly"] + (["Secure"] if is_https else []) + ["Expires=Thu, 01 Jan 1970 00:00:00 GMT", "Path=" + path], rest)

    def test_the_return_from_keycloak_deletes_the_logout_state_cookie_where_it_lives(self):
        # The full round trip: the logout state cookie /oidc/logout sets, handed back to /oidc/post-logout, which deletes it under its Path
        for is_container, is_https, path in [(True, False, "/api/oidc/post-logout"), (False, True, "/api/oidc/post-logout")]:
            with self.subTest(is_container=is_container):
                response, query, back = self.round_trip(cookie=id_token(), is_container=is_container, is_https=is_https)
                self.assertIn("Path=" + path, attributes(response.cookies[COOKIE_OIDC_LOGOUT])[1])
                self.assertEqual(302, back.response_code)
                self.assertEqual(BASE_URL + "/index.html", back.raw_headers["Location"])
                self.assertDeleted(back, path=path, secure=is_https, name=COOKIE_OIDC_LOGOUT)

    def test_the_return_from_keycloak_ends_the_application_session(self):
        # Keycloak has ended its session (silently with the hint, or once its question was answered without one) or had none, and the logout
        # state cookie came back, so /oidc/post-logout deletes the session cookie and the kept token under their Paths, also when /oidc/logout
        # left them: the person's own sign-out without the kept token (a sign-in from before it was kept) still takes one click when Keycloak's
        # session has already ended
        for cookie in [id_token(), None]:
            for is_container, is_https, path, logout_path in [(True, False, "/api", "/api/oidc/logout"), (False, True, "/", "/oidc/logout")]:
                with self.subTest(with_cookie=cookie is not None, is_container=is_container):
                    _, _, back = self.round_trip(cookie=cookie, is_container=is_container, is_https=is_https)
                    self.assertDeleted(back, path=path, secure=is_https, name=COOKIE_JAAQL_AUTH)
                    self.assertDeleted(back, path=logout_path, secure=is_https)

    def test_a_return_without_the_logout_state_cookie_ends_nothing_and_lands_in_the_application(self):
        # The end of a chain a page on another site started: it sent the browser to /oidc/logout, which set the Strict logout state cookie
        # (a browser takes any cookie in the answer to a top-level navigation), and Keycloak, without a session, returned at once without
        # asking. The browser does not send the cookie at the end of that chain, so neither the application's session nor the kept token
        # ends; the person lands where the state says, still signed in. Nor does the cookie of another sign-out, or one forged
        response, query = self.logout()
        other, other_query = self.logout()
        (_, other_cookie), _ = attributes(other.cookies[COOKIE_OIDC_LOGOUT])
        self.assertNotEqual(query["state"], other_query["state"])
        for name, cookie in [("no logout state cookie", None), ("the cookie of another sign-out", other_cookie),
                             ("a forged logout state cookie", "eyJmb3JnZWQ"), ("an empty one", "")]:
            with self.subTest(name):
                back = JAAQLResponse()
                a_model().finish_oidc_logout({"state": query["state"], "logout_cookie": cookie}, back)
                self.assertEqual(302, back.response_code)
                self.assertEqual(BASE_URL + "/index.html", back.raw_headers["Location"])
                self.assertEqual({}, back.cookies)

    def test_of_two_sign_outs_started_at_once_the_later_ends_the_session_as_before(self):
        # The browser keeps one logout state cookie, so the second sign-out's replaces the first's: the first return finds another
        # sign-out's state and leaves the cookie, and the second's return, holding its own, ends the session. Before the cookie was Strict
        # the same happened with the oidc cookie (the first return was refused, the second ended the session)
        first, first_query = self.logout()
        second, second_query = self.logout()
        (_, browser_cookie), _ = attributes(second.cookies[COOKIE_OIDC_LOGOUT])
        back = JAAQLResponse()
        a_model().finish_oidc_logout({"state": first_query["state"], "logout_cookie": browser_cookie}, back)
        self.assertEqual({}, back.cookies)
        back = JAAQLResponse()
        a_model().finish_oidc_logout({"state": second_query["state"], "logout_cookie": browser_cookie}, back)
        self.assertDeleted(back, path="/api/oidc/post-logout", name=COOKIE_OIDC_LOGOUT)
        self.assertDeleted(back, path="/api", name=COOKIE_JAAQL_AUTH)

    def test_a_state_jaaql_did_not_sign_is_refused_and_deletes_nothing(self):
        # /oidc/post-logout is a GET anyone can link to as well: its state must be one /oidc/logout signed, and not expired
        response, query = self.logout()
        (_, state_cookie), _ = attributes(response.cookies[COOKIE_OIDC_LOGOUT])
        login_state = attributes(login_cookie(redirect()))[0][1]
        expired = crypt_utils.jwt_encode(JWT_KEY, {"redirect_uri": BASE_URL + "/index.html", "nonce": "n"}, model.JWT_PURPOSE__oidc_logout,
                                         expiry_ms=-1000)
        forged = jwt.encode({"redirect_uri": "https://another.example/", "nonce": "n", crypt_utils.JWT__purpose: model.JWT_PURPOSE__oidc_logout,
                             crypt_utils.JWT__exp: crypt_utils.fetch_epoch_ms() + 60000}, "not-jaaql's-key-of-thirty-two-b!", algorithm=crypt_utils.JWT__algo)
        for name, state in [("a random state", "a-state-of-someone-else"), ("none", None), ("a login's state", login_state),
                            ("an expired one", expired), ("one signed with another key", forged)]:
            with self.subTest(name):
                back = JAAQLResponse()
                with self.assertRaises(model.HttpStatusException) as refused:
                    a_model().finish_oidc_logout({"state": state, "logout_cookie": state if state else state_cookie}, back)
                self.assertEqual(400, refused.exception.response_code)
                self.assertEqual({}, back.cookies)

    def test_the_logout_state_cookie_is_strict_and_sent_only_to_the_return_route(self):
        # Strict: a browser sends it to /oidc/post-logout only when the sign-out started on the site or Keycloak's question was answered
        # there (the realm's frontendUrl puts Keycloak's pages on the application's origin), never at the end of a chain another site started.
        # Its Path is that of the address Keycloak returns to, the application's base URL and /api/oidc/post-logout, inside the container and
        # out. It holds the very state Keycloak is handed, signed, which names where the application lands and where the cookie lives
        for is_container, is_https, expected in [
                (True, False, ["HttpOnly", "SameSite=Strict", "Path=/api/oidc/post-logout", "Max-Age=1800"]),
                (False, True, ["HttpOnly", "Secure", "SameSite=Strict", "Path=/api/oidc/post-logout", "Max-Age=1800"])]:
            with self.subTest(is_container=is_container):
                response, query = self.logout(cookie=id_token(), is_container=is_container, is_https=is_https)
                (_, value), rest = attributes(response.cookies[COOKIE_OIDC_LOGOUT])
                self.assertEqual(expected, rest)
                self.assertEqual(query["state"], value)
                self.assertEqual(BASE_URL + "/api/oidc/post-logout", query["post_logout_redirect_uri"])
                state = crypt_utils.jwt_decode(JWT_KEY, value, model.JWT_PURPOSE__oidc_logout)
                self.assertEqual(BASE_URL + "/index.html", state["redirect_uri"])
                self.assertEqual("/api/oidc/post-logout", state["path"])
                self.assertEqual({"redirect_uri", "path", "nonce", crypt_utils.JWT__purpose}, set(state))

    def test_the_logout_state_cookie_follows_a_base_url_with_a_path(self):
        response = JAAQLResponse()
        lookups = registry_lookups()
        lookups[0] = mock.patch.object(model, "application__select", return_value={"default_schema": "default", "base_url": BASE_URL + "/app"})
        with Patched(lookups):
            a_model().begin_oidc_logout({"application": "mfatest", "provider": "Relay Systems", "tenant": "default", "redirect_uri": "index.html"},
                                        response, None)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(response.raw_headers["Location"]).query))
        self.assertEqual(BASE_URL + "/app/api/oidc/post-logout", query["post_logout_redirect_uri"])
        self.assertIn("Path=/app/api/oidc/post-logout", attributes(response.cookies[COOKIE_OIDC_LOGOUT])[1])
        back = JAAQLResponse()
        a_model().finish_oidc_logout({"state": query["state"], "logout_cookie": query["state"]}, back)
        self.assertDeleted(back, path="/app/api/oidc/post-logout", name=COOKIE_OIDC_LOGOUT)

    def test_a_sign_out_started_on_another_host_of_the_same_site_ends_nothing(self):
        # Such a page gets the Strict cookies sent: the kept ID token to /oidc/logout and the logout state cookie to /oidc/post-logout. The
        # browser's Sec-Fetch-Site gives it away (started_on_the_site False): /oidc/logout neither ends the session nor sends the token, nor a
        # token the caller sends, and the return ends nothing either, though the cookie came back holding its state
        token = id_token()
        for inputs in [None, {"id_token_hint": id_token(audience="a-session-the-caller-chose")}]:
            with self.subTest(caller_hint=inputs is not None):
                response, query = self.logout(cookie=token, inputs=inputs, started_on_the_site=False)
                self.assertSentWithTheClientIdOnly(query)
                self.assertEqual([], self.posted)
                self.assertNotIn(COOKIE_JAAQL_AUTH, response.cookies)
                self.assertNotIn(COOKIE_OIDC_ID_TOKEN, response.cookies)
                (_, state_cookie), _ = attributes(response.cookies[COOKIE_OIDC_LOGOUT])
                back = JAAQLResponse()
                a_model().finish_oidc_logout({"state": query["state"], "logout_cookie": state_cookie, "started_on_the_site": False}, back)
                self.assertEqual(302, back.response_code)
                self.assertEqual({}, back.cookies)

    def test_the_sign_out_leaves_the_login_state_cookie_alone(self):
        # The login's state cookie (oidc) stays Lax for a login, which can come back through another site; a sign-out no longer overwrites
        # it, so a sign-in under way in another tab is not broken by it
        for cookie in [id_token(), None]:
            with self.subTest(with_cookie=cookie is not None):
                response, _ = self.logout(cookie=cookie)
                self.assertNotIn(COOKIE_OIDC, response.cookies)
                self.assertEqual([], [name for name in response.cookies if name.startswith(COOKIE_OIDC_LOGIN)])

    def test_an_id_token_hint_sent_by_the_caller_is_never_posted(self):
        # In place of the kept token once; now never: with the kept token the kept token is posted, without it nothing, with a session or not,
        # and the hint is never in the address either
        sent = id_token(audience="as-the-caller-sends-it")
        kept = id_token()
        response, query = self.logout(cookie=kept, inputs={"id_token_hint": sent})
        self.assertPosted(kept)
        self.assertSentWithTheClientIdOnly(query)
        for session in [None, session_of_the_sign_in_that_kept(sent), session_of_the_sign_in_that_kept(kept)]:
            with self.subTest(session=session is not None):
                _, query = self.logout(inputs={"id_token_hint": sent}, session=session)
                self.assertEqual([], self.posted)
                self.assertSentWithTheClientIdOnly(query)


if __name__ == "__main__":
    unittest.main()
