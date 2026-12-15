"""
The container's two access logs, nginx's access.log and gunicorn_access.log, write the requests whose address carries a key, a token, a
person's e-mail address or a rendered document's id in its query string without that query string, in the request line and in the Referer
field, and every other line exactly as before. The addresses: Keycloak's sign-in pages and e-mail action links (.../login-actions/...,
whose action-token?key= is a JWT holding the person's Keycloak id and, for a verify-e-mail link, their e-mail address), its end-session
request (.../protocol/openid-connect/logout, with the person's ID token as id_token_hint), JAAQL's /oidc/logout (a caller's id_token_hint),
Keycloak's admin API (.../admin/realms/..., whose user lookup takes the e-mail address as ?username=), JAAQL's /documents and
/rendered_documents (document_id), JAAQL's /exchange-auth-code (response, the identity server's signed sign-in response) and
/oidc/post-logout (state, a JWT), and any address whose query string has oauth_token= or BS_document_id=: the page JAAQL's own browser
renders a document from, which every request of that page names in its Referer, and whose address held the requester's session token up to
JAAQL 5.3.39. Method, path, protocol, status, size, timing and every other field stay.

nginx: docker/nginx_access_log.sh, which the entrypoint runs on every boot, writes the maps to /etc/nginx/conf.d/jaaql-access-log.conf and
changes nginx.conf's log_format main once. gunicorn: docker/gunicorn_config.py's logger_class, with the entrypoint's --access-logformat.

    python -m unittest jaaql.test.test_access_log

TestGunicornAccessLog needs only the package's requirements (gunicorn among them). TestNginxAccessLog runs a real nginx with a copy of the
image's /etc/nginx/nginx.conf and needs JAAQL_TEST_NGINX set to an nginx binary, run as root (the JAAQL image has both), as test_web_config's
nginx tests do
"""
import datetime
import importlib.util
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest

from gunicorn.config import Config
from gunicorn.glogging import Logger

REPOSITORY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
GUNICORN_CONFIG = os.path.join(REPOSITORY, "docker", "gunicorn_config.py")
ACCESS_LOG_SCRIPT = os.path.join(REPOSITORY, "docker", "nginx_access_log.sh")
# The image moves docker/entrypoint.sh to /entrypoint.sh
ENTRYPOINT = next((p for p in (os.path.join(REPOSITORY, "docker", "entrypoint.sh"), "/entrypoint.sh") if os.path.isfile(p)), None)
ENVIRON__nginx = "JAAQL_TEST_NGINX"
IMAGE_NGINX_CONF = "/etc/nginx/nginx.conf"

