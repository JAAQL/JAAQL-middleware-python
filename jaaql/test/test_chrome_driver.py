"""
The email service starts its Chrome (DrivenChrome) with the image's chromedriver named, so that Selenium Manager never runs in the
image: it would look the driver up on every Chrome start, sending usage statistics to plausible.io and waiting on the network when there
is none. Outside the image, where there is no /usr/local/bin/chromedriver, Selenium Manager still finds the driver.

A document's page is rendered in the session of the account that asked for it, given to that Chrome as the session cookie (jaaql_auth,
for the page's own host and Path /api, HttpOnly, SameSite Lax, Secure on https) together with BATON's signed-in flag (localStorage
JAAQL__IS_PUBLIC "false" from the page's first script), both for that one render: up to JAAQL 5.3.39 the token was in the page's address
(oauth_token), and so in nginx's access log and the Referer of every request the page made. The address holds the page's parameters, every
name and value encoded, and the document's id (BS_document_id), never a parameter oauth_token or BS_document_id of the caller's.

    python -m unittest jaaql.test.test_chrome_driver

In the image chromedriver and Chrome run as a user of their own, jaaql-chrome, without the service's environment: their control ports ask for
no key, and up to 5.3.43 they ran as root, with the vault's password in their environment.

The unit tests stand in for Chrome and need only the package's requirements. TestChromeInTheImage starts the real Chrome as the email
service does and prints a page to PDF, and renders a page from a local HTTP server as a document is rendered; it runs only where the
image's chromedriver, its Chrome and their user are
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Lock
from unittest import mock

from selenium.common.exceptions import WebDriverException
from selenium.webdriver.common import driver_finder

from jaaql.email import email_manager_service
from jaaql.email.email_manager_service import DrivenChrome, PATH__image_chromedriver, ATTR__finished_request_success, TIMEOUT__attachment_render, \
    USER__chrome

DOCUMENT_ID = "b47dc954-d608-4e1b-8a8c-d8b754ee554b"
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJ0aGUiOiJyZXF1ZXN0ZXIncyBzZXNzaW9uIn0.c2lnbmVk"


DOCKERFILE = os.path.join(os.path.dirname(__file__), "..", "..", "docker", "Dockerfile")


def driven_chrome():
    # A DrivenChrome without the threads its constructor starts: initialize_chrome_driver needs only these
    chrome = DrivenChrome.__new__(DrivenChrome)
    chrome.is_deployed = True
    chrome.page_load_timeout = 20
    chrome.render_timeout = 60
    return chrome


class RecordingDriver:
    """Chrome's driver, recording the DevTools commands it is sent"""

    def __init__(self):
        self.commands = []

    def execute_cdp_cmd(self, command, parameters):
        self.commands.append((command, parameters))
        return {"identifier": "7"} if command == "Page.addScriptToEvaluateOnNewDocument" else {}


