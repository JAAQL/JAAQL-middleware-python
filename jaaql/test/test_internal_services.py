"""
JAAQL's own services beside gunicorn in the container listen on the loopback only, and the email service takes a message only with the box's
super bypass key. Up to 5.3.39 the email service (port 6061, POST /send-email), the migrations manager (port 6062) and a shared-variable
service (port 6063, which held the flag /internal/frozen answered with) listened on every interface without any check of who calls: on a box, which runs
the container with the host's network, on the host's own addresses, and on a developer's box on the container's address in Docker's bridge.
Every caller of each is a process of JAAQL's own in the same container (JAAQL's workers send mail and read the frozen flag; nothing calls the
migrations manager but a wait for it to be up), so 127.0.0.1 serves them all. On a box that loopback is the host's, so the email service, whose
route sends any message through any application's dispatcher, also asks for the box's super bypass key, which JAAQL's workers hold and which
is in the vault. The migrations manager has no route that changes anything. The shared-variable service is gone: its one variable, the
frozen flag, is the file INSTALL_PATH/frozen, which the container's nginx reads (test_box_peer's TestNginxDecidesTheBox), so freezing works
and holds across set_web_config, and /internal/frozen says whether it is there.

    python -m unittest jaaql.test.test_internal_services

Needs only the package's requirements; it binds a free port on 127.0.0.1 and, to show what is refused, connects to 127.0.0.2 (another
address of the loopback, which Linux answers) and to the machine's own address on its network when it has one
"""
import importlib
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

import requests
from flask import Flask, jsonify

from jaaql import constants
from jaaql.constants import PORT__ems, PORT__mms, HOST__internal_services, ENDPOINT__send_email, ENDPOINT__execute_migrations
from jaaql.email import email_manager_service
from jaaql.email.email_manager import EmailManager
from jaaql.email.email_manager_service import Email, create_app, ERR__email_service_key
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized
from jaaql.mvc.model import JAAQLModel
from jaaql.services import migrations_manager_service
from jaaql.utilities import utils
from monitor.main import HEADER__security_bypass

REPOSITORY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
# The image moves docker/entrypoint.sh to /entrypoint.sh
ENTRYPOINT = next((p for p in (os.path.join(REPOSITORY, "docker", "entrypoint.sh"), "/entrypoint.sh") if os.path.isfile(p)), None)
KEY = "Invented-Box-Key-0123456789"


def free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def refuses(address, port):
    try:
        with socket.create_connection((address, port), timeout=2):
            return False
    except OSError:
        return True


def own_network_address():
    # The machine's address on its network, the one a neighbour container or the host would reach it on; None when it has none
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))
            address = s.getsockname()[0]
        return None if address.startswith("127.") or address == "0.0.0.0" else address
    except OSError:
        return None


def an_email():
    return Email("invented_app", "invented_template", "dispatcher", "ada.invented@example.test", "Subject", "Body")