KEY = "eyJhbGciOiJIUzUxMiJ9.eyJzdWIiOiJ2ZnYtdGVzdC1pZCIsImVtbCI6InZmdi5rZXlAZXhhbXBsZS50ZXN0In0.c2lnbmF0dXJl"
HINT = "eyJhbGciOiJSUzI1NiJ9.eyJlbWFpbCI6InZmdi5oaW50QGV4YW1wbGUudGVzdCJ9.aGludA"
ADDRESS = "vfv.lookup%40example.test"
DOCUMENT_ID = "b47dc954-d608-4e1b-8a8c-d8b754ee554b"
SESSION_TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJhY2NvdW50X2lkIjoic3BlX3Rlc3QifQ.c2Vzc2lvbg"
SIGN_IN_RESPONSE = "eyJhbGciOiJSUzI1NiJ9.eyJzaWQiOiJ2ZnYtc2lnbi1pbi1zaWQifQ.cmVzcG9uc2U"
LOGOUT_STATE = "eyJhbGciOiJIUzI1NiJ9.eyJzdGF0ZSI6InZmdi1sb2dvdXQifQ.c3RhdGU"
# (request line, request line as logged): a private address loses its query string, whatever it holds; any other keeps it
REQUESTS = [
    ("GET /realms/R/login-actions/action-token?key=%s&client_id=account&tab_id=t1 HTTP/1.1" % KEY,
     "GET /realms/R/login-actions/action-token HTTP/1.1"),
    ("GET /realms/R/login-actions/action-token?key=%s HTTP/1.0" % KEY, "GET /realms/R/login-actions/action-token HTTP/1.0"),
    ("GET /realms/R/login-actions/reset-credentials?key=%s&client_id=c HTTP/1.1" % KEY,
     "GET /realms/R/login-actions/reset-credentials HTTP/1.1"),
    ("POST /realms/R/login-actions/authenticate?session_code=s1&execution=e1&client_id=c&tab_id=t1 HTTP/1.1",
     "POST /realms/R/login-actions/authenticate HTTP/1.1"),
    ("GET /realms/R/protocol/openid-connect/logout?post_logout_redirect_uri=x&id_token_hint=%s HTTP/1.1" % HINT,
     "GET /realms/R/protocol/openid-connect/logout HTTP/1.1"),
    ("GET /api/oidc/logout?application=a&provider=p&tenant=default&id_token_hint=%s HTTP/1.1" % HINT, "GET /api/oidc/logout HTTP/1.1"),
    ("GET /admin/realms/R/users?username=%s&exact=true HTTP/1.1" % ADDRESS, "GET /admin/realms/R/users HTTP/1.1"),
    ("GET /realms/R/login-actions/action-token HTTP/1.1", "GET /realms/R/login-actions/action-token HTTP/1.1"),
    ("GET /realms/R/protocol/openid-connect/auth?client_id=c&request_uri=urn%3Aietf%3Aparams HTTP/1.1",
     "GET /realms/R/protocol/openid-connect/auth?client_id=c&request_uri=urn%3Aietf%3Aparams HTTP/1.1"),
    ("GET /realms/R/protocol/openid-connect/logout/logout-confirm?x=1 HTTP/1.1",
     "GET /realms/R/protocol/openid-connect/logout/logout-confirm HTTP/1.1"),
    ("GET /api/documents?document_id=%s HTTP/1.1" % DOCUMENT_ID, "GET /api/documents HTTP/1.1"),
    ("HEAD /api/rendered_documents?document_id=%s&as_attachment=true HTTP/1.1" % DOCUMENT_ID, "HEAD /api/rendered_documents HTTP/1.1"),
    ("GET /week$administratie.html?week=3&school=5&oauth_token=%s&BS_document_id=%s HTTP/1.1" % (SESSION_TOKEN, DOCUMENT_ID),
     "GET /week$administratie.html HTTP/1.1"),
    ("GET /report.html?pupil=7&BS_document_id=%s HTTP/1.1" % DOCUMENT_ID, "GET /report.html HTTP/1.1"),
    ("GET /report.html?BS_document_id=%s HTTP/1.1" % DOCUMENT_ID, "GET /report.html HTTP/1.1"),
    ("GET /report.html?oauth_token=%s HTTP/1.1" % SESSION_TOKEN, "GET /report.html HTTP/1.1"),
    ("GET /api/documents HTTP/1.1", "GET /api/documents HTTP/1.1"),
    ("GET /documents.html?page=2 HTTP/1.1", "GET /documents.html?page=2 HTTP/1.1"),
    ("GET /my_documents?x=1 HTTP/1.1", "GET /my_documents?x=1 HTTP/1.1"),
    ("GET /index.html?not_oauth_token=1&xBS_document_id=2 HTTP/1.1", "GET /index.html?not_oauth_token=1&xBS_document_id=2 HTTP/1.1"),
    ("GET /api/exchange-auth-code?response=%s HTTP/1.1" % SIGN_IN_RESPONSE, "GET /api/exchange-auth-code HTTP/1.1"),
    ("GET /api/oidc/post-logout?state=%s HTTP/1.1" % LOGOUT_STATE, "GET /api/oidc/post-logout HTTP/1.1"),
    ("GET /api/oidc-redirect-url?application=a&tenant=default HTTP/1.1", "GET /api/oidc-redirect-url?application=a&tenant=default HTTP/1.1"),
    ("GET /index.html?a=1&b=2 HTTP/1.1", "GET /index.html?a=1&b=2 HTTP/1.1"),
]
# (Referer sent, Referer as logged; None = no Referer header)
REFERERS = [
    ("https://lesbij.example/week$administratie.html?week=3&oauth_token=%s&BS_document_id=%s" % (SESSION_TOKEN, DOCUMENT_ID),
     "https://lesbij.example/week$administratie.html"),
    ("https://lesbij.example/report.html?pupil=7&BS_document_id=%s" % DOCUMENT_ID, "https://lesbij.example/report.html"),
    ("https://lesbij.example/api/rendered_documents?document_id=%s" % DOCUMENT_ID, "https://lesbij.example/api/rendered_documents"),
    ("http://app.test/realms/R/login-actions/action-token?key=%s&client_id=c" % KEY, "http://app.test/realms/R/login-actions/action-token"),
    ("https://identity.test/realms/R/protocol/openid-connect/logout?client_id=c&state=s1",
     "https://identity.test/realms/R/protocol/openid-connect/logout"),
    ("http://app.test/realms/R/login-actions/required-action#x", "http://app.test/realms/R/login-actions/required-action"),
    ("http://app.test/realms/R/login-actions/required-action", "http://app.test/realms/R/login-actions/required-action"),
    ("https://lesbij.example/api/oidc/post-logout?state=%s" % LOGOUT_STATE, "https://lesbij.example/api/oidc/post-logout"),
    ("http://app.test/pupils.html?id=7", "http://app.test/pupils.html?id=7"),
    (None, "-"),
]
SECRETS = (KEY, HINT, ADDRESS, "vfv.lookup@example.test", DOCUMENT_ID, SESSION_TOKEN, SIGN_IN_RESPONSE, LOGOUT_STATE)
# The Referers written as they were sent
REFERERS_AS_EVER = [(sent, logged) for sent, logged in REFERERS if (sent or "-") == logged]


