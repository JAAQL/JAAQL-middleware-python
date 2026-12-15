"""
Who is the box itself is decided once, by the container's nginx, from the address of the connection (docker/nginx_site.sh): 127.0.0.1 or
::1, one of the box's own addresses calling itself, or, on a developer's box (JAAQL_DEV_UNSAFE_POSTGRES=TRUE), Docker's bridge gateway
172.17.0.1. nginx gives JAAQL the verdict in X-JAAQL-Peer from every location that proxies to it, "box" with a key made at every start of
the container (docker/nginx_peer.sh) or "outside", set_web_config adds that line to the application's own locations with what they inherited,
and a request that sends the header itself is refused. JAAQL follows the verdict alone, and only with the key (jaaql/mvc/box_peer.py)
for the bypass keys, /flush-cache, /cron, /build-time, PREVENT_ARBITRARY_QUERIES and a session's address binding, as nginx does for the
password log-in. The site's server and the localhost server carry the same rate limits for every caller but the box itself, whatever Host a
caller sends. These are the rows of the security review before JAAQL 5.3.38 that matter, made tests: Host: localhost and its variants, the
forwarding headers, an application's nginx.config that turns on the real_ip module, the path variants of the password log-in, the bridge
gateway on a box that is not a developer's, and the rate limits. Since 5.3.41 also the rows of the review before 5.3.39 that it left: a
location that passes no verdict (an older JAAQL's, a hand-made one) makes every caller outside instead of the box, a location that inherits
its proxy_set_header lines keeps them beside the verdict, and a location that relays to the box's own nginx is refused.

    python -m unittest jaaql.test.test_box_peer

All but TestNginxDecidesTheBox need only the package's requirements. TestNginxDecidesTheBox runs docker/nginx_site.sh and a real nginx with
a stand-in for JAAQL on its unix socket, and needs JAAQL_TEST_NGINX set to an nginx binary, run as root on Linux (the JAAQL image has both),
as test_web_config's nginx tests do. The loopback's other addresses play the other callers: 127.0.0.2 is a caller from outside, 127.0.0.3
calling 127.0.0.3 is the box calling one of its own addresses
"""
import concurrent.futures
import http.server
import json
import os
import re
import shutil
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from jaaql.constants import KEY__ip_address, KEY__username, KEY__remember_me, KEY__password, USERNAME__anonymous, JWT_PURPOSE__oauth
from jaaql.mvc.exception_queries import KEY__account_id
from jaaql.documentation.documentation_internal import DOCUMENTATION__flush_cache, DOCUMENTATION__cron, \
    DOCUMENTATION__last_successful_build_timestamp
from jaaql.openapi.swagger_documentation import SwaggerFlatResponse, RESPONSE__200_ok
from jaaql.exceptions.jaaql_interpretable_handled_errors import UserUnauthorized
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.mvc import box_peer, model
from jaaql.mvc.box_peer import PeerAddress, caller, is_the_box
from jaaql.mvc.model import JAAQLModel, _merge_web_config
from jaaql.test.test_slow_queries import SlowQueryCase, StubModel, SUPER_KEY
from jaaql.utilities import crypt_utils
from monitor.main import HEADER__security_bypass

REPOSITORY = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
SITE_SCRIPT = os.path.join(REPOSITORY, "docker", "nginx_site.sh")
PEER_SCRIPT = os.path.join(REPOSITORY, "docker", "nginx_peer.sh")
# The image moves docker/entrypoint.sh to /entrypoint.sh and leaves the Dockerfile out (Dockerfile.dockerignore)
ENTRYPOINT = next((p for p in (os.path.join(REPOSITORY, "docker", "entrypoint.sh"), "/entrypoint.sh") if os.path.isfile(p)), None)
DOCKERFILE = os.path.join(REPOSITORY, "docker", "Dockerfile")
INSTALL_PATH = "/JAAQL-middleware-python"
SITE = "box.example.test"

# This start's key of nginx's verdict (docker/nginx_peer.sh), as JAAQL reads it from box_peer.FILE__peer_key
KEY = "5eb0c7a1" * 8
VERDICT__box = "box " + KEY
# What nginx sends JAAQL (docker/nginx_site.sh): the verdict and X-Real-IP, the address it names the caller ($remote_addr)
BOX = {"X-JAAQL-Peer": VERDICT__box, "X-Real-IP": "127.0.0.1"}
BOX_OWN_ADDRESS = {"X-JAAQL-Peer": VERDICT__box, "X-Real-IP": "203.0.113.20"}
OUTSIDE = {"X-JAAQL-Peer": "outside", "X-Real-IP": "198.51.100.7"}
# An application's nginx.config with the real_ip module trusting X-Forwarded-For: X-Real-IP says loopback, the verdict does not
OUTSIDE_SAYING_LOOPBACK = {"X-JAAQL-Peer": "outside", "X-Real-IP": "127.0.0.1"}
OUTSIDE_SAYING_BRIDGE = {"X-JAAQL-Peer": "outside", "X-Real-IP": "172.17.0.1"}
# Through an nginx location JAAQL did not write: an address and no verdict, or the verdict a caller sent itself, which names no key
NO_VERDICT_LOOPBACK = {"X-Real-IP": "127.0.0.1"}
FORGED = {"X-JAAQL-Peer": "box", "X-Real-IP": "198.51.100.7"}
FORGED_NO_ADDRESS = {"X-JAAQL-Peer": "box"}


def setUpModule():
    box_peer._key = KEY


def tearDownModule():
    box_peer._key = None

# An application's nginx.config as BATON's nginx pattern writes it for a box (fewer headers), with Sentinel's own ingest location and the
# Keycloak proxy, which does not go to JAAQL
APP_CONFIG = """    charset UTF-8;
    expires 0;

    http2 on;
    gzip off;

    add_header "X-Frame-Options" "DENY";

    root /{{JAAQL_INSTALL_LOCATION}}/www;
    index index.html;
    location / {
        limit_req zone=httplimit burst=120 delay=80;
        limit_req_status 429;
        gzip on;
    }

    location /api/ {
        limit_req zone=jaaqllimit burst=40 delay=30;
        limit_req_status 429;
        proxy_pass http://unix:/{{JAAQL_INSTALL_LOCATION}}/jaaql.sock:/;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Real-IP         $remote_addr;
        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }

    location = /api/sentinel/reporting/error {
        client_max_body_size 16m;
        limit_req zone=httplimit burst=300 nodelay;
        limit_req_status 429;
        proxy_pass http://unix:/{{JAAQL_INSTALL_LOCATION}}/jaaql.sock:/sentinel/reporting/error;
        proxy_set_header Host              $http_host;
        proxy_set_header X-Real-IP         $remote_addr;
    }

    location ^~ /realms/ {
        limit_req zone=httplimit burst=120 delay=80;
        limit_req_status 429;
        proxy_pass https://192.0.2.1;
        proxy_set_header X-Real-IP         $remote_addr;
    }"""
PEER_LINE = "proxy_set_header X-JAAQL-Peer $jaaql_peer;"
# What an application's config might add: the real_ip module trusting every caller's X-Forwarded-For, in the server or in /api/ itself, and
# a verdict of its own
REAL_IP_IN_THE_SERVER = APP_CONFIG.replace("    expires 0;\n", "    expires 0;\n    set_real_ip_from 0.0.0.0/0;\n    set_real_ip_from ::/0;\n"
                                                                "    real_ip_header X-Forwarded-For;\n")
REAL_IP_IN_THE_LOCATION = APP_CONFIG.replace("        limit_req zone=jaaqllimit burst=40 delay=30;\n",
                                             "        set_real_ip_from 0.0.0.0/0;\n        real_ip_header X-Forwarded-For;\n"
                                             "        limit_req zone=jaaqllimit burst=40 delay=30;\n")
A_VERDICT_OF_ITS_OWN = APP_CONFIG.replace("        proxy_set_header X-Forwarded-Proto $scheme;\n",
                                          "        proxy_set_header X-Forwarded-Proto $scheme;\n        proxy_set_header X-JAAQL-Peer box;\n")


def site_config(**environ):
    # The jaaql.conf docker/nginx_site.sh writes with the box's environment given (and nothing else of the caller's)
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "jaaql.conf")
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "INSTALL_PATH": INSTALL_PATH, "SERVER_ADDRESS": SITE, **environ}
        subprocess.run(["sh", SITE_SCRIPT, path], env=env, check=True, capture_output=True)
        with open(path, encoding="utf-8") as f:
            return f.read()


