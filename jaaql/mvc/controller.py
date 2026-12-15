from http import HTTPStatus

from jaaql.mvc.exception_queries import SECURITY_EVENT_TYPE__create, SECURITY_EVENT_TYPE__delete, \
    SECURITY_EVENT_TYPE__reset
import jwt

from jaaql.mvc.model import JAAQLModel, ERR__anonymous_secure_webhook, UNREACHABLE__sign_in
from jaaql.mvc.public_frames import anonymous_refused, ERR__anonymous_route_refused
from jaaql.mvc.base_controller import BaseJAAQLController
from jaaql.mvc import cross_site
from jaaql.documentation.documentation_internal import *
from jaaql.documentation.documentation_public import *
from jaaql.documentation.documentation_shared import *
from jaaql.mvc.response import JAAQLResponse
from jaaql.db.db_interface import DBInterface
from flask import request
import queue

from jaaql.utilities.utils_no_project_imports import COOKIE_OIDC, COOKIE_OIDC_LOGIN, COOKIE_OIDC_RETURN, COOKIE_OIDC_ID_TOKEN, COOKIE_OIDC_LOGOUT, COOKIE_JAAQL_AUTH, \
    COOKIE_IDENTITY_SERVER_UNREACHABLE
from monitor.main import HEADER__security
from jaaql.interpreter.interpret_jaaql import KEY_query, KEY_parameters
from jaaql.utilities import server_errors, sentinel_ingest, slow_queries, identity_provider
from jaaql.utilities.server_errors import ANSWERED__oidc_exchange


ERR__security_event_parameters = "Expected 'parameters' to be an object holding the account's 'email'"


def anonymous_only(is_the_anonymous_user: bool) -> dict:
    # Said to the model only of the anonymous account's session (jaaql/mvc/public_frames.py), which the model holds to the public frames
    return {"is_the_anonymous_user": True} if is_the_anonymous_user else {}


def sign_in_cookies(cookies) -> dict:
    # The login state cookies of the sign-ins open in this browser (COOKIE_OIDC_LOGIN + state each, and COOKIE_OIDC of one started before 5.3.41)
    return {name: value for name, value in cookies.items() if name == COOKIE_OIDC or name.startswith(COOKIE_OIDC_LOGIN)}