class TestTheServicesListenOnTheLoopbackOnly(unittest.TestCase):

    def test_the_address_is_the_loopback(self):
        self.assertEqual("127.0.0.1", HOST__internal_services)
        self.assertEqual("http://127.0.0.1:6061", utils.internal_service_url(PORT__ems))
        self.assertEqual("http://127.0.0.1:6062", utils.internal_service_url(PORT__mms))

    def test_a_service_answers_on_127_0_0_1_and_nowhere_else(self):
        # run_internal_service itself, with a real Flask server on a free port: on 0.0.0.0 (up to 5.3.39) every address below answered
        app = Flask("invented")
        app.add_url_rule("/", "alive", lambda: jsonify("OK"))
        port = free_port()
        threading.Thread(target=utils.run_internal_service, args=(app, port), daemon=True).start()
        for _ in range(100):
            if not refuses("127.0.0.1", port):
                break
            time.sleep(0.05)
        self.assertEqual(200, requests.get("http://127.0.0.1:%d/" % port, timeout=5).status_code)
        self.assertTrue(refuses("127.0.0.2", port))
        address = own_network_address()
        if address is not None:
            self.assertTrue(refuses(address, port), address)

    def test_the_email_service_runs_on_its_port_through_it(self):
        with mock.patch.object(email_manager_service, "load_config"), \
                mock.patch.object(email_manager_service, "await_jaaql_installation"), \
                mock.patch.object(email_manager_service, "Vault"), \
                mock.patch.object(email_manager_service, "get_jaaql_connection"), \
                mock.patch.object(email_manager_service, "get_or_seed_vault_secret", return_value=KEY) as seeded, \
                mock.patch.object(email_manager_service, "EmailManagerService"), \
                mock.patch.object(email_manager_service, "run_internal_service") as run:
            email_manager_service.create_flask_app("invented-vault-key", True)
        app, port = run.call_args.args
        self.assertEqual(PORT__ems, port)
        self.assertEqual(constants.VAULT_KEY__super_local_access_key, seeded.call_args.args[1])
        # The key the app asks for is the vault's
        self.assertEqual(401, app.test_client().post(ENDPOINT__send_email, json=an_email().repr_json()).status_code)

    def test_outside_a_container_the_email_service_asks_for_the_fixed_key_the_model_holds_there(self):
        with mock.patch.object(email_manager_service, "load_config"), \
                mock.patch.object(email_manager_service, "await_jaaql_installation"), \
                mock.patch.object(email_manager_service, "Vault"), \
                mock.patch.object(email_manager_service, "get_jaaql_connection"), \
                mock.patch.object(email_manager_service, "get_or_seed_vault_secret") as seeded, \
                mock.patch.object(email_manager_service, "EmailManagerService") as service, \
                mock.patch.object(email_manager_service, "run_internal_service") as run:
            email_manager_service.create_flask_app("invented-vault-key", False)
        seeded.assert_not_called()
        app = run.call_args.args[0]
        answer = app.test_client().post(ENDPOINT__send_email, json=an_email().repr_json(), headers={HEADER__security_bypass: "00000-00000"})
        self.assertEqual(200, answer.status_code)
        service.return_value.send_email.assert_called_once()

    def test_the_migrations_manager_runs_on_its_port_through_it(self):
        answered = SimpleNamespace(status_code=200, text="")
        with mock.patch.object(migrations_manager_service, "load_config"), \
                mock.patch.object(migrations_manager_service, "await_jaaql_bootup", return_value=200), \
                mock.patch.object(migrations_manager_service, "get_base_url", return_value="http+unix://invented"), \
                mock.patch.object(migrations_manager_service, "Vault"), \
                mock.patch.object(migrations_manager_service, "get_or_seed_vault_secret", return_value=KEY), \
                mock.patch.object(migrations_manager_service, "await_jaaql_installation"), \
                mock.patch.object(migrations_manager_service.requests, "post", return_value=answered) as posted, \
                mock.patch.object(migrations_manager_service, "_run_autorun_pattern"), \
                mock.patch.object(migrations_manager_service, "_run_app_migrations"), \
                mock.patch.object(migrations_manager_service, "run_internal_service") as run:
            migrations_manager_service.bootup("invented-vault-key", True)
        self.assertEqual("http+unix://invented" + ENDPOINT__execute_migrations, posted.call_args.args[0])
        app, port = run.call_args.args
        self.assertEqual(PORT__mms, port)
        # Its one route: the check that it is up, which a wait for JAAQL's migrations polls; nothing that changes anything
        self.assertEqual(["/"], sorted(rule.rule for rule in app.url_map.iter_rules() if rule.endpoint != "static"))
        self.assertEqual(200, app.test_client().get("/").status_code)

    def test_the_shared_variable_service_is_gone(self):
        with self.assertRaises(ImportError):
            importlib.import_module("jaaql.services.shared_var_service")
        self.assertFalse(hasattr(constants, "PORT__shared_var_service"))
        self.assertFalse(os.path.exists(os.path.join(REPOSITORY, "jaaql", "services", "patch_shared_var_service.py")))
        if ENTRYPOINT is not None:
            with open(ENTRYPOINT, encoding="utf-8") as f:
                entrypoint = f.read()
            self.assertNotIn("shared_var", entrypoint)
            # The two services the entrypoint starts
            self.assertIn("$PY_PATH /JAAQL-middleware-python/jaaql/email/patch_ems.py >> $LOG_FILE_EMAILS 2>&1 &\n", entrypoint)
            self.assertIn("$PY_PATH /JAAQL-middleware-python/jaaql/services/patch_mms.py >> $LOG_FILE_MIGRATIONS 2>&1 &\n", entrypoint)


