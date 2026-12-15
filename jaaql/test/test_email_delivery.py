"""
POST /api/email with await_delivery waits until the e-mail service has handed the message to the mail server, or failed to, and answers that:
200 when it was delivered to the mail server, 502 (error_code 1036) with the mail server's answer or the failure when it was not, 504
(error_code 1037) when it is still queued after SECONDS__await_delivery. Until 5.3.41 the answer was 200 as soon as the service had queued the
message, so that a caller (Sentinel's DrainOutbox) took a message whose delivery failed for sent; a request without await_delivery is still
answered so. A message whose sender waits is never sent later once it has been told it failed (a dispatcher whose login is refused). And a
mail to the signed-in person goes to their account's e-mail address: for a person who signed in through the identity server the token's
username is its user id, which the mail went "To:" until 5.3.41.

    python -m unittest jaaql.test.test_email_delivery

Needs only the package's requirements: the mail server is a stub on 127.0.0.1 (test_email_from_address.StubSMTP) or a stand-in for smtplib.SMTP
"""
import os
import smtplib
import ssl
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import ENDPOINT__send_email
from jaaql.email import email_manager_service
from jaaql.email.email_manager import EmailManager
from jaaql.email.email_manager_service import create_app, STATE__delivered, STATE__failed, STATE__queued, STATE__maybe_sent
from jaaql.exceptions.jaaql_interpretable_handled_errors import EmailNotDelivered, EmailStillQueued, EmailMayHaveBeenSent
from jaaql.mvc import model
from jaaql.mvc.model import JAAQLModel
from jaaql.test.test_email_from_address import StubSMTP, a_service, an_email, dispatcher, DISPATCHER_KEY, SERVICE_LOGIN, MESSAGE_ID
from monitor.main import HEADER__security_bypass

KEY = "a-key-of-the-box"


def setUpModule():
    MESSAGE_ID.start()


def tearDownModule():
    MESSAGE_ID.stop()


def failing_smtp(on_login=None, on_send=None, on_starttls=None):
    # Stands in for smtplib.SMTP: a connection that fails where it is told to
    class FailingSMTP:
        def __init__(self, host="", port=0, timeout=30, **kwargs):
            pass

        def noop(self):
            return 250, b"OK"

        def starttls(self, context=None):
            if on_starttls is not None:
                raise on_starttls

        def login(self, username, password):
            if on_login is not None:
                raise on_login

        def send_message(self, message, sender, recipients):
            if on_send is not None:
                raise on_send

        def close(self):
            pass

    return FailingSMTP


class DispatcherCase(unittest.TestCase):

    def setUp(self):
        self.service = a_service()
        self.info = dispatcher(SERVICE_LOGIN)
        self.queue = self.service.get_dispatcher_queue_from_key(DISPATCHER_KEY)
        self.service.dispatchers = {DISPATCHER_KEY: (self.info, self.queue)}
        self.printed = []
        printing = mock.patch.object(email_manager_service.traceback, "print_exc")
        printing.start()
        self.addCleanup(printing.stop)

    def run_dispatcher(self, smtp_class):
        patch = mock.patch.object(email_manager_service, "SMTP", smtp_class)
        patch.start()
        thread = threading.Thread(target=self.service.dispatcher_thread, args=[DISPATCHER_KEY, self.info], daemon=True)
        thread.start()

        def stop():
            # The thread ends once the dispatcher is gone and its queue is empty
            self.service.dispatchers = {}
            thread.join(15)
            patch.stop()
        self.addCleanup(stop)
        return thread


