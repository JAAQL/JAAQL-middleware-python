from jaaql.documentation.documentation_public import ARG_RES__query
from jaaql.openapi.swagger_documentation import *
from jaaql.constants import *
from jaaql.mvc.generated_queries import *

TITLE = "JAAQL Internal API"
DESCRIPTION = "Collection of methods in the JAAQL internal API"
FILENAME = "jaaql_internal_api"

ARG_RES__install_key = SwaggerArgumentResponse(
    name=KEY__install_key,
    description="Single use/purpose key. Find in the logs, line starting with 'INSTALL KEY:' at startup",
    arg_type=str,
    example=["aefc1b08-a573-466f-bdd0-706ae281cc99", "ec63aa9a-b189-419f-8e0b-7fcc4ff8c857"],
    required=True
)

DOCUMENTATION__install = SwaggerDocumentation(
    tags="Installation",
    security=False,  # This method is not secured as the system is not setup yet. It uses a OTP token system via logs
    methods=SwaggerMethod(
        name="Install JAAQL",
        description="Installs JAAQL to the configured database. Please allow a minute after running for the server to "
                    "refresh and reload. A connection string is required for local installation and is not allowed when running "
                    "inside a docker container as the docker container comes with a postgres database and JAAQL will use that",
        method=REST__POST,
        body=[
            SwaggerArgumentResponse(
                name="db_connection_string",
                description="Database connection string for the superuser",
                arg_type=str,
                example=["postgresql://postgres:123456@localhost:5432/",
                         "postgresql://postgres:pa55word@localhost:5432/"],
                required=True,
                local_only=True
            ),
            ARG_RES__install_key,
            SwaggerArgumentResponse(
                name=KEY__jaaql_password,
                description="The password for the jaaql user, can create applications, configurations",
                example=["pa55word"],
                strip=True,
                arg_type=str
            ),
            SwaggerArgumentResponse(
                name=KEY__super_db_password,
                description="Gives access to the database super user",
                example=["passw0rd"],
                required=True,
                strip=True,
                arg_type=str
            ),
            SwaggerArgumentResponse(
                name=KEY__allow_uninstall,
                description="Allows uninstall. DO NOT USE ON PROD, used to aid with testing. Defaults to false if not supplied",
                example=[False, True],
                required=False,
                condition="If you want to specify if uninstallation allowed",
                arg_type=bool
            )
        ],
        response=[
            SwaggerFlatResponse(),
            SwaggerFlatResponse(
                description=ERR__already_installed,
                code=HTTPStatus.UNPROCESSABLE_ENTITY,
                body=ERR__already_installed
            )
        ]
    )
)

DOCUMENTATION__migrations = SwaggerDocumentation(
    tags="Migrations",
    security=True,
    methods=SwaggerMethod(
        name="Execute migrations",
        description="Executes the migrations. Can only be done by the super user",
        method=REST__POST
    )
)

DOCUMENTATION__is_installed = SwaggerDocumentation(
    tags="Installation",
    security=False,
    methods=SwaggerMethod(
        name="Is installed",
        description="Returns 200 OK if the service has installed otherwise a 422",
        method=REST__GET,
        response=[
            SwaggerFlatResponse(),
            SwaggerFlatResponse(
                description="Not yet installed",
                code=HTTPStatus.UNPROCESSABLE_ENTITY,
                body="Not yet installed"
            )
        ]
    )
)

DOCUMENTATION__is_alive = SwaggerDocumentation(
    security=False,
    tags="Is Alive",
    methods=SwaggerMethod(
        name="Check is alive",
        description="An endpoint that can be called by any service to see if the service is alive. When JAAQL's own "
                    "check fails it answers the generic 503 Keep alive failed, the reason going to the server's log "
                    "and to Sentinel only, as the route needs no login",
        method=REST__GET,
        response=[
            SwaggerFlatResponse(),
            SwaggerFlatResponse(
                description="JAAQL's own check failed",
                code=HTTPStatus.SERVICE_UNAVAILABLE,
                body="Keep alive failed"
            )
        ]
    )
)