class TestThePageAndItsSession(unittest.TestCase):

    def test_the_address_holds_the_parameters_and_the_document_s_id_and_never_a_token(self):
        address = DrivenChrome.page_address("https://lesbij.example/week$administratie.html", {
            "week": 3, "school": "De Zon & Maan", "@validity": "2026-12-01T00:00", "a&oauth_token=x": "y", "oauth_token": TOKEN,
            "BS_document_id": "another document"}, DOCUMENT_ID)
        self.assertEqual("https://lesbij.example/week$administratie.html?week=3&school=De%20Zon%20%26%20Maan&@validity=2026-12-01T00%3A00"
                         "&a%26oauth_token%3Dx=y&BS_document_id=" + DOCUMENT_ID, address)
        self.assertEqual([("week", "3"), ("school", "De Zon & Maan"), ("@validity", "2026-12-01T00:00"), ("a&oauth_token=x", "y"),
                          ("BS_document_id", DOCUMENT_ID)], urllib.parse.parse_qsl(urllib.parse.urlsplit(address).query))
        self.assertNotIn(TOKEN, address)
        self.assertEqual("https://x.example/p.html?BS_document_id=" + DOCUMENT_ID, DrivenChrome.page_address("https://x.example/p.html", None,
                                                                                                             DOCUMENT_ID))

    def given(self, url, is_deployed=True):
        chrome = DrivenChrome.__new__(DrivenChrome)
        chrome.driver = RecordingDriver()
        chrome.is_deployed = is_deployed
        return chrome.give_session(url, TOKEN), chrome.driver.commands

    def test_the_session_is_the_page_s_cookie_and_baton_s_signed_in_flag(self):
        identifier, commands = self.given("https://lesbij.example/week$administratie.html")
        self.assertEqual("7", identifier)
        self.assertEqual([("Network.setCookie", {"name": "jaaql_auth", "value": TOKEN, "url": "https://lesbij.example/", "path": "/api",
                                                 "httpOnly": True, "secure": True, "sameSite": "Lax"}),
                          ("Page.addScriptToEvaluateOnNewDocument",
                           {"source": "try { localStorage.setItem(\"JAAQL__IS_PUBLIC\", 'false'); } catch (e) { }"})], commands)
        _, commands = self.given("http://localhost:8080/report.html")
        self.assertEqual(("http://localhost:8080/", False), (commands[0][1]["url"], commands[0][1]["secure"]))
        # JAAQL without its container (the debugging server, which has no /api) sets its cookie on /, as this one
        _, commands = self.given("http://localhost:6060/report.html", is_deployed=False)
        self.assertEqual("/", commands[0][1]["path"])

    def test_a_page_that_can_hold_no_cookie_gets_no_session(self):
        for url in ("file:///JAAQL-middleware-python/www/report.html", "data:text/html,<p>x</p>"):
            with self.subTest(url=url):
                self.assertEqual((None, []), self.given(url))

    def test_the_session_is_taken_back_after_the_render(self):
        chrome = DrivenChrome.__new__(DrivenChrome)
        chrome.driver = RecordingDriver()
        chrome.take_session_back("7")
        self.assertEqual([("Network.clearBrowserCookies", {}), ("Page.removeScriptToEvaluateOnNewDocument", {"identifier": "7"})],
                         chrome.driver.commands)

    def test_the_log_names_a_document_by_a_tag_never_by_its_id(self):
        tag = DrivenChrome.logged_as(DOCUMENT_ID)
        self.assertRegex(tag, r"^document [0-9a-f]{12}$")
        self.assertNotIn(DOCUMENT_ID[:8], tag)
        self.assertEqual(tag, DrivenChrome.logged_as(DOCUMENT_ID))


class Stop(BaseException):
    """Ends the render loop, which otherwise runs for ever"""