class JAAQLController(BaseJAAQLController):

    def __init__(self, model: JAAQLModel, is_prod: bool, base_url: str, do_profiling: bool = False):
        super().__init__(model, is_prod, base_url, do_profiling)

    def create_app(self):

        @self.publish_route('/oauth/token', DOCUMENTATION__oauth_token)
        def fetch_oauth_token(http_inputs: dict, ip_address: str, response: JAAQLResponse):
            return self.model.get_auth_token(**http_inputs, ip_address=ip_address, response=response, is_refresh=False)

        # Neither a log-in nor a sign-out by cookie is served to a page on another site or another host (jaaql/mvc/cross_site.py): from outside
        # the box nginx makes every POST /api/oauth/cookie the anonymous account's log-in, which would replace the person's session, and
        # /logout-cookie ends it. BATON calls both on the application's own origin, and the box's own tools send neither Sec-Fetch-Site nor Origin
        @self.publish_route('/oauth/cookie', DOCUMENTATION__oauth_cookie, refuses_other_sites=True)
        def fetch_oauth_cookie(http_inputs: dict, ip_address: str, response: JAAQLResponse):
            self.model.get_auth_token(**http_inputs, ip_address=ip_address, response=response, cookie=True, is_refresh=False)

        # A sign-out ends the session of the token it is sent with on the server too (jaaql/mvc/ended_sessions.py): the cookie, or the
        # Authentication-Token header of a tool logged in by /oauth/token
        @self.publish_route('/logout-cookie', DOCUMENTATION__logout_cookie, refuses_other_sites=True)
        def fetch_oauth_cookie(response: JAAQLResponse):
            self.model.logout_cookie(response, request.cookies.get(COOKIE_JAAQL_AUTH), request.headers.get(HEADER__security))

        @self.publish_route('/oauth/refresh-cookie', DOCUMENTATION__oauth_refresh)
        def refresh_oauth_cookie(auth_token_for_refresh: str, ip_address: str, response: JAAQLResponse):
            self.model.refresh_auth_token(auth_token_for_refresh, ip_address, cookie=True, response=response)

        @self.publish_route('/signed-in-account', DOCUMENTATION__signed_in_account)
        def signed_in_account(account_id: str, is_the_anonymous_user: bool, response: JAAQLResponse):
            return self.model.signed_in_account(account_id, is_the_anonymous_user, response)

        @self.publish_route("/internal/freeze", DOCUMENTATION__freeze)
        def refresh_oauth_token(connection: DBInterface):
            self.model.freeze(connection)

        @self.publish_route("/internal/defrost", DOCUMENTATION__defrost)
        def refresh_oauth_token(connection: DBInterface):
            self.model.defrost(connection)

        @self.publish_route("/internal/frozen", DOCUMENTATION__check_frozen)
        def refresh_oauth_token(ip_address: str):
            return self.model.is_frozen_asked_by(ip_address)

        @self.publish_route(ENDPOINT__refresh, DOCUMENTATION__oauth_refresh)
        def refresh_oauth_token(auth_token_for_refresh: str, ip_address: str):
            return self.model.refresh_auth_token(auth_token_for_refresh, ip_address)

        @self.publish_route(ENDPOINT__install, DOCUMENTATION__install)
        def install(http_inputs: dict):
            return self.model.install(**http_inputs)

        @self.publish_route(ENDPOINT__execute_migrations, DOCUMENTATION__migrations)
        def execute_migrations(connection: DBInterface):
            return self.model.execute_migrations(connection)

        @self.publish_route('/internal/is_installed', DOCUMENTATION__is_installed)
        def is_installed():
            return self.model.is_installed()

        @self.publish_route(ENDPOINT__is_alive, DOCUMENTATION__is_alive)
        def is_alive():
            self.model.is_alive()

        @self.publish_route(ENDPOINT__deep_health, DOCUMENTATION__deep_health)
        def deep_health():
            self.model.deep_health()

        @self.publish_route('/accounts', DOCUMENTATION__create_account)
        def accounts(connection: DBInterface, http_inputs: dict):
            self.model.require_account_rights(connection)
            registered = http_inputs.get(KEY__registered, True)
            if KEY__registered in http_inputs:
                http_inputs.pop(KEY__registered)
            if registered is None:
                registered = True
            self.model.create_account_with_potential_api_key(connection, username=http_inputs[KEY__username],
                                                             api_key=http_inputs[KEY__password], attach_as=http_inputs[KEY__attach_as],
                                                             registered=registered, sub=None, requested=True)

        @self.publish_route('/accounts/batch', DOCUMENTATION__create_account_batch)
        def accounts(connection: DBInterface, http_inputs: dict):
            self.model.require_account_rights(connection)
            self.model.shallow_federate_batch_potential_with_api_key(connection, **http_inputs)

        @self.publish_route('/prepare', DOCUMENTATION__prepare)
        def prepare(http_inputs: dict, account_id: str, is_the_anonymous_user: bool):
            return self.model.prepare_queries(http_inputs, account_id, **anonymous_only(is_the_anonymous_user))

        @self.publish_route('/procedures', DOCUMENTATION__procedures)
        def procedures(connection: DBInterface, http_inputs: dict):
            self.model.set_procedures(http_inputs, connection)

        @self.publish_route('/domains', DOCUMENTATION__domains)
        def prepare(http_inputs: dict, account_id: str, is_the_anonymous_user: bool):
            return self.model.fetch_domains(http_inputs, account_id, **anonymous_only(is_the_anonymous_user))

        @self.publish_route('/submit', DOCUMENTATION__submit)
        def submit(http_inputs: dict, account_id: str, verification_hook: queue.Queue, ip_address: str, is_the_anonymous_user: bool):
            return self.model.submit(http_inputs, account_id, verification_hook=verification_hook, ip_address=ip_address,
                                     **anonymous_only(is_the_anonymous_user))

        @self.publish_route('/execute', DOCUMENTATION__execute)
        def execute(http_inputs: dict, account_id: str, verification_hook: queue.Queue, is_the_anonymous_user: bool):
            return self.model.execute(http_inputs, account_id, verification_hook=verification_hook, **anonymous_only(is_the_anonymous_user))

        @self.publish_route('/call-proc', DOCUMENTATION__execute)
        def call_proc(http_inputs: dict, account_id: str, verification_hook: queue.Queue, is_the_anonymous_user: bool):
            return self.model.call_proc(http_inputs, account_id, verification_hook=verification_hook, **anonymous_only(is_the_anonymous_user))

        @self.publish_route('/internal/clean', DOCUMENTATION__clean)
        def clean(connection: DBInterface):
            self.model.clean(connection)

        @self.publish_route('/security-event', DOCUMENTATION__security_event)
        def security_event(http_inputs: dict, account_id: str, is_the_anonymous_user: bool):
            # Its parameters (any JSON by the documentation) name the account's email address: without, the request is malformed
            if not isinstance(http_inputs[KEY__parameters], dict) or "email" not in http_inputs[KEY__parameters]:
                raise HttpStatusException(ERR__security_event_parameters, HTTPStatus.BAD_REQUEST)
            if is_the_anonymous_user:
                # Only a sign-up (C) a public frame starts, of the application whose queries.json is loaded, before anything is looked up
                # (JAAQLModel.hold_anonymous_to_a_public_sign_up)
                self.model.hold_anonymous_to_a_public_sign_up(http_inputs)
            security_event = security_event__select(self.model.jaaql_lookup_connection, http_inputs[KEY__application],
                                                    name=http_inputs[KG__security_event__name],
                                                    type=http_inputs[KG__security_event__type])
            http_inputs["email"] = http_inputs[KEY__parameters]["email"]
            anonymous = anonymous_only(is_the_anonymous_user)
            if security_event[KG__security_event__type] == SECURITY_EVENT_TYPE__create:
                return self.model.security_event__create_user(http_inputs, account_id, security_event, **anonymous)
            elif security_event[KG__security_event__type] == SECURITY_EVENT_TYPE__delete:
                return self.model.security_event__delete_user(http_inputs, account_id, security_event, **anonymous)
            elif security_event[KG__security_event__type] == SECURITY_EVENT_TYPE__reset:
                return self.model.security_event__reset_user_password(http_inputs, account_id, security_event, **anonymous)
            else:
                raise HttpStatusException("Invalid security event type")

        @self.publish_route('/internal/dispatchers', DOCUMENTATION__dispatchers)
        def dispatchers(connection: DBInterface, http_inputs: dict):
            self.model.attach_dispatcher_credentials(connection, http_inputs)

        # Its client errors are plain text but to a request whose Accept names application/json, which gets JAAQL's error body: a box keeps
        # the BATON runtime its site was last deployed with, and an older one's sendEmail (BATON.library.ts) hands only plain text to the
        # caller's onFailure and throws on JAAQL's error body, which a cloud procedure such as Sentinel's DrainOutbox would never hear back from
        @self.publish_route('/email', DOCUMENTATION__emails, error_body=False, error_body_if_accepted=True)
        def send_email(is_the_anonymous_user: bool, account_id: str, http_inputs: dict, username: str, auth_token: str, ip_address: str,
                       box_acts_for: str):
            return self.model.send_email(is_the_anonymous_user, account_id, http_inputs, username, auth_token, ip_address=ip_address,
                                         box_acts_for=box_acts_for)

        # Every GET route below published with answers_head False acts, so a HEAD to it is answered 405 and does nothing (JAAQLRule): /cron
        # starts the cron jobs due, /flush-cache flushes every worker's cache, the OIDC routes begin, complete and end a login (a pushed
        # authorization request, the login's cookies set and consumed, a code exchanged, an account federated; with EasyAuth a login and its
        # rows provisioned), as do the webhooks below
        @self.publish_route('/cron', DOCUMENTATION__cron, answers_head=False)
        def cron(ip_address: str):
            self.model.execute_cron_jobs(ip_address)

        # The box only: what the anonymous account's grants would warn of, for BATON's build after it has written queries.json
        @self.publish_route('/public-frames', DOCUMENTATION__public_frames_check)
        def public_frames_check(ip_address: str):
            return self.model.public_frames_check(ip_address)

        @self.publish_route('/build-time', DOCUMENTATION__last_successful_build_timestamp)
        def build_time(http_inputs: dict, ip_address: str):
            if self.is_post():
                self.model.set_last_successful_build_time(http_inputs, ip_address)
            else:
                return self.model.get_last_successful_build_time()

        @self.publish_route('/flush-cache', DOCUMENTATION__flush_cache, answers_head=False)
        def flush_cache(ip_address: str):
            self.model.flush_cache(ip_address)

        # A webhook's caller is anyone's (a payment provider): its client errors are answered as they always were, plain text or werkzeug's,
        # whatever the request's Accept
        @self.publish_route('/webhook/<application>/<name>', DOCUMENTATION__webhook, answers_head=False, error_body=False)
        def handle_webhook(application: str, name: str, body: bytes, headers: dict, args: dict, response: JAAQLResponse):
            self.model.handle_webhook(application, name, body, headers, args, response, None)

        @self.publish_route('/secure/<application>/<name>', DOCUMENTATION__secure_webhook, answers_head=False, error_body=False)
        def handle_secure_webhook(application: str, name: str, body: bytes, headers: dict, args: dict,
                                  response: JAAQLResponse, username: str, is_the_anonymous_user: bool):
            # A secure webhook runs as the person who calls it, emulated through the bypass key, which the anonymous account is not
            if is_the_anonymous_user:
                raise anonymous_refused(ERR__anonymous_route_refused % ERR__anonymous_secure_webhook)
            # Pass the username, not the account id: the proc runtime forwards this value as the bypass
            # emulation user (dbms_user), which the server resolves via account.username
            self.model.handle_webhook(application, name, body, headers, args, response, username)

        @self.publish_route('/remote_procedure', DOCUMENTATION__remote_procedures)
        def handle_remote_procedure(http_inputs: dict, is_the_anonymous_user: bool, auth_token: str, username: str, ip_address: str, account_id: str,
                                    response: JAAQLResponse):
            return self.model.handle_procedure(http_inputs, is_the_anonymous_user, auth_token, username, ip_address, account_id, response)

        @self.publish_route('/internal/set-web-config', DOCUMENTATION__set_web_config)
        def set_web_config(connection: DBInterface):
            self.model.set_web_config(connection)

        @self.publish_route('/fetch-user-registries-for-tenant', DOCUMENTATION__oidc_user_registries, answers_head=False)
        def fetch_user_providers_for_tenant(http_inputs: dict):
            return self.model.fetch_user_registries_for_tenant(http_inputs)

        @self.publish_route('/oidc-redirect-url', DOCUMENTATION__oidc_redirect_url, answers_head=False)
        def fetch_redirect_url(http_inputs: dict, response: JAAQLResponse, request_headers=None, ip_address=None):
            self.model.fetch_redirect_uri(http_inputs, response, request_headers=request_headers, ip_address=ip_address,
                                          login_cookies=sign_in_cookies(request.cookies))

        @self.publish_route(ENDPOINT__oidc_get_token, DOCUMENTATION__oidc_exchange_code, answers_head=False)
        def exchange_auth_code(http_inputs: dict, ip_address: str, response: JAAQLResponse):
            try:
                self.model.exchange_auth_code(http_inputs, sign_in_cookies(request.cookies), ip_address, response)
            except Exception as e:
                # Without the person's claims, which a failure past the ID token can quote (slow_queries.note_personal)
                slow_queries.print_exc()
                print("OIDC code exchange failed: " + slow_queries.loggable(e))
                # Swallowed into the redirect, so seen here as any failed request would be: a server-side failure is reported, never a refused
                # login (jaaql/utilities/server_errors.py)
                server_errors.request_failed(e, ENDPOINT__oidc_get_token, self.model.has_installed, answered=ANSWERED__oidc_exchange)
                if isinstance(e, (identity_provider.Unreachable, jwt.PyJWKClientConnectionError)):
                    # The token exchange or the realm's keys could not be had (jaaql/utilities/identity_provider.py): the page is told the
                    # identity server could not be reached, beside the redirect without a session
                    response.cookies[COOKIE_IDENTITY_SERVER_UNREACHABLE] = self.model.identity_server_unreachable_cookie(UNREACHABLE__sign_in)
                # Redirect to the saved return URL if available (survives OIDC cookie consumption),
                # otherwise fall back to the app root
                return_url = request.cookies.get(COOKIE_OIDC_RETURN)
                response.response_code = HTTPStatus.FOUND
                response.raw_headers["Location"] = return_url if return_url else self.model.url.replace("_", "localhost")

        @self.publish_route('/resend-verify-email', DOCUMENTATION__resend_verify_email)
        def resend_verify_email(http_inputs: dict):
            self.model.resend_verification_email(http_inputs.get(KEY__email) or "")

        @self.publish_route('/.well-known/jwks', DOCUMENTATION__jwks)
        def fetch_jwks():
            return self.model.fetch_jwks()

        # Its client errors are plain text but to a request whose Accept names application/json, which gets JAAQL's error body (a 425 as
        # DocumentStillRendering, error_code 1018): a box keeps the BATON runtime its site was last deployed with, and an older one's document
        # functions (requestDocumentRender, pollDocumentRender in BATON.jaaql.ts) take plain text quietly, but their INTERPRETABLE_ERROR returns
        # nothing, so that on JAAQL's error body BATON throws, alerts and reports it, and a render's first poll is almost always answered 425
        # A document is the account's that asked for it (document_request.requested_by): every other session polls for it as for an id that
        # does not exist, and the anonymous account, which every visitor shares, may not ask for one
        @self.publish_route('/documents', DOCUMENTATION__document, error_body=False, error_body_if_accepted=True)
        def documents(http_inputs: dict, auth_token: str, ip_address: str, response: JAAQLResponse, account_id: str,
                      is_the_anonymous_user: bool, box_acts_for: str):
            if self.is_get():
                return self.model.fetch_document(http_inputs, response, account_id)
            else:
                return self.model.render_document(http_inputs, auth_token, ip_address, account_id, is_the_anonymous_user,
                                                  box_acts_for=box_acts_for)

        # The address GET /documents answers, which BATON opens in a new tab: that navigation carries the session cookie (Path /api) and no
        # Authentication-Token header, so the route asks for no session it would answer 401 without, but takes the session it carries. A
        # document is given only to the account that asked for it; to another session, an expired or signed-out one, and a request without
        # one, it is an id that does not exist (404)
        @self.publish_route('/rendered_documents', DOCUMENTATION__rendered_document, session_if_any=True)
        def documents(http_inputs: dict, account_id: str):
            # A HEAD is answered as the GET is but leaves a document its download deletes to the GET
            return self.model.fetch_document_stream(http_inputs, account_id, purge=not self.is_head())

        @self.publish_route(ENDPOINT__oidc_logout, DOCUMENTATION__oidc_begin_logout, answers_head=False)
        def begin_oidc_logout(http_inputs: dict, response: JAAQLResponse):
            # inputs: application, tenant, provider, optional schema, redirect_uri, optional id_token_hint (accepted, never used)
            return self.model.begin_oidc_logout(http_inputs, response, request.cookies.get(COOKIE_OIDC_ID_TOKEN),
                                         started_on_the_site=cross_site.started_on_the_site(request.headers),
                                         session_token=request.cookies.get(COOKIE_JAAQL_AUTH))

        @self.publish_route(ENDPOINT__oidc_post_logout, DOCUMENTATION__oidc_post_logout, answers_head=False)
        def finish_oidc_logout(http_inputs: dict, response: JAAQLResponse):
            # KC returns ?state=... here; the logout state cookie (SameSite=Strict) comes along only when the sign-out started on the site
            self.model.finish_oidc_logout(
                {"state": http_inputs["state"], "logout_cookie": request.cookies.get(COOKIE_OIDC_LOGOUT),
                 "started_on_the_site": cross_site.started_on_the_site(request.headers), "session_token": request.cookies.get(COOKIE_JAAQL_AUTH)},
                response
            )

        @self.publish_route(ENDPOINT__report_sentinel_error, DOCUMENTATION__report_sentinel_error, True)
        def report_sentinel_error(ip_address: str):
            # Public error-reporting endpoint, moved here from the deprecated jaaql-sentinel-middleware.
            # MUST NEVER return a 500: a 500 makes JAAQL self-report (SENTINEL_URL=_) and recurse.
            # Its callers are reporters that cannot be updated (browser tabs and deployed apps keep the BATON they loaded), so the body is
            # read here rather than validated against the documentation: every report is stored, made to fit Sentinel's error table
            # where it does not (jaaql/utilities/sentinel_ingest.py). It is read under the route's own size cap, since an older reporter
            # sends whole parameter values: a body over MAX_CONTENT_LENGTH is stored with its stacktrace cut rather than answered 413
            former_cap = request.max_content_length
            request.max_content_length = sentinel_ingest.LIMIT__body
            body = request.get_data()
            try:
                http_inputs = sentinel_ingest.read_report(body, request.content_type, dict(request.args), former_cap)
            except HttpStatusException:
                raise
            except Exception as ex:
                slow_queries.print_exc()
                raise HttpStatusException(str(ex))
            ins_error = (
                "insert into error (location, source_file, user_agent, ip_address, error_condensed, stacktrace, "
                "file_line_number, file_col_number, version, source_system) "
                "VALUES (:location, :source_file, #user_agent, #ip_address, left(:error_condensed, 200), :stacktrace, "
                ":file_line_number, :file_col_number, :version, :source_system) "
                "RETURNING id::text as error_id"
            )
            try:
                http_inputs["ip_address"] = ip_address  # plaintext -> #ip_address (field-level encrypted)
                inserted = self.model.submit(
                    {KEY_query: ins_error, KEY_parameters: http_inputs, KEY__application: "sentinel"},
                    ROLE__dba, as_objects=True, singleton=True, server_authored_query=True
                )
            except Exception as ex:
                slow_queries.print_exc()
                raise HttpStatusException(str(ex))
            try:
                self.model.submit(
                    {
                        KEY_query: 'SELECT "error.process_alert"(:id, :raw_ip_address)',
                        KEY_parameters: {"id": inserted["error_id"], "raw_ip_address": ip_address},
                        KEY__application: "sentinel"
                    },
                    ROLE__dba, server_authored_query=True
                )
            except Exception:
                # The report is stored (the INSERT has committed): an error answer would only make the reporter send it again, as a
                # second row, so the alert's failure is logged and the report answered as stored
                slow_queries.print_exc()
