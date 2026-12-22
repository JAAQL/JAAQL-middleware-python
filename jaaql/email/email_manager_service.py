import hmac
import html
import os
import traceback
import uuid
import time
from http import HTTPStatus
from urllib.parse import urlparse

from selenium.common.exceptions import NoSuchElementException, TimeoutException
from datetime import datetime

from selenium.webdriver.support.wait import WebDriverWait

from jaaql.constants import *
from urllib.parse import quote
from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.utilities.utils import load_config, await_jaaql_installation, get_jaaql_connection, run_internal_service
from jaaql.utilities.bootstrap_secrets import get_or_seed_vault_secret
from monitor.main import HEADER__security_bypass
from jaaql.utilities.utils_no_project_imports import check_allowable_file_path, time_delta_ms
from email.utils import formatdate, make_msgid, formataddr
from smtplib import SMTP, SMTPException, SMTPAuthenticationError, SMTPRecipientsRefused, SMTPServerDisconnected
import smtplib
import base64
from base64 import urlsafe_b64encode as b64e
from typing import Union, List
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.mime.application import MIMEApplication
from queue import Queue, Empty
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.chrome.service import Service
import re
import hashlib
import json
import ssl
import sys
import threading
from flask import Flask, jsonify, request
from jaaql.mvc.generated_queries import *
from jaaql.utilities.vault import Vault, DIR__vault
from jaaql.constants import VAULT_KEY__db_crypt_key
from jaaql.utilities.utils_no_project_imports import COOKIE_JAAQL_AUTH
from jaaql.mvc import ended_sessions
import jwt

ATTR__finished_request = "data-jaaql-finished-request"
ATTR__finished_request_success = "data-jaaql-finished-request-success"

ERR__email_not_found = "Email account not found with name '%s'"
ERR__invalid_call_to_internal_email_service = "Invalid call to internal email service"
ERR__email_service_key = "The email service takes a message only with the box's super bypass key"
ERR__attachment_timeout = "Could not send email! Attachment took too long to render!"
ERR__attachment_timeout_render = "Could not send email! Attachment timed out whilst rendering!"
ERR__attachment_error = "Could not send email! Attachment rendering received error: '%s'"
# mail_service.log names no recipient: a refused one by the count, an SMTP server's reply without anything shaped like an e-mail address
ERR__recipient_invalid = "A recipient's e-mail address for dispatcher '%s' has no @"
# What POST /send-email answers a caller that waits for the delivery (await_delivery): the message went to the mail server, it did not, it is
# still queued after SECONDS__await_delivery, when it may yet be sent, or the mail server may have taken it (the connection was lost once its
# DATA had begun, may_have_been_taken), when it is not sent again
STATE__delivered = "delivered"
STATE__failed = "failed"
STATE__queued = "queued"
STATE__maybe_sent = "maybe_sent"
KEY__delivery_state = "state"
KEY__delivery_reason = "reason"
# Below the 60 s nginx waits for an answer to a request to /api/ (its proxy_read_timeout, which the box's nginx leaves at its default), so that
# a caller that waits hears JAAQL's answer, 504 with error_code 1037 when the message is still queued, never nginx's own 504 page
SECONDS__await_delivery = 50
REASON__whitelist = "the dispatcher's whitelist (JAAQL_USE_EMAIL_WHITELIST) refused every recipient"
REASON__login_refused = "the mail server refused the dispatcher's login (%s)"
LINE__whitelist_refused = ("%d of the e-mail's %d recipients refused by the whitelist (JAAQL_USE_EMAIL_WHITELIST) of dispatcher '%s': it is "
                           "not sent to them")
# A message nobody waits for that a dispatcher could not send for any reason but the mail server's refusal or a refused login (the mail server
# cannot be reached or drops the connection, its certificate is not accepted, an attachment fails to render) is tried again after each of
# these waits, and given up, in the log, after the last. Up to 5.3.40 it was lost at the first failure, and its dispatcher's thread ended.
# Not once its DATA has begun: the mail server may have taken it (a connection dropped, or a 250 later than the connection's timeout), and
# it is not sent twice (SMTP__data_code)
SECONDS__dispatch_retry_waits = (5, 30, 120)
LINE__dispatch_retry = "Could not send an e-mail through dispatcher '%s' (attempt %d of %d): %s. Trying again in %g s"
LINE__dispatch_given_up = "Gave up an e-mail through dispatcher '%s' after %d attempts: %s"
LINE__dispatch_failed = "Could not send an e-mail through dispatcher '%s': %s. Its sender is told so"
LINE__dispatch_maybe_taken = ("Could not tell whether the mail server took an e-mail through dispatcher '%s': %s. It is not tried again, as it "
                              "may have been sent")
# smtplib.SMTP.data, which sends a message's DATA command, its text and the end of it, and reads the mail server's answer: a failure raised in
# it may come after the mail server took the message
SMTP__data_code = smtplib.SMTP.data.__code__
REGEX__email_address = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+")
EMAIL__shown = "<e-mail address>"

PROTOCOL__imap = "imap"
PROTOCOL__smtp = "smtp"

EMAIL__from = "From"
EMAIL__from_email = "From_Email"
EMAIL__to = "To"
EMAIL__subject = "Subject"
EMAIL__date = "Date"
EMAIL__message_id = "Message-ID"

SPLIT__address = ", "

TIMEOUT__attachment = 90000
TIMEOUT__attachment_render = 60000
TIMEOUT__page_load = 20
TIMEOUT__pdf_generation = 60

# The chromedriver the image installs for its Chrome (docker/Dockerfile)
PATH__image_chromedriver = "/usr/local/bin/chromedriver"
# The image's user chromedriver and Chrome run as (docker/Dockerfile). Their control ports, on the loopback (on a box the host's), ask nobody for
# a key: whoever reaches one drives a browser that can read no more than this user, where as root, until 5.3.43, it could read every file
USER__chrome = "jaaql-chrome"
# What those two are given of the service's environment, which holds the vault's password
ENVIRON__chrome = ("PATH", "LANG", "LANGUAGE", "LC_ALL", "TZ", "DISPLAY", "http_proxy", "https_proxy", "no_proxy", "HTTP_PROXY", "HTTPS_PROXY",
                   "NO_PROXY")

REGEX__html_tags = r'<(\/[a-zA-Z]+|(!?[a-zA-Z]+((\s)*((\"?[^(\">)]*\"?)|[a-zA-Z]*\s*=\s*\"[^\"]*\"))*))>'

# What JAAQL itself puts on the address of the page it renders, and so takes off a caller's parameters: the document's id, by which BATON's
# runtime tells a render's page (it keeps toasts off the print), and oauth_token, the session token until 5.3.39, which an older BATON
# runtime still takes from the address if it is there
HTTP_ARG__oauth_token = "oauth_token"
HTTP_ARG__document_id = "BS_document_id"
# Where BATON's runtime (BATON.jaaql.ts, STORAGE.IS_PUBLIC) keeps that a person is signed in: "false" from the first script on, so that the
# page sends its requests in the session it is given (the cookie) instead of asking for a sign-in. BATON set it itself from oauth_token
STORAGE__baton_is_public = "JAAQL__IS_PUBLIC"
SCRIPT__signed_in = "try { localStorage.setItem(%s, 'false'); } catch (e) { }" % json.dumps(STORAGE__baton_is_public)
# A file of a create_file document, as JAAQL up to 5.3.39 wrote it under www/rendered_documents, where nginx served it to anyone
REGEX__rendered_file = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\.pdf$")