@unittest.skipUnless(ENTRYPOINT is not None, "neither docker/entrypoint.sh nor /entrypoint.sh is here")
class TestTheCronTablesAreWholeBeforeCronStarts(unittest.TestCase):
    """
    cron sees a changed table by its modification time, in whole seconds, and this cron (Debian's) looks for one by itself once a minute;
    service cron reload does nothing (its init script: "cron reloads automatically"). Up to 5.3.39 the entrypoint started cron first and
    then wrote /etc/cron.d/jaaql_cron in two steps, the minute's /api/cron line with > and the nightly audit purge with >>, so a cron that
    read the file between the two, within the same second, kept a table of one line for the life of the container and never ran the purge
    (the Sentinel box from 23 November 2026). Now the table is moved into place whole, and cron starts after every table it reads
    """

    TABLE = ["* * * * * root curl -fsS --retry 3 --max-time 20 http://127.0.0.1/api/cron >/dev/null 2>&1",
             "17 3 * * * root sh /JAAQL-middleware-python/docker/audit_purge.sh >> /JAAQL-middleware-python/log/audit_purge.log 2>&1"]

    def entrypoint(self):
        with open(ENTRYPOINT, encoding="utf-8") as f:
            return f.read()

    def test_cron_starts_once_after_every_table_is_written(self):
        text = self.entrypoint()
        self.assertEqual(1, len(re.findall(r"(?m)^\s*service cron start\s*$", text)))
        self.assertEqual([], re.findall(r"(?m)^\s*service cron reload", text))
        start = text.index("service cron start")
        writes = [m.start() for m in re.finditer(r'(?m)^\s*mv -f /etc/jaaql_cron\.new "\$CRON_FILE"$|\| /usr/bin/crontab -$', text)]
        self.assertEqual(3, len(writes), "the table moved into place and root's crontab, twice")
        self.assertLess(max(writes), start)

    def test_the_container_s_table_is_moved_into_place_whole(self):
        text = self.entrypoint()
        # Never written in place: no > or >> into it, and the file made beside it is outside /etc/cron.d, which cron reads
        self.assertNotRegex(text, r'>>?\s*"?\$CRON_FILE"?')
        self.assertIn('CRON_FILE=/etc/cron.d/jaaql_cron\n', text)
        block = text[text.index("CRON_FILE=/etc/cron.d/jaaql_cron\n"):]
        block = block[:block.index('mv -f /etc/jaaql_cron.new "$CRON_FILE"\n') + len('mv -f /etc/jaaql_cron.new "$CRON_FILE"\n')]
        # The entrypoint's own lines, run with the two paths moved into a directory of the test's
        with tempfile.TemporaryDirectory() as directory:
            table = os.path.join(directory, "cron.d-jaaql_cron")
            run = block.replace("/etc/cron.d/jaaql_cron", table).replace("/etc/jaaql_cron.new", os.path.join(directory, "jaaql_cron.new"))
            subprocess.run(["sh", "-e", "-c", run], check=True, env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                                                                     "INSTALL_PATH": "/JAAQL-middleware-python"})
            with open(table, encoding="utf-8") as f:
                self.assertEqual(self.TABLE, f.read().splitlines())
            if os.name == "posix":
                self.assertEqual(0o644, os.stat(table).st_mode & 0o777)
            self.assertEqual(["cron.d-jaaql_cron"], os.listdir(directory))


class StubService:
    def __init__(self):
        self.sent = []

    def send_email(self, email):
        self.sent.append(email)