DOCUMENTATION__deep_health = SwaggerDocumentation(
    security=False,
    tags="Deep Health",
    methods=SwaggerMethod(
        name="Deep health check",
        description="Resolves a query through the compiled query cache and runs it, so a stale, partial or "
                    "unloaded cache fails the check (unlike is-alive, which only pings the database), with the "
                    "generic 503 saying the JAAQL check failed, the reason going to the server's log and to Sentinel "
                    "only. It then answers 503 when the nightly purge of old records has not gone well for two nights in "
                    "an application's database (view audit.fault) and, when the environment variable "
                    "JAAQL_DEEP_HEALTH_APPLICATION names an application, "
                    "reads that application's view deep_health.fault and answers 503 naming every cause it returns, "
                    "or, when the view cannot be read, 503 saying the application check is unavailable, the reason "
                    "going to the server's log only, as the route needs no login",
        method=REST__GET,
        response=[
            SwaggerFlatResponse(),
            SwaggerFlatResponse(
                description="JAAQL's own check failed, the nightly purge has stopped or keeps failing, the application named "
                            "by JAAQL_DEEP_HEALTH_APPLICATION is not healthy, or a view (audit.fault, deep_health.fault) could "
                            "not be read",
                code=HTTPStatus.SERVICE_UNAVAILABLE,
                body="Deep health, then JAAQL check failed, application check unavailable or each cause, separated "
                     "by semicolons"
            )
        ]
    )
)

DOCUMENTATION__clean = SwaggerDocumentation(
    tags="Installation",
    methods=SwaggerMethod(
        name="Clean database",
        description="Will clear the database and leave jaaql installed",
        method=REST__POST
    )
)

DOCUMENTATION__freeze = SwaggerDocumentation(
    tags="Freeze",
    methods=[
        SwaggerMethod(
            name="Freeze JAAQL",
            description="From now on the container's nginx answers every caller but the box itself 503 with Retry-After and a sentence "
                        "that the site is closed (the site's pages and JAAQL alike), until defrosted; it holds across a restart of "
                        "gunicorn, of the container and in a new container on the same data. A superuser only (422 to anyone else), in a "
                        "container only; 422 when the box is frozen already",
            method=REST__POST
        )
    ]
)

DOCUMENTATION__defrost = SwaggerDocumentation(
    tags="Freeze",
    methods=SwaggerMethod(
        name="Defrost JAAQL",
        description="Serves every caller again. A superuser only (422 to anyone else), in a container only; 422 when the box is not "
                    "frozen",
        method=REST__POST
    )
)

DOCUMENTATION__check_frozen = SwaggerDocumentation(
    tags="Freeze",
    security=False,
    methods=SwaggerMethod(
        name="Check Frozen",
        description="true while the box is frozen, false otherwise. Only the box itself is answered: 401 to anyone else",
        method=REST__GET
    )
)

# Not unused. Used to generate html files
from jaaql.documentation.documentation_shared import DOCUMENTATION__oauth_token, DOCUMENTATION__oauth_refresh, ARG_RES__tenant, ARG_RES__provider

DOCUMENTATION__dispatchers = SwaggerDocumentation(
    tags="Dispatchers",
    methods=SwaggerMethod(
        name="Attach credentials to dispatcher",
        description="Given a prime key for a dispatcher, will encrypt credentials and attach at the database level",
        method=REST__POST,
        body=[
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__application,
                description="The application of the dispatcher",
                arg_type=str,
                example=["out-and-about"]
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__name,
                description="The name of the email dispatcher",
                arg_type=str,
                example="default"
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__url,
                description="The url of the mail server against which the dispatcher will authenticate",
                arg_type=str,
                example="mail-server.nl"
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__port,
                description="The port of the email server which you can connect to using SMTP STARTTLS",
                arg_type=int,
                example=587
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__username,
                description="The username with which the dispatcher will authenticate",
                arg_type=str,
                example="address@domain.com"
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__password,
                description="The password with which the dispatcher will authenticate",
                arg_type=str,
                example="pa55word"
            ),
            SwaggerArgumentResponse(
                name=KG__email_dispatcher__from_address,
                description="The address the dispatcher sends from, when it is not the username",
                arg_type=str,
                required=False,
                condition="If the username is not the sending address. Left unchanged when absent",
                example=["no-reply@relay-systems.com"]
            )
        ]
    )
)

