import re
import threading
import signal

from gunicorn.glogging import Logger

worker_class = "gevent"
worker_connections = 100
enable_stdio_inheritance = True
proc_name = "jaaql-middleware-python"
preload_app = True

has_checked_for_install = False

# The addresses whose query string carries a key, a token, a person's e-mail address or a rendered document's id, the list nginx's access log
# leaves out as well (docker/nginx_access_log.sh): Keycloak's sign-in pages and e-mail action links, its end-session request, JAAQL's
# /oidc/logout (whose id_token_hint a caller may supply), /oidc/post-logout (state, a JWT) and /exchange-auth-code (response, the identity
# server's signed sign-in response), Keycloak's admin API, JAAQL's /documents and /rendered_documents (document_id), and
# any address whose query string has oauth_token= or BS_document_id=: the page JAAQL's own browser renders a document from, which every
# request of that page names in its Referer
_PRIVATE_PATH = r"(?:[^?#\s]*(?:/login-actions/|/protocol/openid-connect/logout|/oidc/logout|/oidc/post-logout|/exchange-auth-code" \
                r"|/admin/realms/)[^?#\s]*|[^?#\s]*/(?:rendered_)?documents" \
                r"|[^?#\s]*(?=\?(?:[^#\s]*&)?(?:oauth_token|BS_document_id)=))"
_PRIVATE_REQUEST = re.compile(r"^(\S+ " + _PRIVATE_PATH + r")\?.*?((?: HTTP/[0-9.]+)?)$")
_PRIVATE_URL = re.compile(r"^(" + _PRIVATE_PATH + r")[?#]")


class AccessLogger(Logger):
    """
    gunicorn's logger, whose access log (gunicorn_access.log) writes the request line of a request for one of the addresses above without
    its query string, and a Referer naming one of them without its query string; every other line, and every other field, as gunicorn
    writes it
    """

    def atoms(self, resp, req, environ, request_time):
        atoms = super().atoms(resp, req, environ, request_time)
        request = _PRIVATE_REQUEST.match(atoms["r"])
        if request:
            atoms["r"] = request.group(1) + request.group(2)
            atoms["q"] = ""
            if "{raw_uri}e" in atoms:
                atoms["{raw_uri}e"] = request.group(1).split(" ", 1)[1]
            if "{query_string}e" in atoms:
                atoms["{query_string}e"] = ""
        for key in ("f", "{referer}i", "{http_referer}e"):
            referer = _PRIVATE_URL.match(atoms[key]) if isinstance(atoms.get(key), str) else None
            if referer:
                atoms[key] = referer.group(1)
        return atoms


logger_class = AccessLogger


def on_starting(server):
    # Every line the master and the workers print reaches the log whole: one write per line (jaaql/utilities/line_output.py). Here, once
    # preload_app has loaded the app (and gevent's monkey patching) from the install path, and before any worker forks. Never in the way
    # of the boot: without it the lines are written as Python's streams write them
    try:
        from jaaql.utilities import line_output
        line_output.install()
    except Exception:
        import traceback
        traceback.print_exc()


def when_ready(server):
    # preload_app has already built the app in this master and no worker has forked yet, so installing
    # here starts every worker installed. The migrations manager's HTTP install still works as a fallback
    # if this raises - it installs inside one worker and then bounces the whole master through child_exit
    # below, which is a second gunicorn boot on every fresh container.
    try:
        server.app.wsgi().model.install_on_bootup()
    except Exception:
        import traceback
        traceback.print_exc()
    # Every boot, the first after an upgrade included: the anonymous account in no role but its own and with only what its public frames
    # use, registered unable to change JAAQL's own configuration (JAAQLModel.secure_on_bootup)
    try:
        server.app.wsgi().model.secure_on_bootup()
    except Exception:
        import traceback
        traceback.print_exc()


def post_worker_init(worker):
    import signal
    import gevent

    worker.wsgi.model.set_jaaql_lookup_connection()
    # Should the master have failed to secure database jaaql, the box serves only its own tools until a worker has (JAAQLModel.secure_on_bootup)
    worker.wsgi.model.keep_jaaql_database_secured()

    # The cache flush (/flush-cache sends the master SIGUSR1, which sends it on to every worker) runs in a greenlet of its own that gevent's
    # hub starts between greenlets, never inside what the worker is running. A handler installed by signal.signal runs between any two
    # bytecodes, also between print()'s text and its newline, where the lines reload_cache prints were joined to that line not yet complete
    gevent.signal_handler(signal.SIGUSR1, worker.wsgi.model.reload_cache)

    # The queries the master loaded at its boot are this worker's: a flush since (a deploy writes queries.json after the boot) reached the
    # workers of that moment only, never the master. Without notify: the flush has brought the anonymous account's rights up to date already
    if worker.wsgi.model.query_cache_is_stale():
        worker.wsgi.model.reload_cache(notify=False)


def child_exit(server, worker):
    global has_checked_for_install
    if not has_checked_for_install:
        import os
        if os.path.exists(os.path.join("vault", "was_installed")):
            os.unlink(os.path.join("vault", "was_installed"))
            has_checked_for_install = True
            print("Halting server. If this step fails, make sure you haven't started any non daemonic threads. When "
                  "creating your threads. Set daemon=True in the constructor to make sure the server can properly "
                  "restart")
            pid = server.pid
            threading.Thread(target=lambda: os.kill(pid, signal.SIGQUIT)).start()
    has_checked_for_install = True