KEY__attachment_name = "name"
KEY__attachment_application = "application"
KEY__template_base = "template_base"


# Every document 5 minutes after it was rendered, and every document of nobody (requested_by empty: asked for before JAAQL 5.3.40, which no
# route gives to anyone) at once, whatever its template: a document of a template removed since was never purged while this joined
# document_template
QUERY__purge_rendered_documents = "DELETE FROM document_request WHERE requested_by is null OR (completed is not null and completed < current_timestamp - interval '5 minutes') RETURNING uuid as document_id, create_file, 'pdf' as render_as"
# The template of the document's own application: until 5.3.40 any application's template of the same name could be the one rendered. The
# oldest document first, but one that has failed an attempt (deferred, its ids joined by commas) only when no other waits: until 5.3.41 its
# next attempts came straight after, so that one document whose page never finishes held every other render up for three timeouts
QUERY__fetch_unrendered_document = "SELECT able.content_path as url, a.base_url, 'pdf' as render_as, rd.uuid as document_id, rd.encrypted_parameters as parameters, rd.create_file, rd.encrypted_access_token as oauth_token FROM document_request rd INNER JOIN document_template able ON rd.application = able.application AND rd.template = able.name INNER JOIN application a ON rd.application = a.name WHERE rd.completed is null ORDER BY rd.uuid::text = ANY(string_to_array(:deferred, ',')), rd.request_timestamp LIMIT 1"
KEY__deferred = "deferred"
LINE__parameters_not_an_object = "Not rendering %s: its parameters are no object (%s), which its page cannot be given"
# The document is kept in its row, a file or not: GET /rendered_documents gives it to the account that asked for it, and nothing is written
# under www any more
QUERY__mark_rendered_document_completed = "UPDATE document_request SET completed = current_timestamp, file_name = :file_name, content = :content WHERE uuid = :document_id"
QUERY__mark_rendered_document_completed_with_error = "UPDATE document_request SET completed = current_timestamp WHERE uuid = :document_id"


CHROME_DEBUGGING = False


def smtp_failure(ex: SMTPException) -> str:
    """
    An SMTP failure as mail_service.log shows it: its kind, the server's reply code and its text, without the recipients' addresses, which
    SMTPRecipientsRefused names one by one and a server's reply can quote
    """
    if isinstance(ex, SMTPRecipientsRefused):
        codes = sorted({str(answer[0]) for answer in ex.recipients.values() if isinstance(answer, tuple) and answer})
        count = len(ex.recipients)
        return "SMTPRecipientsRefused: the server refused %d recipient%s (SMTP %s)" % (count, "" if count == 1 else "s",
                                                                                       ", ".join(codes) or "no code")
    code, reply = getattr(ex, "smtp_code", None), getattr(ex, "smtp_error", None)
    if isinstance(reply, bytes):
        reply = reply.decode("utf-8", "replace")
    text = str(reply) if reply is not None else str(ex)
    return type(ex).__name__ + (" (SMTP %s)" % code if code is not None else "") + ": " + REGEX__email_address.sub(EMAIL__shown, text)