class TestTheRenderLoop(unittest.TestCase):
    """
    A document asked for in a session signed out since is not rendered, and one whose session is signed out while it renders is given up at
    its first timeout, without the retries and the Chrome restart a timeout otherwise gets: its page could only ask for a sign-in, and the
    one Chrome would be held up for minutes, every other render waiting behind it. Any other timeout is tried again as before
    """

    def run_loop(self, renders, ended, parameters=None, seen=None):
        # The render loop over one queued document: renders, what each call of chrome_page_to_pdf does; ended, what each question whether
        # the session was signed out answers; parameters, the row's (as decrypted). Returns what it did: the renders, the statements, the
        # restarts; seen, when given, takes what each fetch was given and each pause
        row = {"url": "report.html", "base_url": "https://lesbij.example", "render_as": "pdf", "document_id": DOCUMENT_ID,
               "parameters": parameters, "create_file": True, "oauth_token": TOKEN}
        done, statements, restarts, asked = [], [], [], list(ended)
        seen = seen if seen is not None else {}
        seen.update(fetched=[], paused=[])
        chrome = DrivenChrome.__new__(DrivenChrome)
        chrome.db_interface = None
        chrome.db_key = b"unused"
        chrome.is_deployed = True
        loops = []

        def fetch(*args, **kwargs):
            seen["fetched"].append(args[2] if len(args) > 2 else None)
            loops.append(1)
            if len(loops) > 20:
                raise Stop()
            if any(statement.startswith("UPDATE") for statement in statements):
                raise Stop()
            return dict(row)

        def render(url, token, parameters, document_id):
            outcome = renders[len(done)]
            done.append(url)
            if isinstance(outcome, Exception):
                raise outcome
            return "report.pdf", b"%PDF-1.7"

        with mock.patch.object(email_manager_service, "execute_supplied_statement_singleton", side_effect=fetch), \
                mock.patch.object(email_manager_service, "execute_supplied_statement",
                                  side_effect=lambda conn, query, *args, **kwargs: statements.append(query)), \
                mock.patch.object(DrivenChrome, "chrome_page_to_pdf", side_effect=render, autospec=False), \
                mock.patch.object(DrivenChrome, "session_ended", side_effect=lambda token: asked.pop(0) if asked else False), \
                mock.patch.object(DrivenChrome, "restart_chrome", side_effect=lambda reason: restarts.append(reason)), \
                mock.patch.object(email_manager_service.time, "sleep", side_effect=lambda seconds: seen["paused"].append(seconds)), \
                mock.patch("builtins.print"):
            with self.assertRaises(Stop):
                chrome.render_document_requests()
        return done, statements, restarts

    def test_a_document_of_a_session_signed_out_since_is_not_rendered(self):
        done, statements, restarts = self.run_loop([], [True])
        self.assertEqual(([], [], [email_manager_service.QUERY__mark_rendered_document_completed_with_error]), (done, restarts, statements))

    def test_one_signed_out_while_it_renders_is_given_up_at_its_first_timeout(self):
        done, statements, restarts = self.run_loop([Exception("Render timeout after 60.0s (limit: 60.0s)")], [False, True])
        self.assertEqual((1, [], [email_manager_service.QUERY__mark_rendered_document_completed_with_error]), (len(done), restarts, statements))

    def test_any_other_timeout_is_tried_again_and_chrome_restarted_as_before(self):
        timeout = Exception("Render timeout after 60.0s (limit: 60.0s)")
        done, statements, restarts = self.run_loop([timeout, timeout, timeout], [False] * 6)
        self.assertEqual(3, len(done))
        self.assertEqual(1, len(restarts))
        self.assertEqual([email_manager_service.QUERY__mark_rendered_document_completed_with_error], statements)

    def test_parameters_that_are_no_object_are_given_up_at_once(self):
        # Asked for before POST /documents refused them (5.3.41): until then tried three times with growing pauses, the queue held for up to
        # 30 s by one request
        for parameters in ["[1, 2]", "\"a string\"", "3"]:
            with self.subTest(parameters=parameters):
                seen = {}
                done, statements, restarts = self.run_loop([], [False] * 4, parameters=parameters, seen=seen)
                self.assertEqual(([], [], [email_manager_service.QUERY__mark_rendered_document_completed_with_error]), (done, restarts, statements))
                self.assertEqual([], seen["paused"])

    def test_a_document_that_failed_is_tried_again_behind_every_other_and_without_a_pause(self):
        # Until 5.3.41 it was tried again at once, a pause after each failure, so that one page that never finishes held every other render up
        # for three timeouts: now each attempt holds the queue for one render at most, and the next goes behind every other document waiting
        seen = {}
        failure = Exception("Chrome lost its tab")
        done, statements, restarts = self.run_loop([failure, None], [False] * 4, seen=seen)
        self.assertEqual(2, len(done))
        self.assertEqual([{"deferred": ""}, {"deferred": DOCUMENT_ID}], seen["fetched"][:2])
        self.assertEqual([], seen["paused"])
        self.assertEqual([email_manager_service.QUERY__mark_rendered_document_completed], statements)

    def test_a_rendered_document_is_kept_in_its_row_a_file_or_not(self):
        done, statements, restarts = self.run_loop([None], [False])
        self.assertEqual([email_manager_service.QUERY__mark_rendered_document_completed], statements)


