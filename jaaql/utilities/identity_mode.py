"""
Which way this box goes to its identity server (jaaql/utilities/post_quantum_identity.py), shown and switched. In the box's container, as root:

    identity-mode                  which way, and the box's certificate
    identity-mode post-quantum     checks the certificate and that the identity server answers on both its ports, then switches
    identity-mode classical        switches back

A switch is for the box and its realm together, within seconds: the realm must ask of its client what the box now sends (devops,
relay-edge/README.md). It takes effect at once in every worker, keeps everybody's session, and ends the sign-ins that were half way: those
people sign in again. nginx's proxy to Keycloak goes the same way, so its configuration is changed and reloaded; should nginx refuse it,
nothing is switched
"""
import contextlib
import os
import subprocess
import sys
from datetime import datetime, timezone

import requests
from cryptography import x509

from jaaql.utilities import post_quantum_identity as way

FILE__nginx = "/etc/nginx/conf.d/jaaql.conf"


class Refused(Exception):
    pass


def certificates_of(file: str) -> list:
    with open(way.path_of(file), "rb") as f:
        return x509.load_pem_x509_certificates(f.read())


def checked_connection() -> way.Connection:
    """The connection the box would use, its certificates post-quantum, of this box and not about to expire; or Refused"""
    try:
        chain = certificates_of(way.FILE__client)
        made = way.Connection()
    except way.Unusable as ex:
        raise Refused(str(ex))
    except Exception as ex:
        raise Refused("%s and %s cannot be used: %s" % (way.path_of(way.FILE__client), way.path_of(way.FILE__identity_ca), ex))
    expected, names = "CN=" + os.environ.get("SERVER_ADDRESS", ""), chain[0].subject.rfc4514_string()
    if names != expected:
        raise Refused("the box's certificate is %s, and Keycloak expects %s" % (names, expected))
    now = datetime.now(timezone.utc)
    if not chain[0].not_valid_before_utc <= now < chain[0].not_valid_after_utc:
        raise Refused("the box's certificate is valid from %s to %s" % (chain[0].not_valid_before_utc, chain[0].not_valid_after_utc))
    return made


def ask(connection: way.Connection):
    """Both ports of the identity server answer with the realm, the box's with the box's certificate and the browser's without one; or Refused"""
    server, realm = os.environ.get("KEYCLOAK_URL", ""), os.environ.get("KEYCLOAK_REALM", "")
    browser = requests.Session()
    browser.trust_env, browser.verify = False, way.path_of(way.FILE__identity_ca)
    browser.adapters.clear()
    browser.mount("https://", way._Adapter(way.trusting_our_authority(browser.verify)))
    for session, port in ((connection.session, way.PORT__box), (browser, way.PORT__browser)):
        address = way.address(server.rstrip("/") + "/realms/" + realm + "/.well-known/openid-configuration", port)
        try:
            answer = session.get(address, timeout=(3, 10), allow_redirects=False)
        except requests.exceptions.RequestException as ex:
            raise Refused("%s does not answer: %s" % (address, ex))
        if answer.status_code != 200:
            raise Refused("%s answers %d" % (address, answer.status_code))


def write(file: str, content: str):
    """The whole file or none of it, keeping its mode"""
    with open(file + ".new", "w") as f:
        f.write(content)
        f.flush()
        os.fsync(f.fileno())
    if os.path.exists(file):
        os.chmod(file + ".new", os.stat(file).st_mode & 0o777)
    os.replace(file + ".new", file)


def nginx(*arguments):
    return subprocess.run(["nginx", *arguments], capture_output=True, text=True)


def switch(on: bool):
    server = os.environ.get("KEYCLOAK_URL", "")
    with open(FILE__nginx) as f:
        before = f.read()
    after = way.proxied(before, server, on)
    if on:
        if not way.can_be_on():
            raise Refused("this box does not sign in with the FAPI flow (USE_FAPI_ADVANCED, without USE_OIDC_BASIC)")
        problem = way.proxy_problem(after, server)
        if problem:
            raise Refused(problem)
        ask(checked_connection())
    mode_before = None
    if os.path.exists(way.path_of(way.FILE__mode)):
        with open(way.path_of(way.FILE__mode)) as f:
            mode_before = f.read()
    try:
        if after != before:
            write(FILE__nginx, after)
            tested = nginx("-t")
            if tested.returncode != 0:
                raise Refused("nginx refuses the configuration: " + tested.stderr.strip())
        os.makedirs(way.FOLDER, mode=0o700, exist_ok=True)
        write(way.path_of(way.FILE__mode), (way.MODE__post_quantum if on else way.MODE__classical) + "\n")
        if after != before:
            reloaded = nginx("-s", "reload")
            if reloaded.returncode != 0:
                raise Refused("nginx could not be reloaded: " + reloaded.stderr.strip())
    except BaseException:
        # Nothing half: the configuration and the mode as they were, so that the next reload does not take nginx the other way
        write(FILE__nginx, before)
        if mode_before is None:
            with contextlib.suppress(FileNotFoundError):
                os.remove(way.path_of(way.FILE__mode))
        else:
            write(way.path_of(way.FILE__mode), mode_before)
        raise


def show():
    print(way.MODE__post_quantum if way.is_on() else way.MODE__classical)
    if os.path.exists(way.path_of(way.FILE__client)):
        leaf = certificates_of(way.FILE__client)[0]
        print("certificate %s, %s, until %s (%d days)" % (leaf.subject.rfc4514_string(), way.algorithm_of(leaf) or "not post-quantum",
              leaf.not_valid_after_utc.strftime("%Y-%m-%d"), (leaf.not_valid_after_utc - datetime.now(timezone.utc)).days))


def main(arguments: list) -> int:
    try:
        if arguments in ([way.MODE__post_quantum], [way.MODE__classical]):
            switch(arguments[0] == way.MODE__post_quantum)
        elif arguments:
            print("usage: identity-mode [%s|%s]" % (way.MODE__post_quantum, way.MODE__classical), file=sys.stderr)
            return 2
        show()
        return 0
    except (Refused, way.Unusable, OSError, ValueError) as ex:
        print("identity-mode: " + str(ex), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