DOCUMENTATION__prepare = SwaggerDocumentation(
    tags="Prepare",
    methods=SwaggerMethod(
        name="Prepares queries",
        description="Prepares a set of queries for an application",
        method=REST__POST,
        arguments=ARG_RESP__allow_all,
        response=RES__allow_all
    )
)

DOCUMENTATION__domains = SwaggerDocumentation(
    tags="Prepare",
    methods=SwaggerMethod(
        name="Fetches domains",
        description="Fetches database level domains",
        method=REST__POST,
        body=SwaggerArgumentResponse(
            name=KEY__database,
            description="The database against which to fetch the domains",
            arg_type=str,
            example=["database"]
        ),
        response=RES__allow_all
    )
)

DOCUMENTATION__set_web_config = SwaggerDocumentation(
    tags="Web Config",
    methods=SwaggerMethod(
        name="Sets web config",
        description="Updates the nginx configuration, including security headers",
        method=REST__POST
    )
)

DOCUMENTATION__last_successful_build_timestamp = SwaggerDocumentation(
    tags="Build Information",
    security=False,
    methods=[
        SwaggerMethod(
            name="Sets build time",
            description="Updates the nginx configuration, including security headers",
            method=REST__POST,
            body=[
                SwaggerArgumentResponse(
                    name=KG__jaaql__last_successful_build_time,
                    description="The build time",
                    arg_type=int,
                    example=[1735462031]
                )
            ]
        ),
        SwaggerMethod(
            name="Gets build time",
            description="Sets the time at which the last successful build happened",
            method=REST__GET,
            response=SwaggerFlatResponse(
                description="The time that this build occurred, or 0 if unset"
            )
        )
    ]
)

# Of a GET route whose GET acts, which is published so that it answers HEAD 405 (BaseJAAQLController.publish_route, answers_head False)
DESCRIPTION__head_refused = ". A HEAD is answered 405 (Allow: GET, OPTIONS) and does nothing, as the GET does more than read"

DOCUMENTATION__flush_cache = SwaggerDocumentation(
    tags="Cache",
    security=False,
    methods=SwaggerMethod(
        name="Flush JAAQL Cache",
        description="Triggers a cache flush" + DESCRIPTION__head_refused,
        method=REST__GET,
    )
)

DOCUMENTATION__public_frames_check = SwaggerDocumentation(
    tags="Cache",
    security=False,
    methods=SwaggerMethod(
        name="Check the public frames' grants",
        description="The box only (as /flush-cache): what giving the anonymous account the rights of the application's public frames would "
                    "warn of, in each of the application's databases, from the queries.json on disk, without granting or taking anything: "
                    "a public query that calls a function whose body JAAQL cannot read for what it uses (PL/pgSQL, any other language but "
                    "SQL, an SQL body that cannot be read), a query or a grant left out. Each line as the boot log has it. BATON's build "
                    "asks after it has written queries.json and prints them",
        method=REST__GET,
        response=SwaggerResponse(
            description="The warnings, one line each, as the boot log has it",
            response=SwaggerSimpleList(str, "A warning", example=["Public frames: public query index.frame.ts:0 calls ..."])
        )
    )
)

DOCUMENTATION__cron = SwaggerDocumentation(
    tags="Cron",
    security=False,
    methods=SwaggerMethod(
        name="Trigger cron jobs",
        description="Internal only method that will trigger cron jobs" + DESCRIPTION__head_refused,
        method=REST__GET
    )
)