class TestChromeDriverService(unittest.TestCase):
    def service_started_with(self, image_driver_exists):
        real_exists = os.path.exists
        exists = lambda path: image_driver_exists if path == PATH__image_chromedriver else real_exists(path)
        with mock.patch.object(email_manager_service.webdriver, "Chrome") as chrome, mock.patch("os.path.exists", exists):
            driven_chrome().initialize_chrome_driver()
        return chrome.call_args.kwargs["service"]

    def test_in_the_image_its_driver_is_named(self):
        self.assertEqual(self.service_started_with(image_driver_exists=True).path, PATH__image_chromedriver)

    def test_outside_the_image_selenium_manager_finds_the_driver(self):
        self.assertFalse(self.service_started_with(image_driver_exists=False).path)

    def test_in_the_image_it_runs_as_its_own_user_without_the_service_s_environment(self):
        with mock.patch.dict(os.environ, {"JAAQL_VAULT_PASSWORD": "the vault's", "TZ": "Europe/Amsterdam"}):
            service = self.service_started_with(image_driver_exists=True)
        self.assertEqual({"user": USER__chrome, "group": USER__chrome, "extra_groups": []}, service.popen_kw)
        self.assertEqual(("Europe/Amsterdam", False), (service.env["TZ"], "JAAQL_VAULT_PASSWORD" in service.env))
        # Outside it there is no such user
        service = self.service_started_with(image_driver_exists=False)
        self.assertEqual(({}, True), (service.popen_kw, service.env is os.environ))

    @unittest.skipUnless(os.path.isfile(DOCKERFILE), "needs docker/Dockerfile")
    def test_the_image_makes_that_user(self):
        with open(DOCKERFILE, encoding="utf-8") as f:
            self.assertRegex(f.read(), r"(?m)^RUN useradd --system [^\n]* " + USER__chrome + "$")


def processes_under(pid):
    # The process and everything it started, from /proc: {pid: its command's name}
    parents = {}
    for entry in filter(str.isdigit, os.listdir("/proc")):
        try:
            with open("/proc/%s/stat" % entry) as f:
                name, rest = f.read().split("(", 1)[1].rsplit(")", 1)
        except OSError:
            continue
        parents[int(entry)] = (int(rest.split()[1]), name)
    found = {pid: parents[pid][1]}
    while True:
        more = {child: name for child, (parent, name) in parents.items() if parent in found and child not in found}
        if not more:
            return found
        found.update(more)


@unittest.skipUnless(os.path.exists(PATH__image_chromedriver) and shutil.which("google-chrome") and os.path.isdir(os.path.expanduser("~" + USER__chrome)),
                     "runs where the image's chromedriver, its Chrome and their user are")
