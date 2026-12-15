#!/bin/sh
# The site's nginx configuration, /etc/nginx/conf.d/jaaql.conf, as the entrypoint writes it when there is none, IS_HTTPS changed or an
# older JAAQL wrote it:
#
#   sh nginx_site.sh <site file>
#
# from the box's environment: SERVER_ADDRESS, IS_HTTPS, IS_HTTPS_WILDCARD, SELF_CERTIFICATES, HSTS_PRELOAD, NO_CACHING, SENTINEL_URL,
# ALLOW_UNSAFE_INLINE_SCRIPTS, ALLOW_UNLIMITED_REQUESTS, INSTALL_PATH and JAAQL_DEV_UNSAFE_POSTGRES. It writes two servers on
# port 80, the site's (server_name SERVER_ADDRESS) and one for 127.0.0.1, localhost and [::1], and on an HTTPS box a third, nginx's default
# server for plain HTTP, which sends every Host the others do not name to the site's https address. set_web_config later replaces each
# server's section from its charset line on with the application's nginx.config (jaaql/mvc/model.py, _merge_web_config); what comes before
# the charset line stays as written here.
#
# The box itself, decided once, here, from the address of the TCP or QUIC connection ($realip_remote_addr), which no Host, X-Real-IP,
# X-Forwarded-For or Forwarded header a caller sends and no set_real_ip_from an application's nginx.config adds can change:
#   127.0.0.1 and ::1                  every tool on a box: the box runs the container with --net=host, so the host's reset_app.sh,
#                                      migrate.sh, the monitor under baton jaaql and the microcompiler's deployment run (http://localhost),
#                                      and the container's cron (http://127.0.0.1/api/cron) and BATON's cron jobs, webhooks and remote
#                                      procedures (http://localhost/api) all call from the loopback
#   a connection to the address        one of the box's own addresses calling itself, as Chrome does when it renders a document from the
#   it came from                       application's public address: only a process on the box can open a connection from an address the
#                                      box holds (the kernel drops such a packet from anywhere else, and TCP needs the handshake)
#   172.17.0.1, on a developer's box   the gateway of Docker's default bridge, from which Docker Desktop delivers everything that reaches a
#                                      published port: the developer's browser, microcompiler and monitor. A box says it is a developer's with
#                                      JAAQL_DEV_UNSAFE_POSTGRES=TRUE, which BATON's microcompiler sets on the container it starts and which
#                                      every box (initialize_box.sh) and every Azure environment pin to FALSE and devops' check_no_dev_flags.sh
#                                      refuses on a box. On a box that is not a developer's, 172.17.0.1 is a caller like any other
# Every other caller is outside, whatever Host it sends: the site's server and the localhost server carry the same rate limits, and the
# box itself is never counted against them (its key is empty), so a deploy is neither slowed nor refused. The verdict reaches JAAQL as
# X-JAAQL-Peer from every location that proxies to it: "box" with a key made at every start of the container, or "outside". Its map,
# $jaaql_peer, is not in this file but in conf.d/jaaql-peer.conf, which docker/nginx_peer.sh writes again at every start with a new key;
# set_web_config adds the verdict beside each proxy_pass to jaaql.sock in the application's config (with the proxy_set_header lines the
# location inherited, which a line of its own would cut off), and a request that sends X-JAAQL-Peer itself is refused, so JAAQL's bypass
# keys, /flush-cache, /cron, /build-time, PREVENT_ARBITRARY_QUERIES and a session's address binding follow the same verdict as the
# password log-in below (jaaql/mvc/box_peer.py). A location that passes no verdict makes every caller outside. X-Real-IP stays
# $remote_addr: the caller's address JAAQL records and binds a session to
SITE_FILE="$1"

CSP_CONNECT_SRC=""
if [ -z "${SENTINEL_URL}" ] || [ "$SENTINEL_URL" = "_" ] ; then
  echo "Setting up CSP to not allow remote sentinel calls from webapp"
else
  CSP_CONNECT_SRC=" connect-src 'self' $SENTINEL_URL;"
fi

SCRIPT_SRC_ATTR=""
if [ "$ALLOW_UNSAFE_INLINE_SCRIPTS" = "TRUE" ] ; then
  SCRIPT_SRC_ATTR=" script-src-attr 'unsafe-inline';"
fi

UPGRADE_INSECURE_REQUESTS=""
if [ "$IS_HTTPS" = "TRUE" ]; then
  UPGRADE_INSECURE_REQUESTS=" upgrade-insecure-requests;"
fi

CSP_HEADER="default-src 'self'; child-src 'none';$SCRIPT_SRC_ATTR$CSP_CONNECT_SRC frame-src 'self'; object-src 'self'; worker-src 'none'; form-action 'self'; frame-ancestors 'self'; style-src-attr 'unsafe-inline';$UPGRADE_INSECURE_REQUESTS"