ARG_RES__application = SwaggerArgumentResponse(
    name=KG__application_schema__application,
    description="The name of the application",
    arg_type=str,
    example=["out-and-about"]
)
ARG_RES__schema = SwaggerArgumentResponse(
    name=KEY__schema,
    description="The schema of the application",
    arg_type=str,
    required=False,
    condition="Whether to use the default schema",
    example=["default"]
)
KEY__redirect_uri = "redirect_uri"
ARG_RES__redirect_uri = SwaggerArgumentResponse(
    name=KEY__redirect_uri,
    description="The redirect uri that shall be used",
    arg_type=str,
    required=True,
    example=["index.html"]
)

DOCUMENTATION__oidc_user_registries = SwaggerDocumentation(
    tags="oidc",
    security=False,
    methods=SwaggerMethod(
        name="Fetch OIDC registries",
        description="Fetches OIDC registries for specified database and tenant, with EasyAuth provisioning the rows its login needs on first "
                    "use" + DESCRIPTION__head_refused,
        method=REST__GET,
        arguments=[
            ARG_RES__tenant,
            ARG_RES__application,
            ARG_RES__schema
        ],
        response=SwaggerResponse(
            description="Providers response",
            response=SwaggerArgumentResponse(
                name="providers",
                description="A list of the providers",
                arg_type=SwaggerList(
                    ARG_RES__provider,
                    SwaggerArgumentResponse(
                        name=KG__identity_provider_service__logo_url,
                        description="The logo url for the provider",
                        arg_type=str,
                        example=["/identity-logos/azure.png"]
                    )
                )
            )
        )
    )
)

DOCUMENTATION__oidc_redirect_url = SwaggerDocumentation(
    tags="oidc",
    security=False,
    methods=SwaggerMethod(
        name="Fetch OIDC base redirect",
        description="Fetches OIDC base redirect URL, pushing the authorization request and setting the login's cookies (with EasyAuth, "
                    "logging in). When the identity server cannot be used (refused, no answer within 5 s, a certificate that fails "
                    "verification, a server error, or busy: as many calls already waiting on it in the gunicorn worker as JAAQL lets wait, "
                    "jaaql/utilities/identity_provider.py), or its discovery document cannot be had, it answers 503 at "
                    "once with error_code 1034 and sets the cookie jaaql_identity_server_unreachable=sign-in (readable by the page, Path=/, "
                    "5 minutes), from which BATON's sign-in card says the identity server could not be reached. When the identity server "
                    "answers that the discovery document does not exist (404: it has no realm of the name the registry's discovery address "
                    "gives, or the address is wrong), it answers 500 with error_code 1035 naming the realm, without that cookie, and reports "
                    "it as a server error: trying again does not help until the realm exists" + DESCRIPTION__head_refused,
        method=REST__GET,
        arguments=[
            ARG_RES__tenant,
            ARG_RES__provider,
            ARG_RES__application,
            ARG_RES__schema,
            ARG_RES__redirect_uri
        ],
        response=SwaggerFlatResponse(
            description="URL",
            code=HTTPStatus.FOUND,
            body="You are being redirected to the identity server..."
        ),
        exceptions=[
            SwaggerResponseException(HTTPStatus.SERVICE_UNAVAILABLE, "error_code 1034, the identity server cannot be reached"),
            SwaggerResponseException(HTTPStatus.INTERNAL_SERVER_ERROR, "error_code 1035, the identity server has no such realm"),
        ]
    )
)

KEY__code = "code"
KEY__state = "state"