def entrypoint_access_log_format():
    with open(ENTRYPOINT, encoding="utf-8") as f:
        return re.search(r"--access-logformat '([^']+)'", f.read()).group(1)


def load_gunicorn_config():
    spec = importlib.util.spec_from_file_location("jaaql_test_gunicorn_config", GUNICORN_CONFIG)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Response:
    def __init__(self, status="302 FOUND", sent=64):
        self.status, self.sent, self.headers = status, sent, [("Content-Type", "text/html")]


class Request:
    def __init__(self, headers):
        self.headers = headers


class TestGunicornAccessLog(unittest.TestCase):
    """docker/gunicorn_config.py's logger_class writing gunicorn_access.log in the entrypoint's --access-logformat"""

    @classmethod
    def setUpClass(cls):
        if ENTRYPOINT is None:
            raise unittest.SkipTest("neither docker/entrypoint.sh nor /entrypoint.sh is here")
        cls.config = load_gunicorn_config()
        cls.access_log_format = entrypoint_access_log_format()

    def log_line(self, logger_class, request_line, referer=None):
        # The line logger_class writes for request_line (as nginx proxies it: /api/ taken off, HTTP/1.0) with the Referer given
        method, raw_uri, protocol = request_line.split(" ")
        path, _, query = raw_uri.partition("?")
        environ = {"REQUEST_METHOD": method, "RAW_URI": raw_uri, "SERVER_PROTOCOL": protocol, "PATH_INFO": path, "QUERY_STRING": query,
                   "REMOTE_ADDR": ""}
        headers = [("HOST", "app.test")]
        if referer is not None:
            environ["HTTP_REFERER"] = referer
            headers.append(("REFERER", referer))
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "gunicorn_access.log")
            cfg = Config()
            cfg.set("accesslog", path)
            cfg.set("access_log_format", self.access_log_format)
            logger = logger_class(cfg)
            logger.access(Response(), Request(headers), environ, datetime.timedelta(milliseconds=3))
            for handler in logger.access_log.handlers:
                handler.close()
            with open(path, encoding="utf-8") as f:
                return f.read().rstrip("\n")

    def test_gunicorn_takes_the_config_s_logger_class(self):
        cfg = Config()
        cfg.set("logger_class", self.config.logger_class)
        self.assertIs(cfg.logger_class, self.config.AccessLogger)
        self.assertTrue(issubclass(self.config.AccessLogger, Logger))

    def test_a_private_address_is_written_without_its_query_string(self):
        for sent, logged in REQUESTS:
            upstream = sent.replace(" /api/", " /", 1)
            with self.subTest(request=upstream[:60]):
                line = self.log_line(self.config.AccessLogger, upstream)
                self.assertIn('"%s"' % logged.replace(" /api/", " /", 1), line)
                self.assertTrue(line.endswith('" 302 64 "-" "3ms"'), line)
                for secret in SECRETS:
                    self.assertNotIn(secret, line)

    def test_jaaql_s_sign_out_route_keeps_its_path_status_size_and_timing(self):
        line = self.log_line(self.config.AccessLogger, "GET /oidc/logout?application=a&id_token_hint=%s HTTP/1.0" % HINT)
        self.assertTrue(line.endswith(' "GET /oidc/logout HTTP/1.0" 302 64 "-" "3ms"'), line)

    def test_a_referer_naming_a_private_address_is_written_without_its_query_string(self):
        for sent, logged in REFERERS:
            with self.subTest(referer=sent and sent[:60]):
                line = self.log_line(self.config.AccessLogger, "GET /oidc-redirect-url?application=a HTTP/1.0", referer=sent)
                self.assertTrue(line.endswith('"GET /oidc-redirect-url?application=a HTTP/1.0" 302 64 "%s" "3ms"' % logged), line)

    def test_every_other_line_is_gunicorn_s_own(self):
        # But for the time, which each line takes when it is written: two lines a moment apart may straddle a second
        def timeless(line):
            return re.sub(r"\[[^\]]+\]", "[]", line)

        self.assertEqual(3, len(REFERERS_AS_EVER))
        for sent, logged in REQUESTS + [("GET /signed-in-account HTTP/1.1", None)]:
            upstream = sent.replace(" /api/", " /", 1)
            for referer, _ in REFERERS_AS_EVER:
                if logged is not None and logged.replace(" /api/", " /", 1) != upstream:
                    continue
                with self.subTest(request=upstream[:60], referer=referer):
                    self.assertEqual(timeless(self.log_line(self.config.AccessLogger, upstream, referer)),
                                     timeless(self.log_line(Logger, upstream, referer)))


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class TestNginxAccessLog(unittest.TestCase):
    """docker/nginx_access_log.sh on a copy of the image's nginx.conf, then a real nginx answering the requests above"""

    @classmethod
    def setUpClass(cls):
        cls.nginx = os.environ.get(ENVIRON__nginx)
        if not cls.nginx:
            raise unittest.SkipTest(ENVIRON__nginx + " is not set")
        if not os.path.isfile(IMAGE_NGINX_CONF):
            raise unittest.SkipTest("no " + IMAGE_NGINX_CONF)

    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.directory, True)
        os.makedirs(os.path.join(self.directory, "conf.d"))
        with open(IMAGE_NGINX_CONF, encoding="utf-8") as f:
            stock = f.read()
        self.assertIn('"$request"', stock)
        self.assertIn('"$http_referer"', stock)
        self.conf = os.path.join(self.directory, "nginx.conf")
        with open(self.conf, "w", encoding="utf-8") as f:
            f.write(self.with_test_paths(stock))
        self.port = free_port()
        with open(os.path.join(self.directory, "conf.d", "site.conf"), "w", encoding="utf-8") as f:
            f.write("server {\n    listen 127.0.0.1:%d;\n    location / {\n        return 200 \"ok\\n\";\n    }\n}\n" % self.port)

    def run_script(self):
        done = subprocess.run(["sh", ACCESS_LOG_SCRIPT, self.conf, os.path.join(self.directory, "conf.d", "jaaql-access-log.conf")],
                              capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def serve(self):
        # Sends every request of REQUESTS with every Referer of REFERERS to a real nginx; returns the access log's lines
        test = subprocess.run([self.nginx, "-t", "-p", self.directory, "-c", self.conf], capture_output=True, text=True)
        self.assertEqual(test.returncode, 0, test.stderr)
        server = subprocess.Popen([self.nginx, "-p", self.directory, "-c", self.conf, "-g", "daemon off;"],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(100):
                try:
                    socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                    break
                except OSError:
                    time.sleep(0.05)
            for sent, _ in REQUESTS:
                for referer, _ in REFERERS:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=5) as s:
                        s.sendall((sent + "\r\nHost: app.test\r\n" + ("Referer: %s\r\n" % referer if referer else "") +
                                   "Connection: close\r\n\r\n").encode("ascii"))
                        while s.recv(65536):
                            pass
        finally:
            server.terminate()
            server.wait(10)
        with open(os.path.join(self.directory, "access.log"), encoding="utf-8") as f:
            return f.read().splitlines()

    @staticmethod
    def fields(line):
        # The access log line as (request line, status, size, Referer), the main format's fields after the time
        match = re.match(r'^\S+ - \S+ \[[^\]]+\] "(.*)" (\d+) (\d+) "(.*)" "(.*)" "(.*)"$', line)
        return match.groups()[:4] if match else line

    def test_twice_changes_nginx_conf_once_and_writes_the_maps(self):
        self.assertEqual(self.run_script(), "")
        with open(self.conf, encoding="utf-8") as f:
            once = f.read()
        self.assertEqual(self.run_script(), "")
        with open(self.conf, encoding="utf-8") as f:
            twice = f.read()
        self.assertEqual(twice, once)
        self.assertEqual(once.count('"$jaaql_access_log_request"'), 1)
        self.assertEqual(once.count('"$jaaql_access_log_referer"'), 1)
        self.assertNotIn('"$request"', once)
        self.assertNotIn('"$http_referer"', once)
        # Nothing else in nginx.conf changed
        with open(IMAGE_NGINX_CONF, encoding="utf-8") as f:
            stock = f.read()
        self.assertEqual(once.replace('"$jaaql_access_log_request"', '"$request"').replace('"$jaaql_access_log_referer"', '"$http_referer"'),
                         self.with_test_paths(stock))

    def with_test_paths(self, stock):
        # The image's nginx.conf with only its paths changed: the conf.d it includes, the logs and the pid file go into the test's directory
        conf = re.sub(r"include\s+/etc/nginx/conf\.d/\*\.conf;", "include %s/conf.d/*.conf;" % self.directory, stock)
        conf = re.sub(r"access_log\s+/var/log/nginx/access\.log\s+main;", "access_log %s/access.log main;" % self.directory, conf)
        conf = re.sub(r"error_log\s+/var/log/nginx/error\.log", "error_log %s/error.log" % self.directory, conf)
        return re.sub(r"pid\s+/run/nginx\.pid;", "pid %s/nginx.pid;" % self.directory, conf)

    def test_a_config_without_the_fields_is_left_alone_and_says_so(self):
        with open(self.conf, "w", encoding="utf-8") as f:
            f.write("events {}\nhttp {\n    log_format custom '$remote_addr $request_uri';\n}\n")
        out = self.run_script()
        self.assertIn("nginx.conf has no log_format logging \"$request\"", out)
        self.assertIn("nginx.conf has no log_format logging \"$http_referer\"", out)
        with open(self.conf, encoding="utf-8") as f:
            self.assertEqual(f.read(), "events {}\nhttp {\n    log_format custom '$remote_addr $request_uri';\n}\n")

    def test_private_addresses_lose_their_query_string_and_every_other_line_is_as_before(self):
        before = self.serve()
        os.remove(os.path.join(self.directory, "access.log"))
        self.run_script()
        after = self.serve()
        self.assertEqual(len(before), len(REQUESTS) * len(REFERERS))
        self.assertEqual(len(after), len(before))
        i = 0
        for sent, logged in REQUESTS:
            for referer, referer_logged in REFERERS:
                with self.subTest(request=sent[:60], referer=referer and referer[:60]):
                    request_line, status, size, referer_field = self.fields(after[i])
                    self.assertEqual(request_line, logged)
                    self.assertEqual(referer_field, referer_logged)
                    self.assertEqual((status, size), self.fields(before[i])[1:3])
                    for secret in SECRETS:
                        self.assertNotIn(secret, after[i])
                    if logged == sent and referer_logged == (referer or "-"):
                        # Not one character changed but the time
                        self.assertEqual(re.sub(r"\[[^\]]+\]", "[]", after[i]), re.sub(r"\[[^\]]+\]", "[]", before[i]))
                i += 1


class TestTheEntrypoint(unittest.TestCase):
    def test_the_entrypoint_runs_the_script_on_the_image_s_nginx_conf_and_gunicorn_uses_the_config(self):
        if ENTRYPOINT is None:
            self.skipTest("neither docker/entrypoint.sh nor /entrypoint.sh is here")
        with open(ENTRYPOINT, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("sh $INSTALL_PATH/docker/nginx_access_log.sh /etc/nginx/nginx.conf /etc/nginx/conf.d/jaaql-access-log.conf\n", text)
        self.assertIn("--config /JAAQL-middleware-python/docker/gunicorn_config.py", text)


if __name__ == "__main__":
    unittest.main()
