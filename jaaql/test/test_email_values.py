"""
What a template's {{NAME}} and [[NAME]] become in the e-mail that is sent. A value is text that somebody may have typed, so in the HTML body it
is escaped, in the subject it is one line, and the plain-text part reads as the HTML one does. Until 5.3.43 a value's tags were taken out by
<.*?>, which let through a tag with a line break in it and one left open, and took harmless text with it: "a < b and c > d" became "a  d".

    python -m unittest jaaql.test.test_email_values

Needs only the package's requirements: the template is given and nothing is sent
"""
import unittest
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import KEY__application
from jaaql.email import email_manager
from jaaql.email.email_manager import EmailManager
from jaaql.email.email_manager_service import EmailManagerService
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.mvc.generated_queries import KG__email_dispatcher__display_name, KG__email_dispatcher__username, KG__email_template__content_url, \
    KG__email_template__name

TEMPLATE = ("Subject: Error in {{VERSION}}\n"
            "<p>An error with {{VERSION}}</p>\n"
            "<a href=\"{{JAAQL__APP_URL}}/index.html?q=[[VERSION]]\">{{JAAQL__APP_URL}}/index.html</a>")
APP_URL = "https://sentinel.example"


class TestEmailValues(unittest.TestCase):

    def sent(self, version, template=TEMPLATE):
        # The subject, the HTML and the plain text of the message as it goes to the mail server
        manager = EmailManager(True, "key")
        with mock.patch.object(email_manager, "load_template", return_value=template), mock.patch.object(manager, "_send_email") as send:
            manager.construct_and_send_email("Templates", "dispatcher", {
                KEY__application: "sentinel", KG__email_template__name: "error_reported", KG__email_template__content_url: "error.template"
            }, "monitoring@example.test", {"version": version, "jaaql__app_url": APP_URL})
        service = SimpleNamespace(sender_address=EmailManagerService.sender_address)
        _, message = EmailManagerService.construct_message(service, {
            KG__email_dispatcher__display_name: "Sentinel", KG__email_dispatcher__username: "no-reply@example.test"}, send.call_args.args[0])
        plain, html = [part.get_payload(decode=True).decode() for part in message.get_payload()[0].get_payload()]
        return message["Subject"], html, plain

    def test_no_value_brings_markup_into_the_mail(self):
        for version, escaped in [
            ("<b>v1</b>", "&lt;b&gt;v1&lt;/b&gt;"),
            ("<a\nhref=\"https://evil.example\">v1</a\n>", "&lt;a\nhref=&quot;https://evil.example&quot;&gt;v1&lt;/a\n&gt;"),
            ("v1<img src=x ", "v1&lt;img src=x "),
            ("\" onclick='x", "&quot; onclick=&#x27;x"),
        ]:
            with self.subTest(version):
                _, html, plain = self.sent(version)
                self.assertIn("<p>An error with " + escaped + "</p>", html)
                self.assertIn("An error with " + version + "\n", plain)

    def test_harmless_text_stays_whole(self):
        subject, html, plain = self.sent("a < b and c > d & \u20ac")
        self.assertEqual("Error in a < b and c > d & \u20ac", subject)
        self.assertIn("a &lt; b and c &gt; d &amp; \u20ac", html)
        self.assertIn("An error with a < b and c > d & \u20ac\n", plain)

    def test_the_subject_is_one_line_and_the_body_starts_after_it(self):
        subject, html, _ = self.sent("v1\r\nBcc: someone@example.test")
        self.assertEqual("Error in v1 Bcc: someone@example.test", subject)
        self.assertIn("<body>\r\n<p>An error with v1", html)

    def test_an_address_keeps_the_whole_value_encoded(self):
        _, html, _ = self.sent("a<b>&c d")
        self.assertIn("<a href=\"" + APP_URL + "/index.html?q=a%3Cb%3E%26c%20d\">" + APP_URL + "/index.html</a>", html)

    def test_a_value_that_names_a_parameter_stays_text(self):
        subject, html, _ = self.sent("{{JAAQL__APP_URL}} [[NOBODY]] {{NOBODY}}")
        self.assertEqual("Error in {{JAAQL__APP_URL}} [[NOBODY]] {{NOBODY}}", subject)
        self.assertIn("<p>An error with {{JAAQL__APP_URL}} [[NOBODY]] {{NOBODY}}</p>", html)

    def test_a_parameter_the_view_lacks_is_still_named(self):
        for template in ("Subject: x\n{{MISSING}}", "Subject: {{MISSING}}\nx", "Subject: x\n[[MISSING]]"):
            with self.subTest(template):
                with self.assertRaises(HttpStatusException) as raised:
                    self.sent("v1", template)
                self.assertTrue(raised.exception.message.startswith("Missing replacement parameter 'MISSING'"), raised.exception.message)


if __name__ == "__main__":
    unittest.main()