DOCUMENTATION__oidc_exchange_code = SwaggerDocumentation(
    tags="oidc",
    security=False,
    methods=SwaggerMethod(
        name="Fetch OIDC code",
        description="Exchanges OIDC auth code for auth token, returns the token. The verified ID token is kept for the sign-out in the "
                    "oidc_id_token cookie, HttpOnly, SameSite=Strict, sent only to /oidc/logout and kept as long as the login can be "
                    "refreshed, and the session's token carries its fingerprint, so that the sign-out posts that token for that session "
                    "only. When the token exchange or the realm's keys cannot be had from the identity server, the redirect back, without a "
                    "session, carries the cookie jaaql_identity_server_unreachable=sign-in" +
                    DESCRIPTION__head_refused,
        method=REST__GET,
        arguments=[
            SwaggerArgumentResponse(
                name="response",
                description="The OIDC response JWT object (FAPI/JARM mode)",
                arg_type=str,
                required=False,
                condition="When USE_FAPI_ADVANCED or standard JARM is enabled",
                example=["eyJ..."]
            ),
            SwaggerArgumentResponse(
                name="code",
                description="The authorization code (basic OIDC mode, and a box switched to the post-quantum way to its identity server)",
                arg_type=str,
                required=False,
                condition="When USE_OIDC_BASIC is enabled, or identity-mode is post-quantum",
                example=["abc123"]
            ),
            SwaggerArgumentResponse(
                name="state",
                description="The state parameter (basic OIDC mode, and the post-quantum way)",
                arg_type=str,
                required=False,
                condition="When USE_OIDC_BASIC is enabled, or identity-mode is post-quantum",
                example=["xyz789"]
            ),
            SwaggerArgumentResponse(
                name="iss",
                description="The identity server that answers (RFC 9207). On a box switched to the post-quantum way it must be the realm's issuer",
                arg_type=str,
                required=False,
                condition="When the identity provider names itself in its answer",
                example=["https://app.example.com/realms/App"]
            ),
            SwaggerArgumentResponse(
                name="error",
                description="Why the identity provider gave no code (post-quantum way)",
                arg_type=str,
                required=False,
                condition="When the sign-in failed at the identity provider",
                example=["access_denied"]
            ),
            SwaggerArgumentResponse(
                name="error_description",
                description="The identity provider's description of that error",
                arg_type=str,
                required=False,
                condition="When the sign-in failed at the identity provider",
                example=["The user refused"]
            ),
            SwaggerArgumentResponse(
                name="session_state",
                description="The session state parameter (Azure AD / OpenID Connect session management)",
                arg_type=str,
                required=False,
                condition="When the identity provider includes session management",
                example=["0022d22a-3a6c-953c-be05-80a155fda337"]
            )
        ],
        response=SwaggerFlatResponse(
            description="URL",
            code=HTTPStatus.FOUND,
            body="You are being redirected back to your place in the app..."
        )
    )
)

DOCUMENTATION__resend_verify_email = SwaggerDocumentation(
    tags="oidc",
    security=False,
    methods=SwaggerMethod(
        name="Resend verification email",
        description="Triggers Keycloak to resend a verification email for a given email address, sent as a JSON body (a form "
                    "body was never read). Answers 200 when Keycloak sent it, and also, sending nothing, for an empty address, one "
                    "that is no Keycloak user's and one Keycloak has already verified. When Keycloak answers the send with an error, "
                    "the answer is a JAAQL error with error_code, message and descriptor null. It is 422 with error_code 1025 when "
                    "the mail service refused the address and the Keycloak e-mail guard has asked the user for another address at "
                    "their next sign-in, and 502 with error_code 1026 for any other error. Keycloak out of reach "
                    "(refused, no answer within 5 s, a certificate that fails verification, a server error, or busy: as many calls "
                    "already waiting on it in the gunicorn worker as JAAQL lets wait, jaaql/utilities/identity_provider.py) is 503 with "
                    "error_code 1034, at once when it is busy. An account is sent at most one mail every "
                    "RESEND_VERIFY_EMAIL_COOLDOWN_SECONDS (default 60) "
                    "and at most RESEND_VERIFY_EMAIL_MAX_PER_HOUR (default 5) an hour, counted per gunicorn worker "
                    "(GUNICORN_WORKERS), the send at its first sign-in included; a resend inside those limits sends nothing and "
                    "answers as the account's last send did (200, 1025 or 1026). While sends succeed, an address with an "
                    "unverified account answers 200 as an unknown or verified one does, but a failed send (1025, 1026) and the "
                    "time a send takes (Keycloak's SMTP transaction) can show that the address has an unverified account, which is "
                    "accepted so that the user is told when the mail did not go",
        method=REST__POST,
        body=SwaggerArgumentResponse(
            name=KEY__email,
            description="The address the account signed up with (its Keycloak username)",
            arg_type=str,
            example=["jane@example.com"]
        ),
        exceptions=[
            SwaggerResponseException(HTTPStatus.UNPROCESSABLE_ENTITY,
                                     "error_code 1025, the mail service refused the address and the user's next sign-in asks for another"),
            SwaggerResponseException(HTTPStatus.BAD_GATEWAY, "error_code 1026, Keycloak did not send the verification email"),
            SwaggerResponseException(HTTPStatus.SERVICE_UNAVAILABLE, "error_code 1034, the identity server cannot be reached"),
        ]
    )
)

