# Docker Instructions
For those entirely new to docker, the following will be helpful so you can setup JAAQL with no knowledge of docker

Please download and install docker

    curl -fsSL https://get.docker.com -o get-docker.sh
    sh ./get-docker.sh

On Almalinux run the following and input y for the prompts

    sudo dnf config-manager --add-repo https://download.docker.com/linux/centos/docker-ce.repo
    sudo dnf remove podman buildah
    sudo dnf install docker-ce docker-ce-cli containerd.io
    sudo systemctl start docker.service
    sudo systemctl enable docker.service
    sudo systemctl enable docker
    sudo service docker start
    
## Using pre-built image
For ease of use, you can pull our pre-built docker image to get you started quickly. If speed and simplicity is the name of the game, we recommend you do this

    mkdir JAAQL-middleware-python
    cd JAAQL-middleware-python
    docker pull jaaql/jaaql-middleware-python:latest

Please now jump to the 'Running docker image section'

## Building your own image
Please run the following commands to clone the repository and navigate to it

    git clone https://github.com/JAAQL/JAAQL-middleware-python.git
    cd JAAQL-middleware-python
    sudo docker build -t jaaql/jaaql-middleware-python -f docker/Dockerfile .

## Setup mount directories
Make the directories you will use as bind mounts within the root JAAQL-middleware-python directory. These offer accessible volumes which persist after your container shuts down. The database is dealt with as a separate anonymous docker volume
    
    mkdir -p log/nginx
    mkdir -p www
    mkdir -p letsencrypt/live

## Running docker image
Please replace the _POSTGRES_PASSWORD_ and _JAAQL_VAULT_PASSWORD_ with different secure passwords of your choosing  
Please replace the _SERVER_ADDRESS_ build arg with your server's ip e.g. 93.184.216.34  
Alternatively if your server has a domain name, please replace it with that e.g. example.com. DO NOT USE www. in the URL. If using https, everything will be forced to www.example.com, else only example.com will be available  
If using https you must use a domain name  

    sudo docker run -d \
        --mount type=bind,source="$(pwd)"/log,target=/JAAQL-middleware-python/log \
        --mount type=bind,source="$(pwd)"/www,target=/JAAQL-middleware-python/www \
        --mount type=bind,source="$(pwd)"/log/nginx,target=/var/log/nginx \
        --name jaaql-middleware-container \
        -p 80:80 \
        -e IS_HTTPS=FALSE \
        -e POSTGRES_PASSWORD=123456 \
        -e JAAQL_VAULT_PASSWORD=pa55word \
        -e SERVER_ADDRESS=YOUR_SERVER_ADDRESS \
        -e MFA_LABEL=YOUR_APP_NAME \
        jaaql/jaaql-middleware-python

For those wishing that this container boots when your system boots (on startup), please add the following argument to the above

    --restart unless-stopped \

Additional lines can be used

    -e CANNED_QUERIES=TRUE \
    -e GUNICORN_WORKERS=5 \
    -e DO_AUDIT=FALSE \
    -e FORCE_MFA=FALSE \
    -e LOG_TO_OUTPUT=TRUE \
    -e OUTPUT_QUERY_EXCEPTIONS=TRUE \
    -e JEQL_VERSION=3.0.6 \
    -e SENTINEL_URL=jaaql.io:8443 \
    -e JAAQL_DEEP_HEALTH_APPLICATION=sentinel \
    -e SENTINEL_SLOW_QUERY_SECONDS=3 \
    -e RESEND_VERIFY_EMAIL_COOLDOWN_SECONDS=60 \
    -e RESEND_VERIFY_EMAIL_MAX_PER_HOUR=5 \
    -e WEBHOOK_MAX_RUNNING=4 \
    -e WEBHOOK_MAX_WAITING=32 \
    -e PUBLIC_PROCEDURE_MAX_RUNNING=4 \
    -e PUBLIC_PROCEDURE_MAX_WAITING=32 \
    --mount type=bind,source="$(pwd)"/install_scripts,target=/JAAQL-middleware-python/install_scripts \

