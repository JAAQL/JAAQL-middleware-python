import base64
import hashlib
import hmac
import string
import sys
import tempfile
import traceback
import urllib.parse
import uuid
import signal
import secrets
import shlex
import pathlib
from typing import Dict, Any

from cryptography.hazmat.primitives import hashes

import glob
import ipaddress
import re
import socket

import jwt
from jwcrypto import jwe
from jwcrypto.common import JWException
from io import BytesIO
from flask import send_file

from jwt import PyJWKClient

from jaaql.documentation.documentation_internal import KEY__code, KEY__redirect_uri, KEY__state
from jaaql.exceptions.jaaql_interpretable_handled_errors import *
from jaaql.db.db_pg_interface import DBPGInterface, QUERY__dba_query_external
from jaaql.email.email_manager_service import EmailAttachment, STATE__delivered, STATE__failed, STATE__maybe_sent, SECONDS__await_delivery, \
    KEY__delivery_state, KEY__delivery_reason
from jaaql.mvc.base_model import BaseJAAQLModel, VAULT_KEY__jwt_crypt_key
from jaaql.utilities.bootstrap_secrets import get_or_seed_vault_secret
from jaaql.utilities.vault import DIR__vault
from jaaql.exceptions.http_status_exception import HttpStatusException, ERR__already_installed, HttpSingletonStatusException, client_fault
from os.path import join
from jaaql.interpreter.interpret_jaaql import KEY_query, KEY_parameters, KEY_store
from jaaql.constants import *
from jaaql.utilities.cron import check_if_should_fire_cron
from jaaql.utilities.utils import get_jaaql_root, get_base_url
from jaaql.db.db_utils import create_interface, jaaql__encrypt, create_interface_for_db, jaaql__decrypt, requested_database, \
    execute_supplied_statements_together
from jaaql.db.db_utils_no_circ import submit, get_required_db, objectify, _describe_rejected_value
from jaaql.utilities import crypt_utils, slow_queries, server_errors, verify_email_resends, process_slots, identity_provider, post_quantum_identity
from jaaql.utilities.utils_no_project_imports import get_cookie_attrs, COOKIE_JAAQL_AUTH, COOKIE_OIDC, COOKIE_OIDC_LOGIN, COOKIE_OIDC_RETURN, \
    COOKIE_LOGIN_MARKER, get_sloppy_cookie_attrs, COOKIE_ATTR_MAX_AGE, COOKIE_ATTR_PATH, COOKIE_OIDC_ID_TOKEN, COOKIE_ATTR_SAME_SITE, \
    COOKIE_VAL_STRICT, COOKIE_OIDC_LOGOUT, COOKIE_IDENTITY_SERVER_UNREACHABLE, COOKIE_VAL_LAX, COOKIE_ATTR_EXPIRES, format_cookie
from jaaql.mvc.response import *
from jaaql.mvc import box_peer
from jaaql.mvc.box_peer import is_the_box
import threading
from datetime import datetime, timedelta, timezone
from jaaql.mvc.handmade_queries import *
from jwt.utils import base64url_decode
import json
import os
from queue import Queue
import subprocess
import time
import random
import requests

from jaaql.migrations.migrations import run_migrations
from jaaql.mvc.public_frames import PublicFrames, anonymous_refused, grant_public_frames, revoke_only, report_grant_failure, \
    ERR__anonymous_route_refused, ERR__anonymous_sql_refused, ERR__anonymous_procedure_refused, SECURITY_EVENT__anonymous_type
from jaaql.mvc import ended_sessions
from jaaql.mvc import jaaql_database_rights
from jaaql.mvc.audit_faults import audit_faults, report_audit_faults
from jaaql.mvc.application_functions import called_name, application_function_guard, refused_at_the_call, unknown_procedure
from jaaql.mvc.jaaql_database_rights import keeps_every_right
from jaaql.mvc.jaaql_database_rights import SecuringState, jaaql_database_guard, LOCK__secure_jaaql_database, SECURE__lock_timeout, \
    SECURE__retry_seconds, SECURE__opening_seconds, LINE__secured, LINE__changed, LINE__closed, LINE__opened, ERR__jaaql_database_unsecured, \
    ERR__jaaql_database_closed, SENTINEL__closed_source, SENTINEL__opened_source, FILE__secure_jaaql_rights, JaaqlDatabaseUnsecured, \
    SecuringFailed, FunctionInTheWay, AttemptOverlapped, SQLSTATE__lock_not_available, read_rule, prepare_functions, take_away, taken_text, reason_of, to_container_output, \
    report_to_sentinel, moment, duration, SharedFlag, Secured, FILE__securing_state, QUERY__securing_state, QUERY__securing_done, \
    QUERY__keep_closed_since, LINE__closed_not_kept, ENVIRON__log_to_output, taken_from, taken_summary, LINE__kept_open, loggable, is_lock_wait

PREPARE__concurrency = 6


ERR__refresh_expired = "Token too old to be used for refresh. Please authenticate again"
ERR__incorrect_install_key = "Incorrect install key!"
ERR__invalid_level = "Invalid level!"
ERR__incorrect_credentials = "Incorrect credentials!"
ERR__email_template_not_installed = "Either email template does not exist"
ERR__lacking_permissions = "Only an administrator can perform this action!"
ERR__cant_send_attachments = "Cannot send attachments to other people"
ERR__keep_alive_failed = "Keep alive failed"
ERR__deep_health_faults = "Deep health: %s"
ERR__deep_health_faults_unavailable = "Deep health: application check unavailable"
ERR__deep_health_jaaql_failed = "Deep health: JAAQL check failed"
LINE__deep_health_unavailable = "Deep health %s answered 503: deep_health.fault could not be read (%s); %d more since the last line"
LINE__deep_health_audit_unavailable = "Deep health answered 503: audit.fault could not be read (%s); %d more since the last line"
LINE__deep_health_jaaql_failed = "Deep health answered 503: JAAQL's own check failed (%s); %d more since the last line"
LINE__is_alive_failed = "Is alive answered 503: JAAQL's own check failed (%s); %d more since the last line"
DEEP_HEALTH__print_seconds = 60
DEEP_HEALTH__reason_length = 500
ERR__template_not_signup = "Sign up template does not have the correct type"
ERR__template_not_already = "Already signed up template does not have the correct type"
ERR__template_not_reset = "Reset template does not have the correct type"
ERR__template_not_unregistered = "Unregistered template does not have the correct type"
ERR__unexpected_validation_column = "Unexpected column in the input parameters '%s'"
ERR__data_validation_table_no_primary = "Data validation table has no primary key"
ERR__cant_find_sign_up = "Cannot locate sign up with key. The key is either incorrect, has expired or has not been activated with the emailed code"
ERR__invite_code_expired = "Invite code expired. Please use the link within the email"
ERR__incorrect_invite_code = "Incorrect invite code"
ERR__template_reset_password = "You cannot use this template to reset your password"
ERR__cant_find_reset = "Cannot locate reset with key. The key is either incorrect, has expired or has not been activated with the emailed code"
ERR__reset_code_expired = "Reset code expired. Please use the link within the email"
ERR__incorrect_reset_code = "Incorrect reset code"
ERR__document_not_rendered = "Document could not be rendered"
ERR__anonymous_document = "render a document, which is given only to the account that asked for it"
ERR__web_config_not_post_quantum = "The box goes the post-quantum way to its identity server, and the site's nginx config would not: %s. Nothing was changed"
ERR__web_config_refused = "nginx -t refused the merged web config, so %s was put back as it was and nginx was not reloaded:\n%s"
ERR__web_config_not_reloaded = "nginx -t accepted the merged web config, now in %s, but nginx -s reload failed:\n%s"
ERR__webhook_busy = "Too many webhooks are running. Try again later"
ERR__public_procedure_busy = "Too many public procedures are running. Try again later"
ERR__query_reference_malformed = "Expected a compiled query as '<file>:<index>', not %s"
ERR__query_not_compiled = "The application has no compiled query %s"
ERR__execute_query_malformed = "Expected 'query' to be an object naming each compiled query to run as '<file>:<index>', not %s"
ERR__call_proc_query_malformed = "Expected 'query' to be the name of the procedure to call, not %s"
# The body of a 302 that sends the browser straight back into the application, not to the identity server
ANSWER__back_in_the_application = "You are being redirected back to your place in the app..."

# A sign-in's state as JAAQL makes it (secrets.token_urlsafe(32)), which names its login cookie; when the state was made (KEY__started), in
# the cookie; and how many a browser keeps at most (JAAQLModel._start_sign_in)
REGEX__oidc_state = re.compile(r"[A-Za-z0-9_-]{16,64}")
KEY__started = "started"
KEY__identity_mode = "identity_mode"
# The error codes of an authorization response (RFC 6749 4.1.2.1, OpenID Connect Core 3.1.2.6, RFC 9126, RFC 9101)
OIDC__authorization_errors = {"invalid_request", "unauthorized_client", "access_denied", "unsupported_response_type", "invalid_scope", "server_error",
                              "temporarily_unavailable", "interaction_required", "login_required", "account_selection_required", "consent_required",
                              "invalid_request_uri", "invalid_request_object", "request_not_supported", "request_uri_not_supported",
                              "registration_not_supported", "invalid_client"}
OIDC__open_sign_ins = 3

ERR__call_proc_parameters_malformed = "Expected 'parameters' to be an object of the procedure's arguments by name, not %s"
ERR__email_parameters_not_an_object = "Expected 'parameters' to be an object of the e-mail's data view's columns by name, not %s"
ERR__document_parameters_not_an_object = "Expected 'parameters' to be an object of the document page's parameters by name, not %s"
ERR__prepare_database_missing = "Expected 'database'"
ERR__prepare_queries_malformed = "Expected 'queries' to be a list of objects, each with its query, file, line_number and name, not %s"
ERR__account_role_exists = "The role '%s' already exists, so no account can be created as it"
ERR__account_id_exists = "An account as the role '%s' already exists"
ERR__account_username_exists = "An account with the username '%s' already exists"
ERR__account_sub_exists = "An account for this user of the identity provider already exists"
ERR__procedure_repeated = "The procedure '%s' is named more than once"
ERR__arbitrary_queries_refused = "Not allowed to send queries to server!"
ERR__federation_procedure_refused = "A federation procedure cannot be called directly"
ERR__configuration_refused = "Only the application's dba, jaaql or a superuser may %s"
ERR__accounts_refused = "Only jaaql or a superuser may create accounts"
ERR__anonymous_database_refused = "the database, schema or role a query runs in"
ERR__anonymous_secure_webhook = "call a secure webhook, which needs a signed-in person"
ERR__anonymous_prepare = "prepare queries or read the database's domains"
ERR__template_not_anonymous = "Cannot send this template anonymously"
ERR__remote_procedure_not_public = "Cannot call a private remote procedure as the public user"
ERR__anonymous_event_refused = "The anonymous account may start only the sign-ups the application's public frames start, not %s"
# What Keycloak's mail asks the owner of a new public sign-up's address to do: verify it, and choose a password
KEYCLOAK__sign_up_actions = ["VERIFY_EMAIL", "UPDATE_PASSWORD"]
# The answer to the anonymous account's sign-up, the same whether the address was new or not
ANSWER__sign_up = {"response": None}
# Public sign-ups waiting to be done after their answer in a worker (JAAQLModel.security_event__sign_up)
SIGN_UPS__waiting_most = 50
_sign_ups_waiting = [0]
_sign_ups_lock = threading.Lock()
ERR__sign_up_address = "Expected the sign-up's 'email' to be an e-mail address"
ERR__sign_ups_busy = "Too many sign-ups at once: please try again in a minute"
# The work of a public sign-up after its answer, as a server-error report names it, and the route that started it
BACKGROUND__sign_up = "public sign-up"
ROUTE__security_event = "/security-event"
FILE__install_super_user_exceptions = "02.install_super_user.exceptions.sql"
FILE__configure_database = "configure_database_for_use_with_jaaql.sql"
# Whose a rendered document is (document_request.requested_by), made where it is missing
FILE__document_requests = "document_requests.sql"
# Whether the caller, as which a request's connection to database jaaql runs, may configure an application: a member of the database's owner
# (jaaql), a superuser, or a member of dba, the role every application's deploy runs as
QUERY__may_configure = """SELECT pg_has_role(current_user, (SELECT datdba FROM pg_database WHERE datname = current_database()), 'MEMBER')
    OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND rolsuper)
    OR (to_regrole('dba') IS NOT NULL AND pg_has_role(current_user, 'dba', 'MEMBER')) AS may_configure"""
QUERY__may_create_accounts = """SELECT pg_has_role(current_user, (SELECT datdba FROM pg_database WHERE datname = current_database()), 'MEMBER')
    OR EXISTS (SELECT 1 FROM pg_roles WHERE rolname = current_user AND rolsuper) AS may_create"""
QUERY__anonymous_account = "SELECT id FROM account WHERE username = %(username)s"
QUERY__application_databases = "SELECT DISTINCT database FROM application_schema WHERE application = %(application)s ORDER BY database"
QUERY__all_application_databases = "SELECT DISTINCT database FROM application_schema ORDER BY database"
# The data view of each template the anonymous account may e-mail, with the database send_email reads it in: its validation schema's, or else
# the application's only schema's, or else its default schema's (get_required_db)
QUERY__anonymous_email_views = """SELECT DISTINCT T.data_view, S.database FROM email_template T JOIN application A ON A.name = T.application
    JOIN application_schema S ON S.application = T.application AND S.name = COALESCE(T.validation_schema,
        (SELECT min(O.name) FROM application_schema O WHERE O.application = T.application HAVING count(*) = 1), A.default_schema)
    WHERE T.application = %(application)s AND T.can_be_sent_anonymously AND T.data_view IS NOT NULL ORDER BY 1, 2"""
# The database procedure /security-event runs, as the caller, for each event a public frame starts
QUERY__public_security_event_procedures = """SELECT DISTINCT database_procedure FROM security_event
    WHERE application = %(application)s AND type = 'C' AND name = ANY(%(names)s) ORDER BY 1"""
LINE__no_public_key = ("Public frames: the queries.json of application %s does not say which frames are public, as the site was built by a BATON "
                       "older than 1.20.48: its public pages are closed to visitors until it is deployed again with BATON 1.20.48 or later")

# The claims of an ID token that name the identity provider and the application, not the person: every other claim's value is the person's,
# never printed or reported (slow_queries.note_personal)
ID_TOKEN__protocol_claims = frozenset({"iss", "aud", "azp", "typ"})
# The federation procedure's parameters that are the application's configuration: every other one is the person's (the email address, the
# subject id and the claims the registry names). The account id is JAAQL's own name for the account, which the log may show
FEDERATION__configuration_parameters = frozenset({"tenant", "application", "provider", "account_id"})

# What create_account raises when what a request asks for exists already, as the database names it: the role the account attaches as
# (CREATE ROLE, duplicate_object), and the account's unique keys (unique_violation): its role, its username, its identity provider's user
SQLSTATE__duplicate_object = "42710"
SQLSTATE__unique_violation = "23505"
CONSTRAINT__account_id = "account_pkey"
CONSTRAINT__account_username = "account_username_key"
CONSTRAINT__account_sub = "account_sub_provider_tenant_key"

# A wipe (clean) reboots Postgres and installs JAAQL again while the email service, the migrations manager and the other workers connect again;
# a statement of the install that meets one of them in a deadlock (or waits out its lock_timeout) is cut off, and the wipe is then done again
# from the reboot, as the install it left is half made. Up to 5.3.40 it answered 500 at once and left a box whose jaaql database or role was
# missing, which every later build met ("jaaql does not exist") until the container was removed by hand
SQLSTATE__deadlock_detected = "40P01"
CLEAN__attempts = 3
LINE__clean_retried = "The wipe met %s in attempt %d of %d, so it reboots Postgres and installs JAAQL again"

PG__default_connection_string = "postgresql://postgres:%s@localhost:5432/jaaql"
DIR__scripts = "scripts"
FILE__audit_trail = "audit_trail.sql"
# The module node preloads into every webhook process, as the file URL --import takes on every platform
WEBHOOK__body_preload_url = pathlib.Path(get_jaaql_root(), DIR__scripts, FILE__webhook_body_preload).resolve().as_uri()
NODE__executables = ("node", "nodejs")
ENVIRON__node_options = "NODE_OPTIONS"
# The longest command a cloud procedure is started with as it is, below MAX_ARG_STRLEN (131,072 bytes with its NUL) for sh -c
PROCEDURE__max_command_bytes = 100000
# JAAQL's own secrets in gunicorn's environment, which no process JAAQL starts for an application is given: a remote procedure runs code for
# a person or a visitor, and a cron or a webhook gets the super bypass key alone, on purpose (env_with_super_bypass_key). With the vault's
# password, a process running as root in the container could open INSTALL_PATH/vault, which holds the super bypass key and the database's
# credentials. The services that need the vault (patch_ems.py, patch_mms.py) are started by the entrypoint, not by gunicorn
ENVIRON__jaaql_secrets = (ENVIRON__vault_key, "POSTGRES_PASSWORD", ENVIRON__JAAQL__SUPER_BYPASS_KEY, ENVIRON__JAAQL__JAAQL_BYPASS_KEY,
                          "KEYCLOAK_REALM_ADMIN_SECRET", "CLIENT_SECRET", "AUTORUN_DISPATCHER_PASSWORD", "JAAQL_ACCEPTANCE_PASSWORD")
HEADER__retry_after = "Retry-After"
CONTENT__text = "text/plain"
ENVIRON__procedure_debugging = "JAAQL_PROCEDURE_DEBUGGING"
LINE__unread_output = ("%s %s/%s exited with code %s, and its output could not be read as its answer: %d characters on stdout and %d "
                       "on stderr, not shown, as they can hold anyone's data (JAAQL_PROCEDURE_DEBUGGING=true shows them)")
TAG__audit_trail_function = "$jaaql_audit_trail_function$"
TAG__audit_trail_script = "$jaaql_audit_trail_script$"


def account_conflict(ex, username, attach_as):
    """
    The answer to a request for an account (/accounts, /accounts/batch) whose create_account raised ex, when ex says that what the request
    asks for exists already: AccountAlreadyExists (409), the client's, never a server error, but for an account whose role is gone, which is
    reported. None for any other error, which is raised as ever: only the database's own diagnostics of create_account's statements are read
    (its SQLSTATE and constraint), never its message
    """
    descriptor = getattr(ex, "descriptor", None)
    if not isinstance(ex, JaaqlInterpretableHandledError) or not isinstance(descriptor, dict):
        return None
    sqlstate = descriptor.get("sqlstate")
    constraint = descriptor.get("constraint_name")
    # The role, the only object create_account makes, and the account's id are only named by the request when it attaches as a role
    if attach_as is not None and sqlstate == SQLSTATE__duplicate_object:
        return client_fault(AccountAlreadyExists(ERR__account_role_exists % attach_as, KG__account__id))
    if attach_as is not None and sqlstate == SQLSTATE__unique_violation and constraint == CONSTRAINT__account_id:
        # create_account makes the role before the account, so an account as it can only exist already when its role is gone, dropped
        # outside JAAQL, which drops none: still the answer the client gets, but JAAQL's own state at fault, and reported as such
        server_errors.note_fault(ex, server_errors.FAULT__account_without_role)
        return AccountAlreadyExists(ERR__account_id_exists % attach_as, KG__account__id)
    if sqlstate == SQLSTATE__unique_violation and constraint == CONSTRAINT__account_username:
        return client_fault(AccountAlreadyExists(ERR__account_username_exists % username, KG__account__username))
    if sqlstate == SQLSTATE__unique_violation and constraint == CONSTRAINT__account_sub:
        return client_fault(AccountAlreadyExists(ERR__account_sub_exists, KG__account__sub))
    return None


def audit_trail_install_function() -> str:
    # configure_database_for_use_with_jaaql installs the audit trail (scripts/audit_trail.sql) into each new application database
    # through dblink, so the jaaql database keeps the script as the result of a function. Installed with the other superuser
    # scripts, which run on a fresh cluster and after every wipe, i.e. before any application database is created
    with open(join(get_jaaql_root(), DIR__scripts, FILE__audit_trail), encoding="utf-8") as file:
        script = file.read()
    if TAG__audit_trail_function in script or TAG__audit_trail_script in script:
        raise Exception("The audit trail script must not contain " + TAG__audit_trail_function + " or " + TAG__audit_trail_script)
    return ("CREATE OR REPLACE FUNCTION audit_trail_install_script() RETURNS text LANGUAGE sql IMMUTABLE AS " + TAG__audit_trail_function +
            " SELECT " + TAG__audit_trail_script + script + TAG__audit_trail_script + "::text " + TAG__audit_trail_function + "; "
            "REVOKE ALL ON FUNCTION audit_trail_install_script() FROM PUBLIC;")


# The failures verifying a JARM response that are the server's, reported though the login is answered with its redirect
# (jaaql/utilities/server_errors.py): Keycloak's keys out of reach, and a response Keycloak signed (the signature is verified first) for
# another issuer or audience than JAAQL's configuration expects. Anyone can send the rest: a key Keycloak does not publish, an algorithm
# not allowed, a response expired or malformed
JARM__servers_failures = (jwt.PyJWKClientConnectionError, jwt.InvalidIssuerError, jwt.InvalidAudienceError)

ERR__discovery_not_json = "answered with something that is no discovery document"

# What the cookie COOKIE_IDENTITY_SERVER_UNREACHABLE says to the page: a sign-out ended the application's session without the identity server,
# or a sign-in could not start or come back for want of it
UNREACHABLE__sign_out = "sign-out"
UNREACHABLE__sign_in = "sign-in"
SECONDS__unreachable_cookie = 300
# Keycloak's own cookies in the browser that hold its session (its single sign-on): on the application's origin, as BATON's installRealm sets the
# realm's frontendUrl to the application's address, under the realm's path
KEYCLOAK__session_cookies = ("KEYCLOAK_IDENTITY", "KEYCLOAK_SESSION")

MODIFIER__allow_conflicts = " ON CONFLICT DO NOTHING"

ATTR__version = "version"
ATTR__count = "count"
ATTR__the_user = "the_user"
ATTR__data_lookup_json = "data_lookup_json"
ATTR__activated = "activated"
ATTR__code_attempts = "code_attempts"
ATTR__closed = "closed"
ATTR__created = "created"
ATTR__expiry_code_ms = "code_expiry_ms"
ATTR__used_key_a = "used_key_a"

SQL__err_duplicate = "duplicate key value violates unique constraint"

RESEND__invite_max = 3
RESEND__reset_max = 2
RESET__not_started = 0
RESET__started = 1
RESET__completed = 2

CODE__letters = "ABCDEFGHIJKLMNPQRSTUVWXYZ"
CODE__invite_length = 6
CODE__max_attempts = 3
CODE__alphanumeric = "ABCDEFGHIJKLMNPQRSTUVWXYZ123456789"
CODE__reset_length = 8

SIGNUP__not_started = 0
SIGNUP__started = 1
SIGNUP__already_registered = 2
SIGNUP__completed = 3

KEY__is_the_anonymous_user = "is_the_anonymous_user"

QUERY__ins_rendered_document = "INSERT INTO document_request (encrypted_parameters, encrypted_access_token, template, create_file, application, requested_by) VALUES (:parameters, :oauth_token, :name, :create_file, :application, :requested_by) RETURNING uuid as document_id"
QUERY__purge_rendered_document = "DELETE FROM document_request WHERE completed is not null and uuid = :document_id RETURNING content"
QUERY__read_rendered_document = "SELECT content FROM document_request WHERE completed is not null and uuid = :document_id"
# A document of the account asking, without its content: a document of another account, or of none (asked for before 5.3.40), is not found,
# as an id that does not exist is. rendered: its render finished and gave a document (a failed render completes without one)
QUERY__fetch_rendered_document = "SELECT app.base_url, rd.uuid as document_id, rd.file_name, rd.create_file, rd.completed, rd.content is not null as rendered FROM document_request rd INNER JOIN application app ON app.name = rd.application WHERE rd.uuid = :document_id AND rd.requested_by = :requested_by"
# Where GET /documents sends the account that asked for a document to fetch it, every kind alike, on the application's own origin, where
# the session cookie (Path /api) goes along with the new tab BATON opens the address in
PATH__rendered_documents = "/api/rendered_documents"
KEY__rendered = "rendered"
KEY__requested_by = "requested_by"
QUERY__fetch_cron_jobs = "SELECT * FROM remote_procedure WHERE access = 'S'";


def _rewrite_endpoint_to_origin(endpoint_url: str, target_origin_url: str) -> str:
    # Swap scheme+host of `endpoint_url` for those of `target_origin_url`,
    # preserving path/query/fragment. Returns endpoint_url unchanged if either
    # input is missing a scheme or host. Used to keep the OIDC auth iframe
    # same-origin with the parent app — see fetch_redirect_uri.
    if not endpoint_url or not target_origin_url:
        return endpoint_url
    parsed_endpoint = urllib.parse.urlparse(endpoint_url)
    parsed_origin = urllib.parse.urlparse(target_origin_url)
    if not parsed_origin.scheme or not parsed_origin.netloc:
        return endpoint_url
    return urllib.parse.urlunparse((
        parsed_origin.scheme,
        parsed_origin.netloc,
        parsed_endpoint.path,
        parsed_endpoint.params,
        parsed_endpoint.query,
        parsed_endpoint.fragment,
    ))


def _post_quantum() -> bool:
    # Whether this box signs in the post-quantum way (jaaql/utilities/post_quantum_identity.py). One that should and cannot is an identity
    # server that cannot be used: a sign-in is answered 503, as when it is down, never made the classical way
    try:
        return post_quantum_identity.is_on()
    except post_quantum_identity.Unusable as ex:
        raise identity_provider.Unreachable(str(ex)) from ex


def _keycloak_backchannel_origin(discovery_url: str) -> str:
    # Canonical scheme+host that JAAQL uses for SERVER-side Keycloak calls
    # (PAR, token, JWKS). With per-realm frontendUrl set, the discovery doc
    # advertises endpoint URLs against the BROWSER host (the app's domain),
    # which routes through the same-origin nginx proxy. That proxy terminates
    # the middleware's mTLS handshake at the app's nginx and opens a fresh
    # upstream TLS connection — the FAPI client cert never reaches Keycloak.
    # So for backchannel we must skip the proxy.
    #
    # Source of truth: KEYCLOAK_URL env var (already set per-deployment).
    # Fallback: the origin of user_registry.discovery_url, which is also the
    # canonical server-side host for the deployment.
    env_url = os.environ.get("KEYCLOAK_URL", "").strip().rstrip("/")
    if env_url:
        return env_url
    if not discovery_url:
        return ""
    parsed = urllib.parse.urlparse(discovery_url)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _explicit_type(explicit_types, parameter_key: str):
    # The request's type for a parameter, which the caller splices into the SQL as '::<type>'. Anything but one bare
    # identifier is refused, as it would be SQL of the caller's choosing (outside PREVENT_ARBITRARY_QUERIES)
    if explicit_types is None:
        return None
    if not isinstance(explicit_types, dict):
        raise HttpStatusException("Expected explicit_types to be an object")
    explicit_type = explicit_types.get(parameter_key)
    if explicit_type is None or explicit_type == "":
        return None
    if not isinstance(explicit_type, str) or re.fullmatch(REGEX__dmbs_type_name, explicit_type) is None:
        raise HttpStatusException("Unsafe explicit type for parameter " + parameter_key)
    return explicit_type


# The HTTP/3 directives set_web_config puts before `listen 443 ssl`. It used to write them without line ends, glued onto the front of
# that line, so they are matched wherever they are on a line and only they are removed from it
WEB_CONFIG__http3_directive = re.compile(r"[ \t]*(?<![^\s;])(?:http3 on|quic_retry on|http3_max_concurrent_streams \d+"
                                         r"|listen (?:\[::\]:)?443 quic[^;]*|add_header Alt-Svc 'h3=[^']*')[ \t]*;")
WEB_CONFIG__http3_lines = [
    "    http3 on;\n",
    "    quic_retry on;\n",
    "    http3_max_concurrent_streams 64;\n",
    "    listen 443 quic reuseport;\n",
    "    listen [::]:443 quic reuseport ipv6only=on;\n",
    "    add_header Alt-Svc 'h3=\":443\"; ma=86400';\n",
]
# HTTPS over IPv6 TCP. Certbot writes `listen [::]:443 ssl ipv6only=on;` next to `listen 443 ssl`, before it or after it, and earlier
# versions lost it whenever it came before, as part of the section they replaced, which left a box with an AAAA record answering HTTP/3
# over IPv6 but refusing HTTPS over IPv6 TCP
WEB_CONFIG__ipv6_tls_listen = re.compile(r"listen\s+\[::\]:443\s(?![^;]*\bquic\b)[^;]*\bssl\b[^;]*;")
# Written when a server has `listen 443 ssl` but no IPv6 TLS listen. nginx makes every [::] listen IPv6-only unless told otherwise, so
# it binds beside 0.0.0.0:443 and beside the UDP [::]:443 of QUIC, whose options are kept apart from TCP's; with no options of its own
# it cannot clash with another server's options for [::]:443 either
WEB_CONFIG__ipv6_tls_listen_line = "    listen [::]:443 ssl;\n"


def _place_ipv6_tls_listens(lines: list) -> list:
    # Each server block with a `listen 443 ssl` gets exactly one IPv6 TLS listen, on the line after it: the one it had wherever it was
    # (Certbot's, with its options and comment), else WEB_CONFIG__ipv6_tls_listen_line. Server blocks end with a `}` in the first column
    servers = [[]]
    for line in lines:
        servers[-1].append(line)
        if line.startswith("}"):
            servers.append([])

    placed_lines = []
    for server in servers:
        listen_ssl_at = next((at for at, line in enumerate(server) if line.strip().startswith("listen 443 ssl")), None)
        if listen_ssl_at is not None:
            ipv6_listens = [line for line in server if WEB_CONFIG__ipv6_tls_listen.match(line.strip())]
            ipv6_listen = ipv6_listens[0].rstrip("\n") + "\n" if ipv6_listens else WEB_CONFIG__ipv6_tls_listen_line
            listen_ssl = server[listen_ssl_at]
            server = [line for line in server if not WEB_CONFIG__ipv6_tls_listen.match(line.strip())]
            listen_ssl_at = server.index(listen_ssl) + 1
            server[listen_ssl_at:listen_ssl_at] = [ipv6_listen]
        placed_lines.extend(server)
    return placed_lines


# Each location of the application's nginx config that proxies to JAAQL passes on nginx's verdict on the caller, box or outside
# (docker/nginx_site.sh, docker/nginx_peer.sh, jaaql/mvc/box_peer.py): the line goes after its proxy_pass, and a line of the application's
# own that sets the header is dropped, so that the verdict is always nginx's and the application's config needs to know nothing of it
WEB_CONFIG__peer_line = "proxy_set_header " + box_peer.HEADER__peer + " $jaaql_peer;"
WEB_CONFIG__socket = "jaaql.sock"
# Where nginx finds a relative include (its prefix's conf directory)
WEB_CONFIG__nginx_directory = "/etc/nginx"
# The URL of a proxy_pass to a server over TCP: its scheme, host and port
WEB_CONFIG__proxy_target = re.compile(r"(?i)^(https?)://(\[[^\]]*\]|[^/:?#]*)(?::([^/?#]*))?")
# On a developer's box (JAAQL_DEV_UNSAFE_POSTGRES=TRUE) the gateway of Docker's default bridge is the box too (docker/nginx_site.sh)
ADDRESS__docker_bridge_gateway = "172.17.0.1"


