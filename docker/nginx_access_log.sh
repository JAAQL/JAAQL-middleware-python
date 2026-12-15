#!/bin/sh
# nginx's access log leaves out the query string of the requests whose address carries a key, a token, a person's e-mail address or a
# rendered document's id in it, in the request line and in the Referer field, and writes every other line exactly as before. The
# entrypoint runs this on every boot:
#
#   sh nginx_access_log.sh <nginx.conf> <map file in conf.d>
#
# The addresses (the same list as the identity server's nginx, devops keycloak/identity-nginx-access-log.conf):
#   .../login-actions/...                   Keycloak's e-mail action links (verify e-mail, reset password, execute actions, invitations:
#                                           action-token?key=<JWT holding the person's Keycloak id and, for a verify-e-mail link, their
#                                           e-mail address>, usable until it is used or expires), and every other page of its sign-in,
#                                           which an application's /realms/ proxy (BATON's nginx.config) passes on to the identity server
#   .../protocol/openid-connect/logout      Keycloak's end-session request, which /oidc/logout sends with the person's ID token as
#                                           id_token_hint (name, e-mail address, session id)
#   .../oidc/logout                         JAAQL's own sign-out route (/api/oidc/logout), which takes a caller's id_token_hint
#   .../admin/realms/...                    Keycloak's admin API, whose user lookup takes the e-mail address as ?username= (it reaches the
#                                           identity server's nginx, never an application box's: listed so that both lists are the same)
#   .../documents, .../rendered_documents   JAAQL's document routes (/api/documents, /api/rendered_documents), whose document_id names a
#                                           rendered document (invoices, reports of pupils)
#   .../exchange-auth-code                  JAAQL's sign-in route (/api/exchange-auth-code), whose response= is the identity server's signed
#                                           sign-in response (a JWT holding its session id)
#   .../oidc/post-logout                    JAAQL's sign-out return (/api/oidc/post-logout), whose state= is a JWT of the sign-out
#   any address whose query string has      the page JAAQL's own browser renders a document from: BS_document_id is the document's id, and
#   oauth_token= or BS_document_id=         up to JAAQL 5.3.39 oauth_token was the requester's working session token. Every request the
#                                           page makes names that address in its Referer (the page's own origin gets the whole address,
#                                           unless the site sends Referrer-Policy: strict-origin, as BATON's do from microcompiler 1.20.90)
# The identity server's list has the first four: no document address, and no other route of JAAQL's own, reaches it.
# Such a line keeps its method, path, protocol, status, size, time and every other field; the Referer field of a request made from such
# a page keeps the page's address without its query string. Keycloak's pages send Referrer-Policy: no-referrer, so a browser sends no
# Referer from them today; the Referer map does not rely on that realm setting.
#
# The map is a file of its own, written on every boot, as set_web_config and Certbot rewrite jaaql.conf. nginx.conf's log_format main is
# changed once: "$request" and "$http_referer" become the mapped variables (neither is there to match afterwards). The map gives "-" for
# a request without a Referer, as nginx writes an absent "$http_referer"
NGINX_CONF="$1"
MAP_FILE="$2"
cat > "$MAP_FILE" <<'EOF'
map $request $jaaql_access_log_request {
    default $request;
    "~^(?<jaaql_private_request>\S+ (?:[^?\s]*(?:/login-actions/|/protocol/openid-connect/logout|/oidc/logout|/oidc/post-logout|/exchange-auth-code|/admin/realms/)[^?\s]*|[^?\s]*/(?:rendered_)?documents|[^?\s]*(?=\?(?:\S*&)?(?:oauth_token|BS_document_id)=)))\?.*?(?<jaaql_private_protocol>(?: HTTP/[0-9.]+)?)$" "$jaaql_private_request$jaaql_private_protocol";
}
map $http_referer $jaaql_access_log_referer {
    default $http_referer;
    "" "-";
    "~^(?<jaaql_private_referer>(?:[^?#\s]*(?:/login-actions/|/protocol/openid-connect/logout|/oidc/logout|/oidc/post-logout|/exchange-auth-code|/admin/realms/)[^?#\s]*|[^?#\s]*/(?:rendered_)?documents|[^?#\s]*(?=\?(?:[^#\s]*&)?(?:oauth_token|BS_document_id)=)))[?#]" "$jaaql_private_referer";
}
EOF
sed -i 's/"\$request"/"$jaaql_access_log_request"/; s/"\$http_referer"/"$jaaql_access_log_referer"/' "$NGINX_CONF"
grep -q '"\$jaaql_access_log_request"' "$NGINX_CONF" || echo "nginx.conf has no log_format logging \"\$request\": the access log is left as it is and may record a key, a token or an e-mail address in a request's address"
grep -q '"\$jaaql_access_log_referer"' "$NGINX_CONF" || echo "nginx.conf has no log_format logging \"\$http_referer\": the access log's Referer field is left as it is"
exit 0