class TestTheEmailServiceAsksForTheKey(unittest.TestCase):

    def setUp(self):
        self.service = StubService()
        self.client = create_app(self.service, KEY).test_client()

    def send(self, headers):
        return self.client.post(ENDPOINT__send_email, json=an_email().repr_json(), headers=headers)

    def test_a_message_without_the_key_is_refused_and_not_sent(self):
        for headers in [{}, {HEADER__security_bypass: ""}, {HEADER__security_bypass: KEY[:-1]}, {HEADER__security_bypass: KEY + "0"},
                        {HEADER__security_bypass: KEY.lower()}, {"Authentication-Token": KEY}]:
            with self.subTest(headers=headers):
                answer = self.send(headers)
                self.assertEqual((401, ERR__email_service_key), (answer.status_code, answer.get_json()))
        self.assertEqual([], self.service.sent)

    def test_a_message_with_the_key_is_sent(self):
        answer = self.send({HEADER__security_bypass: KEY})
        self.assertEqual((200, "OK"), (answer.status_code, answer.get_json()))
        self.assertEqual([["ada.invented@example.test"]], [email.to for email in self.service.sent])

    def test_an_empty_key_takes_nothing(self):
        client = create_app(self.service, "").test_client()
        self.assertEqual(401, client.post(ENDPOINT__send_email, json=an_email().repr_json(), headers={HEADER__security_bypass: ""}).status_code)
        self.assertEqual([], self.service.sent)

    def test_the_check_that_it_is_up_needs_nothing(self):
        self.assertEqual((200, "OK"), (self.client.get("/").status_code, self.client.get("/").get_json()))

    def test_jaaql_s_workers_send_the_key_they_hold(self):
        with mock.patch("jaaql.email.email_manager.requests.post", return_value=SimpleNamespace(status_code=200)) as posted:
            EmailManager(True, KEY)._send_email(an_email())
        self.assertEqual("http://127.0.0.1:6061" + ENDPOINT__send_email, posted.call_args.args[0])
        self.assertEqual({HEADER__security_bypass: KEY}, posted.call_args.kwargs["headers"])
        self.assertEqual(an_email().repr_json(), posted.call_args.kwargs["json"])

    def test_a_refusal_is_never_silent(self):
        # The workers ignored every answer of the service: a refusal of their key would have lost the message without a word
        with mock.patch("jaaql.email.email_manager.requests.post", return_value=SimpleNamespace(status_code=401)):
            with self.assertRaises(Exception) as raised:
                EmailManager(True, "another-key")._send_email(an_email())
        self.assertIn(ERR__email_service_key, str(raised.exception))

    def test_a_worker_s_message_reaches_the_service_end_to_end(self):
        # The worker's request as it goes, into the service's app, with the key a worker and the service read from the same vault
        def post(url, json, headers):
            answer = self.client.post(url.replace("http://127.0.0.1:6061", ""), json=json, headers=headers)
            return SimpleNamespace(status_code=answer.status_code)
        with mock.patch("jaaql.email.email_manager.requests.post", side_effect=post):
            EmailManager(True, KEY)._send_email(an_email())
            with self.assertRaises(Exception):
                EmailManager(True, None)._send_email(an_email())
        self.assertEqual(1, len(self.service.sent))


ENTRYPOINT = next((p for p in (os.path.join(os.path.dirname(__file__), "..", "..", "docker", "entrypoint.sh"), "/entrypoint.sh") if os.path.isfile(p)), None)