def peer_files(directory):
    # The verdict's map and its key as docker/nginx_peer.sh writes them at a start of the container: (map text, key)
    conf, key = os.path.join(directory, "jaaql-peer.conf"), os.path.join(directory, "run", "peer.key")
    subprocess.run(["sh", PEER_SCRIPT, conf, key], env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")}, check=True, capture_output=True)
    with open(conf, encoding="utf-8") as f, open(key, encoding="utf-8") as k:
        return f.read(), k.read().strip()


def merged(site, app_config=APP_CONFIG, install_path=INSTALL_PATH):
    # The site file set_web_config writes over site with app_config, as on a box
    with mock.patch.dict(os.environ, {"JAAQL_HTTP3": "FALSE"}):
        return "".join(_merge_web_config(site.splitlines(keepends=True), app_config.replace("{{JAAQL_INSTALL_LOCATION}}", install_path)))


def servers(text):
    return [server for server in re.split(r"(?m)^(?=server \{)", text) if server.startswith("server {")]


def blocks(server, opening):
    # The text of each block of server that starts with the line opening, up to its closing brace
    found, at = [], server.find(opening)
    while at >= 0:
        depth, end = 0, at
        for end in range(at, len(server)):
            depth += {"{": 1, "}": -1}.get(server[end], 0)
            if depth == 0 and server[end] == "}":
                break
        found.append(server[at:end + 1])
        at = server.find(opening, end + 1)
    return found


class TestCaller(unittest.TestCase):
    """jaaql/mvc/box_peer.py: the caller's address and whether it is the box itself, from what nginx sends"""

    def test_the_verdict_decides_whatever_address_nginx_names(self):
        for headers, address, box in [(BOX, "127.0.0.1", True), (BOX_OWN_ADDRESS, "203.0.113.20", True), (OUTSIDE, "198.51.100.7", False),
                                      (OUTSIDE_SAYING_LOOPBACK, "127.0.0.1", False), (OUTSIDE_SAYING_BRIDGE, "172.17.0.1", False),
                                      ({"X-JAAQL-Peer": "outside", "X-Real-IP": "::1"}, "::1", False),
                                      ({"X-JAAQL-Peer": "BOX", "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False),
                                      ({"X-JAAQL-Peer": "", "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False),
                                      (FORGED, "198.51.100.7", False), (FORGED_NO_ADDRESS, "127.0.0.1", False),
                                      ({"X-JAAQL-Peer": "box " + "0" * 64, "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False),
                                      ({"X-JAAQL-Peer": VERDICT__box + " ", "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False),
                                      ({"X-JAAQL-Peer": KEY, "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False),
                                      ({"X-JAAQL-Peer": "box \u00e9" + KEY[2:], "X-Real-IP": "127.0.0.1"}, "127.0.0.1", False)]:
            with self.subTest(headers=headers):
                peer = caller(headers, "")
                self.assertEqual((address, box), (peer, is_the_box(peer)))

    def test_an_address_without_a_verdict_is_outside(self):
        for real_ip in ["127.0.0.1", "::1", "172.17.0.1", "localhost", SITE, "127.0.0.1, 10.0.0.1"]:
            with self.subTest(real_ip=real_ip):
                peer = caller({"X-Real-IP": real_ip}, "")
                self.assertFalse(is_the_box(peer))
                self.assertEqual(real_ip.split(",")[0], peer)

    def test_the_unix_socket_without_a_verdict_is_outside(self):
        # Up to 5.3.40 it was the box: a location that passed neither the verdict nor X-Real-IP made every caller the box. JAAQL's own
        # processes send the verdict themselves (TestJAAQLsOwnProcesses)
        for remote_addr in ["", None]:
            with self.subTest(remote_addr=remote_addr):
                peer = caller({}, remote_addr)
                self.assertFalse(is_the_box(peer))
                self.assertEqual("127.0.0.1", peer)
                self.assertTrue(is_the_box(caller({"X-JAAQL-Peer": VERDICT__box}, remote_addr)))

    def test_without_a_key_nobody_is_the_box_by_a_verdict(self):
        # Outside a container, or where the key cannot be read: the debugging server's own machine is still the box without nginx
        with mock.patch.object(box_peer, "_key", None), mock.patch.object(box_peer, "FILE__peer_key", os.path.join(REPOSITORY, "no-such-key")):
            for headers in [BOX, {"X-JAAQL-Peer": "box "}, {"X-JAAQL-Peer": "box"}]:
                self.assertFalse(is_the_box(caller(headers, "")))
            self.assertTrue(is_the_box(caller({}, "127.0.0.1")))

    def test_the_key_is_read_from_its_file_once(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(box_peer, "_key", None):
            path = os.path.join(directory, "peer.key")
            with open(path, "w") as f:
                f.write("ab" * 32 + "\n")
            with mock.patch.object(box_peer, "FILE__peer_key", path):
                self.assertEqual("box " + "ab" * 32, box_peer.box_verdict())
                os.remove(path)
                self.assertTrue(is_the_box(caller({"X-JAAQL-Peer": "box " + "ab" * 32}, "")))

    def test_the_debugging_server_over_tcp_counts_the_loopback_only(self):
        for remote_addr, box in [("127.0.0.1", True), ("::1", True), ("172.17.0.1", False), ("203.0.113.20", False), ("127.0.0.2", False)]:
            with self.subTest(remote_addr=remote_addr):
                peer = caller({}, remote_addr)
                self.assertEqual((remote_addr, box), (peer, is_the_box(peer)))

    def test_a_peer_on_the_network_is_outside_whatever_it_sends(self):
        # The debugging server listens on TCP without nginx: what a peer elsewhere sends counts for nothing
        for headers in [BOX, BOX_OWN_ADDRESS, NO_VERDICT_LOOPBACK, {"X-JAAQL-Peer": "box"}, {"X-Real-IP": "::1"}]:
            for remote_addr in ["203.0.113.20", "172.17.0.1", "2001:db8::20"]:
                with self.subTest(headers=headers, remote_addr=remote_addr):
                    self.assertFalse(is_the_box(caller(headers, remote_addr)))
        # From its own machine a verdict still decides, as through the unix socket
        self.assertFalse(is_the_box(caller(OUTSIDE, "127.0.0.1")))
        self.assertTrue(is_the_box(caller(BOX, "::1")))

    def test_the_address_is_an_ordinary_string_and_what_is_made_from_it_is_not_the_box(self):
        peer = caller(BOX, "")
        self.assertIsInstance(peer, str)
        self.assertEqual('{"ip_address": "127.0.0.1"}', json.dumps({"ip_address": peer}))
        self.assertEqual("127.0.0.1", crypt_utils.jwt_decode(b"k" * 32, crypt_utils.jwt_encode(b"k" * 32, {"ip": peer}, "test"), "test")["ip"])
        for made in [peer[:], peer.split(",")[0], peer + "", str(peer), "127.0.0.1"]:
            self.assertFalse(is_the_box(made), repr(made))


class TestJAAQLsOwnProcesses(unittest.TestCase):
    """
    The migrations manager, the monitor it runs, JAAQL's own migrations and Sentinel at "_" call gunicorn's socket without nginx
    (http+unix://, requests_unixsocket): jaaql/patch.py makes each of their requests there carry the box's verdict with this start's key,
    and no request to anything else
    """

    def headers_sent(self, url, adapter_class):
        import requests
        request = requests.Request("GET", url, headers={"X-JAAQL-Peer": "outside"}).prepare()
        adapter_class().add_headers(request)
        return request.headers.get("X-JAAQL-Peer")

    def test_a_request_to_jaaql_s_socket_carries_the_verdict_and_no_other(self):
        from requests_unixsocket.adapters import UnixAdapter
        import urllib.parse

        class Adapter(UnixAdapter):
            pass
        box_peer.send_the_box_verdict(Adapter)
        box_peer.send_the_box_verdict(Adapter)
        socket_url = "http+unix://" + urllib.parse.quote(INSTALL_PATH + "/jaaql.sock", safe="")
        with mock.patch.dict(os.environ, {"INSTALL_PATH": INSTALL_PATH}):
            self.assertEqual(VERDICT__box, self.headers_sent(socket_url + "/internal/execute-migrations", Adapter))
            self.assertEqual(VERDICT__box, self.headers_sent(socket_url + "/sentinel/reporting/error?x=1", Adapter))
            # Another socket keeps what the request had
            other = "http+unix://" + urllib.parse.quote("/run/other.sock", safe="")
            self.assertEqual("outside", self.headers_sent(other + "/x", Adapter))
            self.assertEqual("outside", self.headers_sent("http+unix://" + urllib.parse.quote(INSTALL_PATH + "/jaaql.sock.x", safe="") + "/x",
                                                          Adapter))
            # Without a key nothing is added
            with mock.patch.object(box_peer, "_key", None), mock.patch.object(box_peer, "FILE__peer_key", "/nonexistent/peer.key"):
                self.assertEqual("outside", self.headers_sent(socket_url + "/x", Adapter))
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertEqual("outside", self.headers_sent(socket_url + "/x", Adapter))
        self.assertTrue(box_peer.is_the_box(caller({"X-JAAQL-Peer": VERDICT__box}, "")))

    def test_jaaql_s_monkey_patch_installs_it(self):
        with open(os.path.join(REPOSITORY, "jaaql", "patch.py"), encoding="utf-8") as f:
            patch = f.read()
        self.assertIn("requests_unixsocket.monkeypatch()\n", patch)
        self.assertIn("send_the_box_verdict(UnixAdapter)", patch)
        self.assertLess(patch.index("requests_unixsocket.monkeypatch()"), patch.index("send_the_box_verdict(UnixAdapter)"))


class TestTheModelFollowsTheVerdict(unittest.TestCase):
    """The checks of JAAQLModel that ask whether the caller is the box itself"""

    def model(self):
        return SimpleNamespace(prevent_arbitrary_queries=True, jaaql_lookup_connection=None, local_super_access_key=SUPER_KEY, config=None,
                               vault=SimpleNamespace(get_obj=lambda key: b"j" * 32), get_db_crypt_key=lambda: b"k" * 32,
                               cached_canned_query_service=None)

    def each_caller(self):
        return [("box", caller(BOX, ""), True), ("the box's own address", caller(BOX_OWN_ADDRESS, ""), True),
                ("outside", caller(OUTSIDE, ""), False), ("outside, X-Real-IP 127.0.0.1", caller(OUTSIDE_SAYING_LOOPBACK, ""), False),
                ("outside, X-Real-IP 172.17.0.1", caller(OUTSIDE_SAYING_BRIDGE, ""), False),
                ("X-Real-IP 127.0.0.1 without a verdict", caller(NO_VERDICT_LOOPBACK, ""), False),
                ("a caller's own verdict box, passed on by a location without the verdict", caller(FORGED, ""), False),
                ("a plain 127.0.0.1", "127.0.0.1", False), ("the socket without a verdict", caller({}, ""), False),
                ("the socket, from JAAQL's own process", caller({"X-JAAQL-Peer": VERDICT__box}, ""), True)]

    def test_flush_cache_cron_and_build_time(self):
        for label, peer, box in self.each_caller():
            with self.subTest(caller=label), mock.patch.object(model.os, "kill") as kill, \
                    mock.patch.object(model, "open", mock.mock_open(read_data="4242"), create=True), \
                    mock.patch.object(model, "execute_supplied_statement", return_value=[]) as crons, \
                    mock.patch.object(model, "jaaql__update") as build_time, mock.patch.dict(os.environ, {"JAAQL_DEBUGGING": "TRUE"}):
                for run in [lambda: JAAQLModel.flush_cache(self.model(), peer), lambda: JAAQLModel.execute_cron_jobs(self.model(), peer),
                            lambda: JAAQLModel.set_last_successful_build_time(self.model(), {"last_successful_build_time": 1}, peer)]:
                    if box:
                        run()
                    else:
                        self.assertRaises(UserUnauthorized, run)
                self.assertEqual(box, kill.called)
                self.assertEqual(box, crons.called)
                self.assertEqual(box, build_time.called)

    def test_prevent_arbitrary_queries(self):
        for label, peer, box in self.each_caller():
            with self.subTest(caller=label), mock.patch.object(model, "submit", return_value={"rows": []}) as submit:
                run = lambda: JAAQLModel.submit(self.model(), {"query": "SELECT 1", "application": "app"}, "account-1", ip_address=peer)
                if box:
                    run()
                else:
                    with self.assertRaises(Exception) as raised:
                        run()
                    self.assertIn("Not allowed to send queries to server!", getattr(raised.exception, "message", str(raised.exception)))
                self.assertEqual(box, submit.called)

    def test_a_session_token_of_another_address(self):
        # A token is bound to the address it was issued to; the box itself may use one issued elsewhere (a remote procedure, a rendered
        # document, which Chrome on the box loads from the application's public address)
        stub = self.model()
        token = crypt_utils.jwt_encode(stub.vault.get_obj(None), {KEY__ip_address: "192.0.2.44", KEY__username: USERNAME__anonymous,
                                                                  KEY__account_id: "account-anonymous", KEY__remember_me: False,
                                                                  KEY__password: None}, JWT_PURPOSE__oauth)
        for label, peer, box in self.each_caller():
            with self.subTest(caller=label):
                run = lambda: JAAQLModel.verify_auth_token(stub, token, peer)
                if box:
                    self.assertEqual("account-anonymous", run()[0])
                else:
                    self.assertRaises(UserUnauthorized, run)
        self.assertEqual("account-anonymous", JAAQLModel.verify_auth_token(stub, token, caller({"X-JAAQL-Peer": "outside",
                                                                                                "X-Real-IP": "192.0.2.44"}, ""))[0])


class VerdictModel(StubModel):
    flush_cache = JAAQLModel.flush_cache
    execute_cron_jobs = JAAQLModel.execute_cron_jobs
    set_last_successful_build_time = JAAQLModel.set_last_successful_build_time


class TestRoutesFollowTheVerdict(SlowQueryCase):
    """The routes, as nginx's requests reach them: the bypass keys, /flush-cache, /cron and /build-time"""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # As create_app's produce_all_documentation leaves them at boot: a method that declares no 200 answers 200 OK
        for documentation in (DOCUMENTATION__flush_cache, DOCUMENTATION__cron, DOCUMENTATION__last_successful_build_timestamp):
            for method in documentation.methods:
                if not any(response.code == 200 for response in method.responses):
                    method.responses.append(SwaggerFlatResponse(RESPONSE__200_ok))

    def make_model(self):
        return VerdictModel()

    def setUp(self):
        super().setUp()
        self.patches = [mock.patch.object(model.os, "kill"), mock.patch.object(model, "open", mock.mock_open(read_data="4242"), create=True),
                        mock.patch.object(model, "execute_supplied_statement", return_value=[])]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        super().tearDown()

    CALLERS = [("box", BOX, "127.0.0.1", True), ("the box's own address", BOX_OWN_ADDRESS, "127.0.0.1", True),
               ("outside", OUTSIDE, "127.0.0.1", False), ("outside, X-Real-IP 127.0.0.1", OUTSIDE_SAYING_LOOPBACK, "127.0.0.1", False),
               ("outside, X-Real-IP 172.17.0.1", OUTSIDE_SAYING_BRIDGE, "127.0.0.1", False),
               ("X-Real-IP 127.0.0.1 without a verdict", NO_VERDICT_LOOPBACK, "127.0.0.1", False),
               ("X-Forwarded-For and Forwarded 127.0.0.1, verdict outside", {**OUTSIDE, "X-Forwarded-For": "127.0.0.1",
                                                                              "Forwarded": "for=127.0.0.1"}, "127.0.0.1", False),
               ("a caller's own verdict box, passed on by a location without the verdict", FORGED, "", False),
               ("the same without an address", FORGED_NO_ADDRESS, "", False),
               ("the socket without a verdict", {}, "", False), ("the socket, from JAAQL's own process", {"X-JAAQL-Peer": VERDICT__box}, "", True),
               ("the debugging server, from elsewhere", {}, "203.0.113.20", False),
               ("the debugging server, from elsewhere, sending the verdict box", BOX, "203.0.113.20", False)]

    def test_the_bypass_key(self):
        for label, headers, remote_addr, box in self.CALLERS:
            with self.subTest(caller=label):
                res = self.client.post("/submit", json={"query": "SELECT 1", "application": "x"}, headers={HEADER__security_bypass: "wrong", **headers},
                                       environ_base={"REMOTE_ADDR": remote_addr})
                self.assertEqual(401, res.status_code)
                self.assertIn("Invalid bypass key" if box else "Bypass used in none local context", res.get_data(as_text=True))

    def test_flush_cache_cron_and_build_time(self):
        for label, headers, remote_addr, box in self.CALLERS:
            with self.subTest(caller=label):
                for res in [self.client.get("/flush-cache", headers=headers, environ_base={"REMOTE_ADDR": remote_addr}),
                            self.client.get("/cron", headers=headers, environ_base={"REMOTE_ADDR": remote_addr}),
                            self.client.post("/build-time", json={"last_successful_build_time": 1}, headers=headers,
                                             environ_base={"REMOTE_ADDR": remote_addr})]:
                    self.assertEqual(200 if box else 401, res.status_code, res.get_data(as_text=True))


class TestMergePassesTheVerdict(unittest.TestCase):
    """set_web_config adds nginx's verdict to each location of the application's config that proxies to JAAQL, and only to those"""

    def test_each_proxy_pass_to_jaaql_passes_the_verdict(self):
        for label, conf in {"http": site_config(), "https": site_config(IS_HTTPS="TRUE")}.items():
            with self.subTest(site=label):
                text = merged(conf)
                for server in servers(text)[:2]:
                    api, sentinel_ingest = blocks(server, "    location /api/ {")[0], blocks(server, "    location = /api/sentinel/reporting/error {")[0]
                    keycloak = blocks(server, "    location ^~ /realms/ {")[0]
                    self.assertIn("        proxy_pass http://unix://JAAQL-middleware-python/jaaql.sock:/;\n        " + PEER_LINE + "\n", api)
                    self.assertIn("jaaql.sock:/sentinel/reporting/error;\n        " + PEER_LINE + "\n", sentinel_ingest)
                    self.assertNotIn("X-JAAQL-Peer", keycloak)
                    self.assertEqual(1, api.count("X-JAAQL-Peer"))
                    # The anonymous log-in before the charset line is the entrypoint's, with its own line, and nginx refuses the header
                    self.assertIn("    if ($http_x_jaaql_peer) { return 400; }\n", server)
                    self.assertIn("        proxy_set_header X-JAAQL-Peer      $jaaql_peer;\n", blocks(server, "    location = /__jaaql_anonymous_login__ {")[0])

    def test_an_application_s_own_verdict_is_dropped(self):
        for app_config in [A_VERDICT_OF_ITS_OWN, A_VERDICT_OF_ITS_OWN.replace("X-JAAQL-Peer box", "x-jaaql-peer box"),
                           A_VERDICT_OF_ITS_OWN.replace("proxy_set_header X-JAAQL-Peer box;\n", "proxy_set_header X-JAAQL-Peer box; gzip off;\n")]:
            with self.subTest(app_config=app_config[-400:]):
                text = merged(site_config(), app_config)
                self.assertNotRegex(text.lower(), r"x-jaaql-peer\s+box")
                for server in servers(text)[:2]:
                    self.assertEqual(1, blocks(server, "    location /api/ {")[0].count("X-JAAQL-Peer"))

    def test_a_proxy_pass_on_a_line_with_more_gets_the_verdict_beside_it(self):
        app_config = "    charset UTF-8;\n    location /x/ { proxy_pass http://unix:/j/jaaql.sock:/x/; proxy_set_header Host $http_host; }"
        self.assertIn("location /x/ { proxy_pass http://unix:/j/jaaql.sock:/x/; " + PEER_LINE + " proxy_set_header Host $http_host; }",
                      merged(site_config(), app_config))

    def test_a_config_that_reaches_jaaql_without_the_verdict_is_refused(self):
        for label, location in [("a proxy_pass over two lines", "proxy_pass\n            http://unix:/j/jaaql.sock:/x/;"),
                                ("the socket in a variable", 'set $jaaql "unix:/j/jaaql.sock";\n        proxy_pass http://$jaaql;')]:
            with self.subTest(label):
                with self.assertRaises(HttpStatusException) as raised:
                    merged(site_config(), "    charset UTF-8;\n    location /x/ {\n        %s\n    }" % location)
                self.assertEqual(500, raised.exception.response_code)
                self.assertIn("names jaaql.sock outside a proxy_pass statement on one line", raised.exception.message)
        # A comment that names the socket is no location
        self.assertIn(PEER_LINE, merged(site_config(), APP_CONFIG.replace("    location /api/ {\n", "    # JAAQL is on jaaql.sock\n    location /api/ {\n")))

    def test_a_location_keeps_the_proxy_set_header_lines_it_inherited(self):
        # The review's row: the server sets Host, X-Real-IP and X-Forwarded-*, the location none of its own. Up to 5.3.40 the verdict line
        # cut them off: nginx -t passed, JAAQL saw every caller as 127.0.0.1 and refused a person's token, bound to their own address
        server_level = ("    charset UTF-8;\n    proxy_set_header Host $http_host;\n    proxy_set_header X-Real-IP $remote_addr;\n"
                        "    proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;\n")
        app_config = server_level + "    location /api/ {\n        proxy_pass http://unix:/j/jaaql.sock:/;\n    }\n" \
                                    "    location /own/ {\n        proxy_pass http://unix:/j/jaaql.sock:/;\n        proxy_set_header Host x;\n    }"
        for server in servers(merged(site_config(), app_config))[:2]:
            self.assertIn("    location /api/ {\n        proxy_pass http://unix:/j/jaaql.sock:/;\n        " + PEER_LINE + "\n"
                          "        proxy_set_header Host $http_host;\n        proxy_set_header X-Real-IP $remote_addr;\n"
                          "        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;\n    }", server)
            # A location with a line of its own inherited nothing, and gets nothing
            self.assertIn("    location /own/ {\n        proxy_pass http://unix:/j/jaaql.sock:/;\n        " + PEER_LINE + "\n"
                          "        proxy_set_header Host x;\n    }", server)
            # The server's own lines stay where they were
            self.assertIn(server_level.replace("    charset UTF-8;\n", ""), server)

    def test_a_nested_location_keeps_what_the_nearest_level_with_lines_gives_it(self):
        app_config = ("    charset UTF-8;\n    proxy_set_header X-Real-IP $remote_addr;\n    location / {\n        proxy_set_header Host $host;\n"
                      "        location /api/ { proxy_pass http://unix:/j/jaaql.sock:/; }\n        location /plain/ {\n"
                      "            if ($request_method = POST) { return 405; }\n            location /plain/api/ {\n"
                      "                proxy_pass http://unix:/j/jaaql.sock:/;\n            }\n        }\n    }")
        text = merged(site_config(), app_config)
        self.assertIn("location /api/ { proxy_pass http://unix:/j/jaaql.sock:/; " + PEER_LINE + " proxy_set_header Host $host; }", text)
        self.assertIn("                proxy_pass http://unix:/j/jaaql.sock:/;\n                " + PEER_LINE + "\n"
                      "                proxy_set_header Host $host;\n            }", text)
        self.assertNotIn("proxy_set_header X-Real-IP $remote_addr; }", text)

    def test_an_included_file_s_lines_count_as_the_level_s_own(self):
        with tempfile.TemporaryDirectory() as directory:
            with open(os.path.join(directory, "proxy_params"), "w") as f:
                f.write("proxy_set_header Host $http_host;\nproxy_set_header X-Real-IP $remote_addr; # the caller\n")
            with mock.patch.object(model, "WEB_CONFIG__nginx_directory", directory):
                # In the server: copied into the location, as nginx would have passed them down
                text = merged(site_config(), "    charset UTF-8;\n    include proxy_params;\n    location /api/ {\n"
                                             "        proxy_pass http://unix:/j/jaaql.sock:/;\n    }")
                self.assertIn("jaaql.sock:/;\n        " + PEER_LINE + "\n        proxy_set_header Host $http_host;\n"
                              "        proxy_set_header X-Real-IP $remote_addr;\n    }", text)
                # In the location itself (BATON's patterns of 2024): its own lines, so nothing is copied
                text = merged(site_config(), "    charset UTF-8;\n    proxy_set_header Host x;\n    location /api {\n        include proxy_params;\n"
                                             "        proxy_pass http://unix:/j/jaaql.sock:/;\n    }")
                self.assertIn("        include proxy_params;\n        proxy_pass http://unix:/j/jaaql.sock:/;\n        " + PEER_LINE + "\n    }", text)

    def test_a_quoted_verdict_of_the_application_s_own_is_dropped_too(self):
        app_config = APP_CONFIG.replace("        proxy_set_header X-Forwarded-Proto $scheme;\n",
                                        "        proxy_set_header X-Forwarded-Proto $scheme;\n        proxy_set_header \"X-JAAQL-Peer\" \"box\";\n")
        text = merged(site_config(), app_config)
        self.assertNotIn('"X-JAAQL-Peer"', text)
        for server in servers(text)[:2]:
            self.assertEqual(1, blocks(server, "    location /api/ {")[0].count("X-JAAQL-Peer"))

    def test_a_location_that_relays_to_the_box_s_own_nginx_is_refused(self):
        # The review's /relay/: every caller of the location reached nginx again from 127.0.0.1, and was the box
        for target in ["http://127.0.0.1/api/", "http://127.0.0.1:80/api/", "http://localhost/api/", "https://localhost", "http://[::1]/api/",
                       "http://127.0.0.2/api/", "http://0.0.0.0/", "http://LOCALHOST./api/", "http://[::ffff:127.0.0.1]/api/",
                       "http://%s/api/" % SITE, "https://www.%s/" % SITE, "http://api.localhost/"]:
            with self.subTest(target=target):
                with self.assertRaises(HttpStatusException) as raised:
                    merged(site_config(IS_HTTPS="TRUE"), "    charset UTF-8;\n    location /relay/ {\n        proxy_pass %s;\n"
                                                         "        proxy_set_header Host localhost;\n    }" % target)
                self.assertEqual(500, raised.exception.response_code)
                self.assertIn("relays its callers to this box's own nginx (proxy_pass %s;)" % target, raised.exception.message)
        for target in ["http://$host/api/", "$scheme://127.0.0.1/api/", "http://127.0.0.1:$server_port/", "$target"]:
            with self.subTest(target=target):
                with self.assertRaises(HttpStatusException) as raised:
                    merged(site_config(), "    charset UTF-8;\n    location /relay/ {\n        proxy_pass %s;\n    }" % target)
                self.assertIn("relays its callers to a server a variable names", raised.exception.message)

    def test_a_location_that_relays_elsewhere_is_merged(self):
        # Keycloak on the box's loopback is no nginx of the box's; BATON's identity server; an address of nobody's (TEST-NET)
        for target in ["http://127.0.0.1:8080", "http://localhost:8080/realms/", "https://192.0.2.1", "http://198.51.100.7/api/$uri",
                       "http://192.0.2.1:80/x?$args", "http://unix:/run/other.sock:/"]:
            with self.subTest(target=target):
                self.assertIn("proxy_pass %s;\n" % target,
                              merged(site_config(), "    charset UTF-8;\n    location /x/ {\n        proxy_pass %s;\n    }" % target))

    def test_an_address_the_box_holds_is_the_box(self):
        with mock.patch.object(model.socket, "getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.20", 80))]), \
                mock.patch.object(model, "_is_the_box_s_address", side_effect=lambda address: address == "203.0.113.20"):
            with self.assertRaises(HttpStatusException):
                merged(site_config(), "    charset UTF-8;\n    location /x/ {\n        proxy_pass http://the-box.example/;\n    }")
            self.assertIn("proxy_pass http://the-box.example:8080/;",
                          merged(site_config(), "    charset UTF-8;\n    location /x/ {\n        proxy_pass http://the-box.example:8080/;\n    }"))
        with mock.patch.dict(os.environ, {"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE"}):
            self.assertTrue(model._is_the_box_s_address("172.17.0.1"))
        with mock.patch.dict(os.environ, {"JAAQL_DEV_UNSAFE_POSTGRES": "FALSE"}):
            self.assertFalse(model._is_the_box_s_address("172.17.0.1"))

    def test_repeated_merges_write_the_first_one_s_text(self):
        for app_config in [APP_CONFIG, REAL_IP_IN_THE_SERVER, A_VERDICT_OF_ITS_OWN]:
            first = merged(site_config(IS_HTTPS="TRUE"), app_config)
            self.assertEqual(first, merged(first, app_config))
            self.assertEqual(first, merged(merged(first, app_config), app_config))

    def test_the_localhost_server_keeps_the_application_s_limits(self):
        for server in servers(merged(site_config()))[:2]:
            self.assertEqual(["limit_req zone=httplimit burst=120 delay=80;", "limit_req_status 429;",
                              "limit_req zone=jaaqllimit burst=40 delay=30;", "limit_req_status 429;",
                              "limit_req zone=httplimit burst=300 nodelay;", "limit_req_status 429;",
                              "limit_req zone=httplimit burst=120 delay=80;", "limit_req_status 429;"],
                             [line.strip() for line in server.split("    charset UTF-8;\n")[1].splitlines() if line.strip().startswith("limit_req")])


@unittest.skipUnless(shutil.which("sh") and os.path.isfile(SITE_SCRIPT), "needs sh and docker/nginx_site.sh")
class TestTheEntrypointWritesTheSite(unittest.TestCase):
    """docker/nginx_site.sh's text, and the entrypoint and the image running it"""

    def test_the_entrypoint_runs_the_script_and_the_image_converts_it(self):
        if ENTRYPOINT is None:
            self.skipTest("neither docker/entrypoint.sh nor /entrypoint.sh is here")
        with open(ENTRYPOINT, encoding="utf-8") as f:
            entrypoint = f.read()
        self.assertRegex(entrypoint, r'if \[ "\$DO_OVERWRITE" = "TRUE" \] ; then\n  echo "Writing nginx config file"\n'
                                     r'  SERVER_ADDRESS="\$SERVER_ADDRESS" sh \$INSTALL_PATH/docker/nginx_site.sh \$SITE_FILE\nfi\n')
        # No server, geo, map or limit_req_zone of its own
        self.assertNotRegex(entrypoint, r"(?m)^\s*echo \"(server \{|geo |map |limit_req_zone )")
        if os.path.isfile(DOCKERFILE):
            with open(DOCKERFILE, encoding="utf-8") as f:
                self.assertIn("    dos2unix $INSTALL_PATH/docker/nginx_site.sh && \\\n", f.read())

    def test_every_start_makes_a_new_key_known_only_to_root(self):
        with open(ENTRYPOINT or SITE_SCRIPT, encoding="utf-8") as f:
            entrypoint = f.read()
        if ENTRYPOINT is not None:
            # At every start, after jaaql.conf whether it was kept or not, and before nginx and JAAQL start
            self.assertIn("\nfi\nsh $INSTALL_PATH/docker/nginx_peer.sh $PEER_FILE $PEER_KEY_FILE\n", entrypoint)
            self.assertIn("PEER_FILE=/etc/nginx/conf.d/jaaql-peer.conf\nPEER_KEY_FILE=%s\n" % box_peer.FILE__peer_key, entrypoint)
            self.assertLess(entrypoint.index("docker/nginx_peer.sh $PEER_FILE"), entrypoint.index("service nginx restart"))
            self.assertLess(entrypoint.index("docker/nginx_peer.sh $PEER_FILE"), entrypoint.index("patch_mms.py"))
        if os.path.isfile(DOCKERFILE):
            with open(DOCKERFILE, encoding="utf-8") as f:
                self.assertIn("    dos2unix $INSTALL_PATH/docker/nginx_peer.sh && \\\n", f.read())
        with tempfile.TemporaryDirectory() as directory:
            first, first_key = peer_files(directory)
            second, second_key = peer_files(directory)
            self.assertRegex(first_key, r"^[0-9a-f]{64}$")
            self.assertNotEqual(first_key, second_key)
            self.assertEqual('map $jaaql_peer_is_local $jaaql_peer {\n    1        "box %s";\n    default  outside;\n}\n' % second_key, second)
            if hasattr(os, "geteuid"):
                for path in [os.path.join(directory, "jaaql-peer.conf"), os.path.join(directory, "run", "peer.key")]:
                    self.assertEqual(0o600, os.stat(path).st_mode & 0o777, path)
            self.assertEqual([], [name for name in os.listdir(directory) if name.endswith(".new")])
        # jaaql.conf says nothing of the key, nor who the box is in the verdict: only conf.d/jaaql-peer.conf does
        for environ in [{}, {"IS_HTTPS": "TRUE"}]:
            text = site_config(**environ)
            self.assertNotRegex(text, r"\$jaaql_peer\s*\{")
            self.assertIn("map \"$jaaql_peer_is_box_address$jaaql_peer_is_own_address\" $jaaql_peer_is_local {", text)

    def test_a_kept_jaaql_conf_of_an_older_jaaql_is_written_again(self):
        # The entrypoint's own test of a kept jaaql.conf (IS_HTTPS unchanged): used again only when it names $jaaql_peer_is_local and does not
        # say itself who the box is (5.3.39 and 5.3.40 did, with no key; 5.3.38 and older named no verdict)
        if ENTRYPOINT is None:
            self.skipTest("neither docker/entrypoint.sh nor /entrypoint.sh is here")
        with open(ENTRYPOINT, encoding="utf-8") as f:
            condition = re.search(r"(?m)^  elif (.*) ; then\n    echo \"jaaql.conf was written by an older JAAQL", f.read()).group(1)
        old_540 = site_config() + 'map $jaaql_peer_is_local $jaaql_peer {\n    1        box;\n    default  outside;\n}\n'
        old_538 = re.sub(r"(?s)geo .*?\n\}\n", "", site_config()).replace("$jaaql_peer_is_local", "$x")
        with tempfile.TemporaryDirectory() as directory:
            for label, text, rewritten in [("this JAAQL's", site_config(), False), ("this JAAQL's, merged", merged(site_config()), False),
                                           ("5.3.39 and 5.3.40", old_540, True), ("5.3.38 and older", old_538, True)]:
                with self.subTest(label):
                    path = os.path.join(directory, "jaaql.conf")
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(text)
                    result = subprocess.run(["sh", "-c", "SITE_FILE=\"$1\"; if %s ; then echo again; else echo kept; fi" % condition, "sh", path],
                                            capture_output=True, text=True)
                    self.assertEqual("again" if rewritten else "kept", result.stdout.strip(), result.stderr)

    def test_the_box_is_the_loopback_its_own_addresses_and_on_a_developer_s_box_the_bridge_gateway(self):
        for environ, bridge in [({}, False), ({"JAAQL_DEV_UNSAFE_POSTGRES": "FALSE"}, False), ({"JAAQL_DEV_UNSAFE_POSTGRES": "true"}, False),
                                ({"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE"}, True)]:
            with self.subTest(environ=environ):
                text = site_config(**environ)
                geo = re.search(r"geo \$realip_remote_addr \$jaaql_peer_is_box_address \{\n(.*?)\n\}", text, re.S).group(1)
                self.assertEqual(["default 0;", "127.0.0.1 1;", "::1 1;"] + (["172.17.0.1 1;"] if bridge else []),
                                 [" ".join(line.split()) for line in geo.splitlines()])
                self.assertIn('map "$realip_remote_addr/$server_addr" $jaaql_peer_is_own_address {\n    default     0;\n    ~^(.+)/\\1$  1;\n}', text)
                self.assertNotIn("172.17", text.replace("    172.17.0.1 1;\n", "", 1))

    def test_both_servers_are_rate_limited_for_every_caller_but_the_box(self):
        for environ in [{}, {"IS_HTTPS": "TRUE"}, {"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE", "SERVER_ADDRESS": "_", "NO_CACHING": "TRUE"}]:
            with self.subTest(environ=environ):
                text = site_config(**environ)
                self.assertIn("limit_req_zone $jaaql_request_limit_key zone=jaaqllimit:10m rate=3r/s;\n"
                              "limit_req_zone $jaaql_request_limit_key zone=httplimit:10m rate=5r/s;\n", text)
                self.assertIn('map $jaaql_peer_is_local $jaaql_request_limit_key {\n    1        "";\n    default  $binary_remote_addr;\n}', text)
                site, localhost = servers(text)[:2]
                self.assertIn("    server_name 127.0.0.1 localhost [::1];\n", localhost)
                for server in (site, localhost):
                    self.assertEqual(["limit_req zone=httplimit burst=24 delay=16;", "limit_req zone=jaaqllimit burst=10 delay=7;",
                                      "limit_req zone=jaaqllimit burst=40 delay=30;"],
                                     sorted(line.strip() for line in server.splitlines() if line.strip().startswith("limit_req zone")))
                    self.assertEqual(2, server.count("proxy_set_header X-JAAQL-Peer      $jaaql_peer;"))
                    # Before anything else of the server's rules, and before the charset line, which set_web_config keeps
                    self.assertEqual("    if ($http_x_jaaql_peer) { return 400; }", re.search(r"(?m)^    if (?!\(\$host = www\.).*$", server).group(0))
                    self.assertLess(server.index("if ($http_x_jaaql_peer)"), server.index("    charset UTF-8;"))

    def test_unlimited_requests_leave_out_every_limit(self):
        text = site_config(ALLOW_UNLIMITED_REQUESTS="TRUE")
        self.assertNotIn("limit_req", text)
        self.assertEqual(4, text.count("proxy_set_header X-JAAQL-Peer      $jaaql_peer;"))

    def test_a_frozen_box_is_decided_before_the_charset_in_both_servers_and_kept_by_set_web_config(self):
        # The flag file INSTALL_PATH/frozen and the verdict: every caller but the box is answered 503 while the file is there, in the
        # site's server and the localhost server alike. Up to 5.3.39 /internal/freeze wrote return 503 after the charset line, where
        # set_web_config replaces it, when it found its markers at all (it did not: 500), and IS_FROZEN's 503 was echoed to the log
        rule = ('    set $jaaql_frozen "";\n'
                '    if (-f /JAAQL-middleware-python/frozen) { set $jaaql_frozen "frozen $jaaql_peer $jaaql_error_page"; }\n'
                '    if ($jaaql_frozen = "frozen outside 0") { return 503; }\n')
        for environ in [{}, {"IS_HTTPS": "TRUE"}, {"IS_FROZEN": "TRUE"}, {"ALLOW_UNLIMITED_REQUESTS": "TRUE"},
                        {"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE", "SERVER_ADDRESS": "_", "NO_CACHING": "TRUE"}]:
            with self.subTest(environ=environ):
                text = site_config(**environ)
                for written in [text, merged(text)]:
                    for server in servers(written)[:2]:
                        self.assertEqual(1, server.count(rule))
                        self.assertLess(server.index("    if ($http_x_jaaql_peer) { return 400; }\n"), server.index(rule))
                        self.assertLess(server.index(rule), server.index("    if ($jaaql_password_login = refuse) { return 403; }"))
                        self.assertLess(server.index(rule), server.index("    charset UTF-8;"))
                    # Else only the sentence's own pages answer 503
                    self.assertEqual(2 * len(servers(written)[:2]), written.replace(rule, "").count("return 503"))
                    self.assertNotIn("IS_FROZEN", written)

    def test_an_https_box_sends_www_to_its_main_address(self):
        # TGhxL8B9: the redirect was echoed to the container's output instead of into jaaql.conf, so www.<box> was served as a second name
        redirect = "    if ($host = www.%s) { return 301 https://%s$request_uri; }\n" % (SITE, SITE)
        for environ, expected in [({}, 0), ({"IS_HTTPS": "FALSE"}, 0), ({"IS_HTTPS": "TRUE"}, 1), ({"IS_HTTPS": "TRUE", "IS_HTTPS_WILDCARD": "TRUE"}, 1)]:
            with self.subTest(environ=environ), tempfile.TemporaryDirectory() as directory:
                path = os.path.join(directory, "jaaql.conf")
                env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "INSTALL_PATH": INSTALL_PATH, "SERVER_ADDRESS": SITE, **environ}
                printed = subprocess.run(["sh", SITE_SCRIPT, path], env=env, check=True, capture_output=True, text=True).stdout
                self.assertNotIn("return 301", printed)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                site, localhost = servers(text)[:2]
                self.assertEqual(expected, site.count(redirect))
                self.assertNotIn("www.", localhost)
                if expected:
                    # The first of the site's rules, before the charset line, which set_web_config keeps
                    self.assertLess(site.index(redirect), site.index("    if ($http_x_jaaql_peer) { return 400; }"))
                    self.assertEqual(1, servers(merged(text))[0].count(redirect))

    def test_an_https_box_sends_every_host_no_server_names_to_its_https_address(self):
        # VwV8nR1B: in Certbot's layout the localhost server was nginx's default server for port 80 and served the application over plain
        # HTTP to any Host. An HTTPS box now has a default server of its own that only redirects; a box without HTTPS keeps the site's
        default = ("server {\n    listen 80 default_server;\n    listen [::]:80 default_server;\n    server_name _;\n"
                   "    return 301 https://%s$request_uri;\n}\n" % SITE)
        for environ, expected in [({}, 0), ({"IS_HTTPS": "TRUE"}, 1), ({"IS_HTTPS": "TRUE", "IS_HTTPS_WILDCARD": "TRUE"}, 1),
                                  ({"IS_HTTPS": "TRUE", "SELF_CERTIFICATES": "TRUE"}, 1),
                                  ({"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE", "SERVER_ADDRESS": "_", "NO_CACHING": "TRUE"}, 0)]:
            with self.subTest(environ=environ):
                text = site_config(**environ)
                self.assertEqual(expected, text.count(default))
                self.assertEqual(2 * expected, text.count("default_server"))
                # set_web_config leaves it as it is
                self.assertEqual(expected, merged(text).count(default))

    def test_nginx_s_own_refusals_are_answered_before_the_charset_in_both_servers(self):
        for environ in [{}, {"IS_HTTPS": "TRUE"}, {"ALLOW_UNLIMITED_REQUESTS": "TRUE"}]:
            with self.subTest(environ=environ):
                text = site_config(**environ)
                self.assertIn("map $request_uri $jaaql_error_body {\n    ~^/api/  api;\n    default  page;\n}\n", text)
                for written in [text, merged(text)]:
                    for server in servers(written)[:2]:
                        for status, code in [("403", "1028"), ("413", "1032"), ("429", "1033")]:
                            line = "    error_page %s /__jaaql_error__/%s/$jaaql_error_body;\n" % (status, status)
                            self.assertEqual(1, server.count(line))
                            self.assertLess(server.index(line), server.index("    charset UTF-8;"))
                            api = blocks(server, "    location = /__jaaql_error__/%s/api {" % status)
                            self.assertEqual(1, len(api))
                            self.assertIn("        internal;\n        default_type application/json;\n", api[0])
                            self.assertIn("\"error_code\": %s," % code, api[0])
                            self.assertEqual(["    location = /__jaaql_error__/%s/page {\n        internal;\n        return %s;\n    }" % (status, status)],
                                             blocks(server, "    location = /__jaaql_error__/%s/page {" % status))

    def test_is_frozen_writes_nothing_to_the_log_that_was_meant_for_the_file(self):
        # TGhxL8B9: IS_FROZEN=TRUE echoed "return 503;" twice to the container's output instead of into jaaql.conf. The entrypoint now
        # makes the flag file instead (test_internal_services), and nginx_site.sh no longer reads IS_FROZEN
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "jaaql.conf")
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "INSTALL_PATH": INSTALL_PATH, "SERVER_ADDRESS": SITE, "IS_FROZEN": "TRUE"}
            printed = subprocess.run(["sh", SITE_SCRIPT, path], env=env, check=True, capture_output=True, text=True).stdout
        self.assertNotIn("503", printed)
        if ENTRYPOINT is not None:
            with open(ENTRYPOINT, encoding="utf-8") as f:
                self.assertIn('if [ -f "$FROZEN_RECORD" ] ; then\n  touch $INSTALL_PATH/frozen\n', f.read())


class Echo(http.server.BaseHTTPRequestHandler):
    # Stands in for JAAQL on its unix socket: answers what nginx sent it
    protocol_version = "HTTP/1.0"

    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        sent = {"path": self.path, "body": self.rfile.read(length).decode("utf-8") if length else "",
                "peer": self.headers.get_all("X-JAAQL-Peer") or [], "real_ip": self.headers.get_all("X-Real-IP") or []}
        payload = json.dumps(sent).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Stand-In", "jaaql")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = do_HEAD = answer

    def address_string(self):
        return "unix"

    def log_message(self, *args):
        pass


class UnixServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    # A backlog for the many requests at once of the rate limit tests (socketserver's default is 5)
    request_queue_size = 1024


def bindable(family, address):
    try:
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.bind((address, 0))
        return True
    except OSError:
        return False


@unittest.skipUnless(os.environ.get("JAAQL_TEST_NGINX"), "JAAQL_TEST_NGINX is not set to an nginx binary")
class TestNginxDecidesTheBox(unittest.TestCase):
    """
    docker/nginx_site.sh's configuration in a real nginx on a free port, before and after set_web_config merges an application's
    nginx.config, with a stand-in for JAAQL on the unix socket that answers what nginx sent it
    """

    @classmethod
    def setUpClass(cls):
        if not bindable(socket.AF_INET, "127.0.0.2"):
            raise unittest.SkipTest("the loopback's other addresses (127.0.0.2) cannot be bound here")
        cls.ipv6 = bindable(socket.AF_INET6, "::1")
        cls.directory = tempfile.mkdtemp(prefix="jaaql-box-peer-")
        os.chmod(cls.directory, 0o755)
        os.makedirs(os.path.join(cls.directory, "www"))
        with open(os.path.join(cls.directory, "www", "index.html"), "w") as f:
            f.write("<!DOCTYPE html><title>box</title>")
        cls.upstream = UnixServer(os.path.join(cls.directory, "jaaql.sock"), Echo)
        os.chmod(os.path.join(cls.directory, "jaaql.sock"), 0o777)
        threading.Thread(target=cls.upstream.serve_forever, daemon=True).start()
        cls.nginx = None

    @classmethod
    def tearDownClass(cls):
        cls.stop()
        cls.upstream.shutdown()
        cls.upstream.server_close()
        shutil.rmtree(cls.directory, ignore_errors=True)

    @classmethod
    def stop(cls):
        if cls.nginx is not None:
            cls.nginx.terminate()
            cls.nginx.wait(10)
            cls.nginx = None

    def site(self, **environ):
        return site_config(INSTALL_PATH=self.directory, **environ)

    def serve(self, text):
        # nginx with text as its conf.d/jaaql.conf, port 80 replaced by a free one (and the IPv6 listens left out where there is no IPv6)
        self.stop()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("0.0.0.0", 0))
            self.port = s.getsockname()[1]
        text = text.replace("    listen 80;\n", "    listen %d;\n" % self.port)
        text = text.replace("    listen [::]:80;\n", "    listen [::]:%d;\n" % self.port if self.ipv6 else "")
        text = text.replace("    listen 80 default_server;\n", "    listen %d default_server;\n" % self.port)
        text = text.replace("    listen [::]:80 default_server;\n", "    listen [::]:%d default_server;\n" % self.port if self.ipv6 else "")
        with open(os.path.join(self.directory, "jaaql.conf"), "w") as f:
            f.write(text)
        # The verdict's map with a new key, as at every start of the container
        _, type(self).key = peer_files(self.directory)
        user = "user root;\n" if hasattr(os, "geteuid") and os.geteuid() == 0 else ""
        with open(os.path.join(self.directory, "nginx.conf"), "w") as f:
            f.write(user + f"pid {self.directory}/nginx.pid;\nerror_log {self.directory}/error.log;\nevents {{}}\nhttp {{\n    access_log off;\n"
                    + "".join(f"    {kind}_temp_path {self.directory}/{kind};\n" for kind in ["client_body", "proxy", "fastcgi", "uwsgi", "scgi"])
                    + f"    include {self.directory}/jaaql-peer.conf;\n    include {self.directory}/jaaql.conf;\n}}\n")
        command = [os.environ["JAAQL_TEST_NGINX"], "-p", self.directory, "-c", self.directory + "/nginx.conf", "-e", self.directory + "/error.log"]
        tested = subprocess.run(command + ["-t"], capture_output=True, text=True)
        self.assertEqual(0, tested.returncode, tested.stderr)
        self.assertEqual([], [line for line in tested.stderr.splitlines() if "[warn]" in line or "[emerg]" in line])
        type(self).nginx = subprocess.Popen(command + ["-g", "daemon off;"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                with socket.create_connection(("127.0.0.1", self.port), timeout=1):
                    return
            except OSError:
                time.sleep(0.05)
        self.fail("nginx did not start")

    def send(self, source, path="/api/internal/is-alive", host=SITE, headers=None, method="GET", body=None, target=None):
        # One request from source (an address of this machine) to target (127.0.0.1, or source itself when it is ::1 or "own:<address>"):
        # the status and what JAAQL's stand-in received, None when nginx answered it itself
        if source.startswith("own:"):
            source = target = source[4:]
        family = socket.AF_INET6 if ":" in source else socket.AF_INET
        target = target or ("::1" if family == socket.AF_INET6 else "127.0.0.1")
        data = body.encode("utf-8") if body is not None else b""
        # Without a Host, as HTTP/1.0 allows
        lines = ["%s %s HTTP/1.%d" % (method, path, 1 if host is not None else 0)] + (["Host: " + host] if host is not None else [])
        lines += ["%s: %s" % item for item in (headers or {}).items()] + ["Content-Length: %d" % len(data), "Connection: close"]
        if body is not None:
            lines.append("Content-Type: application/json")
        with socket.socket(family, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.bind((source, 0))
            s.connect((target, self.port))
            s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + data)
            answer = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                answer += chunk
        head, _, rest = answer.partition(b"\r\n\r\n")
        status = int(head.split(b" ")[1])
        return status, json.loads(rest) if b"\r\nX-Stand-In: jaaql" in head else None

    def head(self, source, path="/", host=SITE, headers=None):
        # The status and the head nginx answers a GET with
        status, head, _ = self.exchange(source, path=path, host=host, headers=headers)
        return status, head

    def exchange(self, source, path="/", host=SITE, headers=None, method="GET", body=b""):
        # The status, the head and the body of nginx's answer (the head's lines each end in CRLF)
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(30)
            s.bind((source, 0))
            s.connect(("127.0.0.1", self.port))
            lines = ["%s %s HTTP/1.1" % (method, path), "Host: " + host] + ["%s: %s" % item for item in (headers or {}).items()]
            lines += ["Content-Length: %d" % len(body), "Connection: close"]
            s.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
            try:
                s.sendall(body)
            except OSError:
                # nginx may answer a body over its limit before it has all of it
                pass
            answer = b""
            while True:
                try:
                    chunk = s.recv(65536)
                except ConnectionResetError:
                    break
                if not chunk:
                    break
                answer += chunk
        head, _, rest = answer.partition(b"\r\n\r\n")
        head = head.decode("latin-1") + "\r\n"
        return int(head.split(" ")[1]), head, rest

    def assert_peer(self, expected, source, **kwargs):
        # "box" is the verdict with this start's key, which JAAQL takes for the box's, and "outside" what JAAQL takes for an outsider's
        status, seen = self.send(source, **kwargs)
        self.assertEqual(200, status, kwargs)
        self.assertEqual(["box " + self.key if expected == "box" else expected], seen["peer"], kwargs)
        with mock.patch.object(box_peer, "_key", self.key):
            self.assertEqual(expected == "box", is_the_box(caller({"X-JAAQL-Peer": seen["peer"][0], "X-Real-IP": seen["real_ip"][0]}, "")))
        return seen

    def statuses(self, source, count, path="/api/internal/is-alive", host=SITE, headers=None):
        # count requests from source at once, and how long the last took to be answered
        start = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(count) as pool:
            answers = list(pool.map(lambda _: self.send(source, path=path, host=host, headers=headers)[0], range(count)))
        return answers, time.monotonic() - start

    def assert_never_limited(self, source, count, hosts=(SITE, "localhost")):
        for host in hosts:
            for path in ["/api/internal/is-alive", "/index.html"]:
                answers, took = self.statuses(source, count, path=path, host=host)
                self.assertEqual({200}, set(answers), (source, host, path))
                # Not delayed either: at 3 or 5 requests a second the delayed ones alone would take seconds
                self.assertLess(took, 3, (source, host, path))

    def assert_limited(self, source, count, hosts):
        for host in hosts:
            for path in ["/api/internal/is-alive", "/index.html"]:
                time.sleep(0.5)
                answers, _ = self.statuses(source, count, path=path, host=host)
                self.assertIn(429, answers, (source, host, path))
                self.assertLessEqual(set(answers), {200, 429}, (source, host, path))

    BOX_SOURCES = ["127.0.0.1", "own:127.0.0.3"]
    HOST_VARIANTS = [SITE, "localhost", "127.0.0.1", "[::1]", "172.17.0.1", "LOCALHOST", "localhost.", "localhost:80", "203.0.113.20", None]
    FORWARDING = [{"X-Forwarded-For": "127.0.0.1"}, {"X-Real-IP": "127.0.0.1"}, {"X-Real-IP": "::1"}, {"X-Real-IP": "172.17.0.1"},
                  {"X-Real-IP": "localhost"}, {"Forwarded": "for=127.0.0.1"}, {"X-Forwarded-Host": "localhost"},
                  {"X-Real-IP": "127.0.0.1", "X-Forwarded-For": "127.0.0.1", "Forwarded": "for=127.0.0.1"}]
    TOKEN_PATHS = ["/api/oauth/token", "//api/oauth/token", "/api//oauth/token", "/api/oauth//token", "/api/%6Fauth/token", "/api/oauth/%74oken",
                   "/api/./oauth/token", "/x/../api/oauth/token", "/api/oauth/./token", "/api/%2e%2e/api/oauth/token", "/api/oauth/token?x=1"]
    PASSWORD = json.dumps({"username": "ada.invented", "password": "Invented-Pa55word"})

    def box_sources(self):
        return self.BOX_SOURCES + (["::1"] if self.ipv6 else [])

    # The Hosts an HTTPS box's servers name; every other one an HTTPS box sends to its https address
    NAMED_HOSTS = [SITE, "localhost", "127.0.0.1", "[::1]", "LOCALHOST", "localhost.", "localhost:80"]

    def check_the_verdicts(self, text, bridge=False, https=False):
        self.serve(text)
        for source in self.box_sources():
            for host in self.HOST_VARIANTS:
                with self.subTest(source=source, host=host):
                    if https and host not in self.NAMED_HOSTS:
                        self.assertEqual((301, None), self.send(source, host=host))
                    else:
                        self.assert_peer("box", source, host=host)
        for host in self.HOST_VARIANTS:
            with self.subTest(source="outside", host=host):
                if https and host not in self.NAMED_HOSTS:
                    self.assertEqual((301, None), self.send("127.0.0.2", host=host))
                    continue
                seen = self.assert_peer("outside", "127.0.0.2", host=host)
                self.assertEqual(["127.0.0.2"], seen["real_ip"])
        for headers in self.FORWARDING:
            for host in [SITE, "localhost"]:
                with self.subTest(source="outside", headers=headers, host=host):
                    self.assert_peer("outside", "127.0.0.2", host=host, headers=headers)
        # Nobody sends the verdict: not from outside, nor from the box
        for source in ["127.0.0.2"] + self.box_sources():
            for verdict in ["box", "outside", "BOX"]:
                for host in [SITE, "localhost"]:
                    with self.subTest(source=source, sends=verdict, host=host):
                        self.assertEqual((400, None), self.send(source, host=host, headers={"X-JAAQL-Peer": verdict}))
                        self.assertEqual((400, None), self.send(source, host=host, headers={"x-jaaql-peer": verdict}, path="/index.html"))

    def check_the_password_log_in(self):
        for host in [SITE, "localhost"]:
            for path in self.TOKEN_PATHS:
                with self.subTest(host=host, path=path):
                    time.sleep(0.35)
                    self.assertEqual((403, None), self.send("127.0.0.2", path=path, host=host, method="POST", body=self.PASSWORD))
            time.sleep(0.35)
            status, seen = self.send("127.0.0.2", path="/api/oauth/cookie", host=host, method="POST", body=self.PASSWORD)
            self.assertEqual((200, "/oauth/cookie", ["outside"]), (status, seen["path"], seen["peer"]))
            self.assertEqual("anonymous", json.loads(seen["body"])["username"])
            for source in self.box_sources():
                for path, route in [("/api/oauth/token", "/oauth/token"), ("/api/oauth/cookie", "/oauth/cookie")]:
                    status, seen = self.send(source, path=path, host=host, method="POST", body=self.PASSWORD)
                    self.assertEqual((200, route, ["box " + self.key], self.PASSWORD), (status, seen["path"], seen["peer"], seen["body"]))

    def test_a_box_before_its_application_s_config(self):
        text = self.site()
        self.check_the_verdicts(text)
        self.check_the_password_log_in()
        self.assert_never_limited("127.0.0.1", 120)
        self.assert_never_limited("own:127.0.0.3", 60)
        if self.ipv6:
            self.assert_never_limited("::1", 60)
        self.assert_limited("127.0.0.2", 40, [SITE, "localhost", "127.0.0.1", "203.0.113.20"])

    def test_certbot_s_layout_serves_no_host_it_does_not_name_over_plain_http(self):
        # VwV8nR1B: Certbot's installer leaves the site's server only its TLS listens. Up to 5.3.40 every plain HTTP request whose Host no
        # server named then landed in the localhost server and reached the application and JAAQL; now an HTTPS box's default server sends it
        # to the site's https address, from outside as from the box, and serves nothing. Host: localhost (and 127.0.0.1, [::1]) is still the
        # localhost server's, the box's own tools'
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            elsewhere = s.getsockname()[1]
        for label, written in [("before set_web_config", self.site(IS_HTTPS="TRUE")),
                               ("after set_web_config", merged(self.site(IS_HTTPS="TRUE"), install_path=self.directory))]:
            with self.subTest(label):
                site = servers(written)[0]
                self.serve(written.replace(site, site.replace("    listen 80;\n    listen [::]:80;\n", "    listen 127.0.0.1:%d;\n" % elsewhere)))
                for source in ["127.0.0.2", "127.0.0.1"]:
                    for host in ["203.0.113.20", "anything.example", "172.17.0.1", SITE, "www." + SITE]:
                        for path in ["/", "/api/internal/is-alive", "/api/oauth/cookie"]:
                            status, head = self.head(source, path=path, host=host)
                            self.assertEqual(301, status, (source, host, path))
                            self.assertIn("\r\nLocation: https://%s%s\r\n" % (SITE, path), head)
                            self.assertNotIn("X-Stand-In", head)
                    self.assertEqual((301, None), self.send(source, host=None))
                for source in self.box_sources():
                    for host in ["localhost", "127.0.0.1", "[::1]", "LOCALHOST", "localhost:80"]:
                        with self.subTest(label, source=source, host=host):
                            self.assert_peer("box", source, host=host)
                self.assert_peer("outside", "127.0.0.2", host="localhost")
                self.assert_never_limited("127.0.0.1", 120, ["localhost"])

    def test_an_https_box_sends_www_to_its_main_address(self):
        for label, text in [("before set_web_config", self.site(IS_HTTPS="TRUE")),
                            ("after set_web_config", merged(self.site(IS_HTTPS="TRUE"), install_path=self.directory))]:
            with self.subTest(label):
                self.serve(text)
                for source in ["127.0.0.2", "127.0.0.1"]:
                    for path in ["/", "/api/internal/is-alive?x=1", "/api/oauth/token"]:
                        status, head = self.head(source, path=path, host="www." + SITE)
                        self.assertEqual(301, status, (source, path))
                        self.assertIn("\r\nLocation: https://%s%s\r\n" % (SITE, path), head)
                self.assert_peer("outside", "127.0.0.2")

    def assert_jaaql_error(self, answer, status, error_code):
        # JAAQL's error body as JSON, as JAAQL answers a client error
        self.assertEqual(status, answer[0], answer[1])
        self.assertRegex(answer[1], r"\r\nContent-Type: application/json\r\n")
        body = json.loads(answer[2])
        self.assertEqual({"error_code", "message", "table_name", "index", "column_name", "set", "descriptor"}, set(body))
        self.assertEqual(error_code, body["error_code"])
        self.assertTrue(body["message"])
        self.assertNotIn("X-Stand-In", answer[1])

    def assert_nginx_page(self, answer, status):
        self.assertEqual(status, answer[0], answer[1])
        self.assertRegex(answer[1], r"\r\nContent-Type: text/html(; charset=UTF-8)?\r\n")
        self.assertIn(b"<hr><center>nginx", answer[2])

    def test_nginx_s_own_refusals_are_jaaql_s_error_body_on_the_api_and_nginx_s_page_elsewhere(self):
        # tP0vLX4c: the password log-in from outside (403), a body over client_max_body_size (413) and the rate limits (429) were nginx's
        # HTML pages on /api/ too, which BATON took for an unexpected answer
        too_large = b"x" * (1024 * 1024 + 1)
        for label, text in [("before set_web_config", self.site()), ("after set_web_config", merged(self.site(), install_path=self.directory))]:
            with self.subTest(label):
                self.serve(text)
                for host in [SITE, "localhost"]:
                    time.sleep(0.5)
                    self.assert_jaaql_error(self.exchange("127.0.0.2", path="/api/oauth/token", host=host, method="POST",
                                                          body=self.PASSWORD.encode()), 403, 1028)
                    time.sleep(0.5)
                    self.assert_jaaql_error(self.exchange("127.0.0.2", path="/api/procedures", host=host, method="POST", body=too_large), 413, 1032)
                    time.sleep(0.5)
                    self.assert_nginx_page(self.exchange("127.0.0.2", path="/index.html", host=host, method="POST", body=too_large), 413)
                    # The box itself is refused nothing of the three: its password log-in reaches JAAQL, and it is never rate limited
                    self.assertIn("X-Stand-In: jaaql", self.exchange("127.0.0.1", path="/api/oauth/token", host=host, method="POST",
                                                                     body=self.PASSWORD.encode())[1])
                    # More at once than the application's bursts: 40 on /api/, 120 on its files
                    for path, json_body, count in [("/api/internal/is-alive", True, 80), ("/index.html", False, 200)]:
                        time.sleep(1)
                        with concurrent.futures.ThreadPoolExecutor(count) as pool:
                            answers = list(pool.map(lambda _: self.exchange("127.0.0.2", path=path, host=host), range(count)))
                        limited = [answer for answer in answers if answer[0] == 429]
                        self.assertTrue(limited, (host, path))
                        for answer in limited:
                            if json_body:
                                self.assert_jaaql_error(answer, 429, 1033)
                            else:
                                self.assert_nginx_page(answer, 429)
                # The pages themselves are only nginx's: asked for directly they are not there
                time.sleep(1)
                for path in ["/__jaaql_error__/403/api", "/__jaaql_error__/429/page"]:
                    self.assertEqual(404, self.exchange("127.0.0.2", path=path)[0])
                    self.assertEqual(404, self.exchange("127.0.0.1", path=path)[0])

    def test_the_bridge_gateway_is_outside_on_a_box_that_is_not_a_developer_s(self):
        # Here the loopback's 127.0.0.2 stands in for the gateway: written where 172.17.0.1 is, it is the box on a developer's box only
        for environ, verdict in [({}, "outside"), ({"JAAQL_DEV_UNSAFE_POSTGRES": "FALSE"}, "outside"), ({"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE"}, "box")]:
            with self.subTest(environ=environ):
                self.serve(self.site(**environ).replace("    172.17.0.1 1;\n", "    127.0.0.2  1;\n"))
                self.assert_peer(verdict, "127.0.0.2", host="localhost")
                self.assert_peer(verdict, "127.0.0.2", host=SITE)

    def test_a_box_after_set_web_config(self):
        for http in ["http", "https"]:
            with self.subTest(site=http):
                text = merged(self.site(**({"IS_HTTPS": "TRUE"} if http == "https" else {})), install_path=self.directory)
                if http == "https":
                    # Certbot's listens are not under test here: the site's server keeps plain HTTP
                    self.assertIn("    listen 80;\n", text)
                self.check_the_verdicts(text, https=http == "https")
                self.assert_never_limited("127.0.0.1", 200)
                # The application's bursts: 40 on /api/, 120 on its files
                self.assert_limited("127.0.0.2", 160, [SITE, "localhost"])
        # Sentinel's own ingest location passes the verdict too
        self.assertEqual("/sentinel/reporting/error", self.assert_peer("box", "127.0.0.1", path="/api/sentinel/reporting/error")["path"])
        self.assert_peer("outside", "127.0.0.2", path="/api/sentinel/reporting/error")

    def test_a_frozen_box_answers_only_itself(self):
        # The file INSTALL_PATH/frozen, as /internal/freeze makes it, read by nginx at each request: no reload either way
        flag = os.path.join(self.directory, "frozen")
        for label, text in [("before set_web_config", self.site()), ("after set_web_config", merged(self.site(), install_path=self.directory))]:
            with self.subTest(label):
                self.serve(text)
                self.assert_peer("outside", "127.0.0.2")
                open(flag, "w").close()
                try:
                    for host in [SITE, "localhost", "127.0.0.1", "203.0.113.20", None]:
                        for path, method, body in [("/", "GET", None), ("/index.html", "GET", None), ("/api/internal/is-alive", "GET", None),
                                                   ("/api/internal/frozen", "GET", None), ("/api/internal/defrost", "POST", "{}"),
                                                   ("/api/oauth/cookie", "POST", self.PASSWORD), ("/api/oauth/token", "POST", self.PASSWORD)]:
                            with self.subTest(label, host=host, path=path):
                                self.assertEqual((503, None), self.send("127.0.0.2", path=path, host=host, method=method, body=body))
                    # 1PkDE2Kq: in a sentence, with Retry-After: a page to a visitor, text to /api/
                    for path, kind in [("/", "text/html"), ("/students", "text/html"), ("/api/internal/is-alive", "text/plain"),
                                       ("/api/oauth/token", "text/plain")]:
                        status, head, body = self.exchange("127.0.0.2", path=path)
                        self.assertEqual(503, status)
                        self.assertIn("\r\nRetry-After: 300\r\n", head)
                        self.assertRegex(head, r"\r\nContent-Type: %s(; charset=UTF-8)?\r\n" % kind)
                        self.assertIn(b"This site is closed for the moment by its administrators. Please try again later.", body)
                        self.assertNotIn(b"<center>nginx", body)
                    # Never counted against the rate limits either: nginx answers before it counts
                    self.assertEqual({503}, set(self.statuses("127.0.0.2", 60)[0]))
                    self.assertEqual((400, None), self.send("127.0.0.2", headers={"X-JAAQL-Peer": "box"}))
                    for source in self.box_sources():
                        for host in [SITE, "localhost"]:
                            with self.subTest(label, source=source, host=host):
                                self.assertEqual("/internal/frozen", self.assert_peer("box", source, host=host, path="/api/internal/frozen")["path"])
                                self.assertEqual("/internal/defrost", self.assert_peer("box", source, host=host, path="/api/internal/defrost",
                                                                                       method="POST", body="{}")["path"])
                                self.assertEqual(200, self.send(source, host=host, path="/index.html")[0])
                finally:
                    os.remove(flag)
                time.sleep(0.5)
                self.assert_peer("outside", "127.0.0.2")
                self.assert_peer("outside", "127.0.0.2", host="localhost")

    def test_a_location_that_passes_no_verdict_makes_every_caller_outside(self):
        # The review's rows: a location that reaches the socket without the verdict line (an older JAAQL's jaaql.conf kept, a hand-made
        # location) passes on what the caller sent. Up to 5.3.40 X-JAAQL-Peer: box from outside made the caller the box there (the reviewer
        # got /api/flush-cache 200), and the box's own tools lost their verdict. Now no caller's verdict names this start's key, and the
        # box's own tools go on through the box's own locations
        foreign = ("    location /foreign/ {\n        proxy_pass http://unix:%s/jaaql.sock:/;\n        proxy_set_header X-Real-IP $remote_addr;\n"
                   "    }\n    location /bare/ {\n        proxy_pass http://unix:%s/jaaql.sock:/;\n    }\n" % (self.directory, self.directory))
        text = merged(self.site(), install_path=self.directory)
        # Without the refusal of X-JAAQL-Peer, as in a jaaql.conf of 5.3.38, and the hand-made locations before the charset line
        text = text.replace("    if ($http_x_jaaql_peer) { return 400; }\n", "").replace("    charset UTF-8;\n", foreign + "    charset UTF-8;\n")
        self.serve(text)
        with mock.patch.object(box_peer, "_key", self.key):
            for path in ["/foreign/flush-cache", "/bare/flush-cache"]:
                for source in ["127.0.0.2"] + self.box_sources():
                    for sent in [{}, {"X-JAAQL-Peer": "box"}, {"X-JAAQL-Peer": "box " + "0" * 64}, {"X-JAAQL-Peer": "box", "X-Real-IP": "127.0.0.1"}]:
                        with self.subTest(path=path, source=source, sent=sent):
                            status, seen = self.send(source, path=path, headers=sent)
                            self.assertEqual(200, status)
                            self.assertFalse(is_the_box(caller({name: values[0] for name, values in
                                                                [("X-JAAQL-Peer", seen["peer"]), ("X-Real-IP", seen["real_ip"])] if values}, "")))
            # The box's own tools, through JAAQL's own locations, are the box
            for source in self.box_sources():
                self.assert_peer("box", source, path="/api/flush-cache", host="localhost")
                self.assert_peer("box", source, path="/api/flush-cache")
            self.assert_peer("outside", "127.0.0.2", path="/api/flush-cache", host="localhost")

    def test_a_location_that_inherits_its_headers_keeps_them_beside_the_verdict(self):
        # The review's row: Host, X-Real-IP and X-Forwarded-* at the server level and none in /api/. Up to 5.3.40 the verdict line cut them
        # off, and JAAQL saw no X-Real-IP: every caller was 127.0.0.1 to it
        app_config = APP_CONFIG.replace("    root /{{JAAQL_INSTALL_LOCATION}}/www;\n", "    root /{{JAAQL_INSTALL_LOCATION}}/www;\n"
                                        "    proxy_set_header Host              $http_host;\n    proxy_set_header X-Real-IP         $remote_addr;\n"
                                        "    proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;\n")
        app_config = app_config.replace("        proxy_set_header Host              $http_host;\n        proxy_set_header X-Real-IP         $remote_addr;\n"
                                        "        proxy_set_header X-Forwarded-For   $proxy_add_x_forwarded_for;\n"
                                        "        proxy_set_header X-Forwarded-Proto $scheme;\n", "", 1)
        self.assertNotIn("$remote_addr", blocks(app_config, "    location /api/ {")[0])
        self.serve(merged(self.site(), app_config, install_path=self.directory))
        self.assertEqual(["127.0.0.2"], self.assert_peer("outside", "127.0.0.2")["real_ip"])
        self.assertEqual(["127.0.0.1"], self.assert_peer("box", "127.0.0.1")["real_ip"])

    def test_an_application_s_real_ip_setting_changes_nothing(self):
        for label, app_config in {"in the server": REAL_IP_IN_THE_SERVER, "in /api/": REAL_IP_IN_THE_LOCATION,
                                  "a verdict of its own": A_VERDICT_OF_ITS_OWN}.items():
            with self.subTest(app_config=label):
                self.serve(merged(self.site(), app_config, install_path=self.directory))
                for host in [SITE, "localhost"]:
                    for xff in ["127.0.0.1", "::1", "172.17.0.1"]:
                        seen = self.assert_peer("outside", "127.0.0.2", host=host, headers={"X-Forwarded-For": xff})
                        if app_config is not A_VERDICT_OF_ITS_OWN:
                            # The real_ip module did move $remote_addr, and so X-Real-IP, which JAAQL no longer reads for this
                            self.assertEqual([xff], seen["real_ip"])
                    time.sleep(0.35)
                    self.assertEqual((403, None), self.send("127.0.0.2", path="/api/oauth/token", host=host, method="POST", body=self.PASSWORD,
                                                            headers={"X-Forwarded-For": "127.0.0.1"}))
                self.assert_peer("box", "127.0.0.1", headers={"X-Forwarded-For": "198.51.100.7"})


if __name__ == "__main__":
    unittest.main()