SECURITY_HEADERS="    charset UTF-8;\n"
if [ "$NO_CACHING" = "TRUE" ]; then
  SECURITY_HEADERS=$SECURITY_HEADERS'    expires 0;\n'
  SECURITY_HEADERS=$SECURITY_HEADERS'    add_header Cache-Control "no-cache, no-store, must-revalidate";\n'
  SECURITY_HEADERS=$SECURITY_HEADERS'    add_header Pragma no-cache;\n'
fi
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "X-Frame-Options" "DENY";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "X-Content-Type-Options" "nosniff";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Referrer-Policy" "strict-origin-when-cross-origin";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Opener-Policy" "same-origin";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Embedder-Policy" "require-corp";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Cross-Origin-Resource-Policy" "same-site";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Permissions-Policy" "camera=(), display-capture=(), fullscreen=(), geolocation=(), interest-cohort=(), microphone=(), web-share=()";\n'
SECURITY_HEADERS=$SECURITY_HEADERS'    add_header "Content-Security-Policy" "'$CSP_HEADER'";\n'
HSTS_HEADER=""
if [ "$HSTS_PRELOAD" = "TRUE" ] && [ "$IS_HTTPS" = "TRUE" ]; then
  HSTS_HEADER='    add_header "Strict-Transport-Security" "max-age=63072000; includeSubDomains; preload";\n'
fi

# The rate limits of the site's server, written into both servers
write_limit() {
  if [ "$ALLOW_UNLIMITED_REQUESTS" != "TRUE" ]; then
    echo "        limit_req zone=$1;" >> $SITE_FILE
    echo "        limit_req_status 429;" >> $SITE_FILE
  fi
}

# JAAQL's /api/ location, the same in both servers
write_api_location() {
  echo "    location /api/ {" >> $SITE_FILE
  write_limit "jaaqllimit burst=10 delay=7"
  echo "        proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/;" >> $SITE_FILE
  echo "        proxy_set_header X-Real-IP         \$remote_addr;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-Proto \$scheme;" >> $SITE_FILE
  echo "        proxy_set_header Host              \$http_host;" >> $SITE_FILE
  echo "        proxy_set_header X-JAAQL-Peer      \$jaaql_peer;" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
}

# A frozen box (/internal/freeze, or started with IS_FROZEN=TRUE) answers every caller but the box itself 503, the site's pages and JAAQL
# alike, in both servers, until /internal/defrost: nginx looks for the file INSTALL_PATH/frozen at each request, so freezing and
# defrosting need no change to this file and no reload, and the rule sits before each server's charset, where set_web_config leaves it.
# The box's own tools (/internal/frozen and /internal/defrost among them), its cron and the rendering of documents go on as before.
# write_password_login_rule writes it after the refusal of X-JAAQL-Peer and before the password log-in's rewrite, which ends nginx's
# server rules, so that the anonymous log-in is frozen too. The 503 is write_error_pages' sentence with Retry-After, whose own request
# (nginx runs a server's rules again for it) the rule lets through
write_frozen_rule() {
  echo "    set \$jaaql_frozen \"\";" >> $SITE_FILE
  echo "    if (-f $INSTALL_PATH/frozen) { set \$jaaql_frozen \"frozen \$jaaql_peer \$jaaql_error_page\"; }" >> $SITE_FILE
  echo "    if (\$jaaql_frozen = \"frozen outside 0\") { return 503; }" >> $SITE_FILE
}

# The answers nginx gives of its own, before JAAQL sees the request: 403 to a password log-in from outside the box, 413 to a body over
# client_max_body_size and 429 from the rate limits are JAAQL's error body (error_code, message, ...) as JSON to a request for /api/, as
# JAAQL itself answers a client error, so that BATON hands them to the request's own error handler instead of taking nginx's HTML page for
# an unexpected answer; every other request keeps nginx's own page. A frozen box's 503 says in a sentence that the site is closed, with
# Retry-After, as text to /api/ (as JAAQL's own 503 while it secures its database) and as a page to the rest. They are written before each
# server's charset, where set_web_config leaves them, and hold in every location of the application's config that has no error_page of
# its own. The keys in the order JAAQL writes them
write_error_page() {
  echo "    location = /__jaaql_error__/$1/api {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  echo "        default_type application/json;" >> $SITE_FILE
  echo "        return $1 '{\"error_code\": $2, \"message\": \"$3\", \"table_name\": null, \"index\": null, \"column_name\": null, \"descriptor\": null, \"set\": null}';" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
  echo "    location = /__jaaql_error__/$1/page {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  echo "        return $1;" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
}