class TestTheFrozenFlagIsAFile(unittest.TestCase):

    def setUp(self):
        self.directory = tempfile.mkdtemp(prefix="jaaql-frozen-")
        patcher = mock.patch.dict(os.environ, {"INSTALL_PATH": self.directory})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.directory, True)

    def flag(self):
        return os.path.join(self.directory, "frozen")

    def record(self):
        return os.path.join(self.directory, "vault", "frozen")

    def model(self, is_container=True, superuser=True):
        def is_super_admin(connection):
            if not superuser:
                raise HttpStatusException("You do not have super user privileges")
        stub = SimpleNamespace(is_container=is_container, is_super_admin=is_super_admin, frozen_file=JAAQLModel.frozen_file,
                               frozen_record=JAAQLModel.frozen_record)
        stub.is_frozen = lambda: JAAQLModel.is_frozen(stub)
        return stub

    def test_freeze_and_defrost_make_and_remove_the_file_nginx_reads(self):
        model = self.model()
        self.assertEqual(self.flag(), JAAQLModel.frozen_file())
        self.assertEqual(self.record(), JAAQLModel.frozen_record())
        self.assertIs(False, model.is_frozen())
        JAAQLModel.freeze(model, None)
        self.assertTrue(os.path.isfile(self.flag()))
        self.assertIs(True, model.is_frozen())
        # 1PkDE2Kq: kept in the vault, on the box's data, with when it began
        with open(self.record()) as f:
            self.assertRegex(f.read(), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\n$")
        with self.assertRaises(HttpStatusException) as raised:
            JAAQLModel.freeze(model, None)
        self.assertEqual(("JAAQL is already frozen", 422), (raised.exception.message, raised.exception.response_code))
        self.assertIs(True, model.is_frozen())
        JAAQLModel.defrost(model, None)
        self.assertFalse(os.path.exists(self.flag()))
        self.assertFalse(os.path.exists(self.record()))
        self.assertIs(False, model.is_frozen())
        with self.assertRaises(HttpStatusException) as raised:
            JAAQLModel.defrost(model, None)
        self.assertEqual("JAAQL is already defrosted", raised.exception.message)
        # A record a new container has not yet turned into the flag is defrosted too
        os.makedirs(os.path.dirname(self.record()), exist_ok=True)
        open(self.record(), "w").close()
        JAAQLModel.defrost(model, None)
        self.assertFalse(os.path.exists(self.record()))

    def test_a_file_the_entrypoint_made_is_a_frozen_box(self):
        # IS_FROZEN=TRUE, or a box that was frozen when its container restarted
        open(self.flag(), "w").close()
        self.assertIs(True, self.model().is_frozen())
        JAAQLModel.defrost(self.model(), None)
        self.assertIs(False, self.model().is_frozen())

    def test_only_a_superuser_in_a_container_freezes(self):
        for model, message in [(self.model(superuser=False), "You do not have super user privileges"),
                               (self.model(is_container=False), "Cannot freeze JAAQL running outside a container")]:
            with self.subTest(message=message):
                with self.assertRaises(HttpStatusException) as raised:
                    JAAQLModel.freeze(model, None)
                self.assertEqual(message, raised.exception.message)
                self.assertFalse(os.path.exists(self.flag()))
                self.assertFalse(os.path.exists(self.record()))
        open(self.flag(), "w").close()
        for model, message in [(self.model(superuser=False), "You do not have super user privileges"),
                               (self.model(is_container=False), "Cannot defrost JAAQL running outside a container")]:
            with self.subTest(message=message):
                with self.assertRaises(HttpStatusException) as raised:
                    JAAQLModel.defrost(model, None)
                self.assertEqual(message, raised.exception.message)
                self.assertTrue(os.path.exists(self.flag()))
        # Outside a container nothing is ever frozen
        self.assertIs(False, self.model(is_container=False).is_frozen())

    def test_a_signed_in_person_or_dba_is_refused_plainly(self):
        # 1PkDE2Kq: pg_user lists only the roles that can log in, so a person's role (or dba) found no row and was answered 422 "Expected
        # single row response but received '0' rows"; pg_roles has a row for every role
        answers = {"superuser": [{"rolsuper": True}], "person": [{"rolsuper": False}]}
        for who, rows in answers.items():
            with self.subTest(who=who):
                with mock.patch("jaaql.mvc.model.execute_supplied_statement_singleton", return_value=rows[0]) as query:
                    if rows[0]["rolsuper"]:
                        JAAQLModel.is_super_admin(SimpleNamespace(), None)
                    else:
                        with self.assertRaises(HttpStatusException) as raised:
                            JAAQLModel.is_super_admin(SimpleNamespace(), None)
                        self.assertEqual(("You do not have super user privileges", 422), (raised.exception.message, raised.exception.response_code))
                self.assertIn("pg_roles", query.call_args[0][1])
                self.assertNotIn("pg_user", query.call_args[0][1])

    def test_only_the_box_is_told_whether_it_is_frozen(self):
        # 1PkDE2Kq: an outsider was answered 200 false while the box was open
        from jaaql.mvc.box_peer import PeerAddress
        stub = self.model()
        open(self.flag(), "w").close()
        self.assertIs(True, JAAQLModel.is_frozen_asked_by(stub, PeerAddress("127.0.0.1", True)))
        os.remove(self.flag())
        self.assertIs(False, JAAQLModel.is_frozen_asked_by(stub, PeerAddress("127.0.0.1", True)))
        for outsider in [PeerAddress("198.51.100.7", False), PeerAddress("127.0.0.1", False), "127.0.0.1"]:
            with self.assertRaises(UserUnauthorized):
                JAAQLModel.is_frozen_asked_by(stub, outsider)


@unittest.skipUnless(ENTRYPOINT and shutil.which("sh"), "needs docker/entrypoint.sh and sh")
class TestANewContainerFindsTheFreeze(unittest.TestCase):
    """
    1PkDE2Kq: the entrypoint's freeze block, run as a new container runs it, on a vault that a freeze wrote (a box runs its container with
    --rm, so a crash, a reboot or an upgrade gives a new one) and with IS_FROZEN
    """

    def setUp(self):
        with open(ENTRYPOINT, encoding="utf-8") as f:
            text = f.read()
        self.block = text[text.index("FROZEN_RECORD=$INSTALL_PATH/vault/frozen\n"):text.index("\nSERVER_PROTOCOL=")]
        self.directory = tempfile.mkdtemp(prefix="jaaql-new-container-")
        self.addCleanup(shutil.rmtree, self.directory, True)

    def start(self, **environ):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "INSTALL_PATH": self.directory, **environ}
        return subprocess.run(["sh", "-e", "-c", self.block], env=env, check=True, capture_output=True, text=True).stdout

    def test_a_freeze_holds_in_a_new_container_until_a_defrost(self):
        model = TestTheFrozenFlagIsAFile.model(SimpleNamespace(), True, True)
        with mock.patch.dict(os.environ, {"INSTALL_PATH": self.directory}):
            JAAQLModel.freeze(model, None)
            with open(JAAQLModel.frozen_record()) as f:
                began = f.read().strip()
            # The new container: nothing of the old one's but its volumes, the vault among them
            os.remove(JAAQLModel.frozen_file())
            printed = self.start()
            self.assertTrue(os.path.isfile(JAAQLModel.frozen_file()))
            self.assertIn("JAAQL is FROZEN since %s: every caller but the box itself is answered 503 until POST /api/internal/defrost" % began,
                          printed)
            printed = self.start()
            self.assertIn("JAAQL is FROZEN since %s" % began, printed)
            JAAQLModel.defrost(model, None)
            # A defrosted box starts open, also in the same container (docker restart), whose flag a defrost cut short could have left
            open(JAAQLModel.frozen_file(), "w").close()
            self.assertEqual("", self.start())
            self.assertFalse(os.path.exists(JAAQLModel.frozen_file()))

    def test_is_frozen_freezes_every_start_and_says_since_when(self):
        printed = self.start(IS_FROZEN="true")
        self.assertTrue(os.path.isfile(os.path.join(self.directory, "frozen")))
        self.assertRegex(printed, r"^JAAQL is FROZEN since \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ: .*, and IS_FROZEN=TRUE freezes it again at every start\n$")
        os.remove(os.path.join(self.directory, "frozen"))
        os.remove(os.path.join(self.directory, "vault", "frozen"))
        self.start(IS_FROZEN="TRUE")
        self.assertTrue(os.path.isfile(os.path.join(self.directory, "frozen")))
        # Started again without IS_FROZEN, the box is still frozen until someone defrosts it
        printed = self.start(IS_FROZEN="FALSE")
        self.assertIn("JAAQL is FROZEN since", printed)
        self.assertNotIn("IS_FROZEN", printed)


if __name__ == "__main__":
    unittest.main()