ERR__web_config_peer_not_passed = ("set_web_config refused the application's nginx config, as it names jaaql.sock outside a proxy_pass statement "
                                   "on one line, where nginx's verdict on who is the box itself (X-JAAQL-Peer) cannot be added: %s. "
                                   "/etc/nginx/conf.d/jaaql.conf was left as it was")
ERR__web_config_relays_to_the_box = ("set_web_config refused the application's nginx config, as a location relays its callers to this box's "
                                     "own nginx (%s), which would answer each of them as the box itself: proxy_pass to JAAQL's socket "
                                     "(http://unix:/{{JAAQL_INSTALL_LOCATION}}/jaaql.sock:/) or to another server. "
                                     "/etc/nginx/conf.d/jaaql.conf was left as it was")
ERR__web_config_relays_anywhere = ("set_web_config refused the application's nginx config, as a location relays its callers to a server a "
                                   "variable names (%s), which can be this box's own nginx, which would answer each of them as the box "
                                   "itself: name the server. /etc/nginx/conf.d/jaaql.conf was left as it was")


class _NginxStatement:
    """
    One statement of an nginx config as nginx reads it: its words without their quotes, the block it is in (the statement that opened it,
    None at the top), where it starts and where it ends (its ; or {), and for a block's opening the statements directly in it
    """
    __slots__ = ("words", "block", "start", "end", "children")

    def __init__(self, words: list, block, start: int, end: int):
        self.words, self.block, self.start, self.end, self.children = words, block, start, end, []

    def directive(self) -> str:
        return self.words[0].lower() if self.words else ""


def _nginx_statements(text: str) -> list:
    # Comments, quotes, backslashes and ${variables} as nginx's own reader takes them (ngx_conf_read_token): a # starts a comment only where
    # a word could start, and an unquoted word ends at whitespace, ; or {
    statements, stack = [], [None]
    words, word, start, quote, after_dollar = [], None, None, None, False
    at, length = 0, len(text)
    while at < length:
        ch = text[at]
        if quote is not None:
            if ch == "\\" and at + 1 < length:
                word += text[at + 1]
                at += 2
            elif ch == quote:
                words.append(word)
                word, quote = None, None
                at += 1
            else:
                word += ch
                at += 1
            continue
        if word is not None:
            if ch == "{" and after_dollar:
                word += ch
                after_dollar = False
                at += 1
                continue
            after_dollar = ch == "$"
            if ch in " \t\r\n;{":
                words.append(word)
                word = None
                continue
            if ch == "\\" and at + 1 < length:
                word += text[at:at + 2]
                at += 2
                continue
            word += ch
            at += 1
            continue
        if ch == "#":
            newline = text.find("\n", at)
            at = length if newline < 0 else newline
            continue
        if ch in " \t\r\n":
            at += 1
            continue
        if ch in ";{":
            statement = _NginxStatement(words, stack[-1], at if start is None else start, at)
            statements.append(statement)
            if stack[-1] is not None:
                stack[-1].children.append(statement)
            if ch == "{":
                stack.append(statement)
            words, start = [], None
            at += 1
            continue
        if ch == "}":
            if len(stack) > 1:
                stack.pop()
            words, start = [], None
            at += 1
            continue
        if start is None:
            start = at
        if ch in "\"'":
            quote, word = ch, ""
            at += 1
            continue
        word, after_dollar = "", False
    return statements


def _top_level(statements: list) -> list:
    return [statement for statement in statements if statement.block is None]


def _included_header_lines(pattern: str) -> list:
    # The proxy_set_header lines a file that `include` names sets where it is included, as nginx reads them
    if not os.path.isabs(pattern):
        pattern = os.path.join(WEB_CONFIG__nginx_directory, pattern)
    found = []
    for path in sorted(glob.glob(pattern)) if glob.has_magic(pattern) else [pattern]:
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as included:
                text = included.read()
        except OSError:
            continue
        found.extend(_statement_line(text, statement) for statement in _top_level(_nginx_statements(text))
                     if statement.directive() == "proxy_set_header" and not _is_the_verdict(statement))
    return found


def _statement_line(text: str, statement: _NginxStatement) -> str:
    return re.sub(r"[ \t]*\r?\n[ \t]*", " ", text[statement.start:statement.end + 1])


def _is_the_verdict(statement: _NginxStatement) -> bool:
    return statement.directive() == "proxy_set_header" and len(statement.words) > 1 and \
        statement.words[1].lower() == box_peer.HEADER__peer.lower()


def _own_header_lines(text: str, statements: list) -> list:
    # The proxy_set_header lines statements set themselves, those of a file they include among them; X-JAAQL-Peer's are not kept
    lines = []
    for statement in statements:
        if statement.directive() == "proxy_set_header" and not _is_the_verdict(statement):
            lines.append(_statement_line(text, statement))
        elif statement.directive() == "include" and len(statement.words) > 1:
            lines.extend(_included_header_lines(statement.words[1]))
    return lines


def _inherited_header_lines(text: str, top: list, block) -> list:
    # What a location in block that sets no proxy_set_header of its own gets: nginx passes a level's lines down only to a level that has none
    # of its own, so they are those of the nearest enclosing level that has any, up to the application's server level
    while True:
        lines = _own_header_lines(text, top if block is None else block.children)
        if lines or block is None:
            return lines
        block = block.block


def _listen_ports(statements: list) -> set:
    ports = {80, 443}
    for statement in statements:
        if statement.directive() == "listen" and len(statement.words) > 1 and not statement.words[1].startswith("unix:"):
            address = statement.words[1]
            port = address.rsplit(":", 1)[-1] if (":" in address and not address.endswith("]")) else address
            ports.add(int(port) if port.isdigit() else 80)
    return ports


def _server_names(statements: list) -> set:
    return {name.lower().rstrip(".") for statement in statements if statement.directive() == "server_name"
            for name in statement.words[1:] if name not in ("", "_") and not name.startswith("~")}


def _is_the_box_s_address(address: str) -> bool:
    # An address a connection to which comes back from the box itself: the loopback, any address (0.0.0.0, [::]) or one the box holds,
    # which only a local address can be bound to, and on a developer's box the bridge gateway
    try:
        ip = ipaddress.ip_address(address.split("%")[0])
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None) is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback or ip.is_unspecified:
        return True
    if str(ip) == ADDRESS__docker_bridge_gateway and os.environ.get("JAAQL_DEV_UNSAFE_POSTGRES") == "TRUE":
        return True
    try:
        with socket.socket(socket.AF_INET6 if ip.version == 6 else socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.bind((str(ip), 0))
        return True
    except OSError:
        return False


def _relays_to_the_box(target: str, server_names: set, ports: set) -> bool | None:
    # Whether a proxy_pass to target reaches this box's own nginx: a port nginx listens on, at an address of the box's or a name one of its
    # servers answers to; None when a variable names the server, so that it cannot be told
    scheme, separator, rest = target.partition("://")
    authority = re.split(r"[/?#]", rest, maxsplit=1)[0] if separator else ""
    if "$" in scheme or "$" in authority or (not separator and "$" in target):
        return None
    matched = WEB_CONFIG__proxy_target.match(target)
    if matched is None or authority.lower().startswith("unix:"):
        return False
    scheme, host, port = matched.group(1).lower(), matched.group(2), matched.group(3)
    port = int(port) if port and port.isdigit() else (443 if scheme == "https" else 80)
    if port not in ports:
        return False
    host = host.strip("[]").lower().rstrip(".")
    if host == "localhost" or host.endswith(".localhost") or host in server_names or \
            any(name.startswith("*.") and host.endswith(name[1:]) or name.startswith(".") and (host == name[1:] or host.endswith(name))
                for name in server_names):
        return True
    if _is_the_box_s_address(host):
        return True
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)}
    except (OSError, UnicodeError):
        # nginx -t names a server it cannot find
        return False
    return any(_is_the_box_s_address(address) for address in addresses)


def _pass_the_peer(new_data: str, site_lines: list = ()) -> str:
    """
    The application's nginx config with nginx's verdict on who is the box itself passed on by each location that proxies to JAAQL, and with
    no X-JAAQL-Peer line of its own. A location that sets no proxy_set_header of its own inherits those of the level around it, and a line of
    its own would cut them off: up to 5.3.40 a server's Host, X-Real-IP and X-Forwarded-* lines were then lost in such a location, every
    caller was 127.0.0.1 to JAAQL and a person's token was refused. They are written into the location beside the verdict. Refused: a config
    that names jaaql.sock elsewhere than in a proxy_pass on one line, where no verdict can be added (such a location would make every caller
    outside), and a location that relays to this box's own nginx (http://127.0.0.1/api/, the site's own name), which would make every
    caller the box. site_lines are jaaql.conf's, for the names and ports nginx answers itself
    """
    statements = _nginx_statements(new_data)
    top = _top_level(statements)
    site = _nginx_statements("".join(site_lines))
    server_names, ports = _server_names(site + statements), _listen_ports(site + statements)

    edits = []
    for statement in statements:
        source = new_data[statement.start:statement.end + 1]
        names_the_socket = any(WEB_CONFIG__socket in word for word in statement.words)
        if statement.directive() == "proxy_pass" and len(statement.words) == 2 and names_the_socket and "\n" not in source:
            own = _own_header_lines(new_data, statement.block.children if statement.block is not None else top)
            inherited = [] if own else _inherited_header_lines(new_data, top, statement.block.block if statement.block is not None else None)
            passed = [WEB_CONFIG__peer_line] + inherited
            line_start = new_data.rfind("\n", 0, statement.start) + 1
            line_end = new_data.find("\n", statement.end)
            line_end = len(new_data) if line_end < 0 else line_end
            if new_data[line_start:statement.start].strip() == "" and new_data[statement.end + 1:line_end].strip() == "":
                indent = new_data[line_start:statement.start]
                edits.append((line_end, line_end, "".join("\n" + indent + line for line in passed)))
            else:
                edits.append((statement.end + 1, statement.end + 1, " " + " ".join(passed)))
        elif names_the_socket:
            raise HttpStatusException(ERR__web_config_peer_not_passed % _statement_line(new_data, statement).strip(),
                                      HTTPStatus.INTERNAL_SERVER_ERROR)
        elif _is_the_verdict(statement):
            line_start = new_data.rfind("\n", 0, statement.start) + 1
            line_end = new_data.find("\n", statement.end)
            line_end = len(new_data) if line_end < 0 else line_end
            if new_data[line_start:statement.start].strip() == "" and new_data[statement.end + 1:line_end].strip() == "":
                edits.append((line_start, min(line_end + 1, len(new_data)), ""))
            else:
                blank = len(new_data[:statement.start]) - len(new_data[:statement.start].rstrip(" \t"))
                edits.append((statement.start - blank, statement.end + 1, ""))
        elif statement.directive() == "proxy_pass" and len(statement.words) > 1:
            relays = _relays_to_the_box(statement.words[1], server_names, ports)
            if relays is not False:
                raise HttpStatusException((ERR__web_config_relays_to_the_box if relays else ERR__web_config_relays_anywhere)
                                          % _statement_line(new_data, statement).strip(), HTTPStatus.INTERNAL_SERVER_ERROR)

    for start, end, replacement in sorted(edits, key=lambda edit: (edit[0], edit[1]), reverse=True):
        new_data = new_data[:start] + replacement + new_data[end:]
    return new_data


def _merge_web_config(lines: list, new_data: str) -> list | None:
    # The lines of /etc/nginx/conf.d/jaaql.conf with the application's nginx config in place of each section from `charset` to the end
    # of its server block (or `listen 443 ssl`), each of its proxy_passes to JAAQL passing nginx's verdict on the caller, HTTP/3 in front
    # of `listen 443 ssl` unless JAAQL_HTTP3 is FALSE and one IPv6 TLS listen after it; None when that would lose a TLS listen Certbot put
    # in. The localhost server keeps the application's limit_req as the site's server does: the box itself is never counted against them
    http3 = os.environ.get("JAAQL_HTTP3", "TRUE").upper() != "FALSE"
    new_data = _pass_the_peer(new_data, lines)

    # Strip our existing HTTP/3 directives so they can be cleanly re-added in the second pass, keeping whatever else their line holds
    stripped_lines = []
    for line in lines:
        stripped = WEB_CONFIG__http3_directive.sub("", line)
        if stripped != line and stripped.strip() == "":
            continue
        stripped_lines.append(stripped)

    # Before the section is replaced, so that an IPv6 TLS listen inside it is moved out instead of being replaced with it
    stripped_lines = _place_ipv6_tls_listens(stripped_lines)

    # Initialize variables to track the current state and to store updated lines
    in_section = False
    updated_lines = []

    for line in stripped_lines:
        if line.strip().startswith('charset'):
            in_section = True
            continue  # Skip to the next iteration
        elif (line.startswith('}') or line.strip().startswith("listen 443 ssl") or line.strip().startswith("# listen 443 ssl")) and in_section:
            # Append new data before the end marker when in a section
            updated_lines.append(new_data + "\n")
            in_section = False

        if not in_section or line.startswith('}') or line.strip().startswith("listen 443 ssl") or line.strip().startswith("# listen 443 ssl"):
            updated_lines.append(line)

    second_iteration_updated_lines = []
    for line in updated_lines:
        if http3 and line.strip().startswith("listen 443 ssl"):
            second_iteration_updated_lines.extend(WEB_CONFIG__http3_lines)
        second_iteration_updated_lines.append(line)

    # Defensive: if the input had `listen 443 ssl` or `listen [::]:443 ssl` (Certbot installed them) but our output dropped one, refuse to
    # write. Better to leave Certbot's working config in place than overwrite with a broken one
    input_had_ssl = any('listen 443 ssl' in line for line in lines)
    output_has_ssl = any('listen 443 ssl' in line for line in second_iteration_updated_lines)
    input_had_ipv6_ssl = any(WEB_CONFIG__ipv6_tls_listen.match(line.strip()) for line in lines)
    output_has_ipv6_ssl = any(WEB_CONFIG__ipv6_tls_listen.match(line.strip()) for line in second_iteration_updated_lines)
    if (input_had_ssl and not output_has_ssl) or (input_had_ipv6_ssl and not output_has_ipv6_ssl):
        return None

    return second_iteration_updated_lines


def _keycloak_error_message(response) -> str:
    # Keycloak's own errorMessage of an error answer, for a log line (Failed to send verify email, User email missing, User is
    # disabled), unless it could name an address
    try:
        message = response.json().get("errorMessage")
    except Exception:
        return ""
    if not isinstance(message, str) or "@" in message:
        return ""
    return " (" + message[:200] + ")"


def _keycloak_error_code(answer: dict) -> str:
    # The OAuth error code of a token endpoint's error answer (invalid_client, unauthorized_client, ...), when it is one
    error = answer.get("error") if isinstance(answer, dict) else None
    return error if isinstance(error, str) and re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", error) else "(no error code)"


def _keycloak_failure_description(ex) -> str:
    # A failed Keycloak call for a log line: the class, and for an error answer its status, never the text, as a requests error
    # names the URL it failed on and a user lookup's query string is the address
    if isinstance(ex, JaaqlInterpretableHandledError):
        return type(ex).__name__
    if isinstance(ex, identity_provider.Unreachable):
        return "the identity server cannot be reached: " + ex.kind
    status = getattr(getattr(ex, "response", None), "status_code", None)
    return type(ex).__name__ + ("" if status is None else " (Keycloak answered %s)" % status)


def procedure_environment() -> dict:
    """The environment of a process JAAQL starts for an application: gunicorn's, without JAAQL's own secrets"""
    return {name: value for name, value in os.environ.items() if name not in ENVIRON__jaaql_secrets}


def print_unread_output(kind: str, application, name, result):
    # A cloud or webhook procedure whose output JAAQL could not read as its answer, in gunicorn.log: the procedure, its exit code and the size
    # of what it printed, never the output itself, which can hold the rows it read and the request it was given (nor does its report to
    # Sentinel, server_errors.remote_procedure_crash). With JAAQL_PROCEDURE_DEBUGGING=true, which the local development container sets, the
    # output follows
    print(LINE__unread_output % (kind, application, name, result.returncode, len(result.stdout or ""), len(result.stderr or "")),
          file=sys.stderr)
    if os.environ.get(ENVIRON__procedure_debugging, "false").lower() == "true":
        print("----- STDOUT -----\n" + (result.stdout or ""), file=sys.stderr)
        print("----- STDERR -----\n" + (result.stderr or ""), file=sys.stderr)


def _raw_cursor(conn):
    # A cursor that runs the statements as they are, without JAAQL's pending session authorization
    return conn.jaaql_raw_cursor() if hasattr(conn, "jaaql_raw_cursor") else conn.cursor()


def answer_busy(response: JAAQLResponse, message: str):
    # No place for the node process: 503 with Retry-After, the route's own answer, never a server error (jaaql/utilities/process_slots.py)
    response.response_code = HTTPStatus.SERVICE_UNAVAILABLE.value
    response.raw_headers = {HEADER__retry_after: str(SLOT__retry_after_seconds)}
    response.response_type = CONTENT__text
    response.raw_response = message
    response.is_binary = False


class HealthCheckReason:
    """
    Why a health check answered its generic 503, for the server's log only, as the route's public body says no more than that the check
    failed or is unavailable: line, filled with the names note() is given, then the exception's class and the first line of its text, and
    the number held back. Printed at most once every DEEP_HEALTH__print_seconds in this process (gunicorn worker), with the number held back
    since the line before: Pingdom and the probes poll for as long as the cause lasts. A line of its own, never a SERVER ERROR line
    """

    def __init__(self, line: str):
        self._line = line
        self._lock = threading.Lock()
        self._printed_at = None
        self._held = 0

    def reset(self):
        with self._lock:
            self._printed_at = None
            self._held = 0

    def note(self, ex: BaseException, *names: str):
        with self._lock:
            now = time.monotonic()
            if self._printed_at is not None and now - self._printed_at < DEEP_HEALTH__print_seconds:
                self._held += 1
                return
            self._printed_at = now
            held, self._held = self._held, 0
        first_line = (str(ex).strip().splitlines() or [""])[0]
        reason = slow_queries._printable(type(ex).__name__ + (": " + first_line if first_line else ""))[:DEEP_HEALTH__reason_length]
        print(self._line % (tuple(slow_queries._printable(name) for name in names) + (reason, held)))


# An application's view deep_health.fault that could not be read, never reported to Sentinel (client_fault); JAAQL's own check failing in
# deep-health and in is-alive, reported as the server error it is (server_errors.in_place_of)
DEEP_HEALTH__unavailable = HealthCheckReason(LINE__deep_health_unavailable)
DEEP_HEALTH__audit_unavailable = HealthCheckReason(LINE__deep_health_audit_unavailable)
DEEP_HEALTH__jaaql_failed = HealthCheckReason(LINE__deep_health_jaaql_failed)
IS_ALIVE__failed = HealthCheckReason(LINE__is_alive_failed)


def health_check_failed(ex: Exception, body: str, reason: HealthCheckReason, installed: bool) -> HttpStatusException:
    """
    The answer to JAAQL's own check of a health route failing with ex. The route needs no login (nginx passes /api/internal/... on as it is,
    Pingdom and the probes poll it), so it answers the generic 503 body, never ex's text, which can name the database's internals (a socket
    path, a relation, a file under base/). The request is still reported as the server error it is, by ex (server_errors.in_place_of), and
    why is printed for the server's log at most once a minute (HealthCheckReason), unless JAAQL is not installed yet, when the check cannot
    pass
    """
    if installed:
        reason.note(ex)
    return server_errors.in_place_of(HttpStatusException(body, HTTPStatus.SERVICE_UNAVAILABLE), ex)


def _lock_conflict(ex: BaseException):
    """ "a deadlock" or "the lock timeout" when the exception, or one it came from, is Postgres cutting off a statement for one, else None.
    The install's errors reach clean as HttpStatusException with Postgres's message, a statement's own as psycopg's error with its sqlstate"""
    while ex is not None:
        sqlstate = getattr(ex, "sqlstate", None)
        text = str(ex)
        if sqlstate == SQLSTATE__deadlock_detected or "deadlock detected" in text:
            return "a deadlock"
        if sqlstate == SQLSTATE__lock_not_available or "canceling statement due to lock timeout" in text:
            return "the lock timeout"
        ex = ex.__cause__ or ex.__context__
    return None