JEQL_VERSION specifies the version of JEQL to use  
SENTINEL_SLOW_QUERY_SECONDS (default 3) reports a JAAQL query request whose statements and COMMIT take longer than that many seconds to Sentinel (SENTINEL_URL) as a slow query, and prints it as one line in the log either way; 0 turns it off. The time is wall clock in the gunicorn worker, so a worker busy with other requests can make a fast statement look slow. jaaql-monitor's statements (deploy scripts, migrations) are never reported. A slow-query report names the query (a frame's compiled query by its file and index, the procedure, or the statement as written), how long each statement took, the application and the account by its id, and each parameter by its name, kind and size ("name (text, 14 characters)", "year_of_birth (integer)", a secret's without its size), never its value: a value is found on the box, in the application's own data, by the account, the time and the query  
SENTINEL_URL also receives JAAQL's own server errors: a request that fails because of JAAQL or its infrastructure (an unexpected exception, a 5xx, JAAQL's own SQL failing, the database server failing under any SQL: disk full, out of memory, corruption, an I/O error, a shutdown), never one that fails because of what the client sent (its SQL, a malformed body); each is printed as one line in the log either way. A malformed request (a body that is no JSON object, an argument or a value of another type than the route takes, a key it needs missing, a compiled query or a schema the application lacks) is answered 400 saying what is wrong with it, never 500. A request that conflicts with what exists (/accounts or /accounts/batch for an account whose username, identity provider's user or role exists already, /procedures naming a procedure twice) is answered 409 with JAAQL's error body saying what exists (error_code 1001 for an account, 1027 otherwise), and never reported, but for an account whose role is gone (dropped outside JAAQL), JAAQL's own state at fault, which is reported. A request JAAQL refuses (a query sent to /submit from outside the box when PREVENT_ARBITRARY_QUERIES is true, a federation procedure called through /call-proc) is answered 403 with error_code 1028 and its reason as the message, and never reported. Every client error (4xx) JAAQL answers has JAAQL's error body, a JSON object (application/json) with error_code, message, table_name, index, column_name, set and descriptor, which BATON hands to the request's own error handler: one raised with a status and a message alone, or werkzeug's own (no route, a method the route does not take, a body that is no JSON, one over the size limit), has the error code of its status (400 1029, 401 1009, 403 1028, 404 1030, 405 1031, 409 1027, 413 1032, 425 1018 for a document still rendering, any other 1033); a dict query's refusal keeps its error, set, query and parameters beside them. The webhook routes, whose callers are anyone's, answer theirs as plain text as before, whatever the request's Accept; /email and /documents, whose client errors older BATON runtimes read as text (sendEmail, the document rendering and its polling), answer theirs as plain text as before too, unless the request's Accept names application/json itself (a wildcard does not), as a BATON runtime that reads JAAQL's error body there sends: then with JAAQL's error body, a document still rendering as 425 with error_code 1018. Every server error (5xx) is answered as before; a plain-text answer is sent as text/plain with X-Content-Type-Options nosniff, never as a page. A report says no more than JAAQL's own log: the inputs of /submit, /execute and /call-proc with their parameters by name, kind and size, never a value, other routes' inputs by name only, a database error by the line the log shows (PostgreSQL's first line, its SQLSTATE and where, never its DETAIL, HINT, QUERY or CONTEXT), the account by its id (one that is an e-mail address, as jaaql-monitor's \federate makes, is not shown), what was answered by its status and error code, and no value of the request's parameters, no URL query string and nothing shaped like an e-mail address anywhere in its text  
JAAQL_DEEP_HEALTH_APPLICATION (unset by default) names one application whose view deep_health.fault (cause text) /internal/deep-health also reads, as dba, after JAAQL's own check: any row answers 503 Deep health followed by every cause, and a view that cannot be read 503 Deep health: application check unavailable, neither of which is reported as a server error. Unset, deep-health checks JAAQL alone. Sentinel's box sets it to sentinel. Both 503 bodies are public: nginx passes /api/internal/deep-health on with no login, as Pingdom polls it, so anyone can read the causes the view names. A view must therefore name causes fit for anyone to read (Sentinel's names the kind of cause only, never addresses or personal data). Why a view could not be read (the first line of the database error) is never in the body: it is printed in the log as a line of its own, "Deep health <application> answered 503: deep_health.fault could not be read (<error>); <n> more since the last line", at most once a minute per gunicorn worker and never as a SERVER ERROR line. JAAQL's own check, which comes first whether the variable is set or not, shows no one an error either: when it fails (its cached health query missing, JAAQL's database failing under it) deep-health answers the generic 503 Deep health: JAAQL check failed, and /internal/is-alive, as public, the generic 503 Keep alive failed; each is reported to Sentinel as the server error it is, by the error itself, and why is printed in the log as "Deep health answered 503: JAAQL's own check failed (<error>); <n> more since the last line" (or "Is alive answered 503: ..."), at most once a minute per worker. Both routes, as every GET route whose GET only reads, also answer HEAD, which uptime checkers send, with the status and headers the GET would have and no body, and a method a route does not take with 405 and an Allow header, never as a server error. A GET route whose GET acts answers HEAD 405, with an Allow header that leaves HEAD out as Flask's own answer to OPTIONS on it does, and does nothing, so that no link checker, mail scanner or uptime checker sending HEAD does what the GET does: the webhooks (below), /cron (starts the cron jobs due), /flush-cache (flushes every worker's cache), and the OIDC login and logout routes /fetch-user-registries-for-tenant, /oidc-redirect-url, /exchange-auth-code, /oidc/logout and /oidc/post-logout (a pushed authorization request, the login's cookies set and consumed, a code exchanged, with EasyAuth a login and its rows provisioned). /rendered_documents answers HEAD by reading the document without the download's deleting it  
RESEND_VERIFY_EMAIL_COOLDOWN_SECONDS (default 60) and RESEND_VERIFY_EMAIL_MAX_PER_HOUR (default 5) limit how often /resend-verify-email, which needs no login, has Keycloak send one account its verification mail: at most once in that many seconds and that many times an hour, the send at the account's first sign-in included; a resend inside the limits sends nothing and answers as the last send did. 0 lifts a limit. Each gunicorn worker (GUNICORN_WORKERS) counts on its own  
JAAQL's calls to the identity server (KEYCLOAK_URL and the registry's discovery address: the discovery document, the realm's keys, a sign-in's pushed authorization request and token exchange, the end of a session at a sign-out, the session check at a refresh, the admin API for verification mail and security events) each have a timeout: 3.05 s to connect, and 5 s for the answer (the admin API 10 s, its mail-sending calls 20 s, a refresh's check 3 s). In each gunicorn worker at most 10 of them wait on the identity server at once; the next is not made and fails at once as if the identity server were down, unless the identity server has answered that worker in the last 2 s, when it waits up to 1 s for a place. So an identity server that hangs holds at most 10 of a worker's 100 connections, each for at most a timeout, and the box serves everything else meanwhile. A failure is one line in gunicorn.log, "Identity server: <method> <address> (<what>) failed: <kind>" (connection refused, no answer within so many seconds, a certificate that failed verification, answered 502, not asked: 10 calls already wait on it in this worker), the address without its query string and with an id in its path as {id}, the same failure at most once a minute in each worker with the count of its repeats. A sign-in that cannot reach the identity server is answered 503 at once with error_code 1034 (IdentityServerUnreachable), as is a route that needs its admin API, and reported to Sentinel as a server error. A sign-in whose discovery document the identity server answers 404 for (it has no realm of the name the registry's discovery address gives, or the address is wrong) is answered 500 with error_code 1035 (IdentityRealmUnknown), whose message names the realm and says that trying again will not help, and is reported as a server error too. A sign-out (/oidc/logout) ends the application's session before it asks the identity server anything; when it cannot be used, also right after a start when no worker has its discovery document yet, the browser goes straight back to the application with the cookie jaaql_identity_server_unreachable=sign-out, from which BATON's page says so, and with Keycloak's session cookies deleted in that browser, so that its next sign-in asks for the password. A refresh that cannot ask the identity server goes on as before. A sign-out posts to the identity server only the ID token JAAQL kept for the session whose cookie came with it, never a caller's id_token_hint  
WEBHOOK_MAX_RUNNING (default 4) is the most webhook processes (node, one per request to /webhook/... or /secure/...) one gunicorn worker runs at once, and WEBHOOK_MAX_WAITING (default 32) the most webhooks that wait for a place in it at once, each at most 5 seconds and served in the order they came, so that a burst is served a few at a time; a webhook that finds no place is not started and is answered 503 with Retry-After: 5, never as a server error. WEBHOOK_MAX_RUNNING 0 lifts the bound, WEBHOOK_MAX_WAITING 0 refuses at once. A box runs at most GUNICORN_WORKERS times as many. A webhook's body reaches it on its stdin, so its size is bounded only by the request size limit: nginx's client_max_body_size (JAAQL's nginx config sets none, so nginx's default of 1 MiB holds) and Flask's MAX_CONTENT_LENGTH of 2 MiB behind it, each answering 413. A /webhook POST's body is JSON or form-encoded (application/x-www-form-urlencoded, as payment providers such as Mollie send it), which JAAQL hands over as it came, never parsed (webhook.rawRequestData in BATON); a /secure POST's is JSON only. A webhook URL's query reaches the webhook unchanged as its parameters, whatever its keys, and the path's application and name say which webhook runs. A HEAD to a webhook URL is answered 405 (Allow: GET, OPTIONS, POST) and starts nothing: the webhook is not told the method, so it would act on a HEAD as on the GET, run by every link or uptime checker that sends one  
PUBLIC_PROCEDURE_MAX_RUNNING (default 4) and PUBLIC_PROCEDURE_MAX_WAITING (default 32) bound public cloud procedures (/remote_procedure of a procedure of access public, which the anonymous user may call) in the same way, with places of their own, so that webhooks and public procedures never keep each other out; one that finds no place is not started and is answered 503 with Retry-After: 5. Private procedures, which need a login, are not bounded  
A box closes itself while its own database (jaaql) is not secured: at every boot, after an install and after JAAQL's migrations it takes away every right jaaql/scripts/secure_jaaql_rights.sql lists (the anonymous account in no role; registered and unconfirmed in no role that owns anything there; none of the three able to write JAAQL's tables, read the ones that hold credentials, run a security definer function or create temporary objects, whoever granted the right and through whichever role), each as the role that granted it, and reads that same list back. Until nothing is left, every request from outside the box is answered 503 (Retry-After: 60): "being put right, please try again in a minute" for the first 5 minutes, then that it stays closed until its administrator has put the rights right. The box's own tools are served as before, and every answer to them carries X-JAAQL-Closed (since when, the attempts, what is wrong); devops' initialize_box.sh and reset_app.sh read it from is-alive and fail loudly. A right securing does not take away by itself (an object one of those roles owns, or one of them a superuser) keeps the box closed. The report of a closed box names each right left, its role and grantor and the statement that removes it (run as a superuser in database jaaql; it starts with SET ROLE to the grantor, as PostgreSQL removes a grant only for the role that made it), in log/gunicorn.log and in the container's own output (docker logs, the journal), when the box closes, when the reason changes and every hour while it stays closed: a closed box writes about one report an hour (1 line plus 1 per right left), where 5.3.38 wrote every attempt of every worker to gunicorn.log (about 1,500 lines an hour) and nothing to the container's output. Each worker tries again about once a minute between them, and the box opens by itself within a minute of the cause being put right, saying so in both logs. Where SENTINEL_URL is set, Sentinel gets a report when the box closes (source jaaql-closed@<host>), a reminder every 6 hours while it stays closed, and one when it opens again (jaaql-opened@<host>); none of the lines or reports holds personal data (roles, grantors, objects of database jaaql and PostgreSQL's messages about them). An uptime monitor sees a closed box only on an /api route, such as https://<box>/api/internal/is-alive: the front page is served by nginx and answers 200 while the box is closed.  
You can specify jaaql specific install scripts which will call the various endpoints with input data, after jaaql has been installed
    
## Usage
Please use the command
    
    cat log/gunicorn.log
    
Which will output something like the following

    MFA label is set to default. This isn't a security issue but adds a nice name when added to authenticator apps via QR codes. You can change in the config
    INSTALL KEY: 3278649c-ec9c-41d9-bd8c-3f17fff6e5be
    [2021-10-23 13:19:03 +0000] [28] [INFO] Starting gunicorn 20.1.0
    [2021-10-23 13:19:03 +0000] [28] [INFO] Listening at: unix:jaaql.sock (28)
    [2021-10-23 13:19:03 +0000] [28] [INFO] Using worker: gevent
    [2021-10-23 13:19:03 +0000] [340] [INFO] Booting worker with pid: 340
    [2021-10-23 13:19:03 +0000] [341] [INFO] Booting worker with pid: 341
    [2021-10-23 13:19:03 +0000] [342] [INFO] Booting worker with pid: 342
    [2021-10-23 13:19:04 +0000] [343] [INFO] Booting worker with pid: 343
    [2021-10-23 13:19:04 +0000] [344] [INFO] Booting worker with pid: 344

Here you will see the installation key. You can access swagger via http(s)://your_address/swagger/jaaql_internal_api.html

Every line the master and the workers print reaches log/gunicorn.log whole and at once, in the order each process printed it (jaaql/utilities/line_output.py, installed by docker/gunicorn_config.py's on_starting): one write per line, the cache flush's lines included (on SIGUSR1, which docker/gunicorn_config.py's post_worker_init has gevent's hub run between greenlets, never in the middle of a line being printed), so the lines of workers printing at the same moment are never joined or cut, and a grep -c of SERVER ERROR counts each. PYTHONUNBUFFERED is not needed for that. The limits: a line is written once its newline is printed (or at a flush, or when the process exits); a line over 1 MiB is written as it comes, in pieces; and with LOG_TO_OUTPUT=TRUE, where the output is a pipe rather than the log file, the kernel keeps a write whole only up to 4,096 bytes (PIPE_BUF), so a longer line can still be cut by another worker's there

nginx's access log (log/nginx/access.log on the mount above) and gunicorn's (log/gunicorn_access.log) write the requests whose address carries a key, a token, a person's e-mail address or a rendered document's id in its query string without that query string, in the request line and in the Referer field, with the path, status, size and time kept; every other request is written whole, in nginx.org's main format and in the entrypoint's --access-logformat. Those addresses: .../login-actions/... (Keycloak's e-mail action links, GET /realms/<realm>/login-actions/action-token?key=..., whose key holds the person's Keycloak id and, for a verify-e-mail link, their e-mail address, and the other pages of its sign-in, which an application's nginx config (BATON's) proxies through /realms/ to the identity server), .../protocol/openid-connect/logout (the end-session request, with the person's ID token as id_token_hint), .../oidc/logout (JAAQL's own sign-out route, which takes a caller's id_token_hint), .../admin/realms/... (Keycloak's admin API, which only the identity server's nginx sees: JAAQL looks a user up there by e-mail address), JAAQL's /api/documents and /api/rendered_documents (whose document_id names a rendered document), and any address whose query string has oauth_token= or BS_document_id=: the page JAAQL's own browser renders a document from, which every request of that page names in its Referer (up to JAAQL 5.3.39 its address held the requester's session token as oauth_token; since 5.3.40 the session goes to that browser as its cookie, and only the document's id is in the address). docker/nginx_access_log.sh, which the entrypoint runs on every boot, writes the maps to /etc/nginx/conf.d/jaaql-access-log.conf and logs $jaaql_access_log_request and $jaaql_access_log_referer in place of $request and $http_referer in nginx.conf's log_format main (changed once); docker/gunicorn_config.py's logger_class does the same for gunicorn. The identity server's own nginx leaves out the first four (devops keycloak/identity-nginx-access-log.conf), the only ones that reach it

What only the box itself may do (JAAQL's password log-in, the bypass keys, /flush-cache, /cron, /build-time, a query of its own on /submit when PREVENT_ARBITRARY_QUERIES is true, using a session's token from another address) is decided once, by nginx, from the address of the connection, which no Host, X-Real-IP, X-Forwarded-For or Forwarded header and no real_ip setting of an application's nginx.config can change (docker/nginx_site.sh). The box is a caller from 127.0.0.1 or ::1 (a box runs the container with --net=host, so the host's tools calling http://localhost and the container's own cron and cloud procedures all come from there), a connection from one of the box's own addresses to that same address (Chrome rendering a document from the application's public address), and, on a developer's box only, Docker's bridge gateway 172.17.0.1, from which Docker Desktop delivers everything that reaches a published port. A box says it is a developer's with JAAQL_DEV_UNSAFE_POSTGRES=TRUE, which BATON's microcompiler sets on the container it starts and every box and Azure environment pins to FALSE; anywhere else 172.17.0.1 is a caller like any other. nginx gives JAAQL its verdict as X-JAAQL-Peer (box or outside) from every location that proxies to it, set_web_config adds that line beside each proxy_pass to jaaql.sock in the application's nginx.config, and a request that sends X-JAAQL-Peer itself is answered 400. A request that reaches gunicorn's socket without nginx (JAAQL's own services) is the box; one with X-Real-IP and no verdict is not. X-Real-IP stays the caller's address as nginx names it ($remote_addr), which JAAQL records and binds a session to. The site's server and the localhost server (in Certbot's layout nginx's default server for plain HTTP, whatever the Host) carry the same rate limits for every other caller, whatever Host it sends, and the box itself is never counted against them, so a deploy is neither slowed nor refused; ALLOW_UNLIMITED_REQUESTS=TRUE leaves them out

JAAQL's own services beside gunicorn, the email service (port 6061) and the migrations manager (port 6062), listen on 127.0.0.1 only: their callers are JAAQL's own processes in the same container (the workers hand the email service each message, and nothing calls the migrations manager but a wait for it to be up), so nothing outside the container reaches them, a neighbour container or a developer's host on Docker Desktop no more than the internet. A box runs the container with --net=host, where that loopback is the host's, so the email service, whose POST /send-email sends any message through any application's dispatcher, also takes a message only with the box's super bypass key (Authentication-Token-Bypass), which the workers send and which is in the vault; a request without it is answered 401. Up to 5.3.39 both, and a third service for shared variables on port 6063, listened on every interface without any check. That third service is gone: its one variable was the frozen flag

A frozen box (POST /api/internal/freeze as the superuser, or a box started with IS_FROZEN=TRUE) answers every caller but the box itself 503, its pages and JAAQL alike, in both nginx servers, until POST /api/internal/defrost; GET /api/internal/frozen answers true while it is. Frozen is the file $INSTALL_PATH/frozen, which nginx looks for at each request (a rule before each server's charset line, which set_web_config keeps), so a freeze takes effect at once without a reload, holds across a restart of gunicorn and of the container, and ends with a new container unless that is started with IS_FROZEN=TRUE (which freezes it again at each start of its container, also after a defrost). The box's own tools, its cron and the rendering of documents go on. Up to 5.3.39 the freeze answered 500 and froze nothing (and where it found its place it wrote into nginx's configuration what set_web_config replaces), IS_FROZEN wrote its 503 to the log instead of the configuration, and any process that reached port 6063 could set or clear the flag

A rendered document (POST /api/documents, BATON's BS.renderPDFOpeningLinkInNewTab) is given only to the account that asked for it, which document_request.requested_by names: GET /api/documents (the polling) and GET /api/rendered_documents (the document itself) answer every other session, a request without a session and one whose session expired or was signed out exactly as for an id that does not exist (404), and the anonymous account (BATON's public frames, which every visitor shares) may not ask for one (403, error_code 1028). GET /api/documents answers, once the document is ready, <base_url>/api/rendered_documents?document_id=<id> for a file (create_file, 201) and for any other (200) alike, which BATON opens in a new tab: that navigation carries the session cookie (jaaql_auth, Path /api). The document is kept in its row of document_request until 5 minutes after it was rendered (one asked for without create_file goes with its first download), and nothing is written under www any more: up to 5.3.39 a file was www/rendered_documents/<id>.pdf, which nginx served to anyone with the address, and the email service deletes what is left of those when it starts. A render that finished without a document is answered 422 Document could not be rendered. JAAQL's own browser renders the page as the account that asked, given its session as that browser's jaaql_auth cookie for the page's host and that one render (cleared before and after it), and BATON's signed-in flag (localStorage JAAQL__IS_PUBLIC false) from the page's first script, so that every BATON runtime, older ones included, sends its requests in that session; the page's address holds the template's parameters and BS_document_id, never the session's token (up to 5.3.39 it held oauth_token). A document asked for in a session that is signed out before it is rendered is not rendered, and one signed out while it renders is given up at its first timeout, without the retries and the Chrome restart a timeout otherwise gets, so that no sign-out holds up the other renders. The column is added where it is missing in the transaction that secures database jaaql (jaaql/scripts/document_requests.sql), at every boot; it may be empty, so that 5.3.39 still renders should a box go back to it. A row without it was asked for before 5.3.40 and is nobody's: no route gives it to anyone and the email service's purge deletes it on its first pass, a few seconds after the first boot of 5.3.40 (no such document lived longer than 5 minutes anyway)

POST /api/call-proc calls, for a signed-in person and for the anonymous account, only the application's own functions: those of schema public of the application's database that no extension brings (jaaql/mvc/application_functions.py). The call names the schema, SELECT * FROM public."<name>"(...), and any other name, whether PostgreSQL's own (query_to_xml, database_to_xml, pg_logical_emit_message), an extension's (pgcrypto, plpgsql_check, unaccent, pg_trgm), another schema's or none at all, is answered as a procedure that does not exist: 422 with error_code 1005 (UnhandledProcedureError), the message "The application has no procedure '<name>'" and SQLSTATE 42883 in its descriptor, before anything runs. Every procedure a site's pages call (BATON's BS.callProcedure and the generated _dbms.<table>.<verb>() wrappers) is such a function, so nothing a site does changes. The deploy's dba, jaaql and a superuser call any function on the search path, as before. A procedure's name is letters, digits and _ $ . + -, at most 63 of them.

PostgreSQL's own log is the container's output whether LOG_TO_OUTPUT is set or not (a box runs the container with Docker's journald driver, so it is in the journal: journalctl CONTAINER_NAME=jaaql_container). The entrypoint starts PostgreSQL with log_error_verbosity=terse and log_lock_waits=on on its command line, which no postgresql.conf or postgresql.auto.conf outranks, so both hold on a data directory an older image made as on a new one. A failed statement is logged as its ERROR line and its STATEMENT, without the DETAIL, HINT, QUERY and CONTEXT, which quote the values it refused (Key (email)=(...) already exists, Failing row contains (...)), the statement a procedure EXECUTEd with its values written in, JSON or COPY data, and a deadlock's statements; a statement that waits for a lock longer than deadlock_timeout (1 s) is logged with its STATEMENT, so the other statement of a deadlock is named whenever it had waited that long. The client still gets every field of the error. A STATEMENT line shows the placeholders ($1) of a parameterised statement, as JAAQL sends every request's, but the whole text of one that carries its values in it (a deploy's or a migration's script run through psql or jaaql-monitor); and a primary message that quotes a value itself stays: invalid input syntax for type integer: "...", a RAISE whose own text names a value, a JAAQL handled error's JSON. JAAQL's own log (gunicorn.log) writes such an error as one line without the values: the primary message, the SQLSTATE, the schema, table, column, data type and constraint it names, where in a procedure it was raised (the PL/pgSQL frames of its CONTEXT) and which fields it leaves out, as in duplicate key value violates unique constraint "person_email_key" (SQLSTATE 23505; schema public, table person, constraint person_email_key; in PL/pgSQL function book_person(text,text) line 8 at SQL statement; not logged: DETAIL, the rest of CONTEXT), and a JAAQL handled error by its records' tables, columns and error codes (jaaql/utilities/logged_errors.py). To see an error's DETAIL while diagnosing, a superuser session runs SET log_error_verbosity TO 'default' (quoted: an unquoted DEFAULT is the command line's terse); ALTER SYSTEM does not change it

## Allowing db access outside the container
If you wish to gain access to the database outside of your container then please add the argument

    -p 5432:5432 \

This will open up the database port to be accessible outside. You can use psql to hook up to the database, we recommend installing on centos as follows

    dnf install postgresql

And then accessing the database as such

    psql -U postgres -h 127.0.0.1 -p 5432 -d jaaql

You will then be prompted for a password

## Using HTTPS
If you wish to use https please adjust the 'docker run' command to have the following arguments. The email is used by certbot for registration and recovery contact. An email will also be sent if the certificates cannot auto renew. Please do not remove the -p 80:80 argument as we require port 80 open so those accessing the website with http are redirected to https

    -p 443:443 \
    -e IS_HTTPS=TRUE \
    -e HTTPS_EMAIL=mail@example.com \
    --mount type=bind,source="$(pwd)"/letsencrypt,target=/etc/letsencrypt \

If you take a container that has been ran using IS_HTTPS=TRUE and run it with IS_HTTPS=FALSE you will lose the certificates and need to reconfigure. It is recommended that you backup your certificate

## Extending JAAQL
For those who wish to use JAAQL as a package, there is an example Dockerfile (Dockerfile-extend) that when built will run your app in the same way as JAAQL is ran (gunicorn, nginx, pypy, https etc.). Please make sure there is a wsgi.py in your project base which has a build_app function that returns a flask object. For example  
  
    from jaaql.jaaql import create_app

    def build_app(*args, **kwargs):
        return create_app(is_gunicorn=True, **kwargs)
    
For a better example please see the example application at https://github.com/JAAQL/JAAQL-example-app  
Please note the use of INSTALL_PATH in the Dockerfile. Setting this correctly is essential. Please place any requirements in requirement.txt in your projects base file and they will be installed. Using pip will not work as the image is based on pypy  

# Troubleshooting
If you are seeing a 404 when trying to access http(s)://your_address/swagger/jaaql_internal_api.html, you have likely not replaced the server address in the run command

# Local DEV

    docker run -p 127.0.0.1:80:80 -e LOG_TO_OUTPUT=TRUE -e POSTGRES_PASSWORD=123456 -e JAAQL_LOCAL_INSTALL=TRUE -e JAAQL_DEV_UNSAFE_POSTGRES=TRUE -e JAAQL_VAULT_PASSWORD=pa55word jaaql/jaaql-middleware-python

JAAQL_DEV_UNSAFE_POSTGRES=TRUE says this is a developer's box: Docker Desktop delivers the published port from the bridge gateway 172.17.0.1, which counts as the box itself only then (the password log-in, the bypass keys, no rate limits), and PostgreSQL runs without fsync, as the database is thrown away. Publishing on 127.0.0.1 keeps other machines on the network out of a box that trusts its host

It is also recommended to use the jaaql_docker.bat for rapid local dev rebuild and testing