class TestTheOutcomeOfOneMessage(DispatcherCase):

    def test_a_message_the_mail_server_takes_is_delivered(self):
        server = StubSMTP()
        self.addCleanup(server.close)
        self.run_dispatcher(server.smtp_class())
        self.assertEqual({"state": STATE__delivered, "reason": None}, self.service.send_and_await(an_email(), seconds=10))
        self.assertEqual(1, len(server.messages))

    def test_a_refusal_of_the_mail_server_is_the_answer(self):
        refused = smtplib.SMTPRecipientsRefused({"ann@example.com": (550, b"5.1.1 <ann@example.com>: Recipient address rejected")})
        self.run_dispatcher(failing_smtp(on_send=refused))
        answer = self.service.send_and_await(an_email(), seconds=10)
        self.assertEqual({"state": STATE__failed, "reason": "SMTPRecipientsRefused: the server refused 1 recipient (SMTP 550)"}, answer)

    def test_a_certificate_the_service_does_not_accept_is_the_answer(self):
        # The review's case: 'Unhandled email dispatcher exception' in the container's output, and 200 to the caller
        self.run_dispatcher(failing_smtp(on_starttls=ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")))
        answer = self.service.send_and_await(an_email(), seconds=10)
        self.assertEqual(STATE__failed, answer["state"])
        self.assertTrue(answer["reason"].startswith("SSLCertVerificationError: "), answer["reason"])
        self.assertIn("certificate verify failed", answer["reason"])

    def test_a_refused_login_fails_every_waiting_message_and_none_is_sent_later(self):
        refused = smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication credentials invalid")
        self.run_dispatcher(failing_smtp(on_login=refused))
        answer = self.service.send_and_await(an_email(), seconds=10)
        self.assertEqual(STATE__failed, answer["state"])
        self.assertEqual("the mail server refused the dispatcher's login (SMTPAuthenticationError (SMTP 535): 5.7.8 Authentication credentials "
                         "invalid)", answer["reason"])
        # Not put back in the queue, as a message nobody waits for still is, and the next one fails at once while the login is refused
        self.assertEqual(0, self.queue.qsize())
        started = time.monotonic()
        self.assertEqual(STATE__failed, self.service.send_and_await(an_email(), seconds=10)["state"])
        self.assertLess(time.monotonic() - started, 1)

    def test_a_message_nobody_waits_for_is_put_back_at_a_refused_login_as_before(self):
        refused = smtplib.SMTPAuthenticationError(535, b"5.7.8 Authentication credentials invalid")
        self.queue.put(an_email())
        thread = threading.Thread(target=self.service.dispatcher_thread, args=[DISPATCHER_KEY, self.info], daemon=True)
        with mock.patch.object(email_manager_service, "SMTP", failing_smtp(on_login=refused)):
            thread.start()
            thread.join(15)
        self.assertEqual(1, self.queue.qsize())

    def test_a_message_still_queued_when_the_wait_ends_says_so(self):
        # No dispatcher thread runs: the message waits in its queue
        self.assertEqual({"state": STATE__queued, "reason": None}, self.service.send_and_await(an_email(), seconds=0.3))
        self.assertEqual(1, self.queue.qsize())

    def test_a_whitelist_that_refuses_every_recipient_is_the_answer(self):
        self.info[model.KG__email_dispatcher__whitelist] = "*@elsewhere.org"
        server = StubSMTP()
        self.addCleanup(server.close)
        with mock.patch.dict("os.environ", {"JAAQL_USE_EMAIL_WHITELIST": "TRUE"}):
            self.run_dispatcher(server.smtp_class())
            answer = self.service.send_and_await(an_email(), seconds=10)
        self.assertEqual(STATE__failed, answer["state"])
        self.assertIn("whitelist", answer["reason"])
        self.assertEqual([], server.messages)


class TestAMessageNobodyWaitsFor(DispatcherCase):
    """
    A message without await_delivery that its dispatcher cannot send, not for a refusal of the mail server or a refused login, is tried again
    after each of SECONDS__dispatch_retry_waits and given up, in the log, after the last. Up to 5.3.40 it was taken from the queue, the
    thread printed 'Unhandled email dispatcher exception' and ended, and the message was never sent, also once the mail server was back
    """

    def setUp(self):
        super().setUp()
        self.lines = []
        printed = mock.patch("builtins.print", side_effect=lambda *args, **kwargs: self.lines.append(" ".join(str(a) for a in args)))
        printed.start()
        self.addCleanup(printed.stop)
        waits = mock.patch.object(email_manager_service, "SECONDS__dispatch_retry_waits", (0.2, 0.2, 0.2))
        waits.start()
        self.addCleanup(waits.stop)

    def smtp_down_for(self, server, connections):
        # smtplib.SMTP to a mail server whose port refuses the first connections, as a mail host that is down does, and then answers
        tries = []
        stubbed = server.smtp_class()

        def connect(*args, **kwargs):
            tries.append(time.monotonic())
            if len(tries) <= connections:
                raise ConnectionRefusedError(111, "Connection refused")
            return stubbed(*args, **kwargs)
        return connect, tries

    def wait_for(self, condition, seconds=10):
        until = time.monotonic() + seconds
        while time.monotonic() < until and not condition():
            time.sleep(0.05)
        return condition()

    def test_a_mail_server_that_is_down_for_a_while_gets_the_message_once_it_is_back(self):
        server = StubSMTP()
        self.addCleanup(server.close)
        smtp, tries = self.smtp_down_for(server, 2)
        self.queue.put(an_email())
        self.run_dispatcher(smtp)
        self.assertTrue(self.wait_for(lambda: len(server.messages) == 1), self.lines)
        self.assertEqual(3, len(tries))
        self.assertEqual(["Could not send an e-mail through dispatcher '%s' (attempt %d of 4): ConnectionRefusedError: [Errno 111] Connection "
                          "refused. Trying again in 0.2 s" % (DISPATCHER_KEY, attempt) for attempt in (1, 2)], self.lines)
        self.assertNotIn("Unhandled email dispatcher exception", " ".join(self.lines))

    def test_a_message_is_given_up_after_the_last_attempt_in_the_log_and_the_dispatcher_goes_on(self):
        server = StubSMTP()
        self.addCleanup(server.close)
        smtp, tries = self.smtp_down_for(server, 4)
        self.queue.put(an_email())
        thread = self.run_dispatcher(smtp)
        self.assertTrue(self.wait_for(lambda: any(line.startswith("Gave up") for line in self.lines)), self.lines)
        self.assertEqual("Gave up an e-mail through dispatcher '%s' after 4 attempts: ConnectionRefusedError: [Errno 111] Connection refused"
                         % DISPATCHER_KEY, self.lines[-1])
        self.assertEqual(4, len(tries))
        self.assertEqual([], server.messages)
        # The dispatcher's thread is still there and sends the next message
        self.assertTrue(thread.is_alive())
        self.assertEqual({"state": STATE__delivered, "reason": None}, self.service.send_and_await(an_email(), seconds=10))
        self.assertEqual(1, len(server.messages))

    def test_a_certificate_or_an_attachment_is_tried_again_and_a_dropped_connection_too(self):
        for failure in [ssl.SSLCertVerificationError(1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"),
                        Exception("Could not send email! Attachment rendering received error: 'x'"),
                        smtplib.SMTPServerDisconnected("Connection unexpectedly closed")]:
            with self.subTest(failure=type(failure).__name__):
                server = StubSMTP()
                self.addCleanup(server.close)
                sends = []
                stubbed = server.smtp_class()

                class Once(stubbed):
                    def send_message(self, *args, **kwargs):
                        sends.append(1)
                        if len(sends) == 1:
                            raise failure
                        return super().send_message(*args, **kwargs)
                self.lines.clear()
                self.queue.put(an_email())
                thread = threading.Thread(target=self.service.dispatcher_thread, args=[DISPATCHER_KEY, self.info], daemon=True)
                with mock.patch.object(email_manager_service, "SMTP", Once):
                    thread.start()
                    self.assertTrue(self.wait_for(lambda: len(server.messages) == 1), self.lines)
                    self.service.dispatchers = {}
                    thread.join(15)
                self.service.dispatchers = {DISPATCHER_KEY: (self.info, self.queue)}
                self.assertEqual(1, len(self.lines))
                self.assertIn("(attempt 1 of 4)", self.lines[0])

    def test_a_message_the_mail_server_may_have_taken_is_not_sent_again(self):
        # The mail server takes the message at the end of its DATA, and its 250 never reaches JAAQL: the connection drops, or the answer comes
        # later than the connection's timeout (a mail server that scans a message before it answers). smtplib raises SMTPServerDisconnected for
        # both, which was tried again, so that the recipient got the message twice or more (up to 5.3.40 it was logged and not sent again)
        for how in ["dropped", "late"]:
            with self.subTest(how=how):
                server = StubSMTP()
                self.addCleanup(server.close)
                server.server.handle_error = lambda request, client_address: None
                stubbed = server.smtp_class()

                def taken():
                    if how == "dropped":
                        raise ConnectionAbortedError("the connection is lost before the 250")
                    time.sleep(1)
                server.on_message = taken

                class Impatient(stubbed):
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        self.sock.settimeout(0.3)
                self.lines.clear()
                self.queue.put(an_email())
                thread = threading.Thread(target=self.service.dispatcher_thread, args=[DISPATCHER_KEY, self.info], daemon=True)
                with mock.patch.object(email_manager_service, "SMTP", Impatient):
                    thread.start()
                    self.assertTrue(self.wait_for(lambda: len(server.messages) == 1), self.lines)
                    time.sleep(1.5)
                    self.service.dispatchers = {}
                    thread.join(15)
                self.service.dispatchers = {DISPATCHER_KEY: (self.info, self.queue)}
                self.assertEqual(1, len(server.messages), self.lines)
                self.assertEqual(1, len(self.lines), self.lines)
                self.assertTrue(self.lines[0].startswith("Could not tell whether the mail server took an e-mail through dispatcher '%s': "
                                                         "SMTPServerDisconnected: Connection unexpectedly closed" % DISPATCHER_KEY), self.lines)

    def test_a_sender_that_waits_for_a_message_the_mail_server_may_have_taken_is_told_it_may_have_been_sent(self):
        # The review of 5.3.41: the connection lost once the message's DATA had begun was answered as a failure (502, error_code 1036, "not
        # delivered"), so that a caller that sends again what was not delivered (Sentinel's DrainOutbox) sent it twice
        for how in ["dropped", "late"]:
            with self.subTest(how=how):
                server = StubSMTP()
                self.addCleanup(server.close)
                server.server.handle_error = lambda request, client_address: None
                stubbed = server.smtp_class()

                def taken():
                    if how == "dropped":
                        raise ConnectionAbortedError("the connection is lost before the 250")
                    time.sleep(1)
                server.on_message = taken

                class Impatient(stubbed):
                    def __init__(self, *args, **kwargs):
                        super().__init__(*args, **kwargs)
                        self.sock.settimeout(0.3)
                self.lines.clear()
                thread = threading.Thread(target=self.service.dispatcher_thread, args=[DISPATCHER_KEY, self.info], daemon=True)
                with mock.patch.object(email_manager_service, "SMTP", Impatient):
                    thread.start()
                    answer = self.service.send_and_await(an_email(), seconds=10)
                    time.sleep(1.5)
                    self.service.dispatchers = {}
                    thread.join(15)
                self.service.dispatchers = {DISPATCHER_KEY: (self.info, self.queue)}
                self.assertEqual(STATE__maybe_sent, answer["state"], self.lines)
                self.assertTrue(answer["reason"].startswith("SMTPServerDisconnected: Connection unexpectedly closed"), answer)
                self.assertEqual(1, len(server.messages), self.lines)
                self.assertEqual(1, len(self.lines), self.lines)
                self.assertTrue(self.lines[0].startswith("Could not tell whether the mail server took an e-mail"), self.lines)

    def test_a_message_whose_sender_waits_is_not_tried_again(self):
        smtp, tries = self.smtp_down_for(StubSMTP(), 10)
        self.run_dispatcher(smtp)
        answer = self.service.send_and_await(an_email(), seconds=10)
        self.assertEqual({"state": STATE__failed, "reason": "ConnectionRefusedError: [Errno 111] Connection refused"}, answer)
        time.sleep(0.6)
        self.assertEqual(1, len(tries))
        self.assertEqual(0, self.queue.qsize())


class TestTheWait(unittest.TestCase):

    def test_the_wait_ends_before_nginx_gives_up_on_the_request(self):
        # nginx answers a request to /api/ with its own 504 once JAAQL has said nothing for 60 s (proxy_read_timeout, which the box's nginx
        # leaves at its default). The review of 5.3.41: the wait was 120 s, so a caller still waiting heard nginx's 504 page, not JAAQL's
        self.assertEqual(50, email_manager_service.SECONDS__await_delivery)
        self.assertEqual(50, email_manager_service.EmailManagerService.send_and_await.__defaults__[0])
        self.assertEqual("The e-mail was not delivered within 50 seconds: it is still queued and may yet be sent",
                         EmailStillQueued(model.SECONDS__await_delivery).message)
        docker = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docker")
        for name in sorted(os.listdir(docker)):
            if name.endswith((".sh", ".conf")):
                with open(os.path.join(docker, name), encoding="utf-8") as file:
                    self.assertNotIn("proxy_read_timeout", file.read(), name)


class StubService:
    def __init__(self, answer):
        self.answer = answer
        self.sent = []
        self.awaited = []

    def send_email(self, email):
        self.sent.append(email)

    def send_and_await(self, email):
        self.awaited.append(email)
        return self.answer


class TestTheRoutes(unittest.TestCase):

    def test_the_service_answers_the_outcome_to_a_sender_that_waits_and_ok_to_any_other(self):
        service = StubService({"state": STATE__failed, "reason": "SMTPDataError (SMTP 554): refused"})
        client = create_app(service, KEY).test_client()
        waited = client.post(ENDPOINT__send_email, json={**an_email().repr_json(), "await_delivery": True}, headers={HEADER__security_bypass: KEY})
        self.assertEqual((200, {"state": STATE__failed, "reason": "SMTPDataError (SMTP 554): refused"}), (waited.status_code, waited.get_json()))
        queued = client.post(ENDPOINT__send_email, json=an_email().repr_json(), headers={HEADER__security_bypass: KEY})
        self.assertEqual((200, "OK"), (queued.status_code, queued.get_json()))
        self.assertEqual((1, 1), (len(service.awaited), len(service.sent)))

    def test_a_worker_asks_to_wait_only_when_told_to_and_hears_a_service_that_did_not_take_the_message(self):
        answer = SimpleNamespace(status_code=200, json=lambda: {"state": STATE__delivered, "reason": None})
        with mock.patch("jaaql.email.email_manager.requests.post", return_value=answer) as posted:
            self.assertEqual({"state": STATE__delivered, "reason": None}, EmailManager(True, KEY)._send_email(an_email(), await_delivery=True))
            self.assertTrue(posted.call_args.kwargs["json"]["await_delivery"])
            self.assertGreater(posted.call_args.kwargs["timeout"], email_manager_service.SECONDS__await_delivery)
            self.assertIsNone(EmailManager(True, KEY)._send_email(an_email()))
            self.assertNotIn("await_delivery", posted.call_args.kwargs["json"])
        # A dispatcher the service does not know: until 5.3.41 the worker never looked, and the caller was told it was sent
        with mock.patch("jaaql.email.email_manager.requests.post", return_value=SimpleNamespace(status_code=500)):
            with self.assertRaises(Exception) as raised:
                EmailManager(True, KEY)._send_email(an_email())
        self.assertIn("did not take the message: it answered 500", str(raised.exception))


TEMPLATE = {model.KG__email_template__can_be_sent_anonymously: False, model.KG__email_template__fixed_address: None,
            model.KG__email_template__validation_schema: "default", model.KG__email_template__data_view: "lesson_mail",
            model.KG__email_template__dispatcher: "dispatcher"}


class TestTheModel(unittest.TestCase):

    def send(self, inputs, delivery=None, username="5b0f0c2e-8d0a-4c1e-9a63-2f1e0d9c8b7a", template=None, account_email="ann@example.com",
             account_username=None, anonymous=False):
        stub = SimpleNamespace(jaaql_lookup_connection=None, vault=None, config=None, cached_canned_query_service=None, is_container=False,
                               get_db_crypt_key=lambda: b"k" * 32, replace_default_app_url=lambda url: url,
                               _hold_anonymous_to_the_application=lambda inputs: None,
                               email_manager=SimpleNamespace(construct_and_send_email=mock.Mock(return_value=delivery)))
        with mock.patch.object(model, "application__select", return_value={model.KG__application__base_url: "https://site.example.test",
                                                                           model.KG__application__name: "app",
                                                                           model.KG__application__templates_source: "templates"}), \
                mock.patch.object(model, "email_template__select", return_value=template or TEMPLATE), \
                mock.patch.object(model, "account__select", return_value={model.KG__account__email: account_email,
                                                                           model.KG__account__username: account_username}), \
                mock.patch.object(model, "submit", return_value={"lesson": 1}), \
                mock.patch.object(model, "fetch_document_templates_for_email_template", return_value=[]):
            JAAQLModel.send_email(stub, anonymous, "an-account", {"application": "app", "template": "lesson_mail", **inputs}, username, "a-token")
        return stub.email_manager.construct_and_send_email.call_args

    def test_a_caller_that_waits_hears_the_outcome(self):
        with self.assertRaises(EmailNotDelivered) as failed:
            self.send({"parameters": {}, "await_delivery": True}, {"state": STATE__failed, "reason": "SMTPDataError (SMTP 554): refused"})
        self.assertEqual((502, 1036), (failed.exception.response_code, failed.exception.error_code))
        self.assertEqual("The e-mail was not delivered: SMTPDataError (SMTP 554): refused", failed.exception.message)
        with self.assertRaises(EmailStillQueued) as queued:
            self.send({"parameters": {}, "await_delivery": True}, {"state": STATE__queued, "reason": None})
        self.assertEqual((504, 1037), (queued.exception.response_code, queued.exception.error_code))
        # The mail server may have taken it: 504 with error_code 1037 as for a message still queued, "may have been sent", never 502 "not
        # delivered", which a caller would send again
        with self.assertRaises(EmailMayHaveBeenSent) as maybe:
            self.send({"parameters": {}, "await_delivery": True},
                      {"state": STATE__maybe_sent, "reason": "SMTPServerDisconnected: Connection unexpectedly closed: timed out"})
        self.assertEqual((504, 1037), (maybe.exception.response_code, maybe.exception.error_code))
        self.assertEqual("The e-mail may have been sent: the mail server may have taken it before the connection to it was lost "
                         "(SMTPServerDisconnected: Connection unexpectedly closed: timed out). It is not sent again", maybe.exception.message)
        called = self.send({"parameters": {}, "await_delivery": True}, {"state": STATE__delivered, "reason": None})
        self.assertTrue(called.kwargs["await_delivery"])
        # Without it, as before: the answer as soon as the service has the message
        self.assertFalse(self.send({"parameters": {}}).kwargs["await_delivery"])

    def test_the_anonymous_account_does_not_wait_and_hears_no_mail_server(self):
        # The review of 5.3.41: a visitor of a public page could hold a worker for the wait and read the mail server's answers. Its
        # await_delivery is ignored: the answer comes as soon as the e-mail service has the message, as before 5.3.41
        anonymous = dict(TEMPLATE, **{model.KG__email_template__can_be_sent_anonymously: True})
        for delivery in [None, {"state": STATE__failed, "reason": "SMTPDataError (SMTP 554): 5.7.1 refused by the mail server"},
                         {"state": STATE__maybe_sent, "reason": "SMTPServerDisconnected: Connection unexpectedly closed"},
                         {"state": STATE__queued, "reason": None}]:
            with self.subTest(delivery=delivery):
                called = self.send({"parameters": {}, "await_delivery": True}, delivery, username="anonymous", template=anonymous,
                                   anonymous=True)
                self.assertFalse(called.kwargs["await_delivery"])
        # A signed-in person's is kept
        self.assertTrue(self.send({"parameters": {}, "await_delivery": True}, {"state": STATE__delivered, "reason": None}).kwargs["await_delivery"])

    def test_a_mail_to_the_signed_in_person_goes_to_their_address_not_their_identity_server_user_id(self):
        called = self.send({"parameters": {}})
        self.assertEqual("ann@example.com", called.args[3])
        self.assertEqual("ann@example.com", called.args[4][model.EMAIL_PARAM__email_address])
        # An account a deploy federated has its address as its username and none in its e-mail column (a local build's test users)
        self.assertEqual("ada@example.org", self.send({"parameters": {}}, account_email=None, account_username="ada@example.org").args[3])
        # A password account without an address keeps its username; a template's fixed address is used as ever
        self.assertEqual("a.person", self.send({"parameters": {}}, username="a.person", account_email=None).args[3])
        fixed = dict(TEMPLATE, **{model.KG__email_template__fixed_address: "office@example.com"})
        self.assertEqual("office@example.com", self.send({"parameters": {}}, template=fixed).args[3])

    def test_parameters_that_are_no_object_are_refused_and_none_are_none(self):
        for parameters in [[1, 2], "lesson", 3]:
            with self.subTest(parameters=parameters):
                with self.assertRaises(model.HttpStatusException) as refused:
                    self.send({"parameters": parameters})
                self.assertEqual(400, refused.exception.response_code)
        self.assertEqual("ann@example.com", self.send({}).args[3])


if __name__ == "__main__":
    unittest.main()