class JAAQLModel(BaseJAAQLModel):
    VERIFICATION_QUEUE = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.DISCOVERY_CACHE = {}
        self.JWKS_CACHE = {}

        # Whether database jaaql is secured (jaaql/mvc/jaaql_database_rights.py): in a container closed until a boot, an install or a retry
        # has secured it and read it back, shared by the master and its workers, with what a closed box has told whom. Outside a container
        # nothing secures it, nor closes
        self.jaaql_database_secured = SecuringState(not self.is_container)
        # Whether this start of the box is the first of its JAAQL version on database jaaql (an install, an upgrade): what securing takes
        # away in it is the one-time clean-up, told in one line. Shared as the state, so every securing of this start tells it so
        self.first_start_on_version = SharedFlag(False)
        self.securing_retries = False
        # An open box whose securing gave up behind another session's lock: it stays open, and this process tries again (_keep_open_and_retry)
        self.securing_pending = False
        self.securing_pending_retries = False

    def redeploy(self, connection: DBInterface):
        raise HttpStatusException("Not yet implemented", response_code=HTTPStatus.NOT_IMPLEMENTED)

    def _check_email_confirmation_grace_period(self, account, email: str = None):
        """Check if an unconfirmed account is still within its grace period.
        Raises EmailConfirmationRequired if the grace period has expired."""
        if account[KG__account__email_verified]:
            return  # Already confirmed, nothing to check

        grace_hours = int(os.environ.get("CONFIRMATION_GRACE_PERIOD_HOURS", "-1"))
        if grace_hours < 0:
            return  # Grace period checking disabled (no email verification required)

        descriptor = {"email": email} if email else None

        if grace_hours == 0:
            # Immediate confirmation required
            raise EmailConfirmationRequired(descriptor=descriptor)

        created = account.get(KG__account__created_timestamp)
        if created is None:
            return  # No timestamp available, allow access

        if isinstance(created, str):
            created = datetime.fromisoformat(created)

        if datetime.now(created.tzinfo) > created + timedelta(hours=grace_hours):
            raise EmailConfirmationRequired(descriptor=descriptor)

    def create_account_with_potential_api_key(self, connection: DBInterface,
                                              sub: str | None, provider: str = None, tenant: str = None,
                                              username: str = None,
                                              email: str = None, attach_as: str = None,
                                              api_key: str = None, already_exists: bool = False, allow_already_exists: bool = False,
                                              registered: bool = False, requested: bool = False):
        # requested: the account is the one a request asks for (/accounts, /accounts/batch), so an account or a role that exists already is
        # the request's conflict with what exists, answered 409 and never reported (account_conflict). JAAQL's own accounts (the install's,
        # a login's federation, a security event's) are not: what they find existing is JAAQL's own state, whatever it raises a server error
        if sub is None:
            sub = username

        try:
            account_id = create_account(connection, self.get_db_crypt_key(), self.get_vault_repeatable_salt(),
                                        username, sub, email, provider,
                                        tenant, api_key,
                                        attach_as, already_exists, allow_already_exists)
        except JaaqlInterpretableHandledError as ex:
            conflict = account_conflict(ex, username, attach_as) if requested else None
            if conflict is None:
                raise
            raise conflict from ex

        if account_id == "account_already_existed":
            account_id = attach_as

        if registered:
            mark_account_registered(connection, account_id)

        return account_id

    def shallow_federate_batch_potential_with_api_key(self, connection: DBInterface, accounts: list):
        # Build a cache of database connections keyed by (provider, tenant) -> database name
        registries = database_user_registry__select_all(self.jaaql_lookup_connection, self.get_db_crypt_key())
        registry_lookup = {(r[KG__database_user_registry__provider], r[KG__database_user_registry__tenant]): r[KG__database_user_registry__database]
                          for r in registries}
        app_connections = {}

        try:
            for cur_input in accounts:
                provider = cur_input.get(KG__account__provider)
                tenant = cur_input.get(KG__account__tenant)
                username = cur_input[KG__account__username]
                sub = cur_input[KG__account__sub]

                account_id = self.create_account_with_potential_api_key(
                    connection,
                    sub, provider, tenant,
                    username, attach_as=cur_input[KEY__attach_as],
                    api_key=cur_input[KEY__password], allow_already_exists=True, registered=True, requested=True
                )

                # Insert into federation.federated_user on the app database
                if provider and tenant:
                    database = registry_lookup.get((provider, tenant))
                    if database is None:
                        # Internal provider — find any database for this tenant
                        database = next((db for (p, t), db in registry_lookup.items() if t == tenant), None)

                    if database:
                        if database not in app_connections:
                            app_connections[database] = create_interface_for_db(self.vault, self.config, "jaaql", database)

                        encrypted_email = jaaql__encrypt(
                            username, self.get_db_crypt_key(),
                            self.get_repeatable_salt()
                        ) if username else None

                        execute_supplied_statement(
                            app_connections[database],
                            "INSERT INTO federation.account (account_id) VALUES (:account_id) "
                            "ON CONFLICT (account_id) DO NOTHING",
                            {"account_id": account_id}
                        )
                        execute_supplied_statement(
                            app_connections[database],
                            "INSERT INTO federation.federated_user (account_id, sub, tenant, provider, encrypted_email) "
                            "VALUES (:account_id, :sub, :tenant, :provider, :encrypted_email) "
                            "ON CONFLICT (tenant, provider, sub) DO NOTHING",
                            {
                                "account_id": account_id,
                                "sub": sub,
                                "tenant": tenant,
                                "provider": provider,
                                "encrypted_email": encrypted_email
                            }
                        )
        finally:
            for conn in app_connections.values():
                conn.close()

    def validate_query(self, queries: list, query, allow_list=True):
        if isinstance(query, list) and allow_list:
            for sub_query in query:
                self.validate_query(queries, sub_query, allow_list=False)
            return

        if not isinstance(query, dict):
            raise HttpStatusException("Expected query to be dict")

        if "line_number" not in query:
            raise HttpStatusException("Expected line number in query")
        if not isinstance(query["line_number"], int):
            raise HttpStatusException("Expected integer as line number for query")

        if "position" not in query:
            raise HttpStatusException("Expected position in query")
        if not isinstance(query["position"], int):
            raise HttpStatusException("Expected integer as position for query")

        if "name" not in query:
            raise HttpStatusException("Expected name in query")
        if not isinstance(query["name"], str):
            raise HttpStatusException("Expected string as name for query")

        not_allowed = [key for key in query.keys() if key not in ["name", "position", "line_number"]]
        if len(not_allowed):
            raise HttpStatusException("Unexpected keys in query: " + ", ".join(not_allowed))

        queries.append(query)

    def parse_gdesc_output(self, output):
        """
        Parse the output of gdesc to extract column names and types.

        If duplicate column names exist, raise an exception listing them.
        """
        lines = output.strip().split('\n')
        columns = {}
        parsing = False

        seen = {}
        for line in lines:
            if line.strip().replace(" ", "") == "Column|Type":
                # Found the header line
                parsing = True
                continue

            if parsing:
                if line.strip() == '':
                    # End of table
                    break

                # Parse the line
                parts = [part.strip() for part in line.strip().split('|')]
                if len(parts) >= 2:
                    column_name = parts[0]
                    column_type = parts[1]

                    seen[column_name] = seen.get(column_name, 0) + 1

                    # Still build the dict, but we'll error afterwards if duplicates exist
                    columns[column_name] = {
                        "type": column_type,
                        "nullable": True  # We can't figure this out with gdesc
                    }

        dupes = [name for name, count in seen.items() if count > 1]
        if dupes:
            dupes.sort()
            # Include counts so it's unambiguous
            dupe_str = ", ".join([f"{name} (x{seen[name]})" for name in dupes])
            raise Exception("Duplicate output column names are not supported: " + dupe_str)

        return columns

    def fetch_domains(self, inputs: dict, account_id: str, is_the_anonymous_user: bool = False):
        if is_the_anonymous_user:
            raise anonymous_refused(ERR__anonymous_route_refused % ERR__anonymous_prepare)
        db_connection = create_interface_for_db(self.vault, self.config, account_id, requested_database(inputs[KEY__database]), None)
        self.is_dba(db_connection)

        domains_query = """
SELECT
    t.typname AS type_name,
    CASE
        WHEN t.typtype = 'd' THEN bt.typname
        ELSE t.typname
    END AS base_type,
    t.typtype
FROM
    pg_type t
    JOIN pg_namespace n ON n.oid = t.typnamespace
    LEFT JOIN pg_type bt ON bt.oid = t.typbasetype
WHERE
    t.typtype IN ('b', 'd')
    AND n.nspname NOT IN ('information_schema')
    AND left(t.typname, 1) <> '_'
    AND left(t.typname, 3) <> 'pg_'
ORDER BY
    n.nspname,
    t.typname;
"""

        return execute_supplied_statement(db_connection, domains_query, as_objects=True)

    def prepare_queries(self, inputs: dict, account_id: str, is_the_anonymous_user: bool = False):
        if is_the_anonymous_user:
            raise anonymous_refused(ERR__anonymous_route_refused % ERR__anonymous_prepare)
        # The microcompiler's request: the database, and each query with where it is written. Of another shape, it is malformed (400)
        if KEY__database not in inputs:
            raise HttpStatusException(ERR__prepare_database_missing, HTTPStatus.BAD_REQUEST)
        queries = inputs.get("queries")
        if not isinstance(queries, list) or not all(isinstance(query, dict) and isinstance(query.get("query"), str) and
                                                    isinstance(query.get("file"), str) and "line_number" in query and "name" in query
                                                    for query in queries):
            raise HttpStatusException(ERR__prepare_queries_malformed % _describe_rejected_value(queries), HTTPStatus.BAD_REQUEST)
        cost_only = inputs.get("cost_only", False)
        db_connection = create_interface_for_db(self.vault, self.config, account_id, requested_database(inputs[KEY__database]), None)

        self.is_dba(db_connection)

        def prepare_one(query):
            my_uuid = str(uuid.uuid4()).replace("-", "_")
            exc = None
            cost = None
            type_resolution_method = None
            columns = None

            if not cost_only:
                # Try provenance/temp_view domain type resolution first; its EXPLAIN also yields the
                # plan cost, so a success skips the separate PREPARE validation pass entirely
                try:
                    domain_types = execute_supplied_statement(
                        db_connection,
                        query["query"].strip(),
                        do_prepare_only=my_uuid,
                        attempt_fetch_domain_types=True,
                        client_sql=True
                    )
                    type_resolution_method = "temp_view"
                    cost = domain_types.get("plan_cost")

                    temp_columns = [row[0] for row in domain_types['rows']]

                    # Detect duplicates BEFORE building the dict (dict would overwrite)
                    counts = {}
                    for c in temp_columns:
                        counts[c] = counts.get(c, 0) + 1

                    dupes = [name for name, count in counts.items() if count > 1]
                    if dupes:
                        dupes.sort()
                        dupe_str = ", ".join([f"{name} (x{counts[name]})" for name in dupes])
                        exc = "Duplicate output column names are not supported: " + dupe_str
                        columns = None
                    else:
                        nullable = [row[4] for row in domain_types['rows']]
                        temp_types = [row[3] if row[3] is not None else row[2] for row in domain_types['rows']]
                        columns = {
                            col: {
                                "type": temp_types[idx],
                                "nullable": nullable[idx]
                            }
                            for col, idx in zip(temp_columns, range(len(temp_columns)))
                        }

                except Exception:
                    pass  # This is fine

            if columns is None and exc is None:
                # Introspection unavailable (or cost_only): run the classic PREPARE pass for
                # validation with canonical error messages, and the cost
                try:
                    results = execute_supplied_statement(
                        db_connection,
                        query["query"].strip(),
                        do_prepare_only=my_uuid,
                        client_sql=True
                    )
                    cost = float(results["rows"][0][0].split("..")[1].split(" ")[0])
                except Exception as ex:
                    exc = str(ex).replace("PREPARE _jaaql_query_check_" + my_uuid + " as ", "").replace(
                        " ... _jaaql_query_check_" + my_uuid + " as ", "")

                # If temp_view didn't work, fallback to gdesc/psql
                if exc is None and not cost_only:
                    try:
                        type_resolution_method = "gdesc"
                        psql = [
                            "psql",
                            "-U", "postgres",
                            "-d", inputs[KEY__database],
                            "-q", "-X", "--pset", "pager=off", "-f", "-"
                        ]
                        results = execute_supplied_statement(
                            db_connection,
                            query["query"].strip(),
                            do_prepare_only=my_uuid,
                            psql=psql,
                            pre_psql="SET SESSION AUTHORIZATION \"" + account_id + "\";",
                            client_sql=True
                        )

                        # parse_gdesc_output now throws if duplicates exist
                        columns = self.parse_gdesc_output(results['rows'][0])

                    except Exception as ex:
                        # This catches duplicate column errors and also any parse failures
                        exc = str(ex)
                        type_resolution_method = "failed"
                        columns = None

            return {
                "location": query["file"] + ":" + str(query["line_number"]),
                "name": query["name"],
                "cost": cost,
                "columns": columns,
                "exception": exc,
                "type_resolution_method": type_resolution_method
            }

        try:
            from gevent.pool import Pool as GeventPool
            res = list(GeventPool(PREPARE__concurrency).map(prepare_one, inputs["queries"]))
        except ImportError:
            res = [prepare_one(query) for query in inputs["queries"]]

        if inputs.get("sort_cost", True):
            return sorted(
                res,
                key=lambda x: (
                    x["exception"] if x["exception"] is not None else '',
                    float('-inf') if x["cost"] is None else -x["cost"]
                )
            )
        else:
            return res

    def prepare_queries__old(self, connection: DBInterface, account_id: str, inputs: dict):
        # Important! Permission check by checking that the user can in insert into the application table. This is equivalent of checking if the user
        # owns the application. We currently have no concept of application ownership
        res = execute_supplied_statement_singleton(connection, """SELECT
    *
FROM information_schema.role_table_grants
WHERE
    table_schema = quote_ident('public')
    AND table_catalog = 'jaaql'
    AND table_name = quote_ident('application')
    AND grantee = :grantee
    AND privilege_type = 'INSERT'
        """, parameters={"grantee": account_id}, as_objects=True, singleton_message="You do not have permissions to prepare queries!")

        if KEY__application not in inputs:
            raise HttpStatusException("Missing application from request")

        if not isinstance(inputs[KEY__application], str):
            raise HttpStatusException("Application must be a string")

        application = application__select(connection, inputs[KEY__application])

        for frame, requests in inputs.items():
            if frame == KEY__application:
                continue  # This is not a frame but the application name

            if not isinstance(requests, list):
                raise HttpStatusException("Requests must be a list type")

            found_singletons = []
            found_queries = []

            for found_request in requests:
                if not isinstance(found_request, dict):
                    raise HttpStatusException("Request must be a dictionary type")

                if "singletons" not in found_request and "queries" not in found_request:
                    raise HttpStatusException("Request must have either singletons or queries")

                if "parameters" in found_request:
                    parameters = found_request["parameters"]
                    if not isinstance(parameters, list):
                        raise HttpStatusException("Expected parameters to be list type")
                    for parameter in parameters:
                        if not isinstance(parameter, dict):
                            raise HttpStatusException("Parameter must be of dict type")

                        if "line_number" not in parameter:
                            raise HttpStatusException("Parameter must have line number")
                        if "position" not in parameter:
                            raise HttpStatusException("Parameter must have position")
                        if "name" not in parameter:
                            raise HttpStatusException("Parameter must have name")
                        line_number = parameter["line_number"]
                        position = parameter["position"]
                        name = parameter["name"]
                        if not isinstance(line_number, int):
                            raise HttpStatusException("Parameter line number must be an integer")
                        if not isinstance(position, int):
                            raise HttpStatusException("Parameter position must be an integer")
                        if not isinstance(name, str):
                            raise HttpStatusException("Parameter name must be a string")

                        disallowed_keys = [key for key in parameter.keys() if key not in ["line_number", "position", "name"]]
                        if len(disallowed_keys) != 0:
                            raise HttpStatusException("Unrecognised keys found in parameter: " + ", ".join(disallowed_keys))

                if "singletons" in found_request:
                    singletons = found_request["singletons"]
                    if not isinstance(singletons, dict):
                        raise HttpStatusException("Expected singletons to be dictionary type")
                    for query in singletons:
                        self.validate_query(found_singletons, query)

                if "queries" in found_request:
                    queries = found_request["queries"]
                    if not isinstance(queries, dict):
                        raise HttpStatusException("Expected queries to be dictionary type")
                    for query in queries:
                        if isinstance(query, dict):
                            if "line_number" in query:
                                self.validate_query(found_singletons, query)
                            else:
                                pass  # We are dealing with a store type query
                        if isinstance(query, list):
                            self.validate_query(found_singletons, query)

    def is_super_admin(self, connection: DBInterface):
        # pg_roles, as pg_user lists only the roles that can log in: a signed-in person's role (and dba) cannot, and was answered "Expected
        # single row response but received '0' rows" instead of this refusal
        res = execute_supplied_statement_singleton(connection, "SELECT rolsuper FROM pg_roles WHERE rolname = current_user",
                                                   as_objects=True)["rolsuper"]
        if not res:
            raise HttpStatusException("You do not have super user privileges")

    def is_dba(self, connection: DBInterface):
        res = execute_supplied_statement_singleton(connection, QUERY__dba_query_external, as_objects=True)["pg_has_role"]
        if not res:
            raise HttpStatusException("You do not have dba privileges")

    # A frozen box answers every caller but the box itself 503 while the file INSTALL_PATH/frozen exists: the container's nginx looks for it
    # at each request (docker/nginx_site.sh), so freezing takes effect at once, needs no reload, and holds whatever set_web_config writes.
    # The freeze is kept in the vault too (frozen_record, holding when it began), which is on the box's data: the entrypoint makes
    # INSTALL_PATH/frozen again from it at every start of a container, so a freeze holds until a defrost, whatever happens to the container
    # (a crash, a reboot, an upgrade: a box runs its container with --rm). Up to 5.3.40 it lived in the container alone, and a new
    # container came back open
    @staticmethod
    def frozen_file():
        return os.path.join(os.environ.get(ENVIRON__install_path, ""), FILE__frozen)

    @staticmethod
    def frozen_record():
        return os.path.join(os.environ.get(ENVIRON__install_path, ""), DIR__vault, FILE__frozen)

    def freeze(self, connection: DBInterface):
        self.is_super_admin(connection)

        if not self.is_container:
            raise HttpStatusException("Cannot freeze JAAQL running outside a container")
        if os.path.isfile(self.frozen_file()):
            raise HttpStatusException("JAAQL is already frozen")
        record = self.frozen_record()
        os.makedirs(os.path.dirname(record), exist_ok=True)
        with open(record + ".new", "w") as f:
            f.write(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") + "\n")
        os.replace(record + ".new", record)
        try:
            with open(self.frozen_file(), "x"):
                pass
        except FileExistsError:
            raise HttpStatusException("JAAQL is already frozen")
        print("JAAQL is frozen: nginx answers every caller but the box itself 503 until /internal/defrost, also in a new container")

    def defrost(self, connection: DBInterface):
        self.is_super_admin(connection)

        if not self.is_container:
            raise HttpStatusException("Cannot defrost JAAQL running outside a container")
        # The record first: should the defrost stop between the two, the next start of a container opens the box
        removed = False
        for path in (self.frozen_record(), self.frozen_file()):
            try:
                os.remove(path)
                removed = True
            except FileNotFoundError:
                pass
        if not removed:
            raise HttpStatusException("JAAQL is already defrosted")
        print("JAAQL is defrosted: nginx serves every caller again")

    def is_frozen(self):
        return self.is_container and os.path.isfile(self.frozen_file())

    def is_frozen_asked_by(self, ip_address):
        # Only the box itself is told (its freeze.sh and defrost.sh ask over the loopback), as only the box may /flush-cache or /cron: an
        # outsider was answered false while the box was open, and nginx's 503 while it was frozen
        if not is_the_box(ip_address):
            raise UserUnauthorized()
        return self.is_frozen()

    def fetch_user_registries_for_tenant(self, inputs: dict):
        # In EasyAuth mode, return a synthetic provider so the login form shows
        # a "Login with <provider>" link. The /oidc-redirect-url endpoint handles
        # authentication via EasyAuth headers instead of performing an OIDC redirect.
        if self.use_easyauth:
            self._ensure_easyauth_data_model()
            return {"providers": [{
                KG__user_registry__provider: self.easyauth_provider,
                KG__identity_provider_service__logo_url: ""
            }]}

        schema = inputs.get(KEY__schema, None)
        if not schema:
            schema = application__select(self.jaaql_lookup_connection, inputs[KEY__application])[KG__application__default_schema]

        database = application_schema__select(self.jaaql_lookup_connection, inputs[KEY__application], schema)
        providers = fetch_providers_from_tenant_and_database(self.jaaql_lookup_connection, inputs[KG__user_registry__tenant],
                                                             database[KG__application_schema__database])

        return {
            "providers": [
                {
                    KG__user_registry__provider: provider[KG__identity_provider_service__name],
                    KG__identity_provider_service__logo_url: provider[KG__identity_provider_service__logo_url]
                }
                for provider in providers
            ]
        }

    def fetch_discovery_content(self, database: str, provider: str, tenant: str, discovery_url: str = None):
        # Kept in each worker once fetched. A discovery document that cannot be had (the identity server down, hanging or busy in this worker,
        # an error answer, something that is no JSON) is identity_provider.Unreachable: a sign-in cannot start without it, and a sign-out
        # ends the application's session without it (begin_oidc_logout)
        # Decided once here: the document is fetched and cached the same way, and never used for the other. A call the sign-in makes after it
        # holds to the sign-in's own decision (identity_provider.sent's post_quantum), so a switch in between ends the sign-in
        post_quantum = _post_quantum()
        lookup = database + ":" + provider + ":" + tenant + (":" + post_quantum_identity.MODE__post_quantum if post_quantum else "")
        discovery = self.DISCOVERY_CACHE.get(lookup)
        if not discovery:
            res = identity_provider.sent(requests.get, discovery_url, post_quantum=post_quantum)
            what = identity_provider.what_of(discovery_url)
            if res.status_code != 200:
                if res.status_code < 500:
                    identity_provider.say("GET", discovery_url, what, identity_provider.KIND__answered % res.status_code)
                if res.status_code == HTTPStatus.NOT_FOUND:
                    # A realm the identity server does not know, or a wrong address: no moment later will do better
                    raise identity_provider.RealmUnknown(discovery_url)
                raise identity_provider.Unreachable(identity_provider.KIND__answered % res.status_code)
            try:
                content = res.json()
            except ValueError:
                identity_provider.say("GET", discovery_url, what, ERR__discovery_not_json)
                raise identity_provider.Unreachable(ERR__discovery_not_json)
            if not isinstance(content, dict):
                identity_provider.say("GET", discovery_url, what, ERR__discovery_not_json)
                raise identity_provider.Unreachable(ERR__discovery_not_json)
            self.DISCOVERY_CACHE[lookup] = content
            discovery = self.DISCOVERY_CACHE[lookup]
        return discovery

    def fetch_jwks_client(self, database: str, provider: str, tenant: str, discovery):
        jwks_url = discovery.get("jwks_uri")
        if not jwks_url:
            raise Exception(f"Discovery document for {provider}, {tenant} did not have JWKS url")
        # Force backchannel: skip the app same-origin proxy and hit Keycloak directly.
        # JWKS doesn't require mTLS, but keeping all backchannel calls on the same
        # canonical host avoids surprise routing and an extra hop. KEYCLOAK_URL env
        # is the source of truth; if absent we leave the discovery URL untouched.
        backchannel_origin = os.environ.get("KEYCLOAK_URL", "").strip().rstrip("/")
        if backchannel_origin:
            jwks_url = _rewrite_endpoint_to_origin(jwks_url, backchannel_origin)
        lookup = database + ":" + provider + ":" + tenant
        jwks = self.JWKS_CACHE.get(lookup)
        if not jwks:
            # Fetched as every call to the identity provider is: a place in this worker, a timeout, one line when it fails
            self.JWKS_CACHE[lookup] = identity_provider.KeySet(jwks_url)
            jwks = self.JWKS_CACHE[lookup]
        return jwks

    def generate_code_challenge(self, code_verifier):
        """
        Generate a code challenge from the code verifier.
        Uses SHA256 and then base64-url encodes the result.
        """
        # Compute SHA256 hash of the verifier (as ASCII bytes)
        digest = hashlib.sha256(code_verifier.encode('ascii')).digest()
        # Base64-url encode and strip off any trailing '=' characters
        challenge = base64.urlsafe_b64encode(digest).decode('ascii').rstrip('=')
        return challenge

    def fetch_jwks(self):
        # The post-quantum way signs nothing with these keys and decrypts nothing with them
        return {"keys": []} if _post_quantum() else self.jwks

    def get_cert_thumbprint(self) -> str:
        fingerprint = self.fapi_cert.fingerprint(hashes.SHA256())
        return base64.urlsafe_b64encode(fingerprint).rstrip(b'=').decode('utf-8')

    def _state_the_identity_provider_returned(self, inputs: dict) -> str | None:
        # The state of the sign-in coming back, read only to find its login cookie: the authorization response is verified below, and its
        # state must still be the cookie's
        if self.use_oidc_basic or _post_quantum():
            state = inputs.get(KEY__state)
        else:
            try:
                returned = inputs.get("response")
                if self.use_fapi_advanced:
                    jwe_token = jwe.JWE()
                    jwe_token.deserialize(returned)
                    jwe_token.decrypt(self.fapi_enc_key)
                    returned = jwe_token.payload
                state = jwt.decode(returned, options={"verify_signature": False}).get(KEY__state)
            except Exception:
                return None
        return state if isinstance(state, str) and REGEX__oidc_state.fullmatch(state) else None

    def _login_cookie_path(self) -> str:
        return self._oidc_login_cookie_attrs()[COOKIE_ATTR_PATH]

    def exchange_auth_code(self, inputs: dict, login_cookies: dict, ip_address: str, response: JAAQLResponse):
        # The login cookie of this sign-in, by the state the identity provider returned, and only that one goes: a sign-in open in another tab
        # keeps its own. One started before 5.3.41 has COOKIE_OIDC, which goes as it always did
        login_cookies = login_cookies or {}
        state = self._state_the_identity_provider_returned(inputs)
        name = COOKIE_OIDC_LOGIN + state if state else None
        oidc_cookie = login_cookies.get(name) if name else None
        if oidc_cookie:
            response.delete_cookie(name, self.is_https, path=self._login_cookie_path())
        elif login_cookies.get(COOKIE_OIDC):
            oidc_cookie = login_cookies[COOKIE_OIDC]
            response.delete_cookie(COOKIE_OIDC, self.is_https)
        if not oidc_cookie:
            raise UserUnauthorized()
        oidc_state = crypt_utils.jwt_decode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), oidc_cookie, JWT_PURPOSE__oidc)
        if not isinstance(oidc_state, dict):
            raise UserUnauthorized()

        post_quantum = _post_quantum()
        if (oidc_state.get(KEY__identity_mode) == post_quantum_identity.MODE__post_quantum) != post_quantum:
            # Begun before the box was switched, one way or the other: the person signs in again
            raise UserUnauthorized()

        application = oidc_state[KEY__application]
        application_tuple = application__select(self.jaaql_lookup_connection, application)
        provider = oidc_state[KG__user_registry__provider]
        tenant = oidc_state[KG__user_registry__tenant]
        database = jaaql__decrypt(oidc_state["database"], self.get_db_crypt_key())
        code_verifier = jaaql__decrypt(oidc_state["code_verifier"], self.get_db_crypt_key())

        user_registry = user_registry__select(self.jaaql_lookup_connection, provider, tenant)
        database_user_registry = database_user_registry__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), provider, tenant, database)

        discovery = self.fetch_discovery_content(database, provider, tenant, user_registry[KG__user_registry__discovery_url])
        jwk_client = None if post_quantum else self.fetch_jwks_client(database, provider, tenant, discovery)

        oidc_issuer_override = os.environ.get("OIDC_ISSUER", "").strip()
        if oidc_issuer_override:
            expected_issuer = oidc_issuer_override
        else:
            expected_issuer = discovery.get("issuer")
            if not expected_issuer:
                raise Exception(f"Failed to fetch issuer in discovery document for {provider}, {tenant}")
            # JARMS and id_tokens echo Keycloak's view of the host the BROWSER
            # hit — which, with the same-origin proxy in place, is the app's
            # base_url, not the server-side discovery host. Rewrite the
            # discovery issuer to match so jwt.decode(...issuer=...) lines up.
            expected_issuer = _rewrite_endpoint_to_origin(expected_issuer, application_tuple[KG__application__base_url])

        token_endpoint = discovery.get("token_endpoint")
        if not token_endpoint:
            raise Exception(f"No token endpoint for {provider}, {tenant}")
        # The audience of the client assertion below: the token endpoint as the realm advertises it, on the host the realm's frontendUrl
        # names. Keycloak checks the assertion's aud against its own endpoint URLs for that host and refuses the backchannel URL the request
        # is sent to with "Invalid token audience" (invalid_client), as the PAR's assertion already takes its aud from the discovery document
        token_audience = token_endpoint
        # Force backchannel: hit Keycloak directly (skip the app same-origin proxy)
        # so the FAPI client cert presented at TLS handshake actually reaches Keycloak.
        token_endpoint = _rewrite_endpoint_to_origin(token_endpoint, _keycloak_backchannel_origin(user_registry[KG__user_registry__discovery_url]))
        allowed_algs = discovery.get("id_token_signing_alg_values_supported")
        if not allowed_algs:
            raise Exception(f"No allowed algs for {provider}, {tenant}")

        auth_code = None
        if self.use_oidc_basic:
            auth_code = inputs.get("code")
            if not auth_code:
                raise UserUnauthorized()
            if inputs.get(KEY__state) != oidc_state.get(KEY__state):
                raise UserUnauthorized()
        elif post_quantum:
            # The answer is the address's code, state and iss, unsigned: it is this sign-in's only with its state, and Keycloak's only with
            # Keycloak's name in it (RFC 9207), which the answer of another identity server, brought here by a page that mixes the two up, does
            # not have. Both before anything else, the error included: anyone can send an error, and a report should come from Keycloak only
            if inputs.get(KEY__state) != oidc_state.get(KEY__state) or inputs.get("iss") != expected_issuer:
                raise UserUnauthorized()
            jarms_payload = {KEY__state: inputs.get(KEY__state), KEY__code: inputs.get(KEY__code)}
            if inputs.get("error") is not None:
                # Only the error codes of OAuth and OpenID Connect, and never the description: the person signing in can send this answer
                # for their own sign-in with any text, which is no failure of Keycloak's to report
                if inputs.get("error") not in OIDC__authorization_errors:
                    raise UserUnauthorized()
                jarms_payload["error"] = inputs.get("error")
            elif not jarms_payload.get(KEY__code):
                raise UserUnauthorized()
        else:
            jarms_response = inputs["response"]
            if jarms_response is None:
                # Back on this route without the authorization response: the client's, refused as any failed login (the same redirect)
                raise UserUnauthorized()
            if self.use_fapi_advanced:
                try:
                    jwe_token = jwe.JWE()
                    jwe_token.deserialize(jarms_response)
                    jwe_token.decrypt(self.fapi_enc_key)
                except JWException as jwe_ex:
                    # Anyone can send a response that is no JWE encrypted for JAAQL's key: the client's, never a server error
                    # (jaaql/utilities/server_errors.py), and redirected as before
                    client_fault(jwe_ex)
                    raise
                jarms_response = jwe_token.payload
            else:
                jarms_response = jarms_response.encode('utf-8')

            try:
                signing_key = jwk_client.get_signing_key_from_jwt(jarms_response)
                jarms_payload = jwt.decode(
                    jarms_response,
                    signing_key.key,
                    algorithms=allowed_algs,
                    audience=database_user_registry[KG__database_user_registry__client_id],
                    issuer=expected_issuer,
                    leeway=SECONDS__identity_clock_difference
                )
            except Exception as jarms_ex:
                # JARMS verification failed — likely an error response from Keycloak (e.g. authentication_expired)
                # Redirect the user back to their original page rather than showing an error
                print(f"JARMS decode failed: {jarms_ex}")
                if isinstance(jarms_ex, JARM__servers_failures):
                    server_errors.request_failed(jarms_ex, ENDPOINT__oidc_get_token, self.has_installed,
                                                 answered=server_errors.ANSWERED__oidc_exchange)
                if isinstance(jarms_ex, (identity_provider.Unreachable, jwt.PyJWKClientConnectionError)):
                    # The realm's keys could not be had: the page is told the identity server could not be reached
                    response.cookies[COOKIE_IDENTITY_SERVER_UNREACHABLE] = self.identity_server_unreachable_cookie(UNREACHABLE__sign_in)
                response.response_code = HTTPStatus.FOUND
                response.raw_headers["Location"] = oidc_state[KEY__redirect_uri]
                return

        if not self.use_oidc_basic:
            # The authorization response, verified above either way
            if jarms_payload.get("error"):
                print(f"OIDC error response: {jarms_payload.get('error')} - {jarms_payload.get('error_description')}")
                # Reported unless the user caused it (consent refused, a login page left open until it expired)
                server_errors.authorization_response_failed(jarms_payload.get("error"), jarms_payload.get("error_description"),
                                                            self.has_installed)
                response.response_code = HTTPStatus.FOUND
                response.raw_headers["Location"] = oidc_state[KEY__redirect_uri]
                return
            if jarms_payload[KEY__state] != oidc_state.get(KEY__state):
                raise UserUnauthorized()
            auth_code = jarms_payload[KEY__code]

        token_request_payload = {
            'grant_type': 'authorization_code',
            'code': auth_code,
            'redirect_uri': application_tuple[KG__application__base_url] + "/api" + ENDPOINT__oidc_get_token,
            'client_id': database_user_registry[KG__database_user_registry__client_id],
            'code_verifier': code_verifier
        }

        kwargs = {}
        if self.use_oidc_basic:
            client_secret = database_user_registry.get(KG__database_user_registry__client_secret)
            if client_secret is not None and len(str(client_secret).strip()) != 0:
                token_request_payload["client_secret"] = client_secret
        elif post_quantum:
            pass  # The certificate of the connection says who asks
        elif self.use_fapi_advanced:
            kwargs["verify"] = True
            kwargs["cert"] = (f"/etc/letsencrypt/live/{self.application_url}/fullchain.pem", f"/etc/letsencrypt/live/{self.application_url}/privkey.pem")
        else:
            payload = {
                "iss": database_user_registry[KG__database_user_registry__client_id],
                "sub": database_user_registry[KG__database_user_registry__client_id],
                "aud": token_audience,
                "jti": str(uuid.uuid4()),
                "iat": int(time.time()),
                "exp": int(time.time()) + 300  # Token valid for 5 minutes
            }
            token_request_payload["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
            token_request_payload["client_assertion"] = jwt.encode(payload, self.fapi_pem, algorithm="PS256", headers={
                "kid": self.jwks["keys"][0]["kid"]
            })

        token_response = identity_provider.sent(
            self.idp_session.post,
            token_endpoint,
            data=token_request_payload,
            post_quantum=post_quantum,
            **kwargs
        )
        if identity_provider.is_server_error(token_response):
            raise identity_provider.answered_with_server_error(token_response)

        try:
            token_data = token_response.json()
        except ValueError:
            token_data = {}
        if not isinstance(token_data, dict):
            token_data = {}
        if token_data.get("error") == "invalid_grant":
            # The code was used already or has expired, as a reload of the return page makes it: the client's, refused as any failed login
            raise UserUnauthorized()
        status = getattr(token_response, "status_code", None)
        if (isinstance(status, int) and status >= 400) or not isinstance(token_data.get('id_token'), str):
            # Any other refusal of the identity provider's (invalid_client, unauthorized_client, ...): a refused login, as above. Until 5.3.41
            # the missing ID token went to the JWT library, a DecodeError answered and reported as a server error. Its error code only: its
            # description can quote the request
            print("The identity provider refused the sign-in's token exchange: it answered %s %s" % (status, _keycloak_error_code(token_data)))
            raise UserUnauthorized()
        id_token = token_data.get('id_token')
        access_token = token_data.get('access_token')

        client_id = database_user_registry[KG__database_user_registry__client_id]
        if post_quantum:
            id_payload = post_quantum_identity.claims_of(id_token, client_id, expected_issuer, audience=client_id)
        else:
            signing_key = jwk_client.get_signing_key_from_jwt(id_token)
            id_payload = jwt.decode(
                id_token,
                signing_key.key,
                algorithms=allowed_algs,
                audience=client_id,
                issuer=expected_issuer,
                leeway=SECONDS__identity_clock_difference
            )

        if id_payload.get("nonce") != oidc_state["nonce"]:
            # Whether the ID token has a nonce at all, never the values: they are claims of the login
            print("Nonce mismatch: the ID token's nonce is " + ("missing" if id_payload.get("nonce") is None else "not the login's"))
            raise UserUnauthorized()

        if post_quantum:
            bound_to = post_quantum_identity.claims_of(access_token, client_id, expected_issuer).get("cnf") or {}
            if not post_quantum_identity.is_ours(bound_to.get("x5t#S256")):
                print("The access token is not bound to this box's certificate")
                raise UserUnauthorized()
        elif self.use_fapi_advanced:
            access_signing_key = jwk_client.get_signing_key_from_jwt(access_token)
            access_payload = jwt.decode(
                access_token,
                access_signing_key.key,
                algorithms=allowed_algs,
                issuer=expected_issuer,
                leeway=SECONDS__identity_clock_difference
            )

            # 2. Extract and check the cnf claim.
            cnf_claim = access_payload.get("cnf")
            if not cnf_claim:
                print("No cnf claim!")
                raise UserUnauthorized()  # Access token is missing the 'cnf' claim.

            expected_thumbprint = cnf_claim.get("x5t#S256")
            if not expected_thumbprint:
                print("No thumbprint!")
                raise UserUnauthorized()  # The 'cnf' claim does not contain the 'x5t#S256' field.

            # 3. Compute the thumbprint of the certificate used for mTLS.
            client_cert_thumbprint = self.get_cert_thumbprint()

            # 4. Compare the thumbprints.
            if client_cert_thumbprint != expected_thumbprint:
                self.reload_fapi_cert()
                client_cert_thumbprint = self.get_cert_thumbprint()
                if client_cert_thumbprint != expected_thumbprint:
                    print("Thumbprint mismatch")
                    print(client_cert_thumbprint)
                    print(expected_thumbprint)
                    raise UserUnauthorized()  # Access token 'cnf' claim does not match the client's certificate thumbprint.

        sub = id_payload.get("sub")

        # A session of its own, which a refresh asks Keycloak about (jaaql/mvc/ended_sessions.py): its user, when it issued this sign-in, and
        # the fingerprint of the ID token kept for the sign-out, which posts that token for this session only (begin_oidc_logout)
        account, address = self._federate_and_issue_jwt(
            sub, provider, tenant, id_payload, ip_address, response,
            application=application, schema=oidc_state["schema"],
            database_user_registry=database_user_registry,
            session=ended_sessions.new_session(sub, id_payload.get("iat"), id_token)
        )

        # Kept for the sign-out, which sends it to the identity provider as id_token_hint (begin_oidc_logout)
        response.set_cookie(COOKIE_OIDC_ID_TOKEN, value=id_token, attributes=self._oidc_id_token_cookie_attrs(), is_https=self.is_https)

        response.response_code = HTTPStatus.FOUND
        response.raw_headers["Location"] = oidc_state[KEY__redirect_uri]

    def _run_federation_procedure(self, database_user_registry, application, schema,
                                  account_id, provider, tenant, email, sub, id_payload):
        # Runs the app database's federation procedure (e.g. linking the JAAQL account to an
        # app user row). Safe to call on every login: the procedure is expected to be idempotent.
        if database_user_registry is None or application is None or schema is None:
            return

        db_params = {"tenant": tenant, "application": application, "account_id": account_id, "provider": provider,
                     "email": email, "sub": sub}
        parameters = fetch_parameters_for_federation_procedure(self.jaaql_lookup_connection,
                                                               database_user_registry[KG__database_user_registry__federation_procedure])
        for claim in parameters:
            claim_name = claim[KG__federation_procedure_parameter__name]
            db_params[claim_name] = id_payload.get(claim_name, "")
        # The person's values: nothing printed or reported from here on shows them, the procedure's own errors included (a RAISE naming the
        # email, a unique violation's DETAIL quoting it)
        slow_queries.note_personal(*[value for key, value in db_params.items() if key not in FEDERATION__configuration_parameters])

        procedure_name = database_user_registry[KG__database_user_registry__federation_procedure]
        if re.fullmatch(REGEX__dmbs_procedure_name, procedure_name) is None:
            raise HttpStatusException("Unsafe data federation procedure")

        procedure_params = []
        for key, _ in db_params.items():
            if re.fullmatch(REGEX__dmbs_object_name, key) is None:
                raise HttpStatusException("Unsafe data federation parameter " + key)
            procedure_params.append(f"{key} => :{key}")

        submit_data = {
            KEY__application: application,
            KEY_query: f"SELECT * FROM \"{procedure_name}\"({', '.join(procedure_params)});",
            KEY__schema: schema,
            KEY__parameters: db_params
        }

        print("Preparing federating procedure")

        # Not the client's SQL: the browser only follows a redirect, the procedure is the one the registry names, run as the jaaql role with
        # the identity provider's claims. Its refusals of the user's data or by a rule (22, 23, JQ, P0001) are still the client's, its other
        # failures (an app migration that broke it) the server's (jaaql/utilities/server_errors.py)
        submit(self.vault, self.config, self.get_db_crypt_key(),
               self.jaaql_lookup_connection, submit_data, ROLE__jaaql,
               None, self.cached_canned_query_service, as_objects=True, singleton=True,
               slow_query_label=slow_queries.Label("federation", procedure_name))

        # That it ran, never what it was given: the parameters are the person's email address, subject id and claims
        print("Federated user")

    def _federate_and_issue_jwt(self, sub, provider, tenant, id_payload, ip_address, response,
                                application=None, schema=None, database_user_registry=None, session: dict = None):
        # The person's subject id and claims: nothing printed or reported for the rest of the sign-in shows them, whatever fails on the way
        # (the account's creation, the federation procedure, the verification email)
        slow_queries.note_personal(sub, *[value for claim, value in id_payload.items() if claim not in ID_TOKEN__protocol_claims])
        account = None
        require_email_verification = os.environ.get("REQUIRE_EMAIL_VERIFICATION", "FALSE").upper() == "TRUE"

        try:
            account = fetch_account_from_sub(self.jaaql_lookup_connection, self.get_db_crypt_key(), self.get_vault_repeatable_salt(),
                                             sub, provider, tenant)
            if not account[KG__account__email_verified]:
                email_verified = id_payload.get('email_verified') if require_email_verification else True
                if email_verified:
                    mark_account_registered(self.jaaql_lookup_connection, account[KG__account__id])
                    account[KG__account__email_verified] = True

            # Re-run the federation procedure for already-known accounts so the app-side
            # person<->account linkage self-heals when the app user was created after the
            # account was first federated. Best-effort: a federation procedure failure (e.g. the
            # app user does not exist yet) must not break an otherwise valid login, unless the
            # application says that its procedure decides who may sign in: then its refusal
            # (JQ000) ends the login, as it does a new account's, and only a failure does not.
            try:
                self._run_federation_procedure(database_user_registry, application, schema,
                                               account[KG__account__id], provider, tenant,
                                               id_payload.get('email'), sub, id_payload)
            except Exception as e:
                if isinstance(e, HandledProcedureError) and \
                        application__select(self.jaaql_lookup_connection, application).get(KG__application__federation_refusal_ends_sign_in):
                    raise
                print("Federation procedure (existing-account re-link) skipped: " + slow_queries.loggable(e))

        except HttpSingletonStatusException:
            # User does not exist, federate it
            print("federating user")
            email = id_payload.get('email')
            email_verified = id_payload.get('email_verified') if require_email_verification else True
            account_id = self.create_account_with_potential_api_key(self.jaaql_lookup_connection,
                                                                    sub, provider, tenant,
                                                                    None, email, registered=email_verified)
            print("new federated user with account id " + account_id)
            account = account__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), account_id)

            self._run_federation_procedure(database_user_registry, application, schema,
                                           account_id, provider, tenant, email, sub, id_payload)

            # Insert into federation.federated_user on the app database
            if database_user_registry is not None:
                database = database_user_registry[KG__database_user_registry__database]
                email = id_payload.get('email')
                encrypted_email = jaaql__encrypt(
                    email, self.get_db_crypt_key(),
                    self.get_repeatable_salt()
                ) if email else None
                app_connection = create_interface_for_db(self.vault, self.config, "jaaql", database)
                try:
                    execute_supplied_statement(
                        app_connection,
                        "INSERT INTO federation.account (account_id) VALUES (:account_id) "
                        "ON CONFLICT (account_id) DO NOTHING",
                        {"account_id": account_id}
                    )
                    execute_supplied_statement(
                        app_connection,
                        "INSERT INTO federation.federated_user (account_id, sub, tenant, provider, encrypted_email) "
                        "VALUES (:account_id, :sub, :tenant, :provider, :encrypted_email) "
                        "ON CONFLICT (tenant, provider, sub) DO NOTHING",
                        {
                            "account_id": account_id,
                            "sub": sub,
                            "tenant": tenant,
                            "provider": provider,
                            "encrypted_email": encrypted_email
                        }
                    )
                finally:
                    app_connection.close()

            # Send verification email via Keycloak if the OIDC claim says email not verified
            # This is independent of REQUIRE_EMAIL_VERIFICATION — always send if Keycloak says unverified
            oidc_email_verified = id_payload.get('email_verified', False)
            if not oidc_email_verified:
                self._send_new_account_verification_email(email)

        self._check_email_confirmation_grace_period(account, email=id_payload.get('email'))

        salt_user = self.get_repeatable_salt(account[KG__account__id])
        encrypted_salted_ip_address = jaaql__encrypt(ip_address, self.get_db_crypt_key(), salt_user)
        address = execute_supplied_statement_singleton(self.jaaql_lookup_connection,
                                                       QUERY___add_or_update_validated_ip_address,
                                                       {KG__validated_ip_address__account: account[KG__account__id],
                                                        KG__validated_ip_address__encrypted_salted_ip_address: encrypted_salted_ip_address},
                                                       as_objects=True)[KG__validated_ip_address__uuid]

        jwt_data = {
            KEY__account_id: str(account[KG__account__id]),
            KEY__username: sub,
            KEY__password: None,
            KEY__ip_address: ip_address,
            KEY__ip_id: str(address),
            KEY__created: datetime.now().isoformat(),
            KEY__is_the_anonymous_user: False,
            KEY__remember_me: True,
            **(session or ended_sessions.new_session())
        }

        if response is not None:
            response.account_id = str(account[KG__account__id]),
            response.ip_id = str(address)

        jwt_token = crypt_utils.jwt_encode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), jwt_data, JWT_PURPOSE__oauth, expiry_ms=self.token_expiry_ms)

        response.set_cookie(COOKIE_JAAQL_AUTH, value=jwt_token,
                            attributes=get_cookie_attrs(self.vigilant_sessions, False, self.is_container),
                            is_https=self.is_https)

        response.set_cookie(COOKIE_LOGIN_MARKER, value="true", is_https=self.is_https, attributes=get_sloppy_cookie_attrs())

        return account, address

    def _ensure_easyauth_data_model(self):
        """Auto-provision identity_provider_service, user_registry, and database_user_registry
        rows for EasyAuth on first use. These are normally set up via jqli slurp files for OIDC
        but EasyAuth needs them created automatically.

        Application and federation procedure are auto-detected from the database rather than
        requiring env vars — there is typically one application with one database_user_registry."""
        if self.easyauth_provisioned:
            return

        provider = self.easyauth_provider
        tenant = self.easyauth_tenant

        # 1. identity_provider_service — needed by create_account() SQL to resolve requires_email_verification
        try:
            identity_provider_service__select(self.jaaql_lookup_connection, provider)
        except HttpSingletonStatusException:
            print(f"EasyAuth: Creating identity_provider_service row for '{provider}'")
            identity_provider_service__insert(self.jaaql_lookup_connection, provider, '', False)

        # 2. user_registry — provider/tenant pair (discovery_url is unused for EasyAuth but NOT NULL)
        try:
            user_registry__select(self.jaaql_lookup_connection, provider, tenant)
        except HttpSingletonStatusException:
            print(f"EasyAuth: Creating user_registry row for '{provider}/{tenant}'")
            user_registry__insert(self.jaaql_lookup_connection, provider, tenant, 'easyauth://azure')

        # 3. database_user_registry — auto-detect from existing application + database_user_registry rows
        #    The slurp files create the application, schema, and database_user_registry with federation procedure.
        #    We look up what already exists and clone it for our easyauth provider/tenant if needed.
        try:
            all_registries = database_user_registry__select_all(self.jaaql_lookup_connection, self.get_db_crypt_key())
            if all_registries:
                existing = all_registries[0]
                database_name = existing[KG__database_user_registry__database]
                federation_procedure = existing[KG__database_user_registry__federation_procedure]
                try:
                    database_user_registry__select(self.jaaql_lookup_connection, self.get_db_crypt_key(),
                                                   provider, tenant, database_name)
                except HttpSingletonStatusException:
                    print(f"EasyAuth: Creating database_user_registry row for '{provider}/{tenant}/{database_name}' "
                          f"with federation procedure '{federation_procedure}'")
                    database_user_registry__insert(self.jaaql_lookup_connection, self.get_db_crypt_key(),
                                                   provider, tenant, database_name,
                                                   federation_procedure, 'easyauth')
        except (HttpStatusException, HttpSingletonStatusException) as e:
            print(f"EasyAuth: Could not auto-provision database_user_registry: {e}")

        self.easyauth_provisioned = True

    def authenticate_via_easyauth(self, request_headers, ip_address, response):
        principal_id = request_headers.get("X-MS-CLIENT-PRINCIPAL-ID")
        principal_name = request_headers.get("X-MS-CLIENT-PRINCIPAL-NAME", "")
        id_token_raw = request_headers.get("X-MS-TOKEN-AAD-ID-TOKEN")

        if not principal_id:
            raise UserUnauthorized()

        # Decode the Azure AD ID token without verification (Azure EasyAuth already verified it)
        id_payload = {}
        if id_token_raw:
            try:
                id_payload = jwt.decode(id_token_raw, options={"verify_signature": False})
            except Exception:
                print("EasyAuth: Failed to decode X-MS-TOKEN-AAD-ID-TOKEN, falling back to header values")

        # Ensure critical claims are populated, falling back to EasyAuth headers
        sub = id_payload.get("sub") or principal_id
        email = id_payload.get("email") or principal_name
        if "name" not in id_payload:
            id_payload["name"] = ""
        if "email" not in id_payload:
            id_payload["email"] = email

        provider = self.easyauth_provider
        tenant = self.easyauth_tenant

        # Auto-provision the JAAQL data model rows for EasyAuth on first use
        self._ensure_easyauth_data_model()

        # Auto-detect application and resolve database_user_registry for federation
        database_user_registry = None
        application = None
        schema = None
        try:
            apps = application__select_all(self.jaaql_lookup_connection)
            if apps:
                application = apps[0][KG__application__name]
                schema = apps[0][KG__application__default_schema]
                database_rec = application_schema__select(self.jaaql_lookup_connection, application, schema)
                database_user_registry = database_user_registry__select(
                    self.jaaql_lookup_connection, self.get_db_crypt_key(),
                    provider, tenant, database_rec[KG__application_schema__database]
                )
        except (HttpStatusException, HttpSingletonStatusException):
            print("EasyAuth: No database_user_registry found, skipping federation procedure")

        account, address = self._federate_and_issue_jwt(
            sub, provider, tenant, id_payload, ip_address, response,
            application=application, schema=schema,
            database_user_registry=database_user_registry
        )

        return str(account[KG__account__id]), sub, str(address), False, True

    def _sign_ins_beyond_the_most(self, login_cookies: dict) -> list:
        # The login cookies of this browser's open sign-ins but the newest OIDC__open_sign_ins - 1, for a new one to start: those that no
        # longer decode (expired, or another box's) first
        key = self.vault.get_obj(VAULT_KEY__jwt_crypt_key)
        started = []
        for name, value in login_cookies.items():
            if not name.startswith(COOKIE_OIDC_LOGIN):
                continue
            decoded = crypt_utils.jwt_decode(key, value, JWT_PURPOSE__oidc)
            when = decoded.get(KEY__started) if isinstance(decoded, dict) else None
            started.append((when if isinstance(when, (int, float)) else float("-inf"), name))
        started.sort(reverse=True)
        return [name for _, name in started[OIDC__open_sign_ins - 1:]]

    def _oidc_login_cookie_attrs(self):
        # The oidc and oidc_return cookies carry a login through the identity provider, so they live as long as the OIDC session token
        # in the oidc cookie (oidc_login_expiry_ms) instead of the 15 minutes of an inactivity cookie: a login that sets up a second
        # factor or a passkey on the way can take longer, and its code exchange needs both cookies when it comes back
        attributes = get_cookie_attrs(True, False, self.is_container)
        attributes[COOKIE_ATTR_MAX_AGE] = str(self.oidc_login_expiry_ms // 1000)
        return attributes

    def _oidc_logout_path(self):
        return ("/api" if self.is_container else "") + ENDPOINT__oidc_logout

    def _oidc_logout_state_cookie_attrs(self, path: str):
        # The state of a sign-out through the identity provider, which /oidc/post-logout needs to end the application's session on the way
        # back. SameSite=Strict, sent only to that route (path: the path of the address the identity provider returns to, which is the
        # application's base URL and /api/oidc/post-logout inside the container and out), and kept as long as a login's state
        # (oidc_login_expiry_ms), the time the person may take over the identity provider's question. Strict, where the login's own state cookie (oidc) is Lax: when the identity provider
        # has no session, it answers a sign-out without asking, straight back to /oidc/post-logout, so with Lax a page on another site that
        # sent the browser to /oidc/logout would end the application's session unasked. A browser does not send a Strict cookie at the end of
        # a chain of redirects that a page on another site started, and it does send it when the sign-out started on the site itself
        # (BS.logout()) or when the person answered the question, on the identity provider's page, which the realm's frontendUrl puts on the
        # application's own origin. The login's state cookie stays Lax, as a login can pass through another site (an identity provider the
        # realm brokers) on its way back, and a sign-out no longer overwrites it
        attributes = get_cookie_attrs(False, False, self.is_container)
        attributes[COOKIE_ATTR_SAME_SITE] = COOKIE_VAL_STRICT
        attributes[COOKIE_ATTR_PATH] = path
        attributes[COOKIE_ATTR_MAX_AGE] = str(self.oidc_login_expiry_ms // 1000)
        return attributes

    def _end_oidc_application_session(self, response: JAAQLResponse, session_token: str = None):
        # Deletes the session cookie and the kept ID token, each under the Path it was set with (the session cookie's is /api in the
        # container): a deletion without one is filed under the folder of the request, /api/oidc, and leaves the cookie; and ends the session
        # of the session cookie on the server (jaaql/mvc/ended_sessions.py), so that a copy of it is refused from now on. Should the server
        # not be able to note that, the browser is signed out all the same and the sign-out goes on to the identity provider: the log says so
        response.delete_cookie(COOKIE_JAAQL_AUTH, self.is_https, path=get_cookie_attrs(self.vigilant_sessions, False, self.is_container)[COOKIE_ATTR_PATH])
        response.delete_cookie(COOKIE_OIDC_ID_TOKEN, self.is_https, path=self._oidc_logout_path())
        try:
            self.end_sessions(session_token)
        except ended_sessions.SessionsUnavailable as ex:
            print(loggable(ended_sessions.LINE__sign_out_not_kept % ended_sessions.first_line(ex.__cause__ or ex)), flush=True)

    def _oidc_id_token_cookie_attrs(self):
        # The ID token of a login through the identity provider, which tells it at sign-out which session to end, so that it ends it
        # without asking "Do you want to log out?". HttpOnly, as every JAAQL cookie but the login marker, so a page script never reads
        # it; sent only to the logout route, with the Secure of the other OIDC cookies; kept as long as the login can be refreshed
        # (token_refresh_expiry_ms), as the identity provider takes an ID token past its own expiry as a hint. SameSite=Strict, unlike
        # the others: the logout route is a GET anyone can link to, so with Lax a page on another site could send the browser there and
        # sign its user out of both the application and the identity provider without the question. BATON's BS.logout() navigates on
        # the site itself, so its sign-out still carries the cookie
        attributes = get_cookie_attrs(False, False, self.is_container)
        attributes[COOKIE_ATTR_SAME_SITE] = COOKIE_VAL_STRICT
        attributes[COOKIE_ATTR_PATH] = self._oidc_logout_path()
        attributes[COOKIE_ATTR_MAX_AGE] = str(self.refresh_expiry_ms // 1000)
        return attributes

    def fetch_redirect_uri(self, inputs: dict, response: JAAQLResponse, request_headers=None, ip_address=None, login_cookies: dict = None):
        # In EasyAuth mode, skip the OIDC redirect — authenticate via Azure headers and redirect back
        if self.use_easyauth:
            self._ensure_easyauth_data_model()
            self.authenticate_via_easyauth(request_headers, ip_address, response)
            application_rec = application__select(self.jaaql_lookup_connection, inputs[KEY__application])
            redirect_uri = inputs.get(KEY__redirect_uri, "")
            redirect_target = application_rec[KG__application__base_url] + "/" + redirect_uri
            response.response_code = HTTPStatus.FOUND
            response.raw_headers["Location"] = redirect_target
            return

        try:
            self._start_sign_in(inputs, response, login_cookies)
        except identity_provider.RealmUnknown as unknown:
            # The identity server answers, but has no realm of the name the application signs in with: a fault of the box's configuration,
            # answered 500 with the realm's name (error_code 1035) and reported as a server error, never "try again in a moment"
            raise IdentityRealmUnknown(unknown.realm, unknown.address) from unknown
        except identity_provider.Unreachable as unreachable:
            # Neither a hang nor a server error: 503 at once with JAAQL's error body (error_code 1034), which BATON's sign-in card shows as
            # "signing in is not possible at the moment", and the cookie that tells it why
            raise IdentityServerUnreachable(cookie=self.identity_server_unreachable_cookie(UNREACHABLE__sign_in)) from unreachable

    def identity_server_unreachable_cookie(self, what: str) -> str:
        """The cookie that tells the page the identity server could not be used (what: UNREACHABLE__sign_out or UNREACHABLE__sign_in)"""
        return format_cookie(COOKIE_IDENTITY_SERVER_UNREACHABLE, what, {COOKIE_ATTR_SAME_SITE: COOKIE_VAL_LAX, COOKIE_ATTR_PATH: "/",
                                                                        COOKIE_ATTR_MAX_AGE: str(SECONDS__unreachable_cookie)}, self.is_https)

    def _start_sign_in(self, inputs: dict, response: JAAQLResponse, login_cookies: dict = None):
        # A sign-in through the identity provider: its discovery document and, but for OIDC basic, the pushed authorization request, each of
        # which raises identity_provider.Unreachable when the identity server cannot be used
        schema = inputs.get(KEY__schema, None)
        application = application__select(self.jaaql_lookup_connection, inputs[KEY__application])
        if not schema:
            schema = application[KG__application__default_schema]

        database = application_schema__select(self.jaaql_lookup_connection, inputs[KEY__application], schema)
        user_registry = user_registry__select(self.jaaql_lookup_connection, inputs[KG__user_registry__provider], inputs[KG__user_registry__tenant])
        database_user_registry = database_user_registry__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), inputs[KG__user_registry__provider],
                                                                inputs[KG__user_registry__tenant], database[KG__application_schema__database])

        post_quantum = _post_quantum()
        discovery = self.fetch_discovery_content(database[KG__application_schema__database], inputs[
            KG__user_registry__provider], inputs[KG__user_registry__tenant], user_registry[KG__user_registry__discovery_url])

        auth_endpoint = discovery.get("authorization_endpoint")
        if not auth_endpoint:
            raise Exception("Authorization endpoint not found in discovery document")

        # Rewrite host to the application's own origin so the OIDC login iframe
        # stays same-origin with the parent page (password managers refuse to
        # autofill cross-origin iframes). The nginx proxy in the app container
        # forwards /realms/* and /resources/* back to the identity host.
        # Only the host changes; the path (/realms/<R>/protocol/openid-connect/auth)
        # is preserved verbatim so the proxy can route it as-is. PAR, token,
        # JWKS and discovery endpoints are server-to-server and stay on identity.
        auth_endpoint = _rewrite_endpoint_to_origin(auth_endpoint, application[KG__application__base_url])

        parameters = fetch_parameters_for_federation_procedure(self.jaaql_lookup_connection,
                                                               database_user_registry[KG__database_user_registry__federation_procedure])
        scope_list = [parameter[KG__federation_procedure_parameter__name] for parameter in parameters]
        client_id = urllib.parse.quote(database_user_registry[KG__database_user_registry__client_id])

        nonce = secrets.token_urlsafe(32)
        state = secrets.token_urlsafe(32)
        code_verifier = secrets.token_urlsafe(64)
        code_challenge = self.generate_code_challenge(code_verifier)
        real_redirect_uri = application[KG__application__base_url] + "/" + inputs[KEY__redirect_uri]
        oidc_redirect_uri = application[KG__application__base_url] + "/api" + ENDPOINT__oidc_get_token

        oidc_session = crypt_utils.jwt_encode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            "redirect_uri": real_redirect_uri,
            "code_verifier": jaaql__encrypt(code_verifier, self.get_db_crypt_key()),
            "nonce": nonce,
            "state": state,
            "tenant": inputs[KG__user_registry__tenant],
            "provider": inputs[KG__user_registry__provider],
            "application": inputs[KEY__application],
            "schema": schema,
            "database": jaaql__encrypt(database[KG__application_schema__database], self.get_db_crypt_key()),
            KEY__identity_mode: post_quantum_identity.MODE__post_quantum if post_quantum else post_quantum_identity.MODE__classical,
            KEY__started: time.time()
        }, JWT_PURPOSE__oidc, expiry_ms=self.oidc_login_expiry_ms)

        # One cookie per sign-in, named by its state, so that two tabs signing in at once each find their own at the code exchange. At most
        # OIDC__open_sign_ins in one browser: the oldest beyond go, as every one is sent with each request to /api, and a card opened time
        # after time would otherwise pile them up until the request's headers are too large for nginx
        response.set_cookie(COOKIE_OIDC_LOGIN + state, value=oidc_session,
                            attributes=self._oidc_login_cookie_attrs(),
                            is_https=self.is_https)
        for older in self._sign_ins_beyond_the_most(login_cookies or {}):
            response.delete_cookie(older, self.is_https, path=self._login_cookie_path())

        # Store the return URL in a separate cookie so the exchange catch block can redirect correctly
        # even if the OIDC session cookie has been consumed by a prior exchange request
        response.set_cookie(COOKIE_OIDC_RETURN, value=real_redirect_uri,
                            attributes=self._oidc_login_cookie_attrs(),
                            is_https=self.is_https)

        default_scopes = ["openid", "profile", "email"]

        if self.use_oidc_basic:
            basic_query = {
                "client_id": database_user_registry[KG__database_user_registry__client_id],
                "response_type": "code",
                "code_challenge_method": "S256",
                "scope": " ".join(default_scopes),
                "nonce": nonce,
                "state": state,
                "code_challenge": code_challenge,
                "redirect_uri": oidc_redirect_uri,
            }
            redirect_url = auth_endpoint + "?" + urllib.parse.urlencode(basic_query, doseq=False, safe="/:")
        else:
            par_endpoint = discovery.get("pushed_authorization_request_endpoint")
            if not par_endpoint:
                raise Exception("Pushed Authorization Request endpoint not found in discovery document.")
            # Force backchannel calls to go DIRECT to Keycloak (skip the app's
            # same-origin proxy, which would terminate mTLS at the app's nginx
            # and never forward the FAPI client cert to identity). See
            # _keycloak_backchannel_origin.
            par_endpoint = _rewrite_endpoint_to_origin(par_endpoint, _keycloak_backchannel_origin(user_registry[KG__user_registry__discovery_url]))

            par_payload = {
                "client_id": database_user_registry[KG__database_user_registry__client_id],
                "response_type": "code",
                "code_challenge_method": "S256",
                "scope": " ".join(default_scopes),
                "nonce": nonce,
                "state": state,
                "code_challenge": code_challenge,
                "redirect_uri": oidc_redirect_uri,
            }

            kwargs = {}
            if post_quantum:
                pass  # Unsigned: only this box can send it, over the connection that shows its certificate, and the answer comes as the code itself
            elif self.use_fapi_advanced:
                current_time = int(time.time())
                payload = {
                    **par_payload,
                    "response_mode": "jwt",
                    "iss": database_user_registry[KG__database_user_registry__client_id],
                    "aud": discovery.get("issuer"),
                    "jti": str(uuid.uuid4()),
                    "iat": current_time,
                    "nbf": current_time - 1,
                    "exp": current_time + 300  # Token valid for 5 minutes
                }
                par_payload = {
                    "client_id": database_user_registry[KG__database_user_registry__client_id],
                    "request": jwt.encode(payload, self.fapi_pem, algorithm="PS256", headers={
                        "kid": self.jwks["keys"][0]["kid"],
                        "typ": "oauth-authz-req+jwt"
                    })
                }
                kwargs["verify"] = True
                kwargs["cert"] = (f"/etc/letsencrypt/live/{self.application_url}/fullchain.pem", f"/etc/letsencrypt/live/{self.application_url}/privkey.pem")
            else:
                payload = {
                    "iss": database_user_registry[KG__database_user_registry__client_id],
                    "sub": database_user_registry[KG__database_user_registry__client_id],
                    "aud": discovery.get("pushed_authorization_request_endpoint"),
                    "jti": str(uuid.uuid4()),
                    "iat": int(time.time()),
                    "exp": int(time.time()) + 300  # Token valid for 5 minutes
                }
                par_payload["client_assertion_type"] = "urn:ietf:params:oauth:client-assertion-type:jwt-bearer"
                par_payload["client_assertion"] = jwt.encode(payload, self.fapi_pem, algorithm="PS256", headers={
                    "kid": self.jwks["keys"][0]["kid"]
                })

            par_response = identity_provider.sent(
                self.idp_session.post,
                par_endpoint,
                data=par_payload,
                post_quantum=post_quantum,
                **kwargs
            )
            if identity_provider.is_server_error(par_response):
                raise identity_provider.answered_with_server_error(par_response)

            if par_response.status_code not in (200, 201):
                print(par_response.status_code)
                print(par_response.text)
                raise Exception(f"PAR request failed with status {par_response.status_code}: {par_response.text}")

            par_data = par_response.json()
            request_uri = par_data.get("request_uri")
            if not request_uri:
                raise Exception("No request_uri returned from the PAR endpoint.")

            redirect_url = auth_endpoint + "?request_uri=" + urllib.parse.quote(request_uri) + f"{"" if self.use_fapi_advanced else "&response_mode=query.jwt"
                }&client_id=" + client_id

        response.response_code = HTTPStatus.FOUND
        response.raw_headers["Location"] = redirect_url

    def set_web_config(self, connection: DBInterface):
        self.is_super_admin(connection)

        if self.is_container:
            # Define the path to your file
            file_path = '/etc/nginx/conf.d/jaaql.conf'
            override = os.environ.get("SET_WEB_CONFIG_OVERRIDE", "")
            if len(override) != 0:
                override += "."
            config_path = f"nginx.{override}config"
            if os.path.exists("/nginx-mount/" + config_path):
                config_path = "/nginx-mount/" + config_path
            else:
                if not os.path.exists(config_path):
                    config_path = "www/" + config_path
                    if not os.path.exists(config_path):
                        print("Could not find config file '" + config_path + "'")
                        return

            with open(config_path, "r") as config_file:
                new_data = config_file.read()
            new_data = new_data.replace("{{JAAQL_INSTALL_LOCATION}}", os.environ.get("INSTALL_PATH"))
            post_quantum = _post_quantum()
            new_data = post_quantum_identity.proxied(new_data, os.environ.get("KEYCLOAK_URL", ""), post_quantum)
            # A box switched to the post-quantum way never has its browsers' sign-in pages passed on the classical way. A site without a proxy
            # to the identity server has none to pass on
            problem = post_quantum_identity.proxy_problem(new_data, os.environ.get("KEYCLOAK_URL", ""), without_one=False) if post_quantum else None
            if problem:
                raise HttpStatusException(ERR__web_config_not_post_quantum % problem, HTTPStatus.INTERNAL_SERVER_ERROR)

            # Read the file content, and keep its bytes to put back should nginx refuse what replaces it
            with open(file_path, 'rb') as file:
                previous_content = file.read()
            with open(file_path, 'r') as file:
                lines = file.readlines()

            merged_lines = _merge_web_config(lines, new_data)
            if merged_lines is None:
                print('set_web_config aborting: would have lost listen 443 ssl or listen [::]:443 ssl', file=sys.stderr)
                return

            # Write the updated content back to the file
            with open(file_path, 'w') as file:
                file.writelines(merged_lines)

            # nginx -t reads the whole configuration, this file included. One it refuses is never reloaded: the file is put back as it
            # was, so nginx goes on serving what it has and starts again with it
            nginx_test = subprocess.run(['nginx', '-t'], capture_output=True, text=True)
            if nginx_test.returncode != 0:
                with open(file_path, 'wb') as file:
                    file.write(previous_content)
                raise HttpStatusException(ERR__web_config_refused % (file_path, nginx_test.stderr.strip()), HTTPStatus.INTERNAL_SERVER_ERROR)

            nginx_reload = subprocess.run(['nginx', '-s', 'reload'], capture_output=True, text=True)
            if nginx_reload.returncode != 0:
                raise HttpStatusException(ERR__web_config_not_reloaded % (file_path, nginx_reload.stderr.strip()),
                                          HTTPStatus.INTERNAL_SERVER_ERROR)
        else:
            print("No headers set for local debugging server")

    def _reboot_and_install(self):
        if self.is_container:
            DBPGInterface.close_all_pools()
            subprocess.call("./pg_reboot.sh", cwd="/")
        else:
            subprocess.call("docker kill jaaql_pg")
            subprocess.call("docker rm jaaql_pg")
            subprocess.Popen("docker run --name jaaql_pg -p 5434:5432 --mount type=bind,source=" + tempfile.gettempdir().replace("\\", "/") + "/jaaql-debug-slurp-in,target=/slurp-in jaaql/jaaql_pg", start_new_session=True, creationflags=0x00000008)
            time.sleep(7.5)
            DBPGInterface.close_all_pools()

        self.jaaql_lookup_connection = None
        self.install_key = str(uuid.uuid4())
        self.install(
            self.vault.get_obj(VAULT_KEY__db_connection_string),
            self.vault.get_obj(VAULT_KEY__jaaql_password),
            self.vault.get_obj(VAULT_KEY__super_db_password),
            self.install_key,
            True,
            False,
            self.vault.get_obj(VAULT_KEY__jaaql_db_password)
        )

    def clean(self, connection: DBInterface):
        self.is_super_admin(connection)

        if self.is_container and not self.vault.get_obj(VAULT_KEY__allow_jaaql_uninstall):
            raise HttpStatusException("JAAQL not permitted to uninstall itself")

        for attempt in range(1, CLEAN__attempts + 1):
            try:
                self._reboot_and_install()
                break
            except Exception as ex:
                met = _lock_conflict(ex)
                if met is None or attempt == CLEAN__attempts:
                    raise
                print(LINE__clean_retried % (met, attempt, CLEAN__attempts), file=sys.stderr)

        # Postgres was just rebooted and reinstalled. Discard any connections opened against the old
        # postmaster during that window (by the cron/verifier/install) so the next request cannot be
        # handed a dead connection whose commit silently fails. Runs once per wipe - no per-request cost.
        DBPGInterface.check_all_pools()

        if self.is_container:
            # A \wipe dbms reinstall leaves every gunicorn/gevent worker holding pooled connections to
            # the now-wiped databases. The gunicorn was_installed + child_exit mechanism restarts the
            # server to get fresh workers, but it fires on the NEXT worker exit - non-deterministic, so
            # build requests race the bounce (504s / connections lost mid-transaction). Instead disable
            # that path (remove the marker) and restart DETERMINISTICALLY just after this response is
            # sent, so the caller's post-wipe health-wait sees a clean down-then-up and every subsequent
            # request lands on a fresh worker. SIGQUIT to the gunicorn master (our parent) = the same
            # bounce child_exit performs; the container relaunches it.
            try:
                os.unlink(os.path.join("vault", "was_installed"))
            except FileNotFoundError:
                pass
            master_pid = os.getppid()

            def _deterministic_restart():
                time.sleep(0.2)  # let /internal/clean's 200 reach the caller before we bounce the server
                os.kill(master_pid, signal.SIGQUIT)

            threading.Thread(target=_deterministic_restart, daemon=True).start()

    def execute_migrations(self, connection: DBInterface):
        self.is_super_admin(connection)

        base_url = get_base_url(self.config, self.is_container)
        run_migrations(base_url, self.local_super_access_key, self.local_jaaql_access_key, self.jaaql_lookup_connection)
        # A migration may give registered rights in database jaaql again (4.33.12 re-runs the generated grants), so they are taken away again.
        # Should that fail, the box closes to all but its own tools and keeps trying, and the migrations manager still runs its later steps:
        # the migrations themselves are done
        if not self.try_to_secure_jaaql_database("after JAAQL's migrations"):
            self.keep_jaaql_database_secured()

    def _super_interface(self, database: str):
        address, port, _, username, password = DBInterface.fracture_uri(self.vault.get_obj(VAULT_KEY__super_db_credentials) + database)
        return create_interface(self.config, address, port, database, username, password)

    def secure_jaaql_database(self, interface: DBInterface = None, on_locked=None) -> list:
        # Database jaaql as securing leaves it (jaaql/mvc/jaaql_database_rights.py): JAAQL's own functions as its scripts create them, a
        # function in their way dropped or renamed aside first, then every right jaaql/scripts/secure_jaaql_rights.sql lists taken away as the
        # role that granted it, and that same list read back. As often as wanted; every boot does it. One transaction: a right left that
        # securing does not take away by itself raises, naming each one, and nothing is committed. A GRANT or REVOKE that would wait behind
        # another session fails after SECURE__lock_timeout rather than holding up the boot. Returns the lines of what it changed. on_locked is
        # called once the attempt holds securing's advisory lock (try_to_secure_jaaql_database takes its sequence number there); an attempt
        # that cannot have it within the lock timeout raises AttemptOverlapped. The search path is public (PostgreSQL's own catalog is
        # searched before it all the same), as a superuser's session has it, so the scripts create their functions in public and the shapes
        # of the functions read the same whatever the session was given
        interface = interface or self._super_interface(DB__jaaql)
        scripts = join(get_jaaql_root(), DIR__scripts)
        rule = read_rule(scripts)
        conn = interface.get_conn()
        try:
            with _raw_cursor(conn) as cursor:
                cursor.execute("SET LOCAL lock_timeout = '" + SECURE__lock_timeout + "'")
                cursor.execute("SET LOCAL search_path = public")
                try:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK__secure_jaaql_database,))
                except Exception as ex:
                    if getattr(ex, "sqlstate", None) == SQLSTATE__lock_not_available:
                        raise AttemptOverlapped() from ex
                    raise
                if on_locked is not None:
                    on_locked()
                try:
                    changed = prepare_functions(cursor)
                except FunctionInTheWay:
                    raise
                except Exception as ex:
                    raise SecuringFailed("making room for JAAQL's own functions", ex) from ex
            # ended_sessions.sql: the table of signed-out sessions (jaaql/mvc/ended_sessions.py), which the token check reads, made where it is
            # missing and kept to the jaaql role, so that a box is never open without it. document_requests.sql: the column naming whose a
            # rendered document is, which every document route reads, likewise
            # securing_state.sql: which JAAQL version last secured the database, and since when the box is closed, kept from one start to
            # the next
            for script in (FILE__configure_database, FILE__install_super_user_exceptions, ended_sessions.FILE__ended_sessions,
                           FILE__document_requests, FILE__securing_state):
                _, err = interface.execute_script_file(conn, join(scripts, script), commit=False)
                if err is not None:
                    raise SecuringFailed("running " + script, err) from err
            with _raw_cursor(conn) as cursor:
                try:
                    cursor.execute(QUERY__securing_state)
                    secured_by, kept_closed_since = cursor.fetchone()
                    taken, left, failures = take_away(cursor, rule)
                except SecuringFailed:
                    raise
                except Exception as ex:
                    raise SecuringFailed("reading the rights to take away (" + FILE__secure_jaaql_rights + ")", ex) from ex
            if left:
                # What this attempt took away is rolled back with the rest: counted, so the log says how many rights are still in place
                raise JaaqlDatabaseUnsecured(left, failures, taken)
            with _raw_cursor(conn) as cursor:
                cursor.execute(QUERY__securing_done, {"version": VERSION})
            interface.commit(conn)
            return Secured(changed + [taken_text(finding) for finding in taken], secured_by != VERSION, taken_from(taken), kept_closed_since)
        except BaseException:
            interface.rollback(conn)
            raise
        finally:
            interface.put_conn(conn)

    def jaaql_database_is_secured(self) -> bool:
        return self.jaaql_database_secured.get()

    def jaaql_database_closed_answer(self) -> str:
        # What an outsider is told while the box is closed: being put right for the first minutes, then that it stays closed
        closed_since = self.jaaql_database_secured.closed_since()
        if closed_since and jaaql_database_rights.now() - closed_since >= SECURE__opening_seconds:
            return ERR__jaaql_database_closed
        return ERR__jaaql_database_unsecured

    def jaaql_database_closed_header(self) -> str:
        # X-JAAQL-Closed of every answer to the box's own tools: since when, the attempts and what is wrong, empty while open
        return self.jaaql_database_secured.closed_header()

    def try_to_secure_jaaql_database(self, when: str, gap: float = 0.0) -> bool:
        # One attempt that opens or closes the whole box (every process shares the state, jaaql/mvc/jaaql_database_rights.py), and says so where
        # an operator looks: what it took away, and the state line, at every success; when it closes, when the reason changes and every hour
        # while it stays closed, the report of what is left and how to remove it; once it opens again, one line. gap: a worker's retry, which
        # is left out when another process tried less than that many seconds ago
        state = self.jaaql_database_secured
        attempt = state.claim_attempt(jaaql_database_rights.now(), gap)
        if attempt is None:
            return state.get()
        sequence = []
        try:
            changed = self.secure_jaaql_database(on_locked=lambda: sequence.append(state.next_sequence()))
        except AttemptOverlapped:
            return state.get()
        except Exception as ex:
            if state.get() and is_lock_wait(ex):
                # An open box was secured and read back before: a wait behind another session does not close it. It says so, keeps its
                # state, and this worker tries again
                self._keep_open_and_retry(when, attempt, ex)
                return True
            self._report_closed(when, attempt, ex, sequence[0] if sequence else state.next_sequence())
            return False
        self.securing_pending = False
        opened = state.opened(sequence[0] if sequence else state.next_sequence())
        if opened is None:
            # A later attempt's outcome stands
            return state.get()
        closed_since, attempts = opened
        # Closed in an earlier start of the box (a restart, a reboot, a rebuild while it was closed), which this start's state does not know
        kept_closed_since = getattr(changed, "closed_since", None)
        if kept_closed_since and (not closed_since or kept_closed_since < closed_since):
            closed_since = kept_closed_since
        first_start = getattr(self, "first_start_on_version", None)
        if first_start is not None and getattr(changed, "first", False):
            first_start.set(True)
        counts = getattr(changed, "taken_from", None)
        if first_start is not None and first_start.get() and counts:
            # The one-time clean-up of a first start on this version: one line, each right taken in gunicorn.log only. A right taken at any
            # later start, which something gave back since, keeps its own line in both
            split = len(changed) - sum(counts.values())
            listed = [LINE__changed % (when, line) for line in changed[split:]]
            lines = [LINE__changed % (when, line) for line in changed[:split]] + \
                [taken_summary(when, VERSION, counts, os.environ.get(ENVIRON__log_to_output) == "TRUE"), LINE__secured % when]
        else:
            listed = []
            lines = [LINE__changed % (when, line) for line in changed] + [LINE__secured % when]
        if closed_since:
            lines.append(LINE__opened % (when, attempt, moment(closed_since), duration(jaaql_database_rights.now() - closed_since)))
        self._say(lines, listed)
        if closed_since:
            report_to_sentinel(SENTINEL__opened_source, lines[-1], lines)
        return True

    def _say(self, lines: list, log_only: list = ()):
        # Into gunicorn.log, and into the container's own output (docker logs, the journal) where the box keeps it; log_only, before them,
        # into gunicorn.log only. Each line as one line, whatever the names in it hold (loggable)
        lines = [loggable(line) for line in lines]
        print("\n".join([loggable(line) for line in log_only] + lines), flush=True)
        if self.is_container:
            to_container_output(lines)

    def _keep_open_and_retry(self, when: str, attempt: int, ex: Exception):
        # A securing of an open box that gave up behind another session's lock: the box stays open, the log says so, and this worker tries
        # again after each wait of SECURE__retry_seconds, the last repeated, until an attempt (its own or another process's) finishes. One
        # that finds a right it cannot take away closes the box as any attempt does, and the workers' loop of a closed box takes over
        message = str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__
        self._say([LINE__kept_open % (when, attempt, SECURE__lock_timeout, message, SECURE__retry_seconds[0])])
        self.securing_pending = True
        if getattr(self, "securing_pending_retries", False):
            return
        self.securing_pending_retries = True

        def retry():
            waits = 0
            try:
                while getattr(self, "securing_pending", False) and self.jaaql_database_secured.get():
                    wait = SECURE__retry_seconds[min(waits, len(SECURE__retry_seconds) - 1)]
                    time.sleep(wait)
                    waits += 1
                    if not self.jaaql_database_secured.get():
                        break
                    self.try_to_secure_jaaql_database("retry by worker %d after a wait" % os.getpid(), gap=wait * 0.9)
            finally:
                self.securing_pending_retries = False
            if not self.jaaql_database_secured.get():
                self.keep_jaaql_database_secured()

        threading.Thread(target=retry, daemon=True).start()

    def keep_closed_since(self, closed_since: float):
        # Since when the box is closed, into database jaaql (jaaql/scripts/securing_state.sql), so that a box restarted, rebooted or rebuilt
        # before it opens again still says once that it opened, and tells Sentinel. The earliest is kept. As securing's advisory lock holder,
        # and not once the box is open again. Never raises: a database that cannot be reached is one of the reasons a box closes
        try:
            interface = self._super_interface(DB__jaaql)
            conn = interface.get_conn()
            try:
                with _raw_cursor(conn) as cursor:
                    cursor.execute("SET LOCAL lock_timeout = '" + SECURE__lock_timeout + "'")
                    cursor.execute("SET LOCAL search_path = public")
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK__secure_jaaql_database,))
                if not self.jaaql_database_secured.get():
                    _, err = interface.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, FILE__securing_state), commit=False)
                    if err is not None:
                        raise err
                    with _raw_cursor(conn) as cursor:
                        cursor.execute(QUERY__keep_closed_since, {"since": closed_since})
                interface.commit(conn)
            except BaseException:
                interface.rollback(conn)
                raise
            finally:
                interface.put_conn(conn)
        except Exception as ex:
            print(loggable(LINE__closed_not_kept % slow_queries.loggable(ex).strip().split("\n")[0]), flush=True)

    def _report_closed(self, when: str, attempt: int, ex: Exception, sequence: int):
        reason, summary, findings_lines = reason_of(ex)
        now = jaaql_database_rights.now()
        closed = self.jaaql_database_secured.closed(sequence, now, reason, summary)
        if closed is None:
            # A later attempt's outcome stands
            return
        closed_since, notice, report = closed
        if closed_since == now:
            self.keep_closed_since(closed_since)
        # PostgreSQL's first line only, never what follows it (a DETAIL can hold a row's values), in the logs and in Sentinel alike
        message = str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__
        if notice:
            if not isinstance(ex, (JaaqlDatabaseUnsecured, SecuringFailed, FunctionInTheWay)):
                slow_queries.print_exc()
            self._say([LINE__closed % (moment(closed_since), when, attempt, message)] + findings_lines)
        if report:
            first = closed_since == now
            condensed = ("JAAQL is closed to everyone but the box's own tools: " if first else
                         "JAAQL is still closed, since %s (attempt %d): " % (moment(closed_since), attempt)) + summary
            report_to_sentinel(SENTINEL__closed_source, condensed, [LINE__closed % (moment(closed_since), when, attempt, message)] +
                               findings_lines)

    def keep_jaaql_database_secured(self):
        # In a worker (post_worker_init, or after a failed attempt of its own): while database jaaql is not secured, tries again after each wait
        # of SECURE__retry_seconds, the last repeated, until this or another worker or the master has secured it. One loop per worker, and a
        # worker leaves its turn out when another process has just tried, so the box tries about once a minute, whatever its workers
        if not self.is_container or not self.has_installed or self.jaaql_database_secured.get() or self.securing_retries:
            return
        self.securing_retries = True

        def retry():
            waits = 0
            try:
                while not self.jaaql_database_secured.get():
                    wait = SECURE__retry_seconds[min(waits, len(SECURE__retry_seconds) - 1)]
                    time.sleep(wait)
                    waits += 1
                    if self.jaaql_database_secured.get():
                        break
                    self.try_to_secure_jaaql_database("retry by worker %d" % os.getpid(), gap=wait * 0.9)
            finally:
                self.securing_retries = False

        threading.Thread(target=retry, daemon=True).start()

    def apply_public_frames(self, check: list = None):
        # In every database of the application whose queries.json is loaded, the anonymous account's role gets the rights its public frames
        # use, and those of the templates it may e-mail and the security events they start (jaaql/mvc/public_frames.py); in the databases of
        # every other application it keeps nothing. Without a loaded queries.json that is nothing anywhere, and with one that does not say
        # it is nothing but the e-mail. Each database on its own: one that cannot be reached, or whose grants fail, is logged and left with
        # nothing of the role's own, and the others are done all the same. check: a list that takes, instead, what the grants would log in
        # the application's own databases, nothing granted or taken (GET /public-frames)
        caches = self.query_caches if isinstance(self.query_caches, dict) else {}
        application = caches.get(KEY__application)
        public_frames = PublicFrames(caches)
        jaaql_interface = self._super_interface(DB__jaaql)
        conn = jaaql_interface.get_conn()
        try:
            with _raw_cursor(conn) as cursor:
                cursor.execute(QUERY__anonymous_account, {KEY__username: USERNAME__anonymous})
                row = cursor.fetchone()
                anonymous_role = row[0] if row else None
                cursor.execute(QUERY__all_application_databases)
                databases = [row[0] for row in cursor.fetchall()]
                own, emailed, events = set(), {}, []
                if application is not None:
                    cursor.execute(QUERY__application_databases, {KEY__application: application})
                    own = {row[0] for row in cursor.fetchall()}
                    cursor.execute(QUERY__anonymous_email_views, {KEY__application: application})
                    for data_view, database in cursor.fetchall():
                        emailed.setdefault(database, []).append("SELECT * FROM " + data_view)
                    # Only the creates (C) a public frame starts: the anonymous account never starts any other (controller.security_event)
                    cursor.execute(QUERY__public_security_event_procedures, {KEY__application: application, "names": sorted(
                        name for name, kind in public_frames.security_events if kind == SECURITY_EVENT__anonymous_type)})
                    events = [row[0] for row in cursor.fetchall()]
            jaaql_interface.commit(conn)
        finally:
            jaaql_interface.put_conn(conn)
        if anonymous_role is None:
            return
        if check is not None:
            for database in sorted(own):
                extra = emailed.get(database, [])
                self._check_public_frames_in(database, lambda cursor: grant_public_frames(
                    cursor, anonymous_role, public_frames, extra_queries=extra, procedures=events, log=check.append))
            return
        if application is None:
            print("Public frames: no queries.json is loaded, so the anonymous account may read and run nothing in any application's database")
        elif not public_frames.written:
            print(LINE__no_public_key % application)
        for database in databases:
            if database in own:
                extra = emailed.get(database, [])
                self._apply_public_frames_in(database, lambda cursor: grant_public_frames(
                    cursor, anonymous_role, public_frames, extra_queries=extra, procedures=events,
                    still_current=lambda: self.query_caches is caches), anonymous_role, len(public_frames.queries) + len(extra))
            else:
                self._apply_public_frames_in(database, lambda cursor: revoke_only(cursor, anonymous_role), anonymous_role, 0)

    def _check_public_frames_in(self, database: str, apply):
        # apply in a transaction that is rolled back, whatever it does
        interface = self._super_interface(database)
        conn = interface.get_conn()
        try:
            with _raw_cursor(conn) as cursor:
                apply(cursor)
        finally:
            interface.rollback(conn)
            interface.put_conn(conn)

    def public_frames_check(self, ip_address: str) -> dict:
        """
        For BATON's build, which asks after it has written queries.json into the box: what the grants of the public frames would log in the
        application's databases (a public query that calls a function whose body JAAQL cannot read, a query that cannot be read), each line
        as the boot log has it. The box only, as /flush-cache
        """
        if not is_the_box(ip_address):
            raise UserUnauthorized()
        self.public_frames()
        lines = []
        self.apply_public_frames(check=lines)
        return lines

    def _apply_public_frames_in(self, database: str, apply, anonymous_role: str, queries: int):
        try:
            interface = self._super_interface(database)
            conn = interface.get_conn()
        except Exception as ex:
            print("Public frames: database %s could not be reached, so the anonymous account's rights there were not brought up to date (%s)" %
                  (database, str(ex).strip().splitlines()[0] if str(ex).strip() else type(ex).__name__))
            return
        try:
            try:
                with _raw_cursor(conn) as cursor:
                    granted = apply(cursor)
                interface.commit(conn)
            except Exception as ex:
                interface.rollback(conn)
                report_grant_failure(ex, database)
                # Never older rights kept alive: what the role was given directly goes, in a transaction of its own
                with _raw_cursor(conn) as cursor:
                    granted = revoke_only(cursor, anonymous_role)
                interface.commit(conn)
                print("Public frames: in database %s the anonymous account was left with nothing of its own (%d rights taken back)" %
                      (database, granted["revoked"]))
                return
            if granted["skipped"]:
                return
            if queries:
                print("Public frames: in database %s the anonymous account may read %d relations and execute %d functions of the "
                      "application's public frames (%d of %d %s or grants left out%s)" % (
                          database, granted["relations"], granted["functions"], granted["failed"], queries,
                          "query" if queries == 1 else "queries",
                          "; %d functions whose body JAAQL cannot read, named above" % granted["unreadable"] if granted.get("unreadable") else ""))
            elif granted["revoked"] or granted["relations"] or granted["functions"]:
                print("Public frames: in database %s the anonymous account may read %d relations and execute %d functions (%d rights taken "
                      "back)" % (database, granted["relations"], granted["functions"], granted["revoked"]))
        except Exception as ex:
            interface.rollback(conn)
            report_grant_failure(ex, database)
        finally:
            interface.put_conn(conn)

    def on_query_cache_loaded(self):
        # Every load of queries.json (a boot's first request, a deploy's cache flush, a stale cache) brings the anonymous account's rights up
        # to date with the public frames it names, in a thread of its own so that no request waits for it. Its transaction takes an advisory
        # lock, so the workers that flush together do it one after the other
        if not self.is_container or not self.has_installed:
            return

        def apply():
            try:
                self.apply_public_frames()
            except Exception as ex:
                report_grant_failure(ex)

        threading.Thread(target=apply, daemon=True).start()

    def secure_on_bootup(self):
        # Called from the gunicorn master after install_on_bootup, before any worker forks: an existing box is put right by the upgrade
        # itself, on its first boot and on every later one, with nobody logging in to it
        if not self.is_container or not self.has_installed:
            return
        # Closed to all but the box's own tools until it has succeeded: each worker tries again as it starts (keep_jaaql_database_secured)
        self.try_to_secure_jaaql_database("boot")
        try:
            self.reload_cache(notify=False)
            self.apply_public_frames()
        except Exception as ex:
            report_grant_failure(ex)
        finally:
            DBPGInterface.close_all_pools()

    def is_installed(self):
        if not self.has_installed:
            raise NotYetInstalled()

    def is_alive(self):
        try:
            version = execute_supplied_statement_singleton(self.jaaql_lookup_connection, "SELECT version() as version;",
                                                           as_objects=True)[ATTR__version]
            if "PostgreSQL " not in version:
                raise HttpStatusException(ERR__keep_alive_failed)
        except Exception as ex:
            raise health_check_failed(ex, ERR__keep_alive_failed, IS_ALIVE__failed, self.has_installed) from ex

    def deep_health(self):
        # Deep, unauthenticated health check. is_alive() only pings the DB and so
        # stayed green while a stale/partial query cache broke every real request.
        # This resolves a query THROUGH the query cache - the same lookup execute()
        # performs, including the cache-miss self-heal - and runs it, so an empty,
        # partial or stale cache fails the check. The health query is injected into
        # every compiled queries.json by the BATON microcompiler. A failure answers
        # the generic 503 "Deep health: JAAQL check failed" (health_check_failed)
        try:
            sql = self._lookup_cached_query(QUERY_CACHE_REF__health, requested=False)
            execute_supplied_statement_singleton(self.jaaql_lookup_connection, sql, as_objects=True)
        except Exception as ex:
            raise health_check_failed(ex, ERR__deep_health_jaaql_failed, DEEP_HEALTH__jaaql_failed, self.has_installed) from ex

        # Then the nightly purge of old records in every application's database (view audit.fault) and, when JAAQL_DEEP_HEALTH_APPLICATION
        # names one, that application's own verdict (view deep_health.fault): each row of a view names a cause, and any row answers 503
        # naming them, a view that cannot be read 503 saying the check is unavailable. Never a server error of JAAQL's (client_fault): it is
        # the application's answer, Pingdom pages on the 503, and a report for every poll would fill Sentinel's error table for as long as
        # the cause lasts. The body is public (nginx passes the route on with no login, as Pingdom polls it), so why the view could not be
        # read, a database error that can name the database's internals, is printed for the server's log instead, at most once a minute
        # (HealthCheckReason); the causes are the view's own, generic by design
        try:
            causes = audit_faults(self)
        except Exception as ex:
            DEEP_HEALTH__audit_unavailable.note(ex)
            raise client_fault(HttpStatusException(ERR__deep_health_faults_unavailable, HTTPStatus.SERVICE_UNAVAILABLE))
        application = os.environ.get(ENVIRON__deep_health_application)
        if application:
            try:
                rows = self.submit({KEY_query: QUERY__deep_health_faults, KEY__application: application}, ROLE__dba, as_objects=True,
                                   server_authored_query=True)
                causes = causes + [str(row["cause"]) for row in rows]
            except Exception as ex:
                DEEP_HEALTH__unavailable.note(ex, application)
                raise client_fault(HttpStatusException(ERR__deep_health_faults_unavailable, HTTPStatus.SERVICE_UNAVAILABLE))
        if causes:
            raise client_fault(HttpStatusException(ERR__deep_health_faults % "; ".join(causes), HTTPStatus.SERVICE_UNAVAILABLE))

    def install_on_bootup(self):
        # Called from the gunicorn master (docker/gunicorn_config.py, when_ready) while preload_app has
        # built this model and no worker has forked yet, so every worker starts already installed. The
        # migrations manager still installs over HTTP if this does not run, but that path installs inside
        # one worker and then has to bounce the whole master (child_exit) before the others can see it.
        if not self.is_container or self.has_installed:
            return
        super_db_password = get_or_seed_vault_secret(self.vault, VAULT_KEY__super_db_password, "SUPER_PASSWORD", generate_if_missing=True)
        jaaql_password = get_or_seed_vault_secret(self.vault, VAULT_KEY__jaaql_password, "JAAQL_PASSWORD", generate_if_missing=True)
        self.install(None, jaaql_password, super_db_password, self.install_key, True, do_reboot=False)
        # Nothing may carry a pooled connection across the fork; each worker opens its own in post_worker_init
        if self.jaaql_lookup_connection is not None:
            self.jaaql_lookup_connection.close()
        DBPGInterface.close_all_pools()

    def install(self, db_connection_string: str, jaaql_password: str, super_db_password: str, install_key: str, allow_uninstall: bool,
                do_reboot: bool = True, jaaql_db_password: str = None):
        if self.jaaql_lookup_connection is None:
            if allow_uninstall or not self.is_container:
                self.vault.insert_obj(VAULT_KEY__allow_jaaql_uninstall, True)
                self.vault.insert_obj(VAULT_KEY__db_connection_string, db_connection_string)
                self.vault.insert_obj(VAULT_KEY__jaaql_password, jaaql_password)
                self.vault.insert_obj(VAULT_KEY__super_db_password, super_db_password)

            if install_key != self.install_key:
                raise HttpStatusException(ERR__incorrect_install_key, HTTPStatus.UNAUTHORIZED)

            if db_connection_string is None:
                postgres_password = os.environ.get(PG_ENV__password)
                if (postgres_password is None or len(str(postgres_password).strip()) == 0) and \
                        self.vault.has_obj(VAULT_KEY__postgres_bootstrap_password):
                    postgres_password = self.vault.get_obj(VAULT_KEY__postgres_bootstrap_password)
                if postgres_password is None or len(str(postgres_password).strip()) == 0:
                    raise HttpStatusException("Missing local postgres bootstrap password", HTTPStatus.INTERNAL_SERVER_ERROR)
                db_connection_string = PG__default_connection_string % postgres_password

            address, port, _, username, db_password = DBInterface.fracture_uri(db_connection_string)

            super_interface = create_interface(self.config, address, port, DB__jaaql, username, db_password)
            conn = super_interface.get_conn()
            # A wipe leaves a window where background services (cron, EMS poller, auth verifier)
            # reconnect and can abandon an open transaction holding locks on the fresh jaaql tables.
            # The install DDL below would then queue behind that lock forever (no lock_timeout),
            # wedging /internal/clean into an nginx 504. Kill the strays and bound every lock wait so
            # a re-raced install fails fast (and can be retried) instead of hanging
            super_interface.execute_query(conn, "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                                                "WHERE datname = current_database() AND pid <> pg_backend_pid()")
            super_interface.execute_query(conn, "SET lock_timeout TO '10s'")
            super_interface.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, "01.install_domains.generated.sql"))
            super_interface.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, "02.install_super_user.exceptions.sql"))
            super_interface.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, "03.install_super_user.handwritten.sql"))
            super_interface.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, FILE__configure_database))
            super_interface.execute_query(conn, audit_trail_install_function())
            if jaaql_db_password is not None:
                super_interface.execute_query(conn, QUERY__setup_jaaql_role_with_password, {KEY__password: jaaql_db_password})
            else:
                resp = super_interface.execute_query(conn, QUERY__setup_jaaql_role)
                jaaql_db_password = resp[2][0][0]
            if allow_uninstall or not self.is_container:
                self.vault.insert_obj(VAULT_KEY__jaaql_db_password, jaaql_db_password)
            super_interface.commit(conn)
            super_interface.put_conn(conn)
            super_interface.close()

            self.jaaql_lookup_connection = create_interface(self.config, address, port, DB__jaaql, ROLE__jaaql, jaaql_db_password)
            conn = self.jaaql_lookup_connection.get_conn()
            self.jaaql_lookup_connection.execute_query(conn, "SET lock_timeout TO '10s'")
            self.jaaql_lookup_connection.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts,
                                                                        "04.install_jaaql_data_structures.generated.sql"))
            self.jaaql_lookup_connection.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts,
                                                                        "ZZZZ.reset_references.sql"))
            self.jaaql_lookup_connection.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts,
                                                                        "ZZZZ.generated_functions_views_and_permissions.sql"))
            self.jaaql_lookup_connection.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, "05.install_static_data.generated.sql"))
            self.jaaql_lookup_connection.execute_script_file(conn, join(get_jaaql_root(), DIR__scripts, "06.install_jaaql.exceptions.sql"))
            self.jaaql_lookup_connection.commit(conn)
            self.jaaql_lookup_connection.put_conn(conn)

            self.create_account_with_potential_api_key(self.jaaql_lookup_connection,
                                                       None, None, None,
                                                       USERNAME__jaaql, None, ROLE__jaaql,
                                                       jaaql_password, already_exists=True)
            self.create_account_with_potential_api_key(self.jaaql_lookup_connection,
                                                       None, None, None,
                                                       USERNAME__super_db, None, ROLE__postgres,
                                                       super_db_password, already_exists=True)
            self.create_account_with_potential_api_key(self.jaaql_lookup_connection,
                                                       None, None, None,
                                                       USERNAME__anonymous, None, None,
                                                       PASSWORD__anonymous)

            super_conn_str = PROTOCOL__postgres + username + ":" + db_password + "@" + address + ":" + str(port) + "/"
            self.vault.insert_obj(VAULT_KEY__super_db_credentials, super_conn_str)
            jaaql_lookup_str = PROTOCOL__postgres + ROLE__jaaql + ":" + jaaql_db_password + "@" + address + ":" + str(port) + "/" + DB__jaaql
            self.vault.insert_obj(VAULT_KEY__jaaql_lookup_connection, jaaql_lookup_str)

            # The generated scripts gave registered every right to JAAQL's own tables: taken away again before anything is served, and until
            # that has succeeded the box is closed to all but its own tools (the next boot, or each worker, tries again)
            self.try_to_secure_jaaql_database("install")

            if self.is_container and do_reboot:
                self.jaaql_lookup_connection.close()
                print("Rebooting to allow JAAQL config to be shared among workers")
                threading.Thread(target=self.exit_jaaql).start()
            else:
                self.has_installed = True
        else:
            raise HttpStatusException(ERR__already_installed)

    def verification_thread(self, the_queue: Queue):
        print("Starting auth verification thread")
        # Every authenticated request waits for this one thread's verdict, so its slow queries are reported too
        with slow_queries.background("auth-verification"):
            while True:
                auth_token, ip_address, complete = the_queue.get()
                # Each verification notes server faults of its own (jaaql/utilities/server_errors.py), never an earlier one's
                server_errors.fresh_faults()
                try:
                    self.verify_auth_token(auth_token, ip_address)
                    complete.put((True, None, None))
                except UserUnauthorized as ex:
                    complete.put((False, ex.message, ex.response_code))
                except ended_sessions.SessionsUnavailable as ex:
                    # Whether the session was signed out cannot be read: every request waiting for it is answered 503 (temporarily
                    # unavailable, never PostgreSQL's text), and it is reported once, here, as any failure of the verifier
                    complete.put((False, ex.message, HTTPStatus.SERVICE_UNAVAILABLE))
                    server_errors.background_failed(ex, server_errors.ANSWERED__sessions_unavailable)
                except Exception as ex:
                    complete.put((False, str(ex), 500))
                    # Reported once, here, rather than by every request waiting for the verdict
                    server_errors.background_failed(ex, server_errors.ANSWERED__verification_failed)

    def verify_auth_token_threaded(self, auth_token: str, ip_address: str, complete: Queue):
        try:
            if JAAQLModel.VERIFICATION_QUEUE is None:
                JAAQLModel.VERIFICATION_QUEUE = Queue()
                threading.Thread(target=self.verification_thread, args=[JAAQLModel.VERIFICATION_QUEUE], daemon=True).start()
            JAAQLModel.VERIFICATION_QUEUE.put((auth_token, ip_address, complete))
            payload = json.loads(base64url_decode(auth_token.split(".")[1].encode("UTF-8")).decode())
            return payload[KEY__account_id], payload[KEY__username], payload[KEY__ip_address], payload[KEY__username] == USERNAME__anonymous, \
                payload[KEY__remember_me]
        except Exception:
            raise UserUnauthorized()

    def verify_auth_token(self, auth_token: str, ip_address: str):
        decoded = crypt_utils.jwt_decode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), auth_token, JWT_PURPOSE__oauth)
        if not decoded or (decoded[KEY__ip_address] != ip_address and not is_the_box(ip_address)):
            if os.environ.get("JAAQL_DEBUGGING") == "TRUE":
                print("Token of another address, from outside the box: " + ip_address)
            raise UserUnauthorized()

        if decoded[KEY__username] != USERNAME__anonymous:
            try:
                # The session's account, and whether the session was signed out (jaaql/mvc/ended_sessions.py), in one query
                account = ended_sessions.session_account(self.jaaql_lookup_connection, decoded, ERR__invalid_token)
                if (decoded[KEY__password] is not None and decoded[KEY__password] != "None") and account[KG__account__api_key] != decoded[KEY__password]:
                    raise HttpSingletonStatusException(ERR__invalid_token, HTTPStatus.UNAUTHORIZED)
            except HttpSingletonStatusException:
                raise UserUnauthorized()

        return decoded[KEY__account_id], decoded[KEY__username], decoded[KEY__ip_address], decoded[KEY__username] == USERNAME__anonymous, \
            decoded[KEY__remember_me]

    def refresh_auth_token(self, auth_token: str, ip_address: str, cookie: bool = False, response: JAAQLResponse = None):
        decoded = crypt_utils.jwt_decode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), auth_token, JWT_PURPOSE__oauth, allow_expired=True)
        remember_me = False
        if not decoded:
            raise UserUnauthorized()
        if decoded.get(KEY__remember_me):
            remember_me = decoded[KEY__remember_me]

        if datetime.fromisoformat(decoded[KEY__created]) + timedelta(milliseconds=self.refresh_expiry_ms) < datetime.now():
            raise UserUnauthorized()

        # The token issued goes on with the session of the one refreshed, unless that session was signed out (jaaql/mvc/ended_sessions.py). A
        # token issued before sessions had an id is not refreshed: its holder signs in again. get_auth_token then checks the address and asks
        # whether the session ended since at the account itself (_session_ended_since)
        if not ended_sessions.is_anonymous(decoded):
            if ended_sessions.KEY__session not in decoded or ended_sessions.has_ended(self.jaaql_lookup_connection, decoded):
                raise UserUnauthorized()
            ended_sessions.purge(self.jaaql_lookup_connection)

        return self.get_auth_token(decoded[KEY__username], ip_address, cookie=cookie, remember_me=remember_me, response=response, is_refresh=True, account_id=
                                   decoded[KEY__account_id], refreshed=decoded)

    def ended_session_kept_for_ms(self) -> int:
        return ended_sessions.kept_for_ms(self.token_expiry_ms, self.refresh_expiry_ms)

    def end_sessions(self, *tokens) -> int:
        """
        Ends the session of each token (jaaql/mvc/ended_sessions.py), for a sign-out: from now on every token of it is refused, on every route
        and at a refresh, in every worker. The anonymous account's, and a token JAAQL did not sign, end nothing
        """
        if not any(tokens):
            return 0
        return ended_sessions.end(self.jaaql_lookup_connection, self.vault.get_obj(VAULT_KEY__jwt_crypt_key), JWT_PURPOSE__oauth, tokens,
                                  self.ended_session_kept_for_ms())

    def _session_ended_since(self, refreshed: dict, account: dict):
        """
        Why the session of a token being refreshed has ended at its account since it began, or None: the account's api_key (the password of an
        account made through /accounts) is no longer the one the token carries, which the token check already refuses on every route; or, for
        a session that began with a sign-in through Keycloak, Keycloak ended it (ended_sessions.identity_provider_verdict, None also when
        Keycloak cannot be asked), asked on the backchannel host in the realm of the registry the account signed in with
        """
        if refreshed.get(KEY__password) not in (None, "None") and account[KG__account__api_key] != refreshed[KEY__password]:
            return "the account's password was changed"
        user = refreshed.get(ended_sessions.KEY__identity_provider_user)
        if not user or self.use_easyauth:
            return None
        try:
            discovery_url = user_registry__select(self.jaaql_lookup_connection, account[KG__account__provider],
                                                  account[KG__account__tenant])[KG__user_registry__discovery_url]
        except HttpSingletonStatusException:
            return None
        return ended_sessions.identity_provider_verdict(_keycloak_backchannel_origin(discovery_url), ended_sessions.realm_of(discovery_url), user,
                                                        refreshed.get(ended_sessions.KEY__identity_provider_issued_at),
                                                        lambda: self._kc_get_token(timeout=ended_sessions.TIMEOUT__identity_provider))

    def get_bypass_user(self, username: str, ip_address: str, provider: str = None, tenant: str = None):
        account = fetch_account_from_username(self.jaaql_lookup_connection, username, singleton_code=HTTPStatus.UNAUTHORIZED)
        salt_user = self.get_repeatable_salt(account[KG__account__id])
        encrypted_salted_ip_address = jaaql__encrypt(ip_address, self.get_db_crypt_key(), salt_user)
        address = execute_supplied_statement_singleton(self.jaaql_lookup_connection,
                                                       QUERY___add_or_update_validated_ip_address,
                                                       {KG__validated_ip_address__account: account[KG__account__id],
                                                        KG__validated_ip_address__encrypted_salted_ip_address: encrypted_salted_ip_address},
                                                       as_objects=True)[KG__validated_ip_address__uuid]

        return account[KG__account__id], address

    def logout_cookie(self, response: JAAQLResponse, *session_tokens):
        # The session of the token it was sent with (the cookie, or the Authentication-Token header) ends on the server too, not only in this
        # browser: a copy of it taken before is refused from now on. The cookie is deleted whatever happens on the server: when the session
        # cannot be noted as ended there, the answer is 503 (temporarily unavailable) and deletes the cookie all the same
        response.delete_cookie(COOKIE_JAAQL_AUTH, self.is_https)
        try:
            self.end_sessions(*session_tokens)
        except ended_sessions.SessionsUnavailable as ex:
            print(loggable(ended_sessions.LINE__sign_out_not_kept % ended_sessions.first_line(ex.__cause__ or ex)), flush=True)
            ex.cookies = list(response.cookies.values())
            raise

    def signed_in_account(self, account_id: str, is_the_anonymous_user: bool, response: JAAQLResponse):
        # Who the page shows as signed in: the account's own e-mail address and username, not the token's username, which for a sign-in through
        # the identity server is its subject id. Personal data: kept out of the browser's cache, and masked in anything printed or reported
        response.raw_headers["Cache-Control"] = "no-store"
        if is_the_anonymous_user:
            return {KEY__anonymous: True, KEY__email: None, KEY__username: None}
        account = account__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), account_id)
        email = account[KG__account__email] or None
        username = account[KG__account__username] or None
        slow_queries.note_personal(*[value for value in (email, username) if value])
        return {KEY__anonymous: False, KEY__email: email, KEY__username: username}

    def get_auth_token(
        self,
        username: str, ip_address: str, password: str = None,
        response: JAAQLResponse = None, remember_me: bool = False, cookie: bool = False,
        is_refresh=False, account_id: str = None, refreshed: dict = None
    ):
        # refreshed: the token a refresh refreshes, whose session the token issued carries on (jaaql/mvc/ended_sessions.py); a log-in starts a
        # session of its own
        incorrect_credentials = False
        account = None
        encrypted_salted_ip_address = None

        try:
            if account_id is None:
                account = fetch_account_from_username(
                    self.jaaql_lookup_connection,
                    username,
                    singleton_code=HTTPStatus.UNAUTHORIZED)
            else:
                account = fetch_account_from_id(
                    self.jaaql_lookup_connection,
                    account_id,
                    singleton_code=HTTPStatus.UNAUTHORIZED)
        except HttpStatusException as exc:
            if exc.response_code == HTTPStatus.UNAUTHORIZED:
                incorrect_credentials = True
            else:
                raise exc

        if not incorrect_credentials:
            salt_user = self.get_repeatable_salt(account[KG__account__id])

            encrypted_salted_ip_address = jaaql__encrypt(ip_address, self.get_db_crypt_key(), salt_user)  # An optimisation, it is used later twice

            if is_refresh:
                incorrect_credentials = not exists_matching_validated_ip_address(self.jaaql_lookup_connection, encrypted_salted_ip_address)
            elif os.environ.get("JAAQL_ACCEPTANCE_PASSWORD") is not None:
                incorrect_credentials = password != os.environ["JAAQL_ACCEPTANCE_PASSWORD"]
            elif password is not None and account[KG__account__api_key] is not None:
                incorrect_credentials = jaaql__decrypt(account[KG__account__api_key], self.get_db_crypt_key()) != password
            else:
                # No password, or an account without an api_key (one that only ever logs in through its identity provider): such an
                # account has no password to match, so the login is refused as wrong credentials rather than failing in decrypt
                incorrect_credentials = True

        if incorrect_credentials:
            raise UserUnauthorized()

        if refreshed is not None and not ended_sessions.is_anonymous(refreshed):
            ended_since = self._session_ended_since(refreshed, account)
            if ended_since:
                ended_sessions.end_decoded(self.jaaql_lookup_connection, refreshed, self.ended_session_kept_for_ms())
                print("A refresh was refused and its session ended: " + ended_since)
                raise UserUnauthorized()

        self._check_email_confirmation_grace_period(account, email=username)

        address = execute_supplied_statement_singleton(self.jaaql_lookup_connection,
                                                       QUERY___add_or_update_validated_ip_address,
                                                       {KG__validated_ip_address__account: account[KG__account__id],
                                                        KG__validated_ip_address__encrypted_salted_ip_address: encrypted_salted_ip_address},
                                                       as_objects=True)[KG__validated_ip_address__uuid]

        jwt_data = {
            KEY__account_id: str(account[KG__account__id]),
            KEY__username: username,
            KEY__password: None if account[KG__account__api_key] is None else str(account[KG__account__api_key]),  # This comes out encrypted, it's okay!
            KEY__ip_address: ip_address,
            KEY__ip_id: str(address),
            KEY__created: datetime.now().isoformat(),
            KEY__is_the_anonymous_user: username == USERNAME__anonymous,
            KEY__remember_me: remember_me,
            **((ended_sessions.carried(refreshed) if refreshed else None) or ended_sessions.new_session())
        }

        if response is not None:
            response.account_id = str(account[KG__account__id]),
            response.ip_id = str(address)

        jwt_token = crypt_utils.jwt_encode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), jwt_data, JWT_PURPOSE__oauth, expiry_ms=self.token_expiry_ms)

        if cookie:
            response.set_cookie(COOKIE_JAAQL_AUTH, value=jwt_token,
                                attributes=get_cookie_attrs(self.vigilant_sessions, remember_me, self.is_container),
                                is_https=self.is_https)
        else:
            return jwt_token

    def attach_dispatcher_credentials(self, connection: DBInterface, inputs: dict):
        # The mail server's credentials: only the deploy, jaaql or a superuser sets them, and JAAQL writes them
        self.require_configuration_rights(connection, "attach credentials to an e-mail dispatcher")
        email_dispatcher__update(self.jaaql_lookup_connection, self.get_db_crypt_key(), **inputs)

    def gen_security_event_unlock_code(self, codeset: str, length: int):
        return "".join([codeset[random.randint(0, len(codeset) - 1)] for _ in range(length)])

    def _rendered_document(self, inputs: dict, account_id: str | None) -> dict:
        # The document, finished and rendered, when it is the account's: another account's, nobody's, one asked for without a session and
        # an id that is no uuid at all are each answered as an id that does not exist, 404
        try:
            document_id = str(uuid.UUID(str(inputs[KEY__document_id])))
        except ValueError:
            raise HttpStatusException(ERR__document_id_not_found, HTTPStatus.NOT_FOUND)
        if not account_id:
            raise HttpStatusException(ERR__document_id_not_found, HTTPStatus.NOT_FOUND)
        res = execute_supplied_statement_singleton(self.jaaql_lookup_connection, QUERY__fetch_rendered_document,
                                                   {KEY__document_id: document_id, KEY__requested_by: account_id},
                                                   singleton_message=ERR__document_id_not_found, singleton_code=HTTPStatus.NOT_FOUND,
                                                   as_objects=True)
        if not res[KEY__completed]:
            raise HttpStatusException(ERR__document_still_rendering, HTTPStatus.TOO_EARLY)
        if not res[KEY__rendered]:
            raise HttpStatusException(ERR__document_not_rendered, HTTPStatus.UNPROCESSABLE_ENTITY)
        res[KEY__document_id] = document_id
        return res

    def fetch_document(self, inputs: dict, response: JAAQLResponse, account_id: str):
        # Where the account that asked for the document fetches it, a file or not: 201 for a document asked for with create_file, as ever,
        # 200 for one without. Until 5.3.40 a file's address was www/rendered_documents/<id>.pdf, which nginx served to anyone
        res = self._rendered_document(inputs, account_id)
        if res[KEY__create_file]:
            response.response_code = HTTPStatus.CREATED
        query = {KEY__document_id: res[KEY__document_id]}
        if inputs.get(KEY__as_attachment):
            query[KEY__as_attachment] = "true"
        return res[KG__application__base_url] + PATH__rendered_documents + "?" + urllib.parse.urlencode(query)

    def fetch_document_stream(self, inputs: dict, account_id: str | None, purge: bool = True):
        # The document itself, to the account that asked for it. One asked for with create_file stays until the purge, 5 minutes after it
        # was rendered, as its file did: a PDF viewer may ask for it again. Any other is deleted by its download (purge), not by a HEAD
        res = self._rendered_document(inputs, account_id)
        delete = purge and not res[KEY__create_file]
        content = execute_supplied_statement_singleton(self.jaaql_lookup_connection,
                                                       QUERY__purge_rendered_document if delete else QUERY__read_rendered_document,
                                                       {KEY__document_id: res[KEY__document_id]}, as_objects=True,
                                                       singleton_message=ERR__document_id_not_found,
                                                       singleton_code=HTTPStatus.NOT_FOUND)[KEY__content]
        buffer = BytesIO()
        buffer.write(content)
        buffer.seek(0)

        return send_file(buffer, as_attachment=bool(inputs.get(KEY__as_attachment)), download_name=res[KG__document_request__file_name])

    def render_document(self, inputs: dict, auth_token: str, ip_address: str, account_id: str, is_the_anonymous_user: bool = False,
                        box_acts_for: str = None):
        # Given only to the account that asks for it (requested_by), so never to the anonymous account, which every visitor of every
        # public page shares: no site renders a document for a visitor. Plain text as the route's other client errors (JAAQL's error body,
        # error_code 1028, to a request whose Accept names application/json), which an older BATON runtime's render reads quietly
        if is_the_anonymous_user:
            raise HttpStatusException(ERR__anonymous_route_refused % ERR__anonymous_document, HTTPStatus.FORBIDDEN)
        # An object of the page's parameters or nothing, refused at once: the renderer failed on anything else three times with growing
        # pauses, holding every other render up for as long as 30 s
        if inputs.get(KEY__parameters) is not None and not isinstance(inputs[KEY__parameters], dict):
            raise HttpStatusException(ERR__document_parameters_not_an_object % _describe_rejected_value(inputs[KEY__parameters]),
                                      HTTPStatus.BAD_REQUEST)
        # The page is rendered in a session of the person who asks: their own, refreshed, or for a cloud procedure that runs for a person
        # (the box's key and X-JAAQL-Specify-User, which has no session to refresh) a new one of that person's account
        inputs[KEY__oauth_token] = self.session_for_the_box(account_id, box_acts_for, ip_address) if box_acts_for else \
            self.refresh_auth_token(auth_token, ip_address)
        inputs[KEY__requested_by] = account_id
        if inputs[KEY__parameters] is not None:
            inputs[KEY__parameters] = json.dumps(inputs[KEY__parameters])
        return execute_supplied_statement_singleton(self.jaaql_lookup_connection, QUERY__ins_rendered_document, inputs,
                                                    encryption_key=self.get_db_crypt_key(), encrypt_parameters=[KEY__parameters, KEY__oauth_token],
                                                    as_objects=True)

    def session_for_the_box(self, account_id: str, username: str, ip_address: str) -> str:
        """
        A session token of the account the box's own process acts for (the super bypass key with X-JAAQL-Specify-User: a cloud procedure
        that runs for a person), in which JAAQL's browser renders a document or an e-mail's attachment for it, as a person's own refreshed
        token is for a person's request. Only the box holds that key, and with it acts as that account on every route already; the token is
        kept encrypted in the document's row and given to that one render, and lasts as long as any token (token_expiry_ms)
        """
        account = fetch_account_from_id(self.jaaql_lookup_connection, account_id, singleton_code=HTTPStatus.UNAUTHORIZED)
        if username == USERNAME__anonymous:
            raise HttpStatusException(ERR__anonymous_route_refused % ERR__anonymous_document, HTTPStatus.FORBIDDEN)
        encrypted_salted_ip_address = jaaql__encrypt(ip_address, self.get_db_crypt_key(), self.get_repeatable_salt(account[KG__account__id]))
        address = execute_supplied_statement_singleton(self.jaaql_lookup_connection, QUERY___add_or_update_validated_ip_address,
                                                       {KG__validated_ip_address__account: account[KG__account__id],
                                                        KG__validated_ip_address__encrypted_salted_ip_address: encrypted_salted_ip_address},
                                                       as_objects=True)[KG__validated_ip_address__uuid]
        return crypt_utils.jwt_encode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), {
            KEY__account_id: str(account[KG__account__id]),
            KEY__username: username,
            KEY__password: None if account[KG__account__api_key] is None else str(account[KG__account__api_key]),
            KEY__ip_address: ip_address,
            KEY__ip_id: str(address),
            KEY__created: datetime.now().isoformat(),
            KEY__is_the_anonymous_user: False,
            KEY__remember_me: False,
            **ended_sessions.new_session()
        }, JWT_PURPOSE__oauth, expiry_ms=self.token_expiry_ms)

    def send_email(self, is_the_anonymous_user: bool, account_id: str, inputs: dict, username: str, auth_token: str, ip_address: str = None,
                   box_acts_for: str = None):
        if is_the_anonymous_user:
            # A template of the application whose queries.json is loaded, whichever the request names: its anonymous templates' data views
            # are what the anonymous account's role may read (JAAQLModel.apply_public_frames)
            self._hold_anonymous_to_the_application(inputs)
        app = application__select(self.jaaql_lookup_connection, inputs[KEY__application])

        try:
            fetched_template = email_template__select(self.jaaql_lookup_connection, inputs[KEY__application], inputs[KEY__template])
        except HttpSingletonStatusException:
            if is_the_anonymous_user:
                # As for a template that may not be sent anonymously: the answer tells a visitor nothing of which templates exist
                raise HttpStatusException(ERR__template_not_anonymous)
            raise
        if is_the_anonymous_user and not fetched_template[KG__email_template__can_be_sent_anonymously]:
            raise HttpStatusException(ERR__template_not_anonymous)

        if fetched_template[KG__email_template__fixed_address]:
            username = fetched_template[KG__email_template__fixed_address]
        elif not is_the_anonymous_user:
            # The signed-in person: their account's e-mail address, or its username where it has none (an account a deploy federated, whose
            # username is the address), as /signed-in-account names them. The token's username is the identity server's user id for a person
            # who signed in through it (until 5.3.41 the mail went "To: <that id>", nowhere); an account without either keeps it, as before
            account = account__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), account_id)
            username = account[KG__account__email] or account[KG__account__username] or username
        if inputs.get(KEY__parameters) is None:
            inputs[KEY__parameters] = {}
        if not isinstance(inputs[KEY__parameters], dict):
            raise HttpStatusException(ERR__email_parameters_not_an_object % _describe_rejected_value(inputs[KEY__parameters]),
                                      HTTPStatus.BAD_REQUEST)

        # [25/10/23] The below code is disabled as send email allows only for sending to the current email
        # Anonymous email templates must be sent to the domain recipient
        # if fetched_template[KG__email_template__can_be_sent_anonymously]:
        #     if not fetched_template[KG__email_template__dispatcher_domain_recipient]:
        #         raise HttpStatusException("Must specify dispatcher domain recipient if sending anonymous emails!")

        # recipient = fetched_template[KG__email_template__dispatcher_domain_recipient].split("@")[0]
        # domain = email_dispatcher__select(self.jaaql_lookup_connection, self.get_db_crypt_key(), inputs[KEY__application],
        #                                   fetched_template[KG__email_template__dispatcher])[KG__email_dispatcher__username].split("@")[1]
        # recipient = recipient + "@" + domain

        submit_data = {
            KEY__application: inputs[KG__security_event__application],
            KEY__parameters: inputs[KEY__parameters],
            KEY__schema: fetched_template[KG__email_template__validation_schema]
        }

        data_relation = fetched_template[KG__email_template__data_view]
        if re.match(REGEX__dmbs_object_name, data_relation) is None:
            raise HttpStatusException("Unsafe " + KG__email_template__data_view + " specified for email template")
        safe_parameters = []
        for key, val in inputs[KEY__parameters].items():
            if re.match(REGEX__dmbs_object_name, key) is None:
                raise HttpStatusException("Unsafe parameter specified for email template")
            safe_parameters.append(f'{key} = :{key}')  # Ignore pycharm PEP issue
        where_clause = " AND ".join(safe_parameters)
        if len(where_clause) != 0:
            where_clause = " WHERE " + where_clause
        submit_data[KEY_query] = f'SELECT * FROM {data_relation}{where_clause}'  # Ignore pycharm PEP issue
        # We now get the data that can be shown in the email
        email_replacement_data = submit(self.vault, self.config, self.get_db_crypt_key(), self.jaaql_lookup_connection,
                                        submit_data, account_id, None, self.cached_canned_query_service,
                                        as_objects=True, singleton=True,
                                        slow_query_label=slow_queries.Label("email", str(inputs[KEY__application]) + "." + str(inputs[KEY__template])),
                                        client_sql=True)

        # Inject the JAAQL system email params so templates can deep-link back to
        # the app via {{JAAQL__APP_URL}} (and {{JAAQL__APP_NAME}} / {{JAAQL__EMAIL_ADDRESS}}).
        # The replacement set was otherwise the data-view row only, so these tokens
        # went unresolved on every send path (e.g. cloud-proc alert mail).
        email_replacement_data[EMAIL_PARAM__app_url] = self.replace_default_app_url(app[KG__application__base_url])
        email_replacement_data[EMAIL_PARAM__app_name] = app[KG__application__name]
        email_replacement_data[EMAIL_PARAM__email_address] = username

        document_templates = fetch_document_templates_for_email_template(self.jaaql_lookup_connection, inputs[KEY__application],
                                                                         inputs[KEY__template])
        attachments = [
            EmailAttachment(
                template[KG__document_template__name], template[KG__document_template__application], inputs[KEY__parameters],
                template[KG__document_template__email_template]
            )
            for template in document_templates
        ]

        attachment_base_url = ""
        if self.is_container:
            attachment_base_url = app[KG__application__base_url]
        if attachments and box_acts_for:
            # As for a document (render_document): a cloud procedure's request has no session of the person's
            auth_token = self.session_for_the_box(account_id, box_acts_for, ip_address)

        # Not for the anonymous account, which every visitor of a public page holds: it is answered as soon as the e-mail service has the
        # message, as before 5.3.41, so that a visitor neither holds a worker for the wait nor reads the mail server's answers
        await_delivery = inputs.get(KEY__await_delivery) is True and not is_the_anonymous_user
        delivery = self.email_manager.construct_and_send_email(app[KG__application__templates_source],
                                                               fetched_template[KG__email_template__dispatcher], fetched_template,
                                                               username, email_replacement_data,
                                                               attachments=attachments, attachment_access_token=auth_token,
                                                               attachment_base_url=attachment_base_url,
                                                               await_delivery=await_delivery)
        # Told to the caller who waits for it (await_delivery), and never reported to Sentinel: it is the mail server's answer, and a
        # Sentinel that mails its alerts would report its own failing mail to itself
        if await_delivery and delivery.get(KEY__delivery_state) == STATE__failed:
            raise client_fault(EmailNotDelivered(delivery.get(KEY__delivery_reason)))
        if await_delivery and delivery.get(KEY__delivery_state) == STATE__maybe_sent:
            raise client_fault(EmailMayHaveBeenSent(delivery.get(KEY__delivery_reason)))
        if await_delivery and delivery.get(KEY__delivery_state) != STATE__delivered:
            raise client_fault(EmailStillQueued(SECONDS__await_delivery))

    from typing import Any, Dict

    def _kc_get_token(self, timeout=identity_provider.TIMEOUT__admin) -> str:
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_client_id = os.environ.get("KEYCLOAK_REALM_ADMIN_ID", "admin")
        kc_client_secret = self.vault.get_obj(VAULT_KEY__keycloak_realm_admin_secret) \
            if self.vault.has_obj(VAULT_KEY__keycloak_realm_admin_secret) \
            else os.environ.get("KEYCLOAK_REALM_ADMIN_SECRET", "admin")
        resp = identity_provider.sent(requests.post,
            f"{kc_base}/realms/master/protocol/openid-connect/token",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            data={
                "grant_type": "client_credentials",
                "client_id": kc_client_id,
                "client_secret": kc_client_secret,
            },
            timeout=timeout,
        )
        if identity_provider.is_server_error(resp):
            # As every other call that cannot go on (503, error_code 1034): raise_for_status made it a 500 (/resend-verify-email on a 502)
            raise identity_provider.answered_with_server_error(resp)
        resp.raise_for_status()
        return resp.json()["access_token"]

    def _kc_find_user_id_by_username(self, access_token: str, username: str) -> str | None:
        user = self._kc_find_user_by_username(access_token, username)
        return user.get("id") if user else None

    def _kc_find_user_by_username(self, access_token: str, username: str) -> dict | None:
        # The Keycloak user (its UserRepresentation) whose username is exactly this one
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.get,
            f"{kc_base}/admin/realms/{kc_realm}/users",
            headers={"Authorization": f"Bearer {access_token}"},
            params={"username": username, "exact": "true"},
            timeout=identity_provider.TIMEOUT__admin,
        )
        if identity_provider.is_server_error(r):
            raise identity_provider.answered_with_server_error(r)
        r.raise_for_status()
        # Keycloak keeps a username in lower case and finds it in any case: until 5.3.41 an address in another case than Keycloak's was taken
        # for one without a user (a public sign-up then ran the site's gate procedure for an existing person's address)
        for u in r.json() or []:
            if isinstance(u.get("username"), str) and isinstance(username, str) and u["username"].lower() == username.lower():
                return u
        return None

    def _kc_send_verify_email(self, access_token: str, user_id: str) -> None:
        """
        Has Keycloak send the user its verification mail (send-verify-email). Returns when Keycloak answers 2xx. Raises
        VerificationEmailRefused when it answers with an error and the user now has the e-mail guard's required action
        (the mail service refused the address), VerificationEmailNotSent when it answers with any other error, and what
        requests raises when Keycloak cannot be reached
        """
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.put,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/send-verify-email",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=identity_provider.TIMEOUT__admin_mail,
        )
        if 200 <= r.status_code < 300:
            return
        refused = KEYCLOAK__email_delivery_required_action in self._kc_required_actions(access_token, user_id)
        # The status and Keycloak's own errorMessage (Failed to send verify email, User email missing, User is disabled), never an
        # address, nor the user's id, which is the subject id of the user's logins
        print(f"Warning: Keycloak did not send a verification email: it answered {r.status_code}"
              f"{_keycloak_error_message(r)}" + (", and the mail service refused the address (the user is asked for another at their "
                                                "next sign-in)" if refused else ""))
        raise VerificationEmailRefused() if refused else VerificationEmailNotSent()

    def _kc_required_actions(self, access_token: str, user_id: str) -> list:
        # The user's required actions, or none when Keycloak does not say
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        try:
            r = identity_provider.sent(requests.get,
                f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=identity_provider.TIMEOUT__admin,
            )
            r.raise_for_status()
            actions = r.json().get("requiredActions")
            return actions if isinstance(actions, list) else []
        except Exception as e:
            print(f"Warning: could not read the required actions of the Keycloak user: {_keycloak_failure_description(e)}")
            return []

    def _send_new_account_verification_email(self, email: str):
        """
        Has Keycloak send a new account's verification mail when it first signs in. Never fatal: the sign-in goes on whatever
        Keycloak answers, and the app's Resend button (/resend-verify-email) reports a failure to the user. The log never names
        the address, nor the Keycloak user id, which is the subject id of the user's logins: a requests error's text holds the
        URL it failed on, and the user lookup's query string is the address
        """
        try:
            kc_token = self._kc_get_token()
            kc_user_id = self._kc_find_user_id_by_username(kc_token, email)
            if kc_user_id:
                # Counted towards the resend limits, so the Resend button pressed straight after it sends no second mail
                verify_email_resends.record(kc_user_id)
                self._send_counted_verify_email(kc_token, kc_user_id)
                print("Verification email sent to the new account's Keycloak user")
            else:
                print("Warning: no Keycloak user has the new account's address as its username, no verification email sent")
        except Exception as e:
            print(f"Warning: the verification email of a new account was not sent: {_keycloak_failure_description(e)}")

    def _send_counted_verify_email(self, access_token: str, user_id: str) -> None:
        # _kc_send_verify_email for a send verify_email_resends has counted, which then learns what Keycloak answered
        try:
            self._kc_send_verify_email(access_token, user_id)
        except VerificationEmailRefused:
            verify_email_resends.settle(user_id, verify_email_resends.OUTCOME__refused)
            raise
        except BaseException:
            verify_email_resends.settle(user_id, verify_email_resends.OUTCOME__not_sent)
            raise

    def resend_verification_email(self, email: str):
        """
        Resend a Keycloak verification email for the given email address. Returns when Keycloak sent it, and, sending nothing, for an
        empty address, one that is no Keycloak user's and one Keycloak has already verified: the route, which needs no login, cannot be
        used to mail an account that is verified. Raises VerificationEmailRefused (422, error_code 1025) or VerificationEmailNotSent
        (502, error_code 1026) when Keycloak did not send it (_kc_send_verify_email).

        An account is sent at most one mail every RESEND_VERIFY_EMAIL_COOLDOWN_SECONDS and RESEND_VERIFY_EMAIL_MAX_PER_HOUR an hour, per
        gunicorn worker (jaaql/utilities/verify_email_resends.py). A resend inside those limits sends nothing and is answered as the
        account's last send was, without a second Sentinel report for a send that was not sent.

        What the answer shows: while sends succeed, an address with an unverified account answers 200 as an unknown or verified one does.
        A failed send (422, 502) does show that the address has an unverified account, which is accepted so that the user is told; and a
        send that goes takes as long as Keycloak's SMTP transaction, which the other answers do not, so the time of the answer can show it
        too. The limits leave one such sample per account per cooldown
        """
        if not email or not email.strip():
            return  # Silently ignore empty email to avoid information disclosure
        kc_token = self._kc_get_token()
        kc_user = self._kc_find_user_by_username(kc_token, email)
        if not kc_user or not kc_user.get("id"):
            return  # Silently ignore unknown emails to avoid user enumeration
        if kc_user.get("emailVerified") is True:
            return  # Nothing to verify, answered as a sent mail
        user_id = kc_user["id"]
        last = verify_email_resends.claim(user_id)
        if last is not None:
            print(f"Verification email not sent again within the resend limits, answered as its last send: {last}")
            if last == verify_email_resends.OUTCOME__refused:
                raise VerificationEmailRefused()
            if last == verify_email_resends.OUTCOME__not_sent:
                # Reported to Sentinel with the send it repeats
                raise client_fault(VerificationEmailNotSent())
            return
        self._send_counted_verify_email(kc_token, user_id)

    def _kc_delete_all_credentials(self, access_token: str, user_id: str) -> None:
        # Every credential, whatever its type: the password and every second factor (otp, recovery-authn-codes, webauthn,
        # webauthn-passwordless in Keycloak 26.6, and any type added later), so a reset leaves nothing a lost phone or a stolen
        # password could still use. Group membership and other required actions are not credentials and stay as they are
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        creds = identity_provider.sent(requests.get,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/credentials",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=identity_provider.TIMEOUT__admin,
        )
        creds.raise_for_status()
        for c in creds.json():
            cid = c.get("id")
            if not cid:
                continue
            d = identity_provider.sent(requests.delete,
                f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/credentials/{cid}",
                headers={"Authorization": f"Bearer {access_token}"},
                timeout=identity_provider.TIMEOUT__admin,
            )
            if d.status_code != HTTPStatus.NO_CONTENT:
                d.raise_for_status()

    def _kc_logout_user(self, access_token: str, user_id: str) -> None:
        # Ends every Keycloak session of the user. Deleting credentials and resetting the password never touch sessions, and every
        # browser flow starts with the SSO cookie, so without this a browser still holding the cookie would log in without a password
        # or a factor, set its own new password and enrol its own factor
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.post,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/logout",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=identity_provider.TIMEOUT__admin,
        )
        if r.status_code != HTTPStatus.NO_CONTENT:
            r.raise_for_status()

    def _kc_wipe_and_reset(self, access_token: str, user_id: str) -> str:
        """
        The reset that R, and C on a Keycloak user that already exists, apply: delete every credential, set a new 16-char alphanumeric
        TEMPORARY password (Keycloak asks for a new password at the next login, and a realm with login security has the user enrol a
        second factor again) and end the user's Keycloak sessions. Returns the temporary password
        """
        self._kc_delete_all_credentials(access_token, user_id)
        temp_pw = self._gen_alnum_16()
        self._kc_set_temp_password(access_token, user_id, temp_pw)
        self._kc_logout_user(access_token, user_id)
        return temp_pw

    def _end_jaaql_sessions(self, application: str, kc_user_id: str, email: str) -> None:
        """
        Ends the JAAQL sessions of the person behind the Keycloak user kc_user_id (username email) by deleting the validated_ip_address
        rows of their JAAQL account(s): a refresh needs one (get_auth_token, is_refresh), so the next refresh is refused and an open app
        session ends when its token expires (token_expiry_ms). The accounts are found from the Keycloak user, never from a caller
        parameter: by sub, with the provider and tenant of the registry of the application's default database (federated accounts,
        most of which have no username), and by username = the email (accounts seeded with a password). Either may not exist
        """
        account_ids = []

        application_rec = application__select(self.jaaql_lookup_connection, application)
        default_schema = application_schema__select(self.jaaql_lookup_connection, application, application_rec[KG__application__default_schema])
        database = default_schema[KG__application_schema__database]
        registries = database_user_registry__select_all(self.jaaql_lookup_connection, self.get_db_crypt_key())
        registry = next((r for r in registries if r[KG__database_user_registry__database] == database), None)

        if registry is not None:
            try:
                account_ids.append(fetch_account_from_sub(self.jaaql_lookup_connection, self.get_db_crypt_key(), self.get_vault_repeatable_salt(),
                                                          kc_user_id, registry[KG__database_user_registry__provider],
                                                          registry[KG__database_user_registry__tenant])[KG__account__id])
            except HttpSingletonStatusException:
                pass

        try:
            account_ids.append(fetch_account_from_username(self.jaaql_lookup_connection, email)[KG__account__id])
        except HttpSingletonStatusException:
            pass

        for account_id in dict.fromkeys(account_ids):
            execute_supplied_statement(self.jaaql_lookup_connection, "DELETE FROM validated_ip_address WHERE account = :account",
                                       {KG__validated_ip_address__account: account_id})

    def _kc_set_temp_password(self, access_token: str, user_id: str, temp_pw: str) -> None:
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.put,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/reset-password",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={"type": "password", "value": temp_pw, "temporary": True},
            timeout=identity_provider.TIMEOUT__admin,
        )
        r.raise_for_status()

    def _kc_create_user_if_missing(self, access_token: str, username: str) -> str:
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        uid = self._kc_find_user_id_by_username(access_token, username)
        if uid:
            return uid
        r = identity_provider.sent(requests.post,
            f"{kc_base}/admin/realms/{kc_realm}/users",
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Type": "application/json",
            },
            json={"username": username, "email": username, "enabled": True, "emailVerified": True},
            timeout=identity_provider.TIMEOUT__admin,
        )
        if r.status_code == HTTPStatus.CONFLICT.value:
            # Race with another creator: fetch id again
            uid = self._kc_find_user_id_by_username(access_token, username)
            if not uid:
                r.raise_for_status()
            return uid
        r.raise_for_status()
        loc = r.headers.get("Location", "").rstrip("/")
        return loc.split("/")[-1] if loc else self._kc_find_user_id_by_username(access_token, username)

    def _gen_alnum_16(self) -> str:
        alnum = string.ascii_letters + string.digits
        return "".join(secrets.choice(alnum) for _ in range(16))

    def _gate_run_singleton(self, inputs: dict, account_id: str, security_event: dict) -> Any:
        # Fetch configured procedure
        proc_name = security_event[KG__security_event__database_procedure]
        if re.fullmatch(REGEX__dmbs_procedure_name, proc_name) is None:
            raise HttpStatusException(
                "Unsafe " + KG__security_event__database_procedure + " specified for security event"
            )

        # Validate parameter keys
        params = inputs[KEY__parameters]
        explicit_types = inputs.get("explicit_types", {})
        for k in params.keys():
            if re.fullmatch(REGEX__dmbs_object_name, k) is None:
                raise HttpStatusException("Unsafe parameter specified for database procedure")

        # Build SELECT * FROM proc(arg => :arg::<type>, ...)
        introduced = False
        query = f"SELECT * FROM \"{proc_name}\"("
        for k in params.keys():
            explicit_type = _explicit_type(explicit_types, k)
            v = params[k]

            if introduced:
                query += ","

            if explicit_type and v is not None and explicit_type[0] != "_":
                query += f"\n\t{k} => :{k}::{explicit_type}"
            else:
                query += f"\n\t{k} => :{k}"

            introduced = True

        query += "\n)" if introduced else "()"

        submit_data = {
            KEY__application: inputs[KG__security_event__application],
            KEY__parameters: params,
            KEY_query: query,
        }

        # Must return exactly one row (singleton=True enforces this)
        return submit(
            self.vault,
            self.config,
            self.get_db_crypt_key(),
            self.jaaql_lookup_connection,
            submit_data,
            account_id,
            None,
            self.cached_canned_query_service,
            as_objects=True,
            singleton=True,
            slow_query_label=slow_queries.Label("security-event", proc_name),
            client_sql=True,
        )

    def hold_anonymous_to_a_public_sign_up(self, inputs: dict):
        # The anonymous account starts only a sign-up (a create, C) a public frame starts, as queries.json names it with its type, and only in
        # the application whose queries.json is loaded, whichever the request names: never a reset (R), which answers with the account's new
        # password, nor a delete (D), nor anything a manifest without types names (BATON 1.20.48)
        if inputs.get(KG__security_event__type) != SECURITY_EVENT__anonymous_type:
            raise anonymous_refused(ERR__anonymous_route_refused % ("start a security event of type %s, only a sign-up (C)" %
                                                                    _describe_rejected_value(inputs.get(KG__security_event__type))))
        if (inputs.get(KG__security_event__name), SECURITY_EVENT__anonymous_type) not in self.public_frames().security_events:
            raise anonymous_refused(ERR__anonymous_event_refused % _describe_rejected_value(inputs.get(KG__security_event__name)))
        self._hold_anonymous_to_the_application(inputs)

    def _kc_create_new_user(self, access_token: str, username: str) -> str | None:
        # A Keycloak user for an address that has none, with no password and its address not yet verified; None when one exists already
        # (also one made meanwhile), which is then left as it is
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.post,
            f"{kc_base}/admin/realms/{kc_realm}/users",
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json={"username": username, "email": username, "enabled": True, "emailVerified": False},
            timeout=identity_provider.TIMEOUT__admin,
        )
        if r.status_code == HTTPStatus.CONFLICT.value:
            return None
        r.raise_for_status()
        loc = r.headers.get("Location", "").rstrip("/")
        return loc.split("/")[-1] if loc else self._kc_find_user_id_by_username(access_token, username)

    def _kc_send_set_password_email(self, access_token: str, user_id: str) -> None:
        # Keycloak mails the address a link through which its owner verifies it and sets their own password (execute-actions-email)
        kc_base = os.environ.get("KEYCLOAK_URL", "http://localhost:8080").rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        r = identity_provider.sent(requests.put,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}/execute-actions-email",
            headers={"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"},
            json=KEYCLOAK__sign_up_actions,
            timeout=identity_provider.TIMEOUT__admin_mail,
        )
        if 200 <= r.status_code < 300:
            return
        print(f"Warning: Keycloak did not send a new account's set-password email: it answered {r.status_code}{_keycloak_error_message(r)}")
        raise VerificationEmailNotSent()

    def security_event__sign_up(self, inputs: dict, account_id: str, security_event: dict) -> Dict[str, Any]:
        """
        A sign-up a public frame starts, for the anonymous account (hold_anonymous_to_a_public_sign_up has checked it), answered at once and
        done after the answer (_sign_up_for_the_address): the answer is the same, as fast and with the same status for every address, new or
        with an account, whatever the identity server or the site's gate procedure then does, and holds no password, no subject and no
        account. Until 5.3.41 the work came first, so that an address with an account answered in 0.04 s and a new one in 0.5 s, or 502 when
        the mail failed. At most SIGN_UPS__waiting_most wait in a worker: past them every sign-up is answered 503 alike, whatever its address
        """
        if not isinstance(inputs.get("email"), str) or not inputs["email"].strip():
            raise HttpStatusException(ERR__sign_up_address, HTTPStatus.BAD_REQUEST)
        with _sign_ups_lock:
            if _sign_ups_waiting[0] >= SIGN_UPS__waiting_most:
                raise client_fault(HttpStatusException(ERR__sign_ups_busy, HTTPStatus.SERVICE_UNAVAILABLE))
            _sign_ups_waiting[0] += 1
        self._after_the_answer(lambda: self._sign_up_after_the_answer(dict(inputs), account_id, security_event))
        return dict(ANSWER__sign_up)

    def _after_the_answer(self, work):
        threading.Thread(target=work, daemon=True).start()

    def _sign_up_after_the_answer(self, inputs: dict, account_id: str, security_event: dict):
        # In a scope that holds the request's inputs, so that a report hides their values as the request's own would, and reported by the
        # request's rule: the gate procedure refusing the sign-up is the visitor's, as when it ran before the answer (up to 5.3.40), never a
        # server error
        with slow_queries.background(BACKGROUND__sign_up):
            slow_queries.note_caller(account_id, False)
            slow_queries.note_application(inputs)
            try:
                self._sign_up_for_the_address(inputs, account_id, security_event)
            except Exception as ex:
                # Never the address, nor what Keycloak or the gate procedure said of it
                print("A public sign-up was not completed: " + _keycloak_failure_description(ex))
                server_errors.request_failed(ex, ROUTE__security_event, True, "200, before the sign-up was done")
            finally:
                with _sign_ups_lock:
                    _sign_ups_waiting[0] -= 1

    def _sign_up_for_the_address(self, inputs: dict, account_id: str, security_event: dict):
        """
        For an address that has no Keycloak user, in any letter case, the gate procedure runs as the anonymous account (one row), a Keycloak
        user is made with no password and its address unverified, the JAAQL account as a create (C) makes one, and Keycloak mails the address
        a link to verify it and set a password of the owner's own choosing. For an address that has a Keycloak user nothing runs and nothing
        changes on that user
        """
        username = inputs["email"]  # username == email
        access_token = self._kc_get_token()
        if not self._kc_find_user_id_by_username(access_token, username):
            self._gate_run_singleton(inputs, account_id, security_event)
            user_id = self._kc_create_new_user(access_token, username)
            if user_id:
                try:
                    _ = fetch_account_from_username(self.jaaql_lookup_connection, username)
                    should_create_user = False
                except HttpSingletonStatusException:
                    should_create_user = True
                self._create_jaaql_account_for_keycloak_user(security_event, user_id, username, should_create_user)
                self._kc_send_set_password_email(access_token, user_id)

    def security_event__reset_user_password(
            self,
            inputs: dict,
            account_id: str,
            security_event: dict,
            is_the_anonymous_user: bool = False
    ) -> Dict[str, Any]:
        """
        Gate via DB procedure (must return exactly one row), then:
        - remove every credential of the Keycloak user (password and every second factor),
        - set a new 16-char alphanumeric TEMPORARY password,
        - end the user's Keycloak sessions,
        - end the user's JAAQL sessions,
        - return { temporary_password, response, subject }.
        """
        if is_the_anonymous_user:
            # Never, whatever queries.json says: the answer holds the account's new password (hold_anonymous_to_a_public_sign_up)
            raise anonymous_refused(ERR__anonymous_route_refused % "start a reset")
        # 1) Gate (throws if fails)
        response_obj = self._gate_run_singleton(inputs, account_id, security_event)

        # 2) Keycloak ops
        username = inputs["email"]  # username == email
        access_token = self._kc_get_token()
        user_id = self._kc_find_user_id_by_username(access_token, username)
        if not user_id:
            # If you want to enforce existence only, raise; otherwise create:
            user_id = self._kc_create_user_if_missing(access_token, username)

        temp_pw = self._kc_wipe_and_reset(access_token, user_id)

        # 3) JAAQL sessions, after the Keycloak logout so that no new session can be started from the old login in between
        self._end_jaaql_sessions(security_event[KG__security_event__application], user_id, username)

        return {
            "temporary_password": temp_pw,
            "response": response_obj,
            "subject": user_id
        }

    def security_event__delete_user(
            self,
            inputs: dict,
            account_id: str,
            security_event: dict,
            is_the_anonymous_user: bool = False
    ) -> Dict[str, Any]:
        """
        Gate via DB procedure (must return exactly one row), then:
        - deactivate federation entries for the account,
        - end the JAAQL sessions of the Keycloak user's account(s),
        - delete the Keycloak user (which ends its Keycloak sessions).
        Returns { response } (the singleton row from the gate).
        """
        if is_the_anonymous_user:
            # Never, whatever queries.json says (hold_anonymous_to_a_public_sign_up)
            raise anonymous_refused(ERR__anonymous_route_refused % "start a delete")
        # 1) Gate (throws if fails)
        response_obj = self._gate_run_singleton(inputs, account_id, security_event)

        username = inputs["email"]  # username == email

        # 2) Deactivate all federation entries for this account
        application = security_event[KG__security_event__application]
        default_schema = application_schema__select(self.jaaql_lookup_connection, application, "default")
        database = default_schema[KG__application_schema__database]

        target_account_id = inputs[KEY__parameters].get("account_id")
        if target_account_id:
            app_connection = create_interface_for_db(self.vault, self.config, "jaaql", database)
            try:
                execute_supplied_statement(
                    app_connection,
                    "UPDATE federation.federated_user SET is_active = false "
                    "WHERE account_id = :account_id",
                    {"account_id": target_account_id}
                )
            finally:
                app_connection.close()

        # 3) Keycloak delete
        access_token = self._kc_get_token()
        user_id = self._kc_find_user_id_by_username(access_token, username)
        if not user_id:
            raise HttpStatusException("Keycloak user not found for delete")

        # Before the delete: an open app session would otherwise go on refreshing after the user is gone, and should this fail, the
        # Keycloak user still exists, so the D can be sent again (once the user is deleted, D answers "not found" before it gets here)
        self._end_jaaql_sessions(application, user_id, username)

        kc_base = os.environ["KEYCLOAK_URL"].rstrip("/")
        kc_realm = os.environ["KEYCLOAK_REALM"]
        d = identity_provider.sent(requests.delete,
            f"{kc_base}/admin/realms/{kc_realm}/users/{user_id}",
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=identity_provider.TIMEOUT__admin,
        )
        if d.status_code not in (HTTPStatus.NO_CONTENT,):
            d.raise_for_status()

        return response_obj

    def security_event__create_user(
            self,
            inputs: dict,
            account_id: str,
            security_event: dict,
            is_the_anonymous_user: bool = False
    ) -> Dict[str, Any]:
        """
        Executes the configured database function for the security event (must return exactly 1 row),
        then ensures a Keycloak user exists for inputs["email"] with a newly-set TEMPORARY password,
        and creates a JAAQL account (postgres role) so the account_id is available immediately, unless the Keycloak user already has
        one, which is then returned.
        When the Keycloak user already existed, C is a reset exactly as R is: every credential (the password
        and every second factor) is removed before the temporary password is set, and the user's Keycloak
        and JAAQL sessions are ended.

        Returns:
            {
                "temporary_password": "<16-char alphanumeric>",
                "response": <single row/object from the DB function>,
                "subject": "<keycloak user id>",
                "account_id": "<postgres role name>"
            }
        Raises:
            - Any exception from the submit() call (bubbles up).
            - HTTP errors from Keycloak (bubbles up).
        """

        if is_the_anonymous_user:
            # A public sign-up: never a reset of a user that exists, and never a password in the answer
            return self.security_event__sign_up(inputs, account_id, security_event)
        # 1) Gate: run the configured DB procedure and require exactly one row
        response_obj = self._gate_run_singleton(inputs, account_id, security_event)

        # 2) Keycloak ops
        username = inputs["email"]  # username == email
        access_token = self._kc_get_token()

        # Looked up before anything is created: a Keycloak user that already exists is reset, a new one is only given a password
        existing_user_id = self._kc_find_user_id_by_username(access_token, username)

        # Policy: if exactly one local account row with this username -> no new JAAQL account; if 0 or >1 -> create one (step 3)
        should_create_user = False
        try:
            _ = fetch_account_from_username(self.jaaql_lookup_connection, username)
            should_create_user = False
        except HttpSingletonStatusException:
            should_create_user = True

        if existing_user_id:
            user_id = existing_user_id

            # Remove every credential, set a new 16-char alphanumeric temporary password and end the Keycloak sessions, as R does
            temp_pw = self._kc_wipe_and_reset(access_token, user_id)

            # Before the account creation below, so that its failing cannot leave the user's JAAQL sessions alive
            self._end_jaaql_sessions(security_event[KG__security_event__application], user_id, username)
        else:
            # No Keycloak user yet (whether or not a local account exists) -> create it
            user_id = self._kc_create_user_if_missing(access_token, username)

            # Set a new 16-char alphanumeric temporary password
            temp_pw = self._gen_alnum_16()
            self._kc_set_temp_password(access_token, user_id, temp_pw)

        # 3) Create JAAQL account (postgres role) if it doesn't exist yet
        new_account_id = self._create_jaaql_account_for_keycloak_user(security_event, user_id, username, should_create_user)

        return {
            "temporary_password": temp_pw,
            "response": response_obj,
            "subject": user_id,
            "account_id": new_account_id
        }

    def _create_jaaql_account_for_keycloak_user(self, security_event: dict, user_id: str, username: str, should_create_user: bool):
        # The JAAQL account (postgres role) of a Keycloak user a create (C) made, and its federation rows in the application's default
        # database, unless the address has a JAAQL account already
        new_account_id = None
        if should_create_user:
            application = security_event[KG__security_event__application]
            default_schema = application_schema__select(self.jaaql_lookup_connection, application, "default")
            database = default_schema[KG__application_schema__database]

            registries = database_user_registry__select_all(self.jaaql_lookup_connection, self.get_db_crypt_key())
            registry = next((r for r in registries
                             if r[KG__database_user_registry__database] == database), None)

            if registry:
                provider = registry[KG__database_user_registry__provider]
                tenant = registry[KG__database_user_registry__tenant]
                # The Keycloak user may already have an account without a username (every account a federated login or an earlier C
                # made): that account is the user's, so it is used, where creating another failed on the unique (sub, provider, tenant)
                # after the reset above, and the admin never saw the temporary password
                try:
                    new_account_id = fetch_account_from_sub(self.jaaql_lookup_connection, self.get_db_crypt_key(), self.get_vault_repeatable_salt(),
                                                            user_id, provider, tenant)[KG__account__id]
                except HttpSingletonStatusException:
                    new_account_id = self.create_account_with_potential_api_key(
                        self.jaaql_lookup_connection,
                        sub=user_id, provider=provider, tenant=tenant,
                        email=username, registered=False
                    )

                # 4) Insert into federation.federated_user on the app database
                encrypted_email = jaaql__encrypt(
                    username, self.get_db_crypt_key(),
                    self.get_repeatable_salt()
                )
                app_connection = create_interface_for_db(self.vault, self.config, "jaaql", database)
                try:
                    execute_supplied_statement(
                        app_connection,
                        "INSERT INTO federation.account (account_id) VALUES (:account_id) "
                        "ON CONFLICT (account_id) DO NOTHING",
                        {"account_id": new_account_id}
                    )
                    execute_supplied_statement(
                        app_connection,
                        "INSERT INTO federation.federated_user (account_id, sub, tenant, provider, encrypted_email) "
                        "VALUES (:account_id, :sub, :tenant, :provider, :encrypted_email) "
                        "ON CONFLICT (tenant, provider, sub) DO NOTHING",
                        {
                            "account_id": new_account_id,
                            "sub": user_id,
                            "tenant": tenant,
                            "provider": provider,
                            "encrypted_email": encrypted_email
                        }
                    )
                finally:
                    app_connection.close()

                # Link the freshly-created app user (the person row created by the gate procedure
                # above) to this account now, instead of waiting for a first login that will never
                # trigger federation (the account already exists by then). Best-effort: do not fail
                # user creation if the federation procedure errors.
                try:
                    self._run_federation_procedure(registry, application, "default",
                                                   new_account_id, provider, tenant,
                                                   username, user_id, {"email": username})
                except Exception as e:
                    print("Federation procedure (admin create user) skipped: " + slow_queries.loggable(e))

        return new_account_id

    def handle_procedure(self, http_inputs: dict, is_the_anonymous_user: bool, auth_token: str, username: str, ip_address: str, account_id: str,
                         response: JAAQLResponse):
        if is_the_anonymous_user:
            # A procedure of the application whose queries.json is loaded, whichever the request names, and one answer for a procedure that
            # does not exist, a private one and one of another kind, so that a visitor learns nothing of which exist
            self._hold_anonymous_to_the_application(http_inputs)
            try:
                rpc = remote_procedure__select(self.jaaql_lookup_connection, http_inputs[KG__remote_procedure__application],
                                               http_inputs[KG__remote_procedure__name])
            except HttpSingletonStatusException:
                raise HttpStatusException(ERR__remote_procedure_not_public)
            if rpc[KG__remote_procedure__access] != RPC_ACCESS__public:
                raise HttpStatusException(ERR__remote_procedure_not_public)
        else:
            rpc = remote_procedure__select(self.jaaql_lookup_connection, http_inputs[KG__remote_procedure__application],
                                           http_inputs[KG__remote_procedure__name])

        args = http_inputs[KEY__args]
        if args is None:
            args = {}

        if rpc[KG__remote_procedure__access] not in [RPC_ACCESS__private, RPC_ACCESS__public]:
            raise HttpStatusException(f"Cannot call procedure with type '{rpc[KG__remote_procedure__access]}'")

        encoded_args = base64.b64encode(json.dumps(args).encode(ENCODING__utf)).decode(ENCODING__utf)
        encoded_access_token = base64.b64encode(auth_token.encode(ENCODING__utf)).decode(ENCODING__utf)
        encoded_username = base64.b64encode(username.encode(ENCODING__utf)).decode(ENCODING__utf)
        encoded_ip_address = base64.b64encode(ip_address.encode(ENCODING__utf)).decode(ENCODING__utf)
        encoded_account_id = base64.b64encode(account_id.encode(ENCODING__utf)).decode(ENCODING__utf)

        command = [rpc[KG__remote_procedure__command], encoded_args, encoded_access_token, encoded_username, encoded_ip_address, encoded_account_id]
        stdin, env = None, procedure_environment()
        if len(" ".join(command).encode(ENCODING__utf)) > PROCEDURE__max_command_bytes:
            # sh -c takes the whole command as one argument, which Linux allows at most 128 KiB (MAX_ARG_STRLEN), so args too large for it
            # failed to spawn (OSError, E2BIG) and were answered 500 as JAAQL's own server error. Such args go to the process's stdin instead,
            # with the webhook's marker in their place, and node, preloading jaaql/scripts/webhook_body.mjs through NODE_OPTIONS, puts them
            # back there as base64, where BATON's cloud runtime reads them (initialize, process.argv[2]). Args that fit stay where they were
            command[1] = WEBHOOK__body_on_stdin
            stdin = json.dumps(args)
            env[ENVIRON__node_options] = (env.get(ENVIRON__node_options, "") + " --import=" + WEBHOOK__body_preload_url).strip()
        command = " ".join(command)

        # A public procedure, which the anonymous user may call, runs in one of PUBLIC_PROCEDURE_MAX_RUNNING places per worker, a few more
        # waiting for one in the order they came; one that finds none is not started and is answered 503 with Retry-After. A private one,
        # which needs a login, is not bounded (jaaql/utilities/process_slots.py)
        slots = process_slots.PUBLIC_PROCEDURES if rpc[KG__remote_procedure__access] == RPC_ACCESS__public else None
        if slots is not None and not slots.claim(http_inputs[KG__remote_procedure__application], http_inputs[KG__remote_procedure__name]):
            answer_busy(response, ERR__public_procedure_busy)
            return None
        try:
            result = subprocess.run(command, input=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, shell=True, env=env)
        finally:
            if slots is not None:
                slots.release()

        try:
            res = json.loads(result.stdout)
            if os.environ.get(ENVIRON__procedure_debugging, "false").lower() == "true":
                print(result.stderr)
            if result.returncode == 0:
                return res
            elif "error_code" in res:
                raise JaaqlInterpretableHandledError.deserialize_from_json(res)
            else:
                raise Exception("Unrecognised error object")
        except JaaqlInterpretableHandledError as e:
            raise e
        except Exception:
            print_unread_output("Remote procedure", http_inputs[KG__remote_procedure__application], http_inputs[KG__remote_procedure__name],
                                result)
            if result.returncode != 0:
                raise server_errors.remote_procedure_crash(UnhandledRemoteProcedureError(), http_inputs[KG__remote_procedure__application],
                                                           http_inputs[KG__remote_procedure__name], result.returncode, result.stdout, result.stderr)

            traceback.print_exc()
            raise server_errors.remote_procedure_crash(HttpStatusException("Could not intepret remote procedure result", HTTPStatus.INTERNAL_SERVER_ERROR),
                                                       http_inputs[KG__remote_procedure__application], http_inputs[KG__remote_procedure__name],
                                                       result.returncode, result.stdout, result.stderr)

    def handle_webhook(self, application: str, name: str, body: bytes, headers: dict, args: dict,
                       response: JAAQLResponse, username: str | None):
        rpc = remote_procedure__select(self.jaaql_lookup_connection, application, name)
        if rpc[KG__remote_procedure__access] != RPC_ACCESS__webhook:
            raise HttpStatusException("Procedure type is not type webhook")

        encoded_headers = base64.b64encode(json.dumps(headers).encode(ENCODING__utf)).decode(ENCODING__utf)
        encoded_args = base64.b64encode(json.dumps(args).encode(ENCODING__utf)).decode(ENCODING__utf)

        # --- Build argv & cwd without using a shell ---
        base_cmd = rpc[KG__remote_procedure__command]  # e.g.
        # "cd /procs && node --import ./__imports__.js RemoteProcedures/webhook/document.proc.entrypoint.js"

        cwd = None
        m = re.match(r'^\s*cd\s+([^\s;]+)\s*&&\s*(.*)$', base_cmd)
        if m:
            cwd = m.group(1)
            base_cmd = m.group(2)

        argv = shlex.split(base_cmd)  # ["node","--import","./__imports__.js","RemoteProcedures/...entrypoint.js"]
        # The body goes to the process's stdin, never onto its command line, where Linux allows one argument at most 128 KiB (MAX_ARG_STRLEN):
        # base64-encoded there, a body over about 98,000 bytes failed to spawn (OSError, E2BIG) and was answered 500 as JAAQL's own server
        # error. The marker stands in the body's place, and node, preloading jaaql/scripts/webhook_body.mjs before the webhook's own modules,
        # puts the body back there as base64, so every BATON cloud runtime reads it as before. A body is bounded by the request size limit
        # instead: Flask's MAX_CONTENT_LENGTH (2 MiB), over which the route answers 413, and before it nginx's client_max_body_size
        if argv and os.path.basename(argv[0]) in NODE__executables:
            argv[1:1] = ["--import", WEBHOOK__body_preload_url]
        argv += [encoded_headers, encoded_args, WEBHOOK__body_on_stdin]
        if username is not None:
            argv += [username]  # consumed as webhook.dbms_user: the user the proc emulates via the bypass key

        # At most WEBHOOK_MAX_RUNNING webhook processes per worker, a few more waiting for a place in the order they came; a webhook that
        # finds none is not started and the answer is 503 with Retry-After, the webhook route's own answer and never a server error
        # (jaaql/utilities/process_slots.py)
        if not process_slots.WEBHOOKS.claim(application, name):
            answer_busy(response, ERR__webhook_busy)
            return

        # No shell; pass argv list. The output is read as UTF-8 text.
        # Webhooks are implicit system access on the BATON side, so they need the super bypass key
        try:
            result = subprocess.run(
                argv,
                cwd=cwd,  # None if no "cd … &&" in the command
                input=body,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                check=False,
                env=self.env_with_super_bypass_key()
            )
        finally:
            process_slots.WEBHOOKS.release()
        result.stdout = result.stdout.decode(ENCODING__utf, errors="replace")
        result.stderr = result.stderr.decode(ENCODING__utf, errors="replace")

        try:
            res = json.loads(result.stdout)
            if result.returncode == 0:
                response.response_code = res.get('statusCode', 200)
                response.raw_headers = res.get('headers', {}) or {}

                body_str = res.get('body', '')
                if res.get('isBase64Encoded'):
                    # be tolerant to padding/whitespace
                    import re as _re
                    s = _re.sub(r"\s+", "", body_str)
                    s += "=" * (-len(s) % 4)
                    response.raw_response = base64.b64decode(s)
                    response.is_binary = True
                else:
                    response.raw_response = body_str
                    response.is_binary = False
            elif isinstance(res, dict) and "error_code" in res:
                raise JaaqlInterpretableHandledError.deserialize_from_json(res)
            else:
                raise Exception("Unrecognised error object")
        except JaaqlInterpretableHandledError:
            raise
        except Exception:
            print_unread_output("Webhook procedure", application, name, result)
            if result.returncode != 0:
                raise server_errors.remote_procedure_crash(UnhandledRemoteProcedureError(), application, name, result.returncode, result.stdout,
                                                           result.stderr)
            traceback.print_exc()
            raise server_errors.remote_procedure_crash(HttpStatusException("Could not interpret webhook procedure result", HTTPStatus.INTERNAL_SERVER_ERROR),
                                                       application, name, result.returncode, result.stdout, result.stderr)

    def require_configuration_rights(self, connection: DBInterface, action: str):
        # The caller of a route that changes an application's configuration in database jaaql: the deploy (dba), jaaql or a superuser, never
        # a person or the anonymous account. Asked of the caller's own connection, as which the request runs; the change itself is then
        # written as the jaaql role, as registered may write none of JAAQL's tables (jaaql/scripts/secure_jaaql_rights.sql)
        if not execute_supplied_statement_singleton(connection, QUERY__may_configure, as_objects=True)["may_configure"]:
            raise client_fault(RequestForbidden(ERR__configuration_refused % action))

    def require_account_rights(self, connection: DBInterface):
        if not execute_supplied_statement_singleton(connection, QUERY__may_create_accounts, as_objects=True)["may_create"]:
            raise client_fault(RequestForbidden(ERR__accounts_refused))

    def set_procedures(self, inputs: dict, connection: DBInterface):
        # A row of remote_procedure is a shell command JAAQL runs: only the deploy, jaaql or a superuser sets them, and JAAQL writes them
        self.require_configuration_rights(connection, "set the remote procedures")
        connection = self.jaaql_lookup_connection
        # A procedure named twice is the request's conflict with itself, answered 409 before anything is deleted
        names = [proc.get(KG__remote_procedure__name) for proc in inputs["procs"]]
        repeated = next((name for idx, name in enumerate(names) if name in names[:idx]), None)
        if repeated is not None:
            raise RequestConflict(ERR__procedure_repeated % repeated, "remote_procedure", KG__remote_procedure__name)

        # The DELETE and every INSERT in one transaction: an INSERT refused for any reason (a value its domain does not take, an application
        # that does not exist) leaves the application's procedures exactly as they were. Up to 5.3.40 each statement committed on its own,
        # so the procedures were deleted and only those listed before the refused one put back
        execute_supplied_statements_together(connection, [
            ("DELETE FROM remote_procedure WHERE application = :application", {KEY__application: inputs[KEY__application]})
        ] + [
            ("INSERT INTO remote_procedure (application, name, command, access, cron) VALUES(:application, :name, :command, :access, :cron)",
             {**proc, KG__remote_procedure__application: inputs[KEY__application]})
            for proc in inputs["procs"]
        ])


    def env_with_super_bypass_key(self):
        # System crons and webhooks authenticate back to JAAQL with the super bypass key, which the BATON runtime
        # reads from this env var. get_or_seed_vault_secret scrubs the var from os.environ at startup, so spawned
        # children no longer inherit it - it must be re-injected here. Never inject it for private/public remote
        # procedures (handle_procedure): those run code on behalf of a normal user and must not hold the master key.
        # Neither gets JAAQL's other secrets, the vault's password among them (procedure_environment)
        return {**procedure_environment(), ENVIRON__JAAQL__SUPER_BYPASS_KEY: self.local_super_access_key}

    def execute_cron_jobs(self, ip_address: str):
        if not is_the_box(ip_address):
            raise UserUnauthorized()

        print("Checking cron job execution status...")

        crons = execute_supplied_statement(self.jaaql_lookup_connection, QUERY__fetch_cron_jobs,
                                           as_objects=True)

        for cron in crons:
            if check_if_should_fire_cron(cron["cron"]):
                print("Executing cron job " + cron["name"] + " for application " + cron[KEY__application])
                subprocess.Popen(
                    cron[KEY__command],
                    shell=True,
                    start_new_session=True,  # detach from gunicorn worker
                    text=True,
                    env=self.env_with_super_bypass_key()
                )
        report_audit_faults(self, datetime.now())

    def get_last_successful_build_time(self):
        if os.environ.get("JAAQL_DEBUGGING") == "TRUE":
            return jaaql__select(self.jaaql_lookup_connection)[KG__jaaql__last_successful_build_time]
        else:
            return 0

    def set_last_successful_build_time(self, http_inputs: dict, ip_address: str):
        if not is_the_box(ip_address):
            raise UserUnauthorized()

        if os.environ.get("JAAQL_DEBUGGING") == "TRUE":
            jaaql__update(self.jaaql_lookup_connection, last_successful_build_time=http_inputs[KG__jaaql__last_successful_build_time])

    def flush_cache(self, ip_address: str):
        if not is_the_box(ip_address):
            raise UserUnauthorized()

        os.kill(int(open("app.pid", "r").read()), signal.SIGUSR1)

    def _lookup_cached_query(self, trimmed: str, requested: bool = True):
        # requested: the request named the query, as "<file>:<index>", so a name of another form, or one naming no query of the application,
        # is the client's malformed request, answered 400 (jaaql/utilities/server_errors.py); not for JAAQL's own (deep_health's)
        if requested and (not isinstance(trimmed, str) or re.fullmatch(REGEX__compiled_query_reference, trimmed) is None):
            raise HttpStatusException(ERR__query_reference_malformed % _describe_rejected_value(trimmed), HTTPStatus.BAD_REQUEST)
        name = trimmed.split(":")[0]
        index = int(trimmed.split(":")[1])
        try:
            return self.query_caches["queries"][name][index]
        except (KeyError, IndexError):
            # The compiled query is absent from the in-memory cache. This happens
            # when the container loaded queries.json before / while a deploy or
            # boot was (re)writing it, leaving a stale or partial cache that then
            # serves KeyErrors on the missing queries until the process restarts.
            # If a newer queries.json is on disk, reload once and retry so the
            # process self-heals in place instead of staying wedged.
            stale = self.query_cache_is_stale()
            if stale:
                self.reload_cache()
                try:
                    return self.query_caches["queries"][name][index]
                except (KeyError, IndexError):
                    pass
            if requested and not stale:
                # The cache is the application's queries.json as it is on disk: the request named a query the application does not have.
                # Only a cache that needed reloading is the server's
                raise HttpStatusException(ERR__query_not_compiled % _describe_rejected_value(trimmed), HTTPStatus.BAD_REQUEST)
            missing = HttpStatusException("Compiled query '%s' is not present in the query cache" % name,
                                          response_code=HTTPStatus.INTERNAL_SERVER_ERROR)
            raise missing

    def public_frames(self) -> PublicFrames:
        # What the application's public frames use, as the queries.json on disk says now
        if not self.query_caches or self.query_cache_is_stale():
            self.reload_cache()
        return PublicFrames(self.query_caches)

    def _hold_anonymous_to_the_application(self, inputs: dict):
        # The anonymous account's request runs in the application's own databases, never in one it names, nor as another role it names: a
        # request naming none would otherwise run in database jaaql
        if any(inputs.get(key) is not None for key in (KEY__database, KEY__role)):
            raise anonymous_refused(ERR__anonymous_route_refused % ("choose " + ERR__anonymous_database_refused))
        application = (self.query_caches or {}).get(KEY__application)
        if application is None:
            raise anonymous_refused(ERR__anonymous_route_refused % "run anything in an application whose queries.json is not loaded")
        inputs[KEY__application] = application

    def execute(self, inputs: dict, account_id: str, verification_hook: Queue = None, as_objects: bool = False, singleton: bool = False,
                is_the_anonymous_user: bool = False):
        if not self.query_caches or (is_the_anonymous_user and self.query_cache_is_stale()):
            self.reload_cache()

        if self.db_cache == 1:
            schemas = execute_supplied_statement(self.jaaql_lookup_connection, QUERY__fetch_application_schemas, {
                KG__application_schema__application: self.query_caches["application"]
            }, as_objects=True)
            if len(schemas) == 0:
                print("Couldn't find application " + self.query_caches["application"])
                raise Exception()
            self.db_cache = {itm[KG__application_schema__name]: itm for itm in schemas}
            print("Loaded DB Cache")

        # Snapshot the schema cache before resolving queries: a cache-miss self-heal
        # inside _lookup_cached_query calls reload_cache(), which resets self.db_cache
        # to 1. submit() expects the materialised schema dict (or None), so pass the
        # snapshot - the reload still forces a schema refetch on the next execute.
        db_cache = self.db_cache

        if is_the_anonymous_user and isinstance(inputs.get("query"), dict):
            # Before any is looked up, so that a file that does not exist and one no public frame runs get the same answer
            public_frames = PublicFrames(self.query_caches)
            for val in inputs["query"].values():
                reference = val.get("query") if isinstance(val, dict) else val
                if isinstance(reference, str):
                    public_frames.check_reference(reference.strip())

        # The compiled query each key names ("<file>:<index>"), which is what a slow-query report calls it
        refs = {}
        # What the request names is read as the client's: a key missing or a value of another type is its malformed request, answered 400
        # (jaaql/utilities/server_errors.py)
        if not isinstance(inputs.get("query"), dict):
            raise HttpStatusException(ERR__execute_query_malformed % _describe_rejected_value(inputs.get("query")), HTTPStatus.BAD_REQUEST)
        with server_errors.reading_request():
            queries = inputs["query"].items()
        for key, val in queries:
            if isinstance(val, dict):
                # A store query runs its other keys as SQL text, which would be the caller's own SQL here
                if KEY_store in val:
                    raise HttpStatusException("/execute does not run store queries; call a procedure instead")
                if not isinstance(val.get("query"), str):
                    raise HttpStatusException(ERR__query_reference_malformed % _describe_rejected_value(val.get("query")),
                                              HTTPStatus.BAD_REQUEST)
                with server_errors.reading_request():
                    refs[key] = val["query"].strip()
                val["query"] = self._lookup_cached_query(refs[key])
            else:
                if not isinstance(val, str):
                    raise HttpStatusException(ERR__query_reference_malformed % _describe_rejected_value(val), HTTPStatus.BAD_REQUEST)
                with server_errors.reading_request():
                    refs[key] = val.strip()
                inputs["query"][key] = self._lookup_cached_query(refs[key])

        if is_the_anonymous_user:
            # Only the compiled queries of the application's public frames, as queries.json names them (jaaql/mvc/public_frames.py)
            public_frames = PublicFrames(self.query_caches)
            for reference in refs.values():
                public_frames.check_reference(reference)
            if any(inputs.get(key) is not None for key in (KEY__database, KEY__role)):
                raise anonymous_refused(ERR__anonymous_route_refused % ("choose " + ERR__anonymous_database_refused))

        # The compiled queries belong to the configured application: they run in its databases, never in one the request names, which only
        # jaaql, a superuser or dba may send at all
        inputs[KEY__application] = self.query_caches["application"]
        named_database = inputs.get(KEY__database)

        # Queries here come from the compiled application query cache (server-authored, single
        # statements), so let postgres execute them as prepared statements
        return submit(self.vault, self.config, self.get_db_crypt_key(), self.jaaql_lookup_connection, inputs, account_id, verification_hook,
                      self.cached_canned_query_service, as_objects=as_objects, singleton=singleton, db_cache=db_cache, prepare_statements=True,
                      slow_query_label=slow_queries.Label("execute", refs=refs), client_sql=True,
                      database_guard=jaaql_database_guard(self.jaaql_lookup_connection, account_id, named_database,
                                                          inputs.get(KEY__application)))

    def call_proc(self, inputs: dict, account_id: str, verification_hook: Queue = None, as_objects: bool = False, singleton: bool = False,
                  is_the_anonymous_user: bool = False):
        # What the request sends is read as the client's: a key missing or a value of another type is its malformed request, answered 400
        # (jaaql/utilities/server_errors.py)
        if not isinstance(inputs.get("query"), str):
            raise HttpStatusException(ERR__call_proc_query_malformed % _describe_rejected_value(inputs.get("query")), HTTPStatus.BAD_REQUEST)
        if is_the_anonymous_user:
            # Only a procedure the application's public frames call, in the application's own database (jaaql/mvc/public_frames.py)
            self.public_frames().check_procedure(inputs["query"])
            self._hold_anonymous_to_the_application(inputs)
        if not isinstance(inputs.get("parameters"), dict):
            raise HttpStatusException(ERR__call_proc_parameters_malformed % _describe_rejected_value(inputs.get("parameters")),
                                      HTTPStatus.BAD_REQUEST)
        with server_errors.reading_request():
            parameters = inputs["parameters"]
            query_name = inputs["query"]
            if re.fullmatch(REGEX__dmbs_procedure_name, query_name) is None:
                raise HttpStatusException("Unsafe procedure name " + query_name)
            arguments = ""

            parameter_keys = list(parameters.keys())
            introduced = False
            explicit_types = inputs.get("explicit_types", {})

            absent = ""

            for parameter_key in parameter_keys:
                if re.fullmatch(REGEX__dmbs_object_name, parameter_key) is None:
                    raise HttpStatusException("Unsafe parameter key " + parameter_key)
                explicit_type = _explicit_type(explicit_types, parameter_key)
                parameter_value = parameters[parameter_key]

                if introduced:
                    arguments += ","

                if explicit_type and parameter_value is not None and explicit_type[0] != "_":
                    arguments += f"\n\t{parameter_key} => :{parameter_key}::{explicit_type}"
                else:
                    arguments += f"\n\t{parameter_key} => :{parameter_key}{absent}"

                introduced = True

            arguments += " )"

        # A federation procedure links an account to the application's users from the claims JAAQL vouches for, so
        # only JAAQL may run it (as the jaaql role); a login calling it could link itself to someone else
        if is_federation_procedure(self.jaaql_lookup_connection, query_name):
            raise RequestForbidden(ERR__federation_procedure_refused)

        # jaaql, a superuser and dba call any function on the search path, as before; every other account, the anonymous account too, only
        # a function of the application's schema public that no extension brings, named in that schema (jaaql/mvc/application_functions.py)
        every_right = not is_the_anonymous_user and keeps_every_right(self.jaaql_lookup_connection, account_id)
        inputs["query"] = {
            "_jaaql_procedure": "SELECT * FROM " + called_name(query_name, every_right) + "(" + arguments
        }

        guard = jaaql_database_guard(self.jaaql_lookup_connection, account_id, inputs.get(KEY__database), inputs.get(KEY__application))
        if not every_right:
            guard = self._application_function_guard(guard, query_name, is_the_anonymous_user)
        try:
            return submit(self.vault, self.config, self.get_db_crypt_key(), self.jaaql_lookup_connection, inputs, account_id, verification_hook,
                          self.cached_canned_query_service, as_objects=as_objects, singleton=singleton, db_cache=None,
                          slow_query_label=slow_queries.Label("call-proc", query_name), client_sql=True, database_guard=guard)
        except UnhandledProcedureError as ex:
            # A call PostgreSQL refuses itself (arguments no such function takes, a function the role may not execute) said which function
            # exists and what it takes: answered as an unknown procedure, but on a local build, whose developer needs PostgreSQL's message
            if not every_right and self.prevent_arbitrary_queries and refused_at_the_call(ex):
                raise unknown_procedure(query_name, _describe_rejected_value(query_name)) from None
            raise

    def _application_function_guard(self, guard, name: str, is_the_anonymous_user: bool):
        # For /call-proc by an account that does not keep every right, in the database the call resolves to: only a function of schema public
        # that no extension brings, anything else answered as an unknown procedure. For the anonymous account also only a name with one such
        # function: SELECT * FROM public."<name>"(...) picks among several by the arguments the caller sends, so a public name with more would
        # run one no public frame calls. Refused, and none of them is granted either (grant_public_frames)
        return application_function_guard(guard, self._super_interface, name, _describe_rejected_value(name), is_the_anonymous_user)

    def submit(self, inputs: dict, account_id: str, verification_hook: Queue = None, as_objects: bool = False, singleton: bool = False, ip_address: str = None,
               server_authored_query: bool = False, is_the_anonymous_user: bool = False):
        # server_authored_query asserts the query text is a code literal, not client input. It exempts the caller from the
        # PREVENT_ARBITRARY_QUERIES guard, which exists to stop remote clients supplying their own query text
        if not server_authored_query and not is_the_box(ip_address) and self.prevent_arbitrary_queries:
            # The client's: it sent a query from where none may be sent, which is refused (403), never JAAQL's server error
            raise client_fault(RequestForbidden(ERR__arbitrary_queries_refused))

        if is_the_anonymous_user and not server_authored_query:
            # A development site's frames send their SQL itself: the anonymous account may send only the text of a public frame's query
            # (jaaql/mvc/public_frames.py), from wherever it comes, as plain queries, in the application's own databases
            public_frames = self.public_frames()
            if not isinstance(inputs, dict) or any(key in inputs for key in (KEY__restrictions, KEY__file, KEY__position)):
                raise anonymous_refused(ERR__anonymous_sql_refused)
            queries = inputs.get(KEY_query)
            texts = [queries] if isinstance(queries, str) else list(queries.values()) if isinstance(queries, dict) else [None]
            for text in texts:
                if isinstance(text, dict):
                    if KEY_store in text:
                        raise anonymous_refused(ERR__anonymous_sql_refused)
                    text = text.get(KEY_query)
                public_frames.check_sql(text)
            self._hold_anonymous_to_the_application(inputs)

        # Database jaaql only for jaaql, a superuser or dba, whoever sends the query (jaaql/mvc/jaaql_database_rights.py); JAAQL's own queries
        # are its own
        return submit(self.vault, self.config, self.get_db_crypt_key(), self.jaaql_lookup_connection, inputs, account_id, verification_hook,
                      self.cached_canned_query_service, as_objects=as_objects, singleton=singleton, client_sql=not server_authored_query,
                      database_guard=None if server_authored_query else jaaql_database_guard(
                          self.jaaql_lookup_connection, account_id, inputs.get(KEY__database) if isinstance(inputs, dict) else None,
                          inputs.get(KEY__application) if isinstance(inputs, dict) else None))


    def _kept_id_token_of_the_session(self, session_token: str, id_token: str):
        """
        The ID token to post to the identity provider at a sign-out: the one JAAQL kept itself (the oidc_id_token cookie the code exchange set)
        for the session whose cookie the request carries, or None. The session cookie must be one JAAQL signed (past its expiry is fine while
        it can still be refreshed), of a person's session that has not ended, and the token the one its sign-in kept
        (ended_sessions.is_the_kept_id_token). A token a caller sends (id_token_hint) is never posted, and a request without a session posts
        nothing: else anyone could have JAAQL post a token of their choosing and wait on the identity server for it
        """
        if not session_token or not id_token:
            return None
        decoded = crypt_utils.jwt_decode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), session_token, JWT_PURPOSE__oauth, allow_expired=True)
        if not isinstance(decoded, dict) or ended_sessions.is_anonymous(decoded) or ended_sessions.KEY__session not in decoded:
            why = "the request carries no session of a person's sign-in"
        elif datetime.fromisoformat(decoded[KEY__created]) + timedelta(milliseconds=self.refresh_expiry_ms) < datetime.now():
            why = "the session can no longer be refreshed"
        elif not ended_sessions.is_the_kept_id_token(decoded, id_token):
            why = "the ID token that came with it is not the one kept for its session"
        else:
            try:
                ended = ended_sessions.has_ended(self.jaaql_lookup_connection, decoded)
            except ended_sessions.SessionsUnavailable:
                ended = None
            if ended is None:
                why = "whether its session has ended could not be read"
            elif ended:
                why = "its session has ended already"
            else:
                return id_token
        print("The sign-out posts no ID token to the identity provider, as " + why)
        return None

    def _end_identity_provider_session(self, end_session: str, id_token: str, client_id: str, discovery_url: str) -> bool:
        # The ID token goes to the identity provider from here, in the body of a POST to its end-session endpoint on the backchannel host
        # (KEYCLOAK_URL, as the token request), and never in an address: nginx writes the request line and the upstream address of a request
        # whose upstream cannot be reached into its error log, the box's for the application's /realms/ proxy and the identity server's for
        # Keycloak behind it, and no configuration shortens them. Keycloak, given the hint without a browser of its own, ends the session the
        # token names (it answers 200 with its logged-out page, or 400 for a hint it cannot verify); the browser then goes on to the
        # end-session page with the client_id only, which asks nothing when Keycloak has no session any more, so the sign-out stays one click.
        # When Keycloak refuses the hint (an error answer below 500) the browser goes on all the same and Keycloak asks there if it still has
        # the session (False). When the identity server cannot be used (refused, no answer within TIMEOUT__end_identity_provider_session, a
        # certificate that fails verification, a server error, busy in this worker) this raises identity_provider.Unreachable, and the browser
        # is not sent to it (begin_oidc_logout)
        answer = identity_provider.sent(self.idp_session.post, _rewrite_endpoint_to_origin(end_session, _keycloak_backchannel_origin(discovery_url)),
                                        data={"id_token_hint": id_token, "client_id": client_id}, allow_redirects=False,
                                        timeout=TIMEOUT__end_identity_provider_session)
        if identity_provider.is_server_error(answer):
            raise identity_provider.answered_with_server_error(answer)
        if answer.status_code >= 400:
            print(f"The identity provider's session was not ended from the server, so its sign-out page asks if it still has one: it answered "
                  f"{answer.status_code}")
            return False
        return True

    def _signed_out_without_the_identity_provider(self, response: JAAQLResponse, final_app_redirect: str, ended: bool, base_url: str,
                                                  discovery_url: str):
        """
        A sign-out that could not use the identity server (its discovery document or the end of its session could not be had: down, hanging,
        too slow, failing verification, a server error, busy in this worker). The browser is not sent to the identity server's sign-out page,
        which would answer nginx's 502 or 504 at best: it goes back to where the application wants it, at once.

        When this sign-out ended the application's session (ended: started on the site, with the kept ID token), the page is told so
        (COOKIE_IDENTITY_SERVER_UNREACHABLE "sign-out"), and the browser forgets Keycloak's session: its session cookies (KEYCLOAK__session_cookies,
        on the application's origin under the realm's path, where BATON's installRealm puts Keycloak's pages) are deleted, so that the next
        sign-in in this browser asks for the password, the identity server not having been told to end the session. Keycloak keeps that session
        until its own idle timeout, held by no browser. A sign-out that ended nothing (a page elsewhere sent the browser here) changes nothing
        """
        if ended:
            response.cookies[COOKIE_IDENTITY_SERVER_UNREACHABLE] = self.identity_server_unreachable_cookie(UNREACHABLE__sign_out)
            realm = ended_sessions.realm_of(discovery_url)
            if realm:
                path = urllib.parse.urlsplit(base_url).path.rstrip("/") + "/realms/" + urllib.parse.quote(realm, safe="") + "/"
                for name in KEYCLOAK__session_cookies:
                    # As Keycloak sets them (Secure, SameSite=None, on http://localhost too), so the browser takes the deletion
                    response.cookies[name] = format_cookie(name, "", {COOKIE_ATTR_PATH: path, COOKIE_ATTR_MAX_AGE: "0",
                                                                      COOKIE_ATTR_EXPIRES: "Thu, 01 Jan 1970 00:00:00 GMT",
                                                                      COOKIE_ATTR_SAME_SITE: "None"}, True)
        response.response_code = HTTPStatus.FOUND
        response.raw_headers["Location"] = final_app_redirect
        return ANSWER__back_in_the_application

    def begin_oidc_logout(self, inputs: dict, response: JAAQLResponse, id_token_cookie: str = None, started_on_the_site: bool = True,
                          session_token: str = None):
        """
		Start RP-initiated logout: end the application's session (when the kept ID token came with the request), post the kept ID token to the
		identity provider (when it is the one kept for the session whose cookie came with it), set the logout state cookie (Strict), and 302 to
		OP end-session. When the identity server cannot be used, 302 back to the application at once instead (_signed_out_without_the_identity_provider).
		inputs requires:
			- KEY__application
			- KG__user_registry__provider
			- KG__user_registry__tenant
			- KEY__redirect_uri (final place in your app after logout, e.g. "logged-out" or "")
			- optional: "id_token_hint", accepted for older callers and never used: only the kept ID token of the request's session is posted
		id_token_cookie: the oidc_id_token cookie the code exchange set
		started_on_the_site: False when the browser says a page on another site or another host started the request (jaaql/mvc/cross_site.py)
		session_token: the session cookie (jaaql_auth), whose session ends on the server where the application's session ends here
		"""
        # In EasyAuth mode, redirect to Azure's built-in logout endpoint
        if self.use_easyauth:
            application = application__select(self.jaaql_lookup_connection, inputs[KEY__application])
            redirect_uri = inputs.get(KEY__redirect_uri, "")
            post_logout_url = application[KG__application__base_url] + "/" + redirect_uri
            # The session cookie, which every request with it is served on without asking Azure again, ends here too, on the server as well,
            # when the sign-out was started on the application's own pages (as below)
            if started_on_the_site:
                self._end_oidc_application_session(response, session_token)
            response.set_cookie(COOKIE_LOGIN_MARKER, value="", is_https=self.is_https, attributes=get_sloppy_cookie_attrs())
            response.response_code = HTTPStatus.FOUND
            response.raw_headers["Location"] = "/.auth/logout?post_logout_redirect_uri=" + urllib.parse.quote(post_logout_url)
            return

        # Resolve schema & app
        schema = inputs.get(KEY__schema)
        application = application__select(self.jaaql_lookup_connection, inputs[KEY__application])
        if not schema:
            schema = application[KG__application__default_schema]

        # Resolve the registry, from JAAQL's own database only: nothing here asks the identity server yet
        database = application_schema__select(self.jaaql_lookup_connection, inputs[KEY__application], schema)
        user_registry = user_registry__select(self.jaaql_lookup_connection, inputs[KG__user_registry__provider], inputs[KG__user_registry__tenant])
        db_user_registry = database_user_registry__select(
        	self.jaaql_lookup_connection, self.get_db_crypt_key(),
        	inputs[KG__user_registry__provider], inputs[KG__user_registry__tenant],
        	database[KG__application_schema__database]
        )
        client_id = db_user_registry[KG__database_user_registry__client_id]

        # Final hop inside YOUR app after KC returns
        final_app_redirect = application[KG__application__base_url] + "/" + (inputs.get(KEY__redirect_uri) or "")
        # The URL that KC will call after it logs the user out (your handler)
        post_logout = application[KG__application__base_url] + "/api" + ENDPOINT__oidc_post_logout

        # The kept ID token comes only with a sign-out started on the site: it is SameSite=Strict, and this route is a GET that a page on any
        # other site can send the browser to. A page on another host of the same site gets it too, which the browser's Sec-Fetch-Site gives
        # away (started_on_the_site). So only for a sign-out started on the application's own pages does the application's own session end
        # here, at once, before the identity server is asked anything, so that it ends whatever the identity server does. Otherwise the identity
        # provider asks "Do you want to log out?" when it has a session, and the application's session ends when it returns to
        # /oidc/post-logout (finish_oidc_logout) with the logout state cookie, which the browser sends there only after a sign-out started on
        # the site or a question answered there; when it has no session it asks nothing, and a sign-out a page elsewhere started then ends
        # nothing either. Leaving the token alone also keeps the person's own next sign-out one click.
        # The token is posted only when it is the one kept for the session whose cookie came with it, and only once (_kept_id_token_of_the_session),
        # which is read before that session ends here; a caller's id_token_hint never is: with a token of a session of its own choosing in the
        # hint, Keycloak would end that one without asking, and a client of it with front-channel logout would make Keycloak return from a page
        # of its own, on the application's origin, from which the browser does send the logout state cookie
        on_the_site = bool(id_token_cookie) and started_on_the_site
        kept_id_token = self._kept_id_token_of_the_session(session_token, id_token_cookie) if on_the_site else None
        if on_the_site:
            self._end_oidc_application_session(response, session_token)
        # Optional: clear the UI helper marker
        response.set_cookie(COOKIE_LOGIN_MARKER, value="", is_https=self.is_https, attributes=get_sloppy_cookie_attrs())

        try:
            discovery = self.fetch_discovery_content(database[KG__application_schema__database], inputs[KG__user_registry__provider],
                                                     inputs[KG__user_registry__tenant], user_registry[KG__user_registry__discovery_url])
            end_session = discovery.get("end_session_endpoint")
            if not end_session:
                # Fallback for older KC if discovery is missing the field
                issuer = discovery.get("issuer", "").rstrip("/")
                end_session = issuer + "/protocol/openid-connect/logout"
            if kept_id_token:
                try:
                    self._end_identity_provider_session(end_session, kept_id_token, client_id, user_registry[KG__user_registry__discovery_url])
                except identity_provider.Busy as busy:
                    if not busy.answering:
                        raise
                    # The identity server answers, but this worker had no place to ask it from in time (a burst of sign-outs to a slow one):
                    # the browser goes to its sign-out page all the same, which asks "Do you want to log out?" and ends its session there.
                    # Until 5.3.41 the person was told it could not be reached, and its session lived on
                    print("The identity provider's session was not ended from the server, as every place to ask it from was taken: its "
                          "sign-out page asks instead")
        except requests.RequestException:
            # identity_provider.Unreachable among them, each already printed as one line
            return self._signed_out_without_the_identity_provider(response, final_app_redirect, on_the_site,
                                                                  application[KG__application__base_url],
                                                                  user_registry[KG__user_registry__discovery_url])

        # The logout round trip's state: the identity provider hands it back to /oidc/post-logout as it was given, signed so that that route
        # knows where the application wants to land and where the logout state cookie lives (and nothing else) whether or not that cookie
        # comes back with it, and the same value in that cookie, SameSite=Strict, which proves the sign-out was started on the site itself or
        # answered there
        cookie_path = urllib.parse.urlsplit(post_logout).path
        state = crypt_utils.jwt_encode(
            self.vault.get_obj(VAULT_KEY__jwt_crypt_key),
            {"redirect_uri": final_app_redirect, "path": cookie_path, "nonce": secrets.token_urlsafe(32)},
            JWT_PURPOSE__oidc_logout,
            expiry_ms=self.oidc_login_expiry_ms
        )

        response.set_cookie(COOKIE_OIDC_LOGOUT, value=state, attributes=self._oidc_logout_state_cookie_attrs(cookie_path), is_https=self.is_https)

        # Build front-channel logout URL (Keycloak requires either id_token_hint OR client_id with post_logout_redirect_uri). It carries the
        # client_id, never the ID token (_end_identity_provider_session): with its session ended by the post, Keycloak asks nothing there
        url = urllib.parse.urlsplit(end_session)
        q = dict(urllib.parse.parse_qsl(url.query, keep_blank_values=True))

        q["post_logout_redirect_uri"] = post_logout
        q["state"] = state
        q["client_id"] = client_id  # KC >= 18 accepts this fallback

        logout_url = urllib.parse.urlunsplit((
            url.scheme, url.netloc, url.path,
            urllib.parse.urlencode(q, doseq=False, safe="/:"), url.fragment
        ))

        response.response_code = HTTPStatus.FOUND
        response.raw_headers["Location"] = logout_url

    def finish_oidc_logout(self, inputs: dict, response: JAAQLResponse):
        """
        Handle the OP redirect after logout: 302 to the final URL in the state it hands back, ending the application's session too when the
        logout state cookie came with it, holding that same state, on a return that started on the site.
        inputs: 'state' (the query parameter), 'logout_cookie' (the oidc_logout cookie, if the browser sent it), 'started_on_the_site' (False
        when the browser says a page on another site or another host started the chain, jaaql/mvc/cross_site.py; True when absent) and
        'session_token' (the session cookie, whose session ends on the server with the application's session)
        """
        state = inputs.get("state")
        logout_state = crypt_utils.jwt_decode(self.vault.get_obj(VAULT_KEY__jwt_crypt_key), state, JWT_PURPOSE__oidc_logout) if state else None
        if not logout_state:
            raise HttpStatusException("Invalid logout state", HTTPStatus.BAD_REQUEST)

        # The identity provider has ended its session (or had none), so the application's ends too, if /oidc/logout left it (a sign-out
        # without the kept ID token), but only when the sign-out was started on the site itself or the person answered the identity provider's
        # question there: only then does the Strict cookie come back. At the end of a chain a page on another site started it does not, and
        # the person lands on the application still signed in, the identity provider having asked nothing because it had nothing to end. A
        # chain a page on another host of the same site started brings it, and Sec-Fetch-Site gives that away.
        # The cookie is deleted, under the Path it was set with, only with the session it ended: one that holds another sign-out's state (the
        # browser keeps one, so a second sign-out started meanwhile replaced it) is left to that sign-out's own return
        logout_cookie = inputs.get("logout_cookie")
        if logout_cookie and hmac.compare_digest(logout_cookie.encode(), state.encode()) and inputs.get("started_on_the_site", True):
            response.delete_cookie(COOKIE_OIDC_LOGOUT, self.is_https, path=logout_state.get("path") or "/api" + ENDPOINT__oidc_post_logout)
            self._end_oidc_application_session(response, inputs.get("session_token"))

        # Redirect to the place the app wanted to land after logout
        response.response_code = HTTPStatus.FOUND
        response.raw_headers["Location"] = logout_state["redirect_uri"]
