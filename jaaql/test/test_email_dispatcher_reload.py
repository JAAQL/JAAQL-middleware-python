"""
An email is sent through its dispatcher as the database holds it when the email is queued: a dispatcher pointed at another mail server (as a
test points a local box's dispatcher at a sink) carries the next email there at once, where it used to wait for the manager thread's reload,
up to 15 seconds later, and went out through the old server meanwhile. Without the database the last reload's dispatchers still send.

    python -m unittest jaaql.test.test_email_dispatcher_reload

Needs only the package's requirements: SMTP is the stub server of test_email_from_address, the database a mock of email_dispatcher__select_all.
"""
import threading
import unittest
from queue import Queue
from unittest import mock

from jaaql.email import email_manager_service
from jaaql.test.test_email_from_address import DISPATCHER_KEY, MAILBOX_LOGIN, PASSWORD, SERVICE_LOGIN, StubSMTP, a_service, an_email, \
    dispatcher, setUpModule, tearDownModule  # noqa: F401 (the module's set up and tear down)


class TestARepointedDispatcher(unittest.TestCase):
    def setUp(self):
        self.stub = StubSMTP()
        self.addCleanup(self.stub.close)

    def test_the_next_email_goes_through_the_new_server(self):
        real = dispatcher(MAILBOX_LOGIN, url="mail-server.nl")
        sink = dispatcher(SERVICE_LOGIN, url="sink.invalid")
        database = {"rows": [real]}
        service = a_service()
        service.connection = None
        service.db_crypt_key = b"k" * 32
        queue = Queue()
        service.dispatchers = {DISPATCHER_KEY: (real, queue)}
        first_sent = threading.Event()

        def on_message():
            if len(self.stub.messages) == 1:
                first_sent.set()
            else:
                database["rows"] = []
                service.dispatchers.pop(DISPATCHER_KEY)

        self.stub.on_message = on_message
        with mock.patch.object(email_manager_service, "SMTP", self.stub.smtp_class()), \
                mock.patch.object(email_manager_service, "email_dispatcher__select_all", side_effect=lambda *args: list(database["rows"])):
            thread = threading.Thread(target=service.dispatcher_thread, args=[DISPATCHER_KEY, real])
            thread.start()
            service.send_email(an_email())
            self.assertTrue(first_sent.wait(20))
            # The row is changed (UPDATE email_dispatcher ...) and the next email is sent at once, long before any reload
            database["rows"] = [sink]
            service.send_email(an_email(to="bob@example.com"))
            thread.join(20)
        self.assertFalse(thread.is_alive())
        self.assertEqual([(MAILBOX_LOGIN, PASSWORD), (SERVICE_LOGIN, PASSWORD)], self.stub.logins)
        self.assertEqual(["<ann@example.com>", "<bob@example.com>"], [message["rcpt_to"][0] for message in self.stub.messages])

    def test_without_the_database_the_last_reload_sends(self):
        service = a_service()
        service.connection = None
        service.db_crypt_key = b"k" * 32
        queue = Queue()
        service.dispatchers = {DISPATCHER_KEY: (dispatcher(MAILBOX_LOGIN), queue)}
        with mock.patch.object(email_manager_service, "email_dispatcher__select_all", side_effect=ConnectionError("the database is down")):
            service.send_email(an_email())
        self.assertEqual(1, queue.qsize())

    def test_an_unknown_dispatcher_is_still_refused(self):
        service = a_service()
        service.connection = None
        service.db_crypt_key = b"k" * 32
        with mock.patch.object(email_manager_service, "email_dispatcher__select_all", return_value=[]):
            with self.assertRaises(Exception) as raised:
                service.send_email(an_email())
        self.assertIn("Unable to find dispatcher", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