FROZEN__sentence="This site is closed for the moment by its administrators. Please try again later."
FROZEN__retry_after=300

write_error_pages() {
  for status in 403 413 429 503; do
    echo "    error_page $status /__jaaql_error__/$status/\$jaaql_error_body;" >> $SITE_FILE
  done
  write_error_page 403 1028 "A password log-in is answered only on the box itself"
  write_error_page 413 1032 "The request is larger than the server accepts"
  write_error_page 429 1033 "Too many requests at once. Please try again in a moment"
  echo "    location = /__jaaql_error__/503/api {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  echo "        default_type text/plain;" >> $SITE_FILE
  echo "        add_header Retry-After $FROZEN__retry_after always;" >> $SITE_FILE
  echo "        return 503 '$FROZEN__sentence';" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
  echo "    location = /__jaaql_error__/503/page {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  echo "        default_type text/html;" >> $SITE_FILE
  echo "        add_header Retry-After $FROZEN__retry_after always;" >> $SITE_FILE
  echo "        return 503 '<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"><title>Closed for the moment</title></head><body><p>$FROZEN__sentence</p></body></html>';" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
}

# JAAQL's password log-in (/api/oauth/token and /api/oauth/cookie) answers only the box itself. From anywhere else /api/oauth/token is
# refused and /api/oauth/cookie logs in as the anonymous account whatever its body says, which is the log-in BATON's public frames send
# (PUBLIC_CREDENTIALS in BATON.jaaql.ts, PASSWORD__anonymous in jaaql/constants.py), so no password sent from the internet is ever checked:
# no api_key and no JAAQL_ACCEPTANCE_PASSWORD. A request that sends X-JAAQL-Peer, the verdict nginx gives JAAQL, is refused before
# anything else, and a frozen box's 503 comes next (write_frozen_rule). The rule sits before each server's charset, as set_web_config
# replaces a server from its charset on with the application's nginx.config, and matches the normalised $uri, so no encoding, dot segment
# or doubled slash gets past it
write_password_login_rule() {
  echo "    if (\$http_x_jaaql_peer) { return 400; }" >> $SITE_FILE
  write_frozen_rule
  echo "    if (\$jaaql_password_login = refuse) { return 403; }" >> $SITE_FILE
  echo "    if (\$jaaql_password_login = anonymous) { rewrite ^ /__jaaql_anonymous_login__? last; }" >> $SITE_FILE
  echo "    location = /__jaaql_anonymous_login__ {" >> $SITE_FILE
  echo "        internal;" >> $SITE_FILE
  write_limit "jaaqllimit burst=40 delay=30"
  echo "        proxy_pass http://unix:$INSTALL_PATH/jaaql.sock:/oauth/cookie;" >> $SITE_FILE
  echo "        proxy_set_body '{\"username\": \"anonymous\", \"password\": \"jaaql_public_password\", \"remember_me\": true}';" >> $SITE_FILE
  echo "        proxy_set_header Content-Type      application/json;" >> $SITE_FILE
  echo "        proxy_set_header X-Real-IP         \$remote_addr;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-For   \$proxy_add_x_forwarded_for;" >> $SITE_FILE
  echo "        proxy_set_header X-Forwarded-Proto \$scheme;" >> $SITE_FILE
  echo "        proxy_set_header Host              \$http_host;" >> $SITE_FILE
  echo "        proxy_set_header X-JAAQL-Peer      \$jaaql_peer;" >> $SITE_FILE
  echo "    }" >> $SITE_FILE
  write_error_pages
}

echo "geo \$realip_remote_addr \$jaaql_peer_is_box_address {" >> $SITE_FILE
echo "    default    0;" >> $SITE_FILE
echo "    127.0.0.1  1;" >> $SITE_FILE
echo "    ::1        1;" >> $SITE_FILE
if [ "$JAAQL_DEV_UNSAFE_POSTGRES" = "TRUE" ]; then
  echo "    172.17.0.1 1;" >> $SITE_FILE
fi
echo "}" >> $SITE_FILE
# A regular expression with a back reference, which echo could turn into a control character
cat >> $SITE_FILE <<'EOF'
map "$realip_remote_addr/$server_addr" $jaaql_peer_is_own_address {
    default     0;
    ~^(.+)/\1$  1;
}
map "$jaaql_peer_is_box_address$jaaql_peer_is_own_address" $jaaql_peer_is_local {
    00       0;
    default  1;
}
map $jaaql_peer_is_local $jaaql_request_limit_key {
    1        "";
    default  $binary_remote_addr;
}
map "$jaaql_peer_is_local $uri" $jaaql_password_login {
    volatile;
    default                "";
    "0 /api/oauth/token"  refuse;
    "0 /api/oauth/cookie" anonymous;
}
map $request_uri $jaaql_error_body {
    ~^/api/  api;
    default  page;
}
map $uri $jaaql_error_page {
    volatile;
    ~^/__jaaql_error__/  1;
    default              0;
}
EOF
if [ "$ALLOW_UNLIMITED_REQUESTS" = "TRUE" ]; then
  echo "Allowing unlimited requests"