DOCUMENTATION__jwks = SwaggerDocumentation(
    tags="jwks",
    security=False,
    methods=SwaggerMethod(
        name="Fetch JWKS",
        description="Fetches the JWKS so that mTLS can be used with JAAQL",
        method=REST__GET,
        response=SwaggerResponse(
            description="The Keys",
            response=SwaggerArgumentResponse(
                name="keys",
                description="A list of keys",
                arg_type=SwaggerList(
                    SwaggerArgumentResponse(
                        name="e",
                        description="JWKS e",
                        arg_type=str,
                        example=["AQAB"]
                    ),
                    SwaggerArgumentResponse(
                        name="kty",
                        description="JWKS kty",
                        arg_type=str,
                        example=["RSA"]
                    ),
                    SwaggerArgumentResponse(
                        name="n",
                        description="The public key",
                        arg_type=str,
                        example=["tKiq..."]
                    ),
                    SwaggerArgumentResponse(
                        name="kid",
                        description="The unique id",
                        arg_type=str,
                        example=["tKiq..."]
                    ),
                    SwaggerArgumentResponse(
                        name="alg",
                        description="The algorithm",
                        arg_type=str,
                        example=["RS256"]
                    ),
                    SwaggerArgumentResponse(
                        name="use",
                        description="The use",
                        arg_type=str,
                        example=["SIG"]
                    )
                )
            )
        )
    )
)


DOCUMENTATION__procedures = SwaggerDocumentation(
    tags="procedures",
    methods=SwaggerMethod(
        name="Set Procedures",
        description="Sets the procedures",
        method=REST__POST,
        body=[
            ARG_RES__application,
            SwaggerArgumentResponse(
                name="procs",
                description="A list of procs",
                arg_type=SwaggerList(
                    SwaggerArgumentResponse(
                        name=KG__remote_procedure__name,
                        description="The name of the procedure",
                        arg_type=str,
                        example=["webhook$receive"]
                    ),
                    SwaggerArgumentResponse(
                        name=KG__remote_procedure__command,
                        description="The command used to execute the procedure",
                        arg_type=str,
                        example=["cd /procs && node 'some/file.js'"]
                    ),
                    SwaggerArgumentResponse(
                        name=KG__remote_procedure__access,
                        description="The access level of the procedure",
                        arg_type=str,
                        example=["P"]
                    ),
                    SwaggerArgumentResponse(
                        name="cron",
                        description="The cron expression",
                        arg_type=str,
                        required=False,
                        condition="Only for system procedures",
                        example=["16 17 * * WED"]
                    )
                )
            )
        ],
        exceptions=SwaggerResponseException(HTTPStatus.CONFLICT, "error_code 1027, a procedure is named more than once, and nothing "
                                                                 "is changed")
    )
)

ARG_RES__id_token_hint = SwaggerArgumentResponse(
	name="id_token_hint",
	description="Accepted for older callers and never used: JAAQL posts to the OP only the ID token it kept itself (the oidc_id_token "
	            "cookie the code exchange set) for the session whose jaaql_auth cookie comes with the request. A caller that puts it in this "
	            "route's own address puts it in that address's logs, so BATON never sends one.",
	arg_type=str,
	required=False,
    condition="Never used",
	example=["eyJ..."]
)