class TestChromeInTheImage(unittest.TestCase):
    def test_chromedriver_and_chrome_are_no_root_processes_and_read_no_file_of_root_s(self):
        import pwd
        chrome = driven_chrome()
        with mock.patch.dict(os.environ, {"JAAQL_VAULT_PASSWORD": "the vault's"}), tempfile.NamedTemporaryFile("w", suffix=".txt") as secret:
            secret.write("root's own")
            secret.flush()
            chrome.initialize_chrome_driver()
            try:
                running = processes_under(chrome.driver.service.process.pid)
                self.assertTrue({"chromedriver", "chrome"} <= set(running.values()), running)
                uid = str(pwd.getpwnam(USER__chrome).pw_uid)
                for pid, name in running.items():
                    with self.subTest(name=name):
                        with open("/proc/%d/status" % pid) as f:
                            self.assertEqual([uid] * 4, next(line for line in f if line.startswith("Uid:")).split()[1:])
                # A process's environment is its own user's to read, not root's in a container
                environment = subprocess.run(["cat", "/proc/%d/environ" % chrome.driver.service.process.pid], user=USER__chrome,
                                             group=USER__chrome, capture_output=True, check=True).stdout
                self.assertIn(b"HOME=/var/lib/jaaql-chrome", environment)
                self.assertNotIn(b"JAAQL_VAULT_PASSWORD", environment)
                try:
                    chrome.driver.get("file://" + secret.name)
                except WebDriverException:
                    pass
                self.assertNotIn("root's own", chrome.driver.page_source)
            finally:
                chrome.driver.quit()

    def test_chrome_starts_without_selenium_manager_and_prints_a_pdf(self):
        chrome = driven_chrome()
        with mock.patch.object(driver_finder.SeleniumManager, "binary_paths", side_effect=AssertionError("Selenium Manager ran")):
            chrome.initialize_chrome_driver()
        try:
            chrome.driver.get("data:text/html,<p>JAAQL</p>")
            pdf = chrome.driver.execute_cdp_cmd("Page.printToPDF", {"printBackground": True})
            self.assertTrue(pdf["data"].startswith("JVBERi0"))  # base64 of %PDF-
        finally:
            chrome.driver.quit()

    def test_a_document_s_page_is_rendered_in_the_session_given_as_its_cookie_and_the_token_is_in_no_address(self):
        # A page as BATON's runtime would read it: its first script reads the signed-in flag, then it asks JAAQL (/api) for data and marks
        # the body finished. The server records every request: its address, its Cookie and its Referer
        seen = []
        page = ("<!doctype html><html><head><title>report</title><script>window.flag = localStorage.getItem('JAAQL__IS_PUBLIC');</script></head>"
                "<body><p>Report</p><script>fetch('/api/whoami?flag=' + window.flag).then(r => r.text()).then(t => {"
                "document.querySelector('p').textContent = t; document.body.setAttribute('%s', 'pupil-report'); });</script></body></html>"
                % ATTR__finished_request_success)

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append({"path": self.path, "cookie": self.headers.get("Cookie"), "referer": self.headers.get("Referer")})
                body = (page if self.path.startswith("/report.html") else json.dumps({"cookie": self.headers.get("Cookie")})).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html" if self.path.startswith("/report.html") else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        chrome = driven_chrome()
        chrome.chrome_lock = Lock()
        chrome.last_progress_log = None
        chrome.render_timeout = TIMEOUT__attachment_render / 1000
        chrome.pdf_generation_timeout = 60
        chrome.a4_params = {"printBackground": True}
        chrome.initialize_chrome_driver()
        try:
            url = "http://127.0.0.1:%d/report.html" % server.server_address[1]
            filename, pdf = chrome.chrome_page_to_pdf(url, TOKEN, {"pupil": 7, "oauth_token": "a caller's"}, DOCUMENT_ID)
            self.assertEqual(("pupil-report.pdf", b"%PDF-"), (filename, pdf[:5]))
            self.assertEqual(["/report.html?pupil=7&BS_document_id=" + DOCUMENT_ID, "/api/whoami?flag=false"],
                             [request["path"] for request in seen if request["path"] != "/favicon.ico"])
            report, whoami = seen[0], next(request for request in seen if request["path"].startswith("/api/"))
            # The cookie goes to JAAQL's /api only, and the session's token is in no address and no Referer
            self.assertEqual("jaaql_auth=" + TOKEN, whoami["cookie"])
            self.assertIsNone(report["cookie"])
            self.assertEqual(url + "?pupil=7&BS_document_id=" + DOCUMENT_ID, whoami["referer"])
            for request in seen:
                self.assertNotIn(TOKEN, request["path"] + str(request["referer"]))
            # Taken back once the render is over
            self.assertEqual([], chrome.driver.execute_cdp_cmd("Network.getAllCookies", {})["cookies"])
            # The next render in that Chrome has no session of the last one
            seen.clear()
            chrome.chrome_page_to_pdf(url, None, {}, DOCUMENT_ID)
            self.assertIsNone(next(request for request in seen if request["path"].startswith("/api/"))["cookie"])
        finally:
            chrome.driver.quit()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
