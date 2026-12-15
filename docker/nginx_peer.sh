#!/bin/sh
# nginx's verdict on who is the box itself, as JAAQL believes it, made again at every start of the container:
#
#   sh nginx_peer.sh <nginx conf file> <key file>
#
# A new key of 32 random bytes goes into the key file, which JAAQL reads (jaaql/mvc/box_peer.py), and into the nginx conf file, which writes
# the verdict that every location proxying to JAAQL passes on: "box <key>" for the box itself and "outside" for every other caller
# ($jaaql_peer_is_local, docker/nginx_site.sh). JAAQL takes a request for the box's only when it carries this boot's key, so a location that
# does not pass the verdict (one an older JAAQL wrote, a hand-made one) makes every caller outside, never the box: a caller's own X-JAAQL-Peer
# names no key it can know. Up to 5.3.40 the verdict was the word box, which such a location passed on from the caller. Both files are
# readable by root alone (nginx's master process, JAAQL and its services run as root); the key is never on a command line, in jaaql.conf or in
# a log, and JAAQL's own processes that call gunicorn's socket directly send it as nginx does
umask 077
mkdir -p "$(dirname "$2")"
KEY=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
if [ ${#KEY} -ne 64 ]; then
  echo "Could not make the key of nginx's verdict on who is the box itself" >&2
  exit 1
fi
printf '%s\n' "$KEY" > "$2.new"
mv -f "$2.new" "$2"
{
  printf 'map $jaaql_peer_is_local $jaaql_peer {\n'
  printf '    1        "box %s";\n' "$KEY"
  printf '    default  outside;\n'
  printf '}\n'
} > "$1.new"
mv -f "$1.new" "$1"
exit 0