DOCUMENTATION__oidc_begin_logout = SwaggerDocumentation(
	tags="oidc",
	security=False,
	methods=SwaggerMethod(
		name="Begin OIDC logout",
		description="Sets a logout state cookie (oidc_logout, SameSite=Strict, sent only to /api/oidc/post-logout) and redirects the browser to "
		            "the OP end-session endpoint with the same signed state and the client_id. After logout, the OP redirects to "
		            "/api/oidc/post-logout. Before the redirect, JAAQL itself posts the ID token of the login as id_token_hint (the "
		            "oidc_id_token cookie that the code exchange set, and only when it is the one kept for the session whose jaaql_auth cookie "
		            "came with the request, a session that has not ended; never a caller's id_token_hint argument) to the OP's end-session "
		            "endpoint on the backchannel host (KEYCLOAK_URL), in the body of the request, so the OP ends that session without asking "
		            "whether to log out and the end-session page then has nothing to ask either; the token is never in the redirect's address, "
		            "and so never in an nginx log of the application's box or the identity server. Without a session, with a kept token that is "
		            "not the session's, or when the OP refuses that post (an error answer below 500), the OP asks on its end-session page when it "
		            "has a session. When the identity server cannot be used (refused, no answer within 5 s, a certificate that fails "
		            "verification, a server error, or busy: as many calls already waiting on it in the gunicorn worker as JAAQL lets wait, "
		            "jaaql/utilities/identity_provider.py), or its discovery document cannot be had (as right after a "
		            "restart), the browser is not sent to it but straight back to redirect_uri; where this route ended the app session, with the "
		            "cookie jaaql_identity_server_unreachable=sign-out (readable by the page, Path=/, 5 minutes), from which BATON says so, and "
		            "with the OP's own session cookies (KEYCLOAK_IDENTITY, KEYCLOAK_SESSION under /realms/<realm>/ on the application's origin) "
		            "deleted, so that the next sign-in in that browser asks for the password. The oidc_id_token cookie is SameSite=Strict, so it "
		            "comes only with a sign-out started on the site (a page on another host of the same site gets it too, which Sec-Fetch-Site: "
		            "same-site gives away); only for one started on the application's own pages (Sec-Fetch-Site same-origin or none, or no "
		            "Sec-Fetch-Site) does this route also clear the app session and delete the cookie at once, before it asks the identity "
		            "server anything. "
		            "Otherwise, as when a page on another site sends the browser here, nothing is cleared here, and /api/oidc/post-logout clears "
		            "the app session only if the logout state cookie comes back to it, which a browser sends only when the sign-out started on "
		            "the site or the OP's question was answered there, never at the end of a chain a page on another site started, even when "
		            "the OP had no session and so asked nothing. Where the app session is cleared, its session ends on the server too: every "
		            "token of it (the jaaql_auth cookie's value, copies of it and tokens refreshed from it) is refused from then on, on every "
		            "route and at a refresh" + DESCRIPTION__head_refused,
		method=REST__GET,
		arguments=[
			ARG_RES__tenant,
			ARG_RES__provider,
			ARG_RES__application,
			ARG_RES__schema,
			ARG_RES__redirect_uri,
			ARG_RES__id_token_hint
		],
		response=SwaggerFlatResponse(
			description="Redirect",
			code=HTTPStatus.FOUND,
			body="You are being redirected to the identity server for logout..."
		)
	)
)

DOCUMENTATION__oidc_post_logout = SwaggerDocumentation(
	tags="oidc",
	security=False,
	methods=SwaggerMethod(
		name="OIDC post-logout redirect",
		description="Receives the OP redirect after logout, validates the signed state and redirects to the final app URL the state names. "
		            "Only when the logout state cookie (oidc_logout) came with the request and holds the same state (the sign-out started on "
		            "the site itself, or the OP's question was answered there), and Sec-Fetch-Site is same-origin or none or absent, does it "
		            "also delete that cookie and clear the app session and the oidc_id_token cookie; otherwise, as at the end of a chain a "
		            "page on another site or another host started, the person lands on the app still signed in. Where it clears the app "
		            "session, its session ends on the server too: every token of it is refused from then on, on every route and at a refresh. "
		            "A state that is not one /api/oidc/logout signed, or has expired, is answered 400"
		            + DESCRIPTION__head_refused,
		method=REST__GET,
		arguments=SwaggerArgumentResponse(
			name="state",
			description="The state /api/oidc/logout signed and the OP returns as it was given: where the app lands, and the value of the "
			            "logout state cookie.",
			arg_type=str,
			example=["y3nvJ..."]
		),
		response=SwaggerFlatResponse(
			description="Redirect",
			code=HTTPStatus.FOUND,
			body="You are being redirected back to your place in the app..."
		)
	)
)

