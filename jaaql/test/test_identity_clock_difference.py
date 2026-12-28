"""
A sign-in whose answer or tokens were made by an identity server with a clock a little ahead of the box's. On 16 December 2026 an ID token was
refused with "The token is not yet valid (iat)": iat is in whole seconds and no difference at all was allowed. Up to
SECONDS__identity_clock_difference is now, for the authorization response (JARM), the ID token and, with FAPI advanced, the access token.

    python -m unittest jaaql.test.test_identity_clock_difference

Needs only the package's requirements: the lookups in JAAQL's database and the identity provider's requests are replaced, the signatures and
claims of the tokens are really made and really checked
"""
import os
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwcrypto import jwe, jwk

from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel
from jaaql.mvc.response import JAAQLResponse

APPLICATION_URL = "https://app.example.test"
ISSUER = APPLICATION_URL + "/realms/App"
CLIENT = "the-client"
PAGE = APPLICATION_URL + "/page.html"
THUMBPRINT = "the-thumbprint"


class TestClockDifference(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.keycloaks = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.ours = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        cls.encryption = jwk.JWK.generate(kty="RSA", size=2048)

    def token(self, ahead, **claims):
        now = int(time.time()) + ahead
        claims = {"iss": ISSUER, "aud": CLIENT, "iat": now, "exp": now + 60, **claims}
        return jwt.encode({name: value for name, value in claims.items() if value is not None}, self.keycloaks, algorithm="PS256")

    def sign_in(self, jarm=0, id_token=0, access_token=0, fapi=False):
        """Where the browser is sent, and the claims the sign-in was done with (None when it was not)"""
        made = JAAQLModel.__new__(JAAQLModel)
        made.use_easyauth = made.use_oidc_basic = made.is_https = False
        made.use_fapi_advanced, made.has_installed, made.application_url = fapi, True, "app.example.test"
        made.jaaql_lookup_connection = None
        made.vault = SimpleNamespace(get_obj=lambda name: "k" * 32)
        made.get_db_crypt_key = lambda: b"k" * 32
        made.fapi_enc_key = self.encryption
        made.fapi_pem = self.ours.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        made.jwks = {"keys": [{"kid": "k1"}]}
        made.get_cert_thumbprint = lambda: THUMBPRINT
        made.fetch_discovery_content = lambda *args: {"issuer": ISSUER, "token_endpoint": ISSUER + "/token",
                                                      "id_token_signing_alg_values_supported": ["PS256"]}
        made.fetch_jwks_client = lambda *args: SimpleNamespace(
            get_signing_key_from_jwt=lambda token: SimpleNamespace(key=self.keycloaks.public_key()))
        answer = self.token(jarm, state="s1", code="the-code")
        if fapi:
            encrypted = jwe.JWE(answer.encode(), protected={"alg": "RSA-OAEP-256", "enc": "A256GCM"})
            encrypted.add_recipient(self.encryption)
            answer = encrypted.serialize(compact=True)
        tokens = {"id_token": self.token(id_token, sub="person", nonce="n1"),
                  "access_token": self.token(access_token, aud=None, sub="person", cnf={"x5t#S256": THUMBPRINT})}
        made.idp_session = SimpleNamespace(post=lambda url, **kwargs: SimpleNamespace(status_code=200, json=lambda: tokens))
        done = []
        made._federate_and_issue_jwt = lambda sub, provider, tenant, claims, *args, **kwargs: done.append(claims) or ("account", "address")
        made._oidc_id_token_cookie_attrs = lambda: {}
        state = {"application": "app", "provider": "Relay Systems", "tenant": "default", "database": "db", "code_verifier": "v" * 50,
                 "state": "s1", "nonce": "n1", "redirect_uri": PAGE, "schema": "default"}
        response = JAAQLResponse()
        with mock.patch.dict(os.environ, {"KEYCLOAK_URL": APPLICATION_URL, "OIDC_ISSUER": ""}), \
                mock.patch.object(model.crypt_utils, "jwt_decode", return_value=state), \
                mock.patch.object(model, "jaaql__decrypt", side_effect=lambda value, key: value), \
                mock.patch.object(model, "application__select", return_value={"default_schema": "default", "base_url": APPLICATION_URL}), \
                mock.patch.object(model, "user_registry__select", return_value={"discovery_url": ISSUER}), \
                mock.patch.object(model, "database_user_registry__select", return_value={"client_id": CLIENT}):
            made.exchange_auth_code({"response": answer}, {"oidc": "the-cookie"}, "127.0.0.1", response)
        return response.raw_headers.get("Location"), done[0] if done else None

    def test_clocks_that_agree(self):
        for fapi in (False, True):
            with self.subTest(fapi=fapi):
                where, claims = self.sign_in(fapi=fapi)
                self.assertEqual((PAGE, "person"), (where, claims["sub"]))

    def test_an_identity_server_a_few_seconds_ahead(self):
        for what in (dict(jarm=5), dict(id_token=5), dict(jarm=5, id_token=5), dict(jarm=5, id_token=5, access_token=5, fapi=True)):
            with self.subTest(what):
                where, claims = self.sign_in(**what)
                self.assertEqual((PAGE, "person"), (where, claims["sub"]))

    def test_a_token_from_further_ahead_is_refused(self):
        for what in (dict(id_token=30), dict(access_token=30, fapi=True)):
            with self.subTest(what), self.assertRaises(jwt.ImmatureSignatureError):
                self.sign_in(**what)
        self.assertEqual((PAGE, None), self.sign_in(jarm=30), "back to the page, not signed in")

    def test_a_token_that_expired_longer_ago_is_refused(self):
        for what in (dict(id_token=-90), dict(access_token=-90, fapi=True)):
            with self.subTest(what), self.assertRaises(jwt.ExpiredSignatureError):
                self.sign_in(**what)
        self.assertEqual((PAGE, None), self.sign_in(jarm=-90), "back to the page, not signed in")


if __name__ == "__main__":
    unittest.main()
