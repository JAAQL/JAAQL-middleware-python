"""
A public sign-up against a real Keycloak: the anonymous account's create (C) of a sign-up a public frame starts, end to end, as
JAAQLModel.security_event__sign_up does it with Keycloak's admin API.

For a new address a Keycloak user is made with no password and its address unverified, and Keycloak mails the address a link through which
its owner verifies it and chooses a password, with which they then sign in. For an address that has a user already nothing changes on that
user (its credentials, required actions and sessions are as they were) and nothing is mailed. The answer is the same for both and holds no
password, no subject and no account.

    python -m unittest jaaql.test.test_public_sign_up_keycloak

Runs only with JAAQL_TEST_KEYCLOAK=1 and a scratch Keycloak: KEYCLOAK_URL, KEYCLOAK_REALM (whose mail goes to an SMTP sink that writes each
message into JAAQL_TEST_KEYCLOAK_MAIL), KEYCLOAK_REALM_ADMIN_ID and KEYCLOAK_REALM_ADMIN_SECRET (a client of master with the admin role), a
public client ebq-site that allows the password grant, and a user existing@example.test whose password is JAAQL_TEST_KEYCLOAK_EXISTING_PASSWORD
"""
import email
import glob
import html
import os
import re
import secrets
import time
import unittest
from email import policy
from types import SimpleNamespace
from unittest import mock

import requests

from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel

EXISTING = "existing@example.test"
EVENT = {"application": "site", "name": "sign_up", "type": "C", "database_procedure": "sign_up.request"}
KC_METHODS = ["_kc_get_token", "_kc_find_user_by_username", "_kc_find_user_id_by_username", "_kc_create_new_user", "_kc_send_set_password_email",
              "security_event__sign_up", "security_event__create_user"]


@unittest.skipUnless(os.environ.get("JAAQL_TEST_KEYCLOAK") == "1", "set JAAQL_TEST_KEYCLOAK=1 and a scratch Keycloak's KEYCLOAK_* to run")
class TestPublicSignUp(unittest.TestCase):

    def setUp(self):
        self.base = os.environ["KEYCLOAK_URL"].rstrip("/")
        self.realm = os.environ["KEYCLOAK_REALM"]
        self.stub = SimpleNamespace(vault=SimpleNamespace(has_obj=lambda key: False), jaaql_lookup_connection=None)
        for name in KC_METHODS:
            setattr(self.stub, name, getattr(JAAQLModel, name).__get__(self.stub))
        self.stub._gate_run_singleton = mock.Mock(return_value={"person": 1})
        self.stub._create_jaaql_account_for_keycloak_user = mock.Mock(return_value="new-account")
        self.admin = {"Authorization": "Bearer " + self.stub._kc_get_token()}

    def user(self, username):
        found = requests.get(self.base + "/admin/realms/%s/users" % self.realm, headers=self.admin,
                             params={"username": username, "exact": "true"}).json()
        if not found:
            return None
        user = found[0]
        credentials = requests.get(self.base + "/admin/realms/%s/users/%s/credentials" % (self.realm, user["id"]), headers=self.admin).json()
        sessions = requests.get(self.base + "/admin/realms/%s/users/%s/sessions" % (self.realm, user["id"]), headers=self.admin).json()
        return {"id": user["id"], "enabled": user.get("enabled"), "emailVerified": user.get("emailVerified"),
                "requiredActions": user.get("requiredActions"), "credentials": sorted((c["id"], c["type"], c.get("createdDate")) for c in credentials),
                "sessions": sorted(s["id"] for s in sessions)}

    def sign_in(self, username, password):
        return requests.post(self.base + "/realms/%s/protocol/openid-connect/token" % self.realm, data={
            "grant_type": "password", "client_id": "ebq-site", "username": username, "password": password})

    def mails_to(self, address):
        found = []
        for path in sorted(glob.glob(os.path.join(os.environ["JAAQL_TEST_KEYCLOAK_MAIL"], "*.eml"))):
            with open(path, "rb") as file:
                message = email.message_from_binary_file(file, policy=policy.default)
            if address in str(message["To"]):
                found.append(message)
        return found

    def sign_up(self, address):
        inputs = {"application": "site", "name": "sign_up", "type": "C", "email": address, "parameters": {"email": address}}
        with mock.patch.object(model, "fetch_account_from_username", side_effect=model.HttpSingletonStatusException("none", 0)):
            return JAAQLModel.security_event__create_user(self.stub, inputs, "anonymous-role", EVENT, is_the_anonymous_user=True)

    def test_a_sign_up_for_an_address_with_a_user_changes_nothing_mails_nothing_and_answers_as_for_a_new_one(self):
        password = os.environ["JAAQL_TEST_KEYCLOAK_EXISTING_PASSWORD"]
        self.assertEqual(200, self.sign_in(EXISTING, password).status_code)
        before = self.user(EXISTING)
        self.assertEqual(1, len(before["sessions"]))
        mails = len(self.mails_to(EXISTING))
        answered = self.sign_up(EXISTING)
        self.assertEqual({"response": None}, answered)
        time.sleep(1)
        self.assertEqual(before, self.user(EXISTING))
        self.assertEqual(mails, len(self.mails_to(EXISTING)))
        self.assertEqual(200, self.sign_in(EXISTING, password).status_code)
        self.stub._gate_run_singleton.assert_not_called()
        self.stub._create_jaaql_account_for_keycloak_user.assert_not_called()

    def test_a_new_address_gets_a_user_without_a_password_and_a_mail_through_which_its_owner_chooses_one(self):
        address = "new-%s@example.test" % secrets.token_hex(4)
        answered = self.sign_up(address)
        self.assertEqual({"response": None}, answered)
        self.stub._gate_run_singleton.assert_called_once()
        made = self.user(address)
        self.assertEqual((True, False, []), (made["enabled"], made["emailVerified"], made["credentials"]))
        self.stub._create_jaaql_account_for_keycloak_user.assert_called_once_with(EVENT, made["id"], address, True)
        for _ in range(30):
            mails = self.mails_to(address)
            if mails:
                break
            time.sleep(1)
        self.assertEqual(1, len(mails))
        body = mails[0].get_body(preferencelist=("plain", "html")).get_content()
        link = html.unescape(re.search(r"https?://\S+/login-actions/action-token\?key=[\w.\-]+(?:&amp;|&)?[^\s\"<>]*", body).group(0))
        # The owner of the address follows the link, verifies it and chooses their own password
        browser = requests.Session()
        page = browser.get(link)
        self.assertEqual(200, page.status_code)
        for _ in range(4):
            proceed = re.search(r'href="([^"]*login-actions/action-token[^"]*)"', page.text)
            form = re.search(r'<form[^>]*id="kc-passwd-update-form"[^>]*action="([^"]+)"', page.text)
            if form:
                break
            self.assertIsNotNone(proceed, page.text[:2000])
            page = browser.get(html.unescape(proceed.group(1)))
        self.assertIsNotNone(form, page.text[:2000])
        chosen = secrets.token_urlsafe(16) + "aA1!"
        done = browser.post(html.unescape(form.group(1)), data={"password-new": chosen, "password-confirm": chosen})
        self.assertEqual(200, done.status_code)
        after = self.user(address)
        self.assertEqual(["password"], [kind for _, kind, _ in after["credentials"]])
        self.assertTrue(after["emailVerified"])
        self.assertEqual(200, self.sign_in(address, chosen).status_code)


if __name__ == "__main__":
    unittest.main()