DOCUMENTATION__security_event = SwaggerDocumentation(
    tags="security",
    methods=SwaggerMethod(
        name="Action security event",
        description="Executes a security event",
        method=REST__POST,
        body=[
            ARG_RES__application,
            SwaggerArgumentResponse(
                name=KG__security_event__name,
                description="The name of the security event",
                arg_type=str,
                example=["add-user"]
            ),
            SwaggerArgumentResponse(
                name=KG__security_event__type,
                description="The name of the security event",
                arg_type=str,
                example=["add-user"]
            ),
            SwaggerArgumentResponse(
                name=KEY__parameters,
                description="Any parameters to pass to the underlying function",
                arg_type=ARG_RESP__allow_all
            ),
            SwaggerArgumentResponse(
                name="explicit_types",
                description="Explicit types for parameters",
                arg_type=ARG_RESP__allow_all
            )
        ],
        response=RES__allow_all
    )
)

DOCUMENTATION__report_sentinel_error = SwaggerDocumentation(
    tags="Reporting",
    security=False,  # PUBLIC: also receives self-posts from the in-core sentinel reporter (SENTINEL_URL=_)
    methods=SwaggerMethod(
        name="Report error",
        description="Logs an application error (user_agent + ip_address encrypted at rest) and triggers Sentinel "
                    "alert processing. Never returns 500 (would otherwise make JAAQL report itself recursively). "
                    "Any JSON object holding a report key is stored, whatever its Content-Type. A value that does not fit "
                    "Sentinel's error table is adapted (cut, NULL for a line or column out of range, defaults for missing keys, "
                    "unknown keys ignored), with each adaptation listed under 'Ingest adjustments:' in the stored stacktrace; a "
                    "stacktrace over 128 KB keeps its start and end, and once a day's reports hold 100 MB the next are stored "
                    "without stacktrace and user agent. Refused are only a body holding no JSON object "
                    "(400), an object with none of the report keys (400) and a body over 16 MiB (413). A stored report is "
                    "answered 200 even if its alert processing fails.",
        method=REST__POST,
        body=[
            SwaggerArgumentResponse(name="location", description="URL/location where the error occurred", arg_type=str, example=["https://app/index.html"]),
            SwaggerArgumentResponse(name="source_file", description="Source file the error occurred in", arg_type=str, example=["common.js"]),
            SwaggerArgumentResponse(name="error_condensed", description="Condensed error (truncated to 200 chars for grouping)", arg_type=str, example=["Uncaught TypeError"]),
            SwaggerArgumentResponse(name="stacktrace", description="Full stacktrace", arg_type=str, example=["at <anonymous>:1:16"]),
            SwaggerArgumentResponse(name="version", description="Product version", arg_type=str, example=["1.2.3"]),
            SwaggerArgumentResponse(name="source_system", description="Originating system/application", arg_type=str, example=["JAAQL"]),
            SwaggerArgumentResponse(name="file_line_number", description="Line number", arg_type=int, required=False, condition="If available", example=[123]),
            SwaggerArgumentResponse(name="file_col_number", description="Column number", arg_type=int, required=False, condition="If available", example=[21]),
            SwaggerArgumentResponse(name="user_agent", description="Browser user agent (encrypted at rest). Absent on internal self-posts.", arg_type=str, required=False, condition="If present", example=["Mozilla/5.0"]),
        ]
    )
)