class DrivenChrome:
    def __init__(self, db_interface: DBInterface, db_key: bytes, is_deployed: bool):
        self.attachments = Queue()
        self.completed_attachments = set()
        self.errored_attachments = {}
        self.db_interface = db_interface
        self.chrome_lock = threading.Lock()
        self.driver = None
        self.is_deployed = is_deployed
        self.db_key = db_key
        self.template_dir_path = os.path.join(DIR__www, DIR__render_template)

        self.chrome_restart_lock = threading.Lock()
        self.chrome_restart_count = 0
        self.max_chrome_restarts = 5
        self.chrome_restart_cooldown = {}
        self.last_progress_log = None

        self.a4_params = {
            "landscape": False,          # Portrait
            "paperWidth": 8.27,          # A-4 inches
            "paperHeight": 11.69,
            "marginTop": 0,
            "marginBottom": 0,
            "marginLeft": 0,
            "marginRight": 0,
            "scale": 0.8,                # 80 %
            "printBackground": True,     # keep the dark frame
            "preferCSSPageSize": True    # honour @page if you ever add one
            # "displayHeaderFooter": False   # (default) – no extra header/footer
        }

        self.page_load_timeout = TIMEOUT__page_load
        self.pdf_generation_timeout = TIMEOUT__pdf_generation
        self.render_timeout = TIMEOUT__attachment_render / 1000  # Convert to seconds

        self.remove_rendered_files()
        threading.Thread(target=self.start_chrome, daemon=True).start()
        threading.Thread(target=self.purge_rendered_documents, daemon=True).start()

    def remove_rendered_files(self):
        # The files JAAQL up to 5.3.39 wrote under www/rendered_documents, which nginx served to anyone who had the address: nothing writes
        # there any more and their rows are nobody's, so whatever is left of them goes when the email service starts
        try:
            names = os.listdir(self.template_dir_path)
        except OSError:
            return
        for name in names:
            if REGEX__rendered_file.match(name):
                try:
                    os.remove(os.path.join(self.template_dir_path, name))
                except OSError:
                    pass

    @staticmethod
    def chrome_environment() -> dict:
        given = {name: os.environ[name] for name in ENVIRON__chrome if name in os.environ}
        return {**given, "HOME": os.path.expanduser("~" + USER__chrome)}

    def initialize_chrome_driver(self):
        """Initialize Chrome driver with all settings"""
        options = Options()
        options.add_argument("--window-size=1920,1080")
        options.add_argument("--force-color-profile=srgb")
        options.add_argument("--font-render-hinting=none")
        options.add_argument("--disable-gpu")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--disable-extensions")
        options.add_argument("--headless=new")

        if os.environ.get("IGNORE_CERTS") == "TRUE":
            print("Chrome starting with --ignore-certificate-errors (IGNORE_CERTS=TRUE)")
            options.add_argument("--ignore-certificate-errors")

        # Add options to handle long-running JavaScript
        options.add_argument("--disable-background-timer-throttling")
        options.add_argument("--disable-renderer-backgrounding")

        if CHROME_DEBUGGING:
            options.add_argument("--enable-logging=stderr")
            options.add_argument("--v=1")
            options.set_capability(
                "goog:loggingPrefs",
                {"browser": "ALL", "performance": "ALL"}
            )

        if self.is_deployed:
            options.add_argument('--no-sandbox')

        service_args = []

        # Naming the image's driver skips Selenium Manager, which on every Chrome start would otherwise look the driver up, sending
        # usage statistics to plausible.io and waiting on the network when there is none. Outside the image Selenium Manager finds it
        if os.path.exists(PATH__image_chromedriver):
            service = Service(executable_path=PATH__image_chromedriver, service_args=service_args, env=self.chrome_environment(),
                              popen_kw={"user": USER__chrome, "group": USER__chrome, "extra_groups": []})
        else:
            service = Service(service_args=service_args)

        self.driver = webdriver.Chrome(options=options, service=service)

        self.driver.set_page_load_timeout(self.page_load_timeout)
        self.driver.set_script_timeout(self.render_timeout)

        print(
            f"Chrome driver initialized with {self.page_load_timeout}s page load timeout, {self.render_timeout}s render timeout")

    def restart_chrome(self, reason="unspecified"):
        """Safely restart Chrome driver"""
        with self.chrome_restart_lock:
            # Check if we're restarting too frequently
            current_time = datetime.now()
            recent_restarts = [
                t for t in self.chrome_restart_cooldown.values()
                if (current_time - t).seconds < 300  # 5 minute window
            ]

            if len(recent_restarts) >= self.max_chrome_restarts:
                print(f"ERROR: Too many Chrome restarts ({len(recent_restarts)}) in 5 minutes. Not restarting.")
                raise Exception("Chrome restart limit exceeded")

            print(f"Restarting Chrome driver. Reason: {reason}")

            # Acquire the main chrome lock to ensure no operations are in progress
            with self.chrome_lock:
                # Try to quit existing driver
                if hasattr(self, 'driver') and self.driver:
                    try:
                        self.driver.quit()
                    except Exception as e:
                        print(f"Error quitting Chrome driver: {e}")

                    # Small delay to ensure Chrome process is fully terminated
                    time.sleep(2)

                # Initialize new Chrome instance
                try:
                    self.initialize_chrome_driver()
                    self.chrome_restart_count += 1
                    self.chrome_restart_cooldown[self.chrome_restart_count] = current_time

                    # Clean old restart records
                    self.chrome_restart_cooldown = {
                        k: v for k, v in self.chrome_restart_cooldown.items()
                        if (current_time - v).seconds < 3600  # Keep last hour
                    }

                except Exception as e:
                    print(f"CRITICAL: Failed to restart Chrome: {e}")
                    traceback.print_exc()
                    raise

    @staticmethod
    def page_address(url: str, parameters: dict, document_id: str) -> str:
        # The page's address: its parameters, every name and value encoded (a name can no longer carry & or = into another parameter), and
        # the document's id. Never the session's token, which a page's address takes into nginx's access log, the Referer of every request
        # the page makes and whatever the page reports; the page gets the session as its cookie (give_session)
        pairs = [(key, value) for key, value in (parameters or {}).items() if key not in (HTTP_ARG__oauth_token, HTTP_ARG__document_id)]
        pairs.append((HTTP_ARG__document_id, document_id))
        return url + "?" + "&".join([quote(str(key).encode("UTF-8"), safe="@") + "=" +
                                     quote(value if isinstance(value, bytes) else str(value).encode("UTF-8")) for key, value in pairs])

    def give_session(self, url: str, access_token: str):
        # The session the page is rendered in, as the session cookie JAAQL itself sets at a sign-in (jaaql_auth: HttpOnly, SameSite Lax, Path
        # /api on a box), for the page's own host only and for this one render: every cookie is cleared before and after it. And BATON's
        # signed-in flag, so that the page sends its requests in that session instead of asking for a sign-in. Returns the flag's script, to
        # be removed afterwards. A page that is no http(s) address (a file of a JAAQL run without its container) can hold no cookie, and is
        # rendered without a session
        parts = urlparse(url)
        if parts.scheme not in ("http", "https") or not access_token:
            return None
        self.driver.execute_cdp_cmd("Network.setCookie", {
            "name": COOKIE_JAAQL_AUTH,
            "value": access_token,
            "url": parts.scheme + "://" + parts.netloc + "/",
            "path": "/api" if self.is_deployed else "/",
            "httpOnly": True,
            "secure": parts.scheme == "https",
            "sameSite": "Lax"
        })
        return self.driver.execute_cdp_cmd("Page.addScriptToEvaluateOnNewDocument", {"source": SCRIPT__signed_in}).get("identifier")

    def take_session_back(self, script_identifier):
        try:
            self.driver.execute_cdp_cmd("Network.clearBrowserCookies", {})
            if script_identifier:
                self.driver.execute_cdp_cmd("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script_identifier})
        except Exception as ex:
            print(f"Could not clear the rendered page's session: {ex}")

    @staticmethod
    def logged_as(document_id: str) -> str:
        # How a document is named in the log: a tag that tells the lines of one render apart, never its id
        return "document " + hashlib.sha256(str(document_id).encode(ENCODING__ascii)).hexdigest()[:12]

    def session_ended(self, access_token: str) -> bool:
        # Whether the session a document was asked for in has been signed out since (jaaql/mvc/ended_sessions.py): its token is then refused
        # on every route, so the page could only ask for a sign-in until the render times out. The token is JAAQL's own, from the document's
        # row, so it is read without its signature being checked
        try:
            decoded = jwt.decode(access_token, options={"verify_signature": False})
        except Exception:
            return False
        if ended_sessions.is_anonymous(decoded):
            return False
        try:
            return ended_sessions.has_ended(self.db_interface, decoded)
        except Exception as ex:
            print(f"Could not ask whether a render's session was signed out: {ex}")
            return False

    def chrome_page_to_pdf(self, url: str, access_token: str, parameters: dict, document_id: str):
        with self.chrome_lock:
            script_identifier = None
            try:
                self.last_progress_log = None
                logged = self.logged_as(document_id)

                origin = "{uri.scheme}://{uri.netloc}".format(uri=urlparse(url))
                self.driver.execute_cdp_cmd(
                    "Storage.clearDataForOrigin",
                    {
                        "origin": origin,
                        "storageTypes": "local_storage,session_storage,cookies"
                    }
                )
                self.driver.execute_cdp_cmd("Network.clearBrowserCookies", {})

                old_handle = self.driver.current_window_handle
                self.driver.switch_to.new_window('tab')
                self.driver.switch_to.window(old_handle)
                self.driver.close()
                survivor_handles = [h for h in self.driver.window_handles if h != old_handle]
                self.driver.switch_to.window(survivor_handles[0])

                script_identifier = self.give_session(url, access_token)
                full_url = self.page_address(url, parameters, document_id)
                try:
                    self.driver.get(full_url)
                except TimeoutException:
                    raise Exception(
                        f"Page load timeout after {self.page_load_timeout}s for {logged}")

                start_time = datetime.now()
                filename = ""
                error_message = None

                print(f"Waiting up to {self.render_timeout}s for {logged} to render...")

                # Use explicit wait with custom condition
                def check_render_completion(driver):
                    try:
                        # First check if body exists
                        body = driver.find_element(By.TAG_NAME, "body")
                        if body is None:
                            return False

                        finished = body.get_attribute(ATTR__finished_request)
                        finished_success = body.get_attribute(ATTR__finished_request_success)

                        if finished_success is not None:
                            # Success case
                            return True
                        elif finished is not None:
                            # Error case - also return True to stop waiting
                            return True

                        elapsed = time_delta_ms(start_time, datetime.now()) / 1000
                        current_second = int(elapsed)

                        # Only log every 10 seconds, and only once per second
                        if current_second % 10 == 0 and current_second > 0:
                            if self.last_progress_log is None or \
                                    self.last_progress_log < current_second:
                                print(f"Still waiting for {logged}... {elapsed:.0f}s elapsed")
                                self.last_progress_log = current_second

                        return False
                    except NoSuchElementException:
                        # Body not found yet
                        return False
                    except Exception as e:
                        print(f"Error checking render completion: {e}")
                        return False

                try:
                    # Wait up to render_timeout seconds
                    wait = WebDriverWait(self.driver, self.render_timeout, poll_frequency=0.25)
                    wait.until(check_render_completion)

                    # Check what happened
                    body = self.driver.find_element(By.TAG_NAME, "body")
                    finished = body.get_attribute(ATTR__finished_request)
                    finished_success = body.get_attribute(ATTR__finished_request_success)

                    if finished_success is not None:
                        # Success
                        if finished_success != ATTR__finished_request_success:
                            filename = finished_success
                    elif finished is not None:
                        # Error
                        error_message = base64.b64decode(finished).decode("UTF-8")
                        raise HttpStatusException(f"Application level exception: '{error_message}'")

                    elapsed = time_delta_ms(start_time, datetime.now()) / 1000
                    print(f"The page of {logged} rendered successfully in {elapsed:.1f}s")

                except TimeoutException:
                    elapsed = time_delta_ms(start_time, datetime.now()) / 1000
                    print(f"Timeout after {elapsed:.1f}s waiting for {logged}")

                    try:
                        # The page's address without its query string, which names the document
                        print("Current URL:", self.driver.current_url.split("?")[0].split("#")[0])

                        # Dump HTML for inspection
                        tag = logged.split(" ")[-1]
                        html_path = f"/tmp/render_failure_{tag}.html"
                        with open(html_path, "w", encoding="utf-8") as f:
                            f.write(self.driver.page_source)
                        print(f"Wrote failing page HTML to {html_path}")

                        # Screenshot
                        png_path = f"/tmp/render_failure_{tag}.png"
                        self.driver.save_screenshot(png_path)
                        print(f"Wrote failing page screenshot to {png_path}")

                    except Exception as dump_ex:
                        print(f"Error while dumping failure artefacts: {dump_ex}")

                    for log in self.driver.get_log('browser'):
                        print(f"CHROMEFAILURE: {log if isinstance(log, str) else json.dumps(log)}")

                    raise Exception(f"Render timeout after {elapsed:.1f}s (limit: {self.render_timeout}s)")

                # Process filename
                if len(filename) == 0:
                    filename = url.split("/")[-1].split(".html")[0]
                if not filename.endswith(".pdf"):
                    filename += ".pdf"

                # Generate PDF with timeout
                print(f"Generating PDF for {logged}...")
                pdf_start = datetime.now()

                try:
                    # Set timeout for CDP commands
                    self.driver.execute_cdp_cmd(
                        "Emulation.setEmulatedMedia",
                        {"media": "print"}
                    )

                    # Generate PDF - this can also take time for complex documents
                    pdf_result = self.driver.execute_cdp_cmd("Page.printToPDF", self.a4_params)
                    pdf_data = base64.b64decode(pdf_result["data"])

                    pdf_elapsed = (datetime.now() - pdf_start).total_seconds()
                    print(f"PDF generated for {logged} in {pdf_elapsed:.1f}s")

                    if pdf_elapsed > self.pdf_generation_timeout:
                        print(
                            f"WARNING: PDF generation took {pdf_elapsed:.1f}s, exceeding timeout of {self.pdf_generation_timeout}s")

                except Exception as e:
                    pdf_elapsed = (datetime.now() - pdf_start).total_seconds()
                    raise Exception(f"PDF generation failed after {pdf_elapsed:.1f}s: {str(e)}")

                # Clean up
                self.driver.execute_cdp_cmd("HeapProfiler.collectGarbage", {})

                total_elapsed = time_delta_ms(start_time, datetime.now()) / 1000
                print(f"Total time for {logged}: {total_elapsed:.1f}s")

                return filename, pdf_data

            except Exception as e:
                if not isinstance(e, HttpStatusException):  # This is an application level error. Chrome is fine!
                    # Try to recover the Chrome instance
                    self.attempt_chrome_recovery()
                raise
            finally:
                self.take_session_back(script_identifier)

    def attempt_chrome_recovery(self):
        """Try to recover Chrome to a good state, restart if needed"""
        try:
            # First, try simple recovery
            handles = self.driver.window_handles
            if len(handles) > 1:
                # Close all tabs except one
                for handle in handles[1:]:
                    try:
                        self.driver.switch_to.window(handle)
                        self.driver.close()
                    except:
                        pass  # Tab might already be closed

                self.driver.switch_to.window(handles[0])

            # Navigate to blank page to clear any bad state
            self.driver.get("about:blank")

            # Test if Chrome is responsive
            test_result = self.driver.execute_script("return 1+1")
            if test_result != 2:
                raise Exception("Chrome JavaScript execution failed")

        except Exception as e:
            # Recovery failed, restart Chrome
            print(f"Chrome recovery failed: {e}. Initiating restart...")
            self.restart_chrome(reason=f"Recovery failed: {str(e)}")

    def purge_rendered_documents(self):
        failing = False
        while True:
            # A failed pass (the database restarting, or requested_by not there yet on the first boot of 5.3.40, until securing has added it)
            # is tried again at the next: until 5.3.40 one failure ended the purge for good, and documents were kept until the next boot
            try:
                resp = execute_supplied_statement(self.db_interface, QUERY__purge_rendered_documents, as_objects=True)
                failing = False
            except Exception as ex:
                if not failing:
                    print(f"Could not purge the rendered documents, trying again every 5 seconds: {ex}")
                failing = True
                resp = []
            for to_purge in resp:
                # A file only a document asked for with create_file under JAAQL 5.3.39 or before can have
                if to_purge[KEY__create_file]:
                    try:
                        os.remove(os.path.join(self.template_dir_path,
                                               str(to_purge[KEY__document_id]) + "." + to_purge[KEY__render_as]))
                    except FileNotFoundError:
                        pass
            time.sleep(5)

    def render_document_requests(self):
        consecutive_failures = 0

        # Per-document attempt tracking
        doc_failures = {}  # { document_id (str): int }
        max_attempts_per_doc = 3  # 1 + 1 + (restart) + 1 final
        restart_after_attempt = 2  # restart Chrome after 2nd timeout

        while True:
            resp = None

            try:
                # A document that failed an attempt is tried again (doc_failures), but behind every other document waiting (deferred)
                resp = execute_supplied_statement_singleton(
                    self.db_interface,
                    QUERY__fetch_unrendered_document,
                    {KEY__deferred: ",".join(sorted(doc_failures))},
                    as_objects=True,
                    decrypt_columns=[KEY__parameters, KEY__oauth_token],
                    encryption_key=self.db_key
                )

                parameters = {}
                if resp[KEY__parameters]:
                    parameters = json.loads(resp[KEY__parameters])

                document_id = str(resp[KEY__document_id])

                if not isinstance(parameters, dict):
                    # Asked for before POST /documents refused it (5.3.41): its page cannot be given it, whatever is tried, so it is given up at
                    # once. Until then it was tried three times with growing pauses, holding every other render up for up to 30 s
                    print(LINE__parameters_not_an_object % (self.logged_as(document_id), type(parameters).__name__))
                    execute_supplied_statement(self.db_interface, QUERY__mark_rendered_document_completed_with_error,
                                               {KEY__document_id: resp[KEY__document_id]})
                    doc_failures.pop(document_id, None)
                    continue

                if self.session_ended(resp[KEY__oauth_token]):
                    # Asked for in a session signed out since: no request of the page would be answered
                    print(f"Not rendering {self.logged_as(document_id)}: the session that asked for it has signed out")
                    execute_supplied_statement(self.db_interface, QUERY__mark_rendered_document_completed_with_error,
                                               {KEY__document_id: resp[KEY__document_id]})
                    doc_failures.pop(document_id, None)
                    continue

                base_url = EmailAttachment.static_format_attached_url(
                    resp[KG__application__base_url] + "/" + resp["url"],
                    self.is_deployed
                )

                filename, content = self.chrome_page_to_pdf(
                    base_url,
                    resp[KEY__oauth_token],
                    parameters,
                    document_id
                )

                inputs = {
                    KEY__document_id: resp[KEY__document_id],
                    KEY__content: content,
                    KG__document_request__file_name: filename
                }

                execute_supplied_statement(
                    self.db_interface,
                    QUERY__mark_rendered_document_completed,
                    inputs
                )

                # Success: reset counters for this document
                consecutive_failures = 0
                doc_failures.pop(document_id, None)

            except HttpStatusException as ex:
                # Application-level error, not a Chrome/timeout error
                consecutive_failures = 0

                document_id = None
                if resp is not None and KEY__document_id in resp:
                    document_id = str(resp[KEY__document_id])

                if ex.response_code == HTTPStatus.UNPROCESSABLE_ENTITY:
                    # "No work" case, or doc no longer valid
                    if resp is not None:
                        execute_supplied_statement(
                            self.db_interface,
                            QUERY__mark_rendered_document_completed_with_error,
                            {KEY__document_id: resp[KEY__document_id]}
                        )
                    time.sleep(0.25)
                else:
                    # Some other app-level error: give up on this document
                    traceback.print_exc()
                    if document_id is not None:
                        try:
                            execute_supplied_statement(
                                self.db_interface,
                                QUERY__mark_rendered_document_completed_with_error,
                                {KEY__document_id: resp[KEY__document_id]}
                            )
                        except Exception:
                            traceback.print_exc()
                        doc_failures.pop(document_id, None)

            except Exception as ex:
                consecutive_failures += 1
                print(f"Error in render_document_requests: {ex}")

                document_id = None
                if resp is not None and KEY__document_id in resp:
                    document_id = str(resp[KEY__document_id])

                if document_id is not None and self.session_ended(resp[KEY__oauth_token]):
                    # Signed out while it rendered, so the page was asking for a sign-in: tried again it would wait as long once more, and
                    # Chrome would be restarted for it, holding up every other render. It is given up at once
                    print(f"Giving up {self.logged_as(document_id)}: the session that asked for it signed out while it rendered")
                    try:
                        execute_supplied_statement(self.db_interface, QUERY__mark_rendered_document_completed_with_error,
                                                   {KEY__document_id: resp[KEY__document_id]})
                    except Exception:
                        traceback.print_exc()
                    doc_failures.pop(document_id, None)
                    consecutive_failures = 0
                    continue

                if document_id is not None:
                    # Track attempts for this specific document
                    doc_failures[document_id] = doc_failures.get(document_id, 0) + 1
                    attempt_no = doc_failures[document_id]

                    # Only treat these as "Chrome problems" if they are timeouts
                    is_timeout = "Render timeout after" in str(ex)

                    if attempt_no < max_attempts_per_doc:
                        # Tried again, behind every other document waiting (deferred in the fetch); after a 2nd failure that is a timeout,
                        # with Chrome restarted first
                        if attempt_no == restart_after_attempt and is_timeout:
                            print(
                                f"{self.logged_as(document_id)} has timed out twice, "
                                "restarting Chrome then trying once more"
                            )
                            try:
                                self.restart_chrome(
                                    reason=f"{self.logged_as(document_id)} timed out twice"
                                )
                            except Exception as restart_error:
                                print(f"Failed to restart Chrome: {restart_error}")
                                traceback.print_exc()
                                # Don't spin if restart keeps failing
                                time.sleep(30)
                    else:
                        # We are at or beyond max attempts for this document: give up
                        print(
                            f"{self.logged_as(document_id)} failed {attempt_no} times, "
                            "marking as error and skipping further attempts"
                        )
                        try:
                            execute_supplied_statement(
                                self.db_interface,
                                QUERY__mark_rendered_document_completed_with_error,
                                {KEY__document_id: resp[KEY__document_id]}
                            )
                        except Exception as db_ex:
                            print(f"Failed to mark {self.logged_as(document_id)} as error: {db_ex}")
                            traceback.print_exc()

                        doc_failures.pop(document_id, None)

                # Back-off only while failures follow each other (Chrome itself in trouble): never after a document's first failure,
                # which held every other render up for its pause too
                if consecutive_failures > 1:
                    time.sleep(min((consecutive_failures - 1) * 2, 10))

    def start_chrome(self):
        try:
            self.initialize_chrome_driver()
        except Exception as e:
            print(f"Failed to start Chrome initially: {e}")
            traceback.print_exc()
            # Try once more after a delay
            time.sleep(5)
            self.initialize_chrome_driver()

        # Start the document rendering thread
        threading.Thread(target=self.render_document_requests, daemon=True).start()

        while True:
            current_attachment: 'EmailAttachment' = self.attachments.get()
            try:
                template = document_template__select(self.db_interface, current_attachment.application, current_attachment.name)
                content_path = template[KG__document_template__content_path]
                if not content_path.endswith(".html"):
                    content_path += ".html"
                content_path = current_attachment.template_base + "/" + content_path
                filename, content = self.chrome_page_to_pdf(content_path, current_attachment.access_token, current_attachment.parameters, str(uuid.uuid4()))
                current_attachment.content = content
                current_attachment.filename = filename
            except HttpStatusException as ex:
                self.errored_attachments[current_attachment.id] = str(ex)
            except Exception as ex:
                traceback.print_exc()
                self.errored_attachments[current_attachment.id] = str(ex)
            self.completed_attachments.add(current_attachment.id)


class EmailAttachment:
    def __init__(self, name: str, application: str, parameters: dict, template: str, template_base: str = None):
        self.name = name
        self.application = application
        self.template_base = template_base
        self.parameters = parameters
        self.id = str(uuid.uuid4())
        self.filename = None
        self.content = None
        self.access_token = None
        self.template = str(template)

    @staticmethod
    def static_format_attached_url(template_base_url: str, is_container: bool):
        if not template_base_url.startswith("https://") and not template_base_url.startswith("http://"):
            if is_container:
                if check_allowable_file_path(template_base_url):
                    raise Exception("Illegal template base url: '" + template_base_url + "'")

            if template_base_url.startswith("file:///"):
                return template_base_url
            else:
                return "file://" + os.environ.get(ENVIRON__install_path, os.getcwd().replace("\\", "/")) + "/www" + template_base_url
        else:
            return template_base_url

    def format_attachment_url(self, template_base_url: str, is_container: bool):
        self.template_base = EmailAttachment.static_format_attached_url(template_base_url, is_container)

    def repr_json(self):
        return dict(name=self.name, application=self.application, parameters=self.parameters,
                    template=self.template, template_base=self.template_base)

    @staticmethod
    def deserialize(attachment: dict, template: str = None, artiface_base_url: str = None):
        if template is not None:
            return EmailAttachment(attachment[KEY__attachment_name], attachment[KEY__attachment_application], attachment[KEY__parameters],
                                   template, artiface_base_url)
        else:
            return EmailAttachment(attachment[KEY__attachment_name], attachment[KEY__attachment_application], attachment[KEY__parameters],
                                   attachment[KEY__template], attachment[KEY__template_base])

    @staticmethod
    def deserialize_list(attachments: list, template: str, artiface_base_url: str):
        if attachments is None:
            return None
        else:
            return [EmailAttachment.deserialize(attachment, template, artiface_base_url) for attachment in attachments]

    def encode_filename(self):
        return b64e(self.filename.encode(ENCODING__ascii)).decode(ENCODING__ascii)

    def encode_content(self):
        return b64e(self.content).decode(ENCODING__ascii)

    def build_attachment(self, access_token: str, driven_chrome: DrivenChrome, is_gunicorn: bool) -> MIMEApplication:
        self.access_token = access_token
        driven_chrome.attachments.put(self)

        start_time = datetime.now()
        while time_delta_ms(start_time, datetime.now()) < TIMEOUT__attachment:
            if self.id in driven_chrome.completed_attachments:
                break
            time.sleep(1)

        if self.id not in driven_chrome.completed_attachments:
            raise Exception(ERR__attachment_timeout)
        driven_chrome.completed_attachments.remove(self.id)

        if self.id in driven_chrome.errored_attachments:
            raise Exception(ERR__attachment_error % driven_chrome.errored_attachments.pop(self.id))

        attachment = MIMEApplication(self.content, _subtype=self.filename.split(".")[-1])
        attachment.add_header('Content-Disposition', 'attachment', filename=self.filename)

        if not is_gunicorn:
            os.makedirs("rendered_templates", exist_ok=True)
            with open("rendered_templates/" + self.filename, "wb") as f:
                f.write(self.content)

        return attachment


TYPE__email_attachments = Union[EmailAttachment, List[EmailAttachment]]


class Delivery:
    """
    What became of one message whose sender waits for it (POST /send-email with await_delivery): its state, and for a failure why, as
    mail_service.log shows it (smtp_failure, never a recipient's address)
    """

    def __init__(self):
        self.done = threading.Event()
        self.state = STATE__queued
        self.reason = None

    def settle(self, state: str, reason: str = None):
        if not self.done.is_set():
            self.state, self.reason = state, reason
            self.done.set()

    def answer(self) -> dict:
        return {KEY__delivery_state: self.state, KEY__delivery_reason: self.reason}


def failure_of(ex: Exception) -> str:
    # A failure as an awaiting sender is told it: an SMTP answer by its code and text, anything else (a certificate the service does not accept,
    # a mail server that cannot be reached, an attachment that failed) by its kind and text, never anything shaped like an e-mail address
    if isinstance(ex, SMTPException):
        return smtp_failure(ex)
    text = str(ex).strip().splitlines()[0] if str(ex).strip() else ""
    return type(ex).__name__ + (": " + REGEX__email_address.sub(EMAIL__shown, text) if text else "")


def settle(email, state: str, reason: str = None):
    delivery = getattr(email, "delivery", None)
    if delivery is not None:
        delivery.settle(state, reason)


class Email:
    def __init__(self, application: str, template: str, dispatcher: str, to: Union[str, List[str]],
                 subject: str, body: str, attachments: TYPE__email_attachments = None, recipient_names: Union[str, List[str]] = None,
                 is_html: bool = True, attachment_access_token: str = None, override_send_name: str = None):
        self.application = application
        self.template = template
        self.dispatcher = dispatcher
        if recipient_names is None:
            recipient_names = to
        if isinstance(to, list) != isinstance(recipient_names, list):
            raise Exception(ERR__invalid_call_to_internal_email_service)
        if not isinstance(to, list):
            to = [to]
            recipient_names = [recipient_names]
        if len(to) != len(recipient_names):
            raise Exception(ERR__invalid_call_to_internal_email_service)
        recipient_names = [to[idx] if itm is None else itm for idx, itm in zip(range(len(recipient_names)), recipient_names)]
        self.to = to
        self.recipient_names = recipient_names
        self.subject = subject
        self.body = body
        self.attachments = attachments
        self.override_send_name = override_send_name
        if not isinstance(self.attachments, List) and self.attachments is not None:
            self.attachments = [attachments]
        self.is_html = is_html
        self.attachment_access_token = attachment_access_token
        # Set by the service for a sender that waits for the outcome; never sent between processes
        self.delivery = None

    def repr_json(self):
        return dict(application=self.application, template=self.template, dispatcher=self.dispatcher,
                    to=self.to, recipient_names=self.recipient_names, subject=self.subject, body=self.body,
                    attachments=[attachment.repr_json() for attachment in self.attachments] if self.attachments is not None else None,
                    is_html=self.is_html, attachment_access_token=self.attachment_access_token, override_send_name=self.override_send_name)

    @staticmethod
    def deserialize(email: dict):
        attachments = None
        if email["attachments"] is not None:
            attachments = [EmailAttachment.deserialize(attachment) for attachment in email["attachments"]]
        return Email(email["application"], email["template"], email["dispatcher"], email["to"],
                     email["subject"], email["body"], attachments, email["recipient_names"], email["is_html"], email["attachment_access_token"],
                     email["override_send_name"])


class ParameterisedLock:
    def __init__(self):
        self.namespace_lock = threading.Lock()
        self._lock_dict = {}

    def acquire_lock(self, key: str, blocking: bool = False):
        if key not in self._lock_dict:
            with self.namespace_lock:
                if key not in self._lock_dict:
                    self._lock_dict[key] = threading.Lock()

        return self._lock_dict[key].acquire(blocking=blocking)

    def release_lock(self, key: str):
        self._lock_dict[key].release()

    def check_lock_held(self, key: str):
        if key not in self._lock_dict:
            return False
        else:
            return self._lock_dict[key].locked()


class ThreadsafeQueueInitialiser:
    def __init__(self):
        self.parameterised_lock = ParameterisedLock()
        self.queues = {}

    def fetch_queue(self, key: str):
        if key not in self.queues:
            self.parameterised_lock.acquire_lock(key, True)
            if key not in self.queues:
                self.queues[key] = Queue()
            self.parameterised_lock.release_lock(key)
        return self.queues[key]


class EmailManagerService:

    def __init__(self, connection: DBInterface, db_crypt_key: bytes, is_gunicorn: bool):
        self.connection = connection
        self.db_crypt_key = db_crypt_key
        self.is_gunicorn = is_gunicorn
        self.dispatchers = {}
        self.dispatcher_blacklist = {}
        self.parameterised_lock = ParameterisedLock()
        self.threadsafe_queue_initialiser = ThreadsafeQueueInitialiser()
        threading.Thread(target=self.dispatcher_manager_thread, daemon=True).start()

        self.driven_chrome = DrivenChrome(connection, self.db_crypt_key, self.is_gunicorn)

    @staticmethod
    def sender_address(dispatcher_info: dict) -> str:
        # Transactional mail services log in with a generated username that is not an address
        return dispatcher_info.get(KG__email_dispatcher__from_address) or dispatcher_info[KG__email_dispatcher__username]

    def construct_message(self, dispatcher_info: dict, email: Email) -> (str, MIMEMultipart):
        send_body = email.body

        message = MIMEMultipart("alternative")

        if email.is_html:
            message.attach(MIMEText(html.unescape(re.sub(REGEX__html_tags, "", send_body)).strip()))
            message.attach(MIMEText(send_body, 'html'))
        else:
            message.attach(MIMEText(send_body, 'plain'))

        message_final = MIMEMultipart('mixed')
        message_final.attach(message)
        message_final[EMAIL__to] = SPLIT__address.join(email.to)
        send_name = dispatcher_info[KG__email_dispatcher__display_name]
        if email.override_send_name is not None:
            send_name = email.override_send_name
        message_final[EMAIL__from] = formataddr((send_name, self.sender_address(dispatcher_info)))
        message_final[EMAIL__subject] = email.subject
        message_final[EMAIL__date] = formatdate()
        message_final[EMAIL__message_id] = make_msgid()

        if email.attachments is not None:
            email_attachments = email.attachments
            for attachment in email_attachments:
                message_final.attach(attachment.build_attachment(email.attachment_access_token, self.driven_chrome, self.is_gunicorn))

        return send_body, message_final

    def is_connected(self, conn: SMTP):
        try:
            status = conn.noop()[0]
        except:
            status = -1
        return True if status == 250 else False

    def try_close_conn(self, conn):
        try:
            conn.close()
        except:
            pass

    def fetch_conn(self, dispatcher_key: str, host: str, port: int, username: str, password: str):
        if not self.is_gunicorn:
            return None

        conn = SMTP(host, port=port, timeout=30)
        try:
            conn.starttls(context=ssl.create_default_context())
            conn.login(username, password)
        except BaseException:
            # A connection whose STARTTLS or login failed is closed, not left open at each new attempt
            self.try_close_conn(conn)
            raise

        return conn

    def form_dispatcher_key(self, application: str, name: str):
        return application + ":" + name

    def fetch_dispatchers_from_db(self):
        return {
            self.form_dispatcher_key(dispatcher[KG__email_dispatcher__application], dispatcher[KG__email_dispatcher__name]): (
                dispatcher,
                self.get_dispatcher_queue_from_key(self.form_dispatcher_key(dispatcher[KG__email_dispatcher__application],
                                                                            dispatcher[KG__email_dispatcher__name]))
            )
            for dispatcher in email_dispatcher__select_all(self.connection, self.db_crypt_key)
        }

    def update_dispatchers(self):
        new_dispatchers = self.fetch_dispatchers_from_db()
        potentially_require_threads = {key: val for key, val in new_dispatchers.items() if not self.parameterised_lock.check_lock_held(key)}
        self.dispatchers = new_dispatchers
        for dispatcher_key, dispatcher_tuple in potentially_require_threads.items():
            threading.Thread(target=self.dispatcher_thread, args=[dispatcher_key, dispatcher_tuple[0]]).start()

    def get_dispatcher_queue_from_key(self, dispatcher_key: str) -> Queue:
        _, ret = self.dispatchers.get(dispatcher_key, (None, self.threadsafe_queue_initialiser.fetch_queue(dispatcher_key)))
        return ret

    def get_dispatcher_info_from_key(self, dispatcher_key: str) -> Union[dict, None]:
        info, _ = self.dispatchers.get(dispatcher_key, (None, None))
        return info

    def dispatcher_manager_thread(self):
        printed = False
        while True:
            try:
                self.update_dispatchers()
                if printed:
                    print("Successfully refreshed dispatchers after downtime")
                printed = False
            except Exception:
                if not printed:
                    print("Could not update dispatchers. Is db disconnected?")
                    traceback.print_exc()
                printed = True

            time.sleep(15)

    def send_email_with_connection(self, conn: SMTP, email: Email, dispatcher_key: str, dispatcher_info: dict):
        send_to = email.to
        send_recipients = email.recipient_names
        whitelist = dispatcher_info[KG__email_dispatcher__whitelist]

        if whitelist is not None and whitelist != "" and os.environ.get("JAAQL_USE_EMAIL_WHITELIST") == "TRUE":
            send_to = []
            send_recipients = []
            refused = 0
            for to, recipient in zip(email.to, email.recipient_names):
                if "@" not in to:
                    raise Exception(ERR__recipient_invalid % dispatcher_key)
                start_len = len(send_to)

                for check in whitelist.split(","):
                    check = check.strip()
                    domain = check.split("@")[1].lower()

                    to_domain = to.strip().split("@")[1].lower()
                    if check.startswith("*@"):
                        if domain == to_domain:
                            send_to.append(to)
                            send_recipients.append(recipient)
                            break
                    elif domain == to_domain:
                        person = check.split("@")[0].lower()
                        to_person = to.strip().split("@")[0].lower().split("+")[0]
                        if person == to_person:
                            send_to.append(to)
                            send_recipients.append(recipient)
                            break

                if len(send_to) == start_len:
                    refused += 1
            if refused:
                print(LINE__whitelist_refused % (refused, len(email.to), dispatcher_key), file=sys.stderr)

        if len(send_to) == 0:
            return False

        email.to = send_to
        email.recipient_names = send_recipients
        formatted_body, to_send = self.construct_message(dispatcher_info, email)

        if self.is_gunicorn:
            conn.send_message(to_send, self.sender_address(dispatcher_info), send_to)
        else:
            print("==============================================")
            print("Sending Email from '" + dispatcher_key + "'")
            print(email.subject)
            print(email.body)
            print(dispatcher_info[KG__email_dispatcher__display_name])
            print(self.sender_address(dispatcher_info))
            print(send_to)
            print("==============================================")
        return True

    def hash_dispatcher_info(self, dispatcher_info):
        return hashlib.md5(json.dumps(dispatcher_info, default=str).encode()).hexdigest()

    @staticmethod
    def may_have_been_taken(ex: Exception) -> bool:
        # Whether ex was raised once the message's DATA had begun (smtplib.SMTP.data): from then on the mail server may have taken it, whatever
        # it answers or fails to answer after it. A failure before (connecting, STARTTLS, the login, MAIL FROM, RCPT TO) leaves it unsent
        tb = ex.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code is SMTP__data_code:
                return True
            tb = tb.tb_next
        return False

    @staticmethod
    def again_or_given_up(dispatcher_key: str, email, ex: Exception):
        """
        A message the dispatcher could not send, not for the mail server's refusal or a refused login: the message to try again once the wait
        before its next attempt is over, or None once it is given up. A message whose sender waits is not tried again: its sender is told it
        failed, and may send it again itself. Nor is one the mail server may have taken (may_have_been_taken): a sender that waits for it is
        told it may have been sent, not that it failed, so that it does not send it again
        """
        if email is None:
            print(LINE__dispatch_failed % (dispatcher_key, failure_of(ex)), file=sys.stderr)
            traceback.print_exc()
            return None
        if EmailManagerService.may_have_been_taken(ex):
            print(LINE__dispatch_maybe_taken % (dispatcher_key, failure_of(ex)), file=sys.stderr)
            settle(email, STATE__maybe_sent, failure_of(ex))
            return None
        if getattr(email, "delivery", None) is not None:
            print(LINE__dispatch_failed % (dispatcher_key, failure_of(ex)), file=sys.stderr)
            traceback.print_exc()
            settle(email, STATE__failed, failure_of(ex))
            return None
        email.attempts = getattr(email, "attempts", 0) + 1
        attempts = len(SECONDS__dispatch_retry_waits) + 1
        if email.attempts >= attempts:
            print(LINE__dispatch_given_up % (dispatcher_key, email.attempts, failure_of(ex)), file=sys.stderr)
            traceback.print_exc()
            return None
        wait = SECONDS__dispatch_retry_waits[email.attempts - 1]
        print(LINE__dispatch_retry % (dispatcher_key, email.attempts, attempts, failure_of(ex), wait), file=sys.stderr)
        time.sleep(wait)
        return email

    def dispatcher_thread(self, dispatcher_key: str, dispatcher_info: dict):
        did_acquire = self.parameterised_lock.acquire_lock(dispatcher_key)
        if not did_acquire:
            return  # Did not acquire the thread lock. Another thread is operating

        queue = self.get_dispatcher_queue_from_key(dispatcher_key)
        email = None

        if self.dispatcher_blacklist.get(dispatcher_key, None) != self.hash_dispatcher_info(dispatcher_info):
            if dispatcher_key in self.dispatcher_blacklist:
                self.dispatcher_blacklist.pop(dispatcher_key)

            try:
                conn = None
                # A message to try again (again_or_given_up), before the next one of the queue
                again = None
                while (again is not None or dispatcher_key in self.dispatchers or queue.qsize() != 0) and \
                        dispatcher_key not in self.dispatcher_blacklist:
                    try:
                        # The dispatcher has been removed from the database AND all emails in the queue have been removed
                        email, again = (again, None) if again is not None else (queue.get(timeout=10), None)
                        if getattr(email, "delivery", None) is not None and email.delivery.done.is_set():
                            # Its sender has been told it failed (send_and_await, the dispatcher's login refused)
                            email = None
                            continue
                        new_dispatcher_info = self.get_dispatcher_info_from_key(dispatcher_key)
                        if new_dispatcher_info is not None and \
                                self.hash_dispatcher_info(new_dispatcher_info) != self.hash_dispatcher_info(dispatcher_info):
                            # Reloaded with other settings: the open connection is still logged in with the old ones
                            self.try_close_conn(conn)
                            conn = None
                            dispatcher_info = new_dispatcher_info

                        if not self.is_connected(conn):
                            conn = self.fetch_conn(dispatcher_key, dispatcher_info[KG__email_dispatcher__url],
                                                   dispatcher_info[KG__email_dispatcher__port], dispatcher_info[KG__email_dispatcher__username],
                                                   dispatcher_info[KG__email_dispatcher__password])

                        if self.send_email_with_connection(conn, email, dispatcher_key, dispatcher_info):
                            settle(email, STATE__delivered)
                        else:
                            settle(email, STATE__failed, REASON__whitelist)
                        email = None
                    except Empty:
                        pass  # Nothing wrong here. There were simply no emails received in the 10 seconds of queue wait time
                    except SMTPAuthenticationError as ex:
                        raise ex  # Caught in outer loop, we want to break free
                    except SMTPServerDisconnected as ex:
                        # The mail server dropped the connection: no refusal of the message
                        self.try_close_conn(conn)
                        conn = None
                        again = self.again_or_given_up(dispatcher_key, email, ex)
                        email = None
                    except SMTPException as ex:
                        print("Issue sending email for dispatcher '%s': %s" % (dispatcher_key, smtp_failure(ex)), file=sys.stderr)
                        settle(email, STATE__failed, smtp_failure(ex))
                        email = None
                    except Exception as ex:
                        # The mail server cannot be reached, its certificate is not accepted, an attachment fails to render: the dispatcher
                        # goes on, with a new connection
                        self.try_close_conn(conn)
                        conn = None
                        again = self.again_or_given_up(dispatcher_key, email, ex)
                        email = None

            except SMTPAuthenticationError as ex:
                # Blacklisted first, so that a sender told below that its message failed finds the next one fails at once (send_and_await)
                self.dispatcher_blacklist[dispatcher_key] = self.hash_dispatcher_info(dispatcher_info)
                if getattr(email, "delivery", None) is None:
                    queue.put(email)
                else:
                    # Its sender is told it failed, so it is not sent later, once the dispatcher's credentials are put right: a sender that
                    # tries again would send it twice
                    settle(email, STATE__failed, REASON__login_refused % smtp_failure(ex))
                # The same for every other message waiting whose sender waits: none is sent until the dispatcher's settings change
                waiting = []
                while True:
                    try:
                        waiting.append(queue.get_nowait())
                    except Empty:
                        break
                for other in waiting:
                    if getattr(other, "delivery", None) is None:
                        queue.put(other)
                    else:
                        settle(other, STATE__failed, REASON__login_refused % smtp_failure(ex))
                print("Incorrect credentials for email dispatcher with key '%s'" % dispatcher_key, file=sys.stderr)
            except Exception as ex:
                print("Unhandled email dispatcher exception", file=sys.stderr)
                traceback.print_exc()
                settle(email, STATE__failed, failure_of(ex))

        self.parameterised_lock.release_lock(dispatcher_key)

    def send_email(self, email: Email):
        dispatcher_key = self.form_dispatcher_key(email.application, email.dispatcher)
        # The dispatchers as the database holds them now. Up to 5.3.40 only the manager thread's reload every 15 seconds read them, so an
        # email queued within 15 seconds of a dispatcher being pointed at another mail server (a test sink) still went out through the old
        # one. Without the database, the last reload's dispatchers still send
        try:
            self.update_dispatchers()
        except Exception:
            if dispatcher_key not in self.dispatchers:
                raise
        if dispatcher_key not in self.dispatchers:
            raise Exception("Unable to find dispatcher with key '" + dispatcher_key + "'")
        self.get_dispatcher_queue_from_key(dispatcher_key).put(email)

    def send_and_await(self, email: Email, seconds: float = SECONDS__await_delivery) -> dict:
        """
        Queues the message and waits until the dispatcher has sent it to the mail server or failed to, for at most seconds: its state then,
        queued when it is still waiting (it may yet be sent). A blacklisted dispatcher (its login refused, until its settings change) sends
        nothing, so the message fails at once
        """
        email.delivery = Delivery()
        dispatcher_key = self.form_dispatcher_key(email.application, email.dispatcher)
        self.send_email(email)
        info = self.get_dispatcher_info_from_key(dispatcher_key)
        if info is not None and self.dispatcher_blacklist.get(dispatcher_key) == self.hash_dispatcher_info(info):
            email.delivery.settle(STATE__failed, REASON__login_refused % "it refused it before, and the dispatcher's settings have not changed")
        email.delivery.done.wait(seconds)
        return email.delivery.answer()


def holds_the_service_key(given: str | None, service_key: str) -> bool:
    return given is not None and len(service_key) != 0 and hmac.compare_digest(given.encode(), service_key.encode())


def create_app(ems: EmailManagerService, service_key: str):
    # The service listens on the loopback only (run_internal_service). On a box the container has the host's network, so every process on
    # the host reaches that loopback: a message is taken only with the box's super bypass key, which JAAQL's workers send
    # (EmailManager._send_email) and which is in the vault, readable by root on the box only. The is-alive check needs nothing

    app = Flask(__name__, instance_relative_config=True)

    @app.route(ENDPOINT__send_email, methods=["POST"])
    def send_email():
        if not holds_the_service_key(request.headers.get(HEADER__security_bypass), service_key):
            return jsonify(ERR__email_service_key), HTTPStatus.UNAUTHORIZED

        email = Email.deserialize(request.json)
        if request.json.get(KEY__await_delivery):
            return jsonify(ems.send_and_await(email))
        ems.send_email(email)

        return jsonify("OK")

    @app.route("/", methods=["GET"])
    def is_alive():
        return jsonify("OK")

    return app


def create_flask_app(vault_key=None, is_gunicorn: bool = False):
    config = load_config(is_gunicorn)
    await_jaaql_installation(config, is_gunicorn)
    vault = Vault(vault_key, DIR__vault)
    jaaql_lookup_connection = get_jaaql_connection(config, vault)
    db_crypt_key = vault.get_obj(VAULT_KEY__db_crypt_key).encode(ENCODING__ascii)

    # The key JAAQL's workers hold (BaseJAAQLModel.local_super_access_key): the vault's in a container, the fixed one outside it
    service_key = get_or_seed_vault_secret(vault, VAULT_KEY__super_local_access_key, ENVIRON__JAAQL__SUPER_BYPASS_KEY,
                                           generate_if_missing=True) if is_gunicorn else "00000-00000"

    flask_app = create_app(EmailManagerService(jaaql_lookup_connection, db_crypt_key, is_gunicorn), service_key)
    print("Created email manager app host, running flask", file=sys.stderr)
    run_internal_service(flask_app, PORT__ems)