else
  echo "limit_req_zone \$jaaql_request_limit_key zone=jaaqllimit:10m rate=3r/s;" >> $SITE_FILE
  echo "limit_req_zone \$jaaql_request_limit_key zone=httplimit:10m rate=5r/s;" >> $SITE_FILE
fi
echo "server {" >> $SITE_FILE
if [ "$IS_HTTPS_WILDCARD" != "TRUE" ]; then
  echo "    listen 80;" >> $SITE_FILE
  echo "    listen [::]:80;" >> $SITE_FILE
fi
if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
  echo "    server_name $SERVER_ADDRESS *.$SERVER_ADDRESS;" >> $SITE_FILE
else
  echo "    server_name $SERVER_ADDRESS www.$SERVER_ADDRESS;" >> $SITE_FILE
fi
# www.<box> is the main address's other name: its certificate names both, and a request for it goes to the main address. Certbot's HTTP-01
# challenge for it still reaches Certbot's location: Certbot puts a rewrite ... break before this rule while it lasts
if [ "$IS_HTTPS" = "TRUE" ] ; then
  echo "    if (\$host = www.$SERVER_ADDRESS) { return 301 https://$SERVER_ADDRESS\$request_uri; }" >> $SITE_FILE
fi
write_password_login_rule
echo "$SECURITY_HEADERS$HSTS_HEADER" >> $SITE_FILE
echo "    root $INSTALL_PATH/www;" >> $SITE_FILE
echo "    index index.html;" >> $SITE_FILE
echo "    location / {" >> $SITE_FILE
write_limit "httplimit burst=24 delay=16"
echo "    }" >> $SITE_FILE
write_api_location
if [ "$IS_HTTPS_WILDCARD" = "TRUE" ] || [ "$SELF_CERTIFICATES" = "TRUE" ]; then
  echo "    # listen 443 ssl http2;" >> $SITE_FILE
fi
echo "}" >> $SITE_FILE
echo "" >> $SITE_FILE
# For plain HTTP to 127.0.0.1, localhost and [::1], the addresses the box's own tools use, and on a box that is not HTTPS every plain HTTP
# request whose Host no other server names: as rate limited as the site's server for every caller but the box itself
echo "server {" >> $SITE_FILE
echo "    listen 80;" >> $SITE_FILE
echo "    listen [::]:80;" >> $SITE_FILE
echo "    server_name 127.0.0.1 localhost [::1];" >> $SITE_FILE
write_password_login_rule
echo "$SECURITY_HEADERS" >> $SITE_FILE
echo "    root $INSTALL_PATH/www;" >> $SITE_FILE
write_api_location
echo "    index index.html;" >> $SITE_FILE
echo "    location / {" >> $SITE_FILE
write_limit "httplimit burst=24 delay=16"
echo "    }" >> $SITE_FILE
echo "}" >> $SITE_FILE

if [ "$IS_HTTPS_WILDCARD" = "TRUE" ]; then
  echo "server {" >> $SITE_FILE
  echo "    listen 80;" >> $SITE_FILE
  echo "    listen [::]:80;" >> $SITE_FILE
  echo "    server_name $SERVER_ADDRESS *.$SERVER_ADDRESS;" >> $SITE_FILE
  echo "    return 301 https://\$host\$request_uri;" >> $SITE_FILE
  echo "}" >> $SITE_FILE
fi

# On an HTTPS box, plain HTTP with a Host no other server names (the box's IP address, any other name, none) is sent to the site's https
# address instead of being served: in Certbot's layout the localhost server was otherwise nginx's default server for port 80 and served
# the application over plain HTTP to whatever Host a request sent. 127.0.0.1, localhost and [::1] stay the localhost server's, for the box's
# own tools, and the site's own names its server's or Certbot's redirect server's, whose HTTP-01 renewals reach Certbot's location there
if [ "$IS_HTTPS" = "TRUE" ]; then
  echo "" >> $SITE_FILE
  echo "server {" >> $SITE_FILE
  echo "    listen 80 default_server;" >> $SITE_FILE
  echo "    listen [::]:80 default_server;" >> $SITE_FILE
  echo "    server_name _;" >> $SITE_FILE
  echo "    return 301 https://$SERVER_ADDRESS\$request_uri;" >> $SITE_FILE
  echo "}" >> $SITE_FILE
fi

sed 's/\\n/\
/g' -i $SITE_FILE
exit 0
