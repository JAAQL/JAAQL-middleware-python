"""
Who reaches the container's PostgreSQL, and how (docker/entrypoint.sh). Up to 5.3.40 pg_hba.conf trusted every TCP connection from 127.0.0.1
and ::1 and PostgreSQL listened on every address: on a box, which runs the container with --net=host, any process on the host, of any user,
was let in as postgres without a password, and port 5432 took password log-ins on the host's public addresses. Now only the Unix socket in
the container is trusted, every TCP connection gives a password, pg_hba.conf is written again at every start (it is on the data volume, so a
data directory an older image made keeps its own until then), and PostgreSQL listens on the loopback only, except on a developer's box
(JAAQL_DEV_UNSAFE_POSTGRES=TRUE) or when POSTGRES_LISTEN_ADDRESSES says otherwise. The socket itself is for root and postgres: up to 5.3.43
every user in the container, nginx's workers among them, was let in through it as postgres.

    python -m unittest jaaql.test.test_postgres_access

Needs sh and docker/entrypoint.sh (or the image's /entrypoint.sh); TestTheSocket starts a PostgreSQL of its own for a moment and runs as root
in the image. The real server's answers are checked on a booted box
"""
import glob
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest

ENTRYPOINT = next((p for p in (os.path.join(os.path.dirname(__file__), "..", "..", "docker", "entrypoint.sh"), "/entrypoint.sh")
                   if os.path.isfile(p)), None)
OLD_PG_HBA = """local   all             all                                     trust
host    all             all             127.0.0.1/32            trust
host    all             all             ::1/128                 trust
local   replication     all                                     trust
host    replication     all             127.0.0.1/32            trust
host    replication     all             ::1/128                 trust
host all all all scram-sha-256
"""


@unittest.skipUnless(ENTRYPOINT and shutil.which("sh"), "needs docker/entrypoint.sh and sh")
class TestPostgresTrustsTheSocketOnly(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        with open(ENTRYPOINT, encoding="utf-8") as f:
            cls.text = f.read()

    def part(self, start, end):
        return self.text[self.text.index(start):self.text.index(end)]

    def run_sh(self, script, **environ):
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **environ}
        return subprocess.run(["sh", "-e", "-c", script], env=env, check=True, capture_output=True, text=True).stdout

    def test_only_the_unix_socket_is_trusted(self):
        quoted = re.search(r"(?m)^PG_HBA__lines='([^']*)'$", self.text).group(1)
        rules = [line.split() for line in quoted.splitlines()]
        self.assertEqual([["local", "all", "all", "trust"], ["local", "replication", "all", "trust"],
                          ["host", "all", "all", "all", "scram-sha-256"]], rules)
        self.assertNotRegex(self.text, r"(?m)^\s*echo \"host\s.*trust")

    def test_every_start_writes_pg_hba_again(self):
        # A data directory an older image made, or a restore brought, trusts the TCP loopback until the next start; that start writes it
        # again before PostgreSQL starts, and says so once
        script = (self.part("PG_HBA__lines='", "\n# Every database records") + "\n"
                  + self.part("# pg_hba.conf is on the data volume", "\n# PostgreSQL listens on the loopback only"))
        self.assertLess(self.text.index("# pg_hba.conf is on the data volume"), self.text.index("docker-entrypoint.sh postgres "))
        with tempfile.TemporaryDirectory() as data:
            with open(os.path.join(data, "PG_VERSION"), "w") as f:
                f.write("18\n")
            with open(os.path.join(data, "pg_hba.conf"), "w") as f:
                f.write(OLD_PG_HBA)
            printed = self.run_sh(script, PG_DATA_DIR=data)
            self.assertEqual("PostgreSQL's pg_hba.conf rewritten: only the Unix socket is trusted, every TCP connection gives a password\n",
                             printed)
            with open(os.path.join(data, "pg_hba.conf")) as f:
                written = f.read()
            self.assertNotIn("127.0.0.1", written)
            self.assertNotIn("::1", written)
            self.assertEqual(2, written.count("trust"))
            self.assertTrue(all(line.startswith("local ") for line in written.splitlines() if line.endswith("trust")))
            # Once right, it is left alone
            self.assertEqual("", self.run_sh(script, PG_DATA_DIR=data))
        with tempfile.TemporaryDirectory() as data:
            # No cluster yet: nothing is written (initdb and write_pg_hba come first)
            self.assertEqual("", self.run_sh(script, PG_DATA_DIR=data))
            self.assertFalse(os.path.exists(os.path.join(data, "pg_hba.conf")))

    def test_postgres_listens_on_the_loopback_unless_told_otherwise(self):
        script = self.part("PG_LISTEN_ADDRESSES=localhost", "\n# max_connections is given here") + '\necho "$PG_LISTEN_ADDRESSES"'
        for environ, expected in [({}, "localhost"), ({"JAAQL_DEV_UNSAFE_POSTGRES": "FALSE"}, "localhost"),
                                  ({"JAAQL_DEV_UNSAFE_POSTGRES": "TRUE"}, "*"), ({"POSTGRES_LISTEN_ADDRESSES": "*"}, "*"),
                                  ({"POSTGRES_LISTEN_ADDRESSES": "127.0.0.1,10.0.0.5"}, "127.0.0.1,10.0.0.5")]:
            with self.subTest(environ=environ):
                self.assertEqual(expected + "\n", self.run_sh(script, **environ))
        self.assertIn('docker-entrypoint.sh postgres -c "listen_addresses=$PG_LISTEN_ADDRESSES" ', self.text)


POSTGRES = next(iter(sorted(glob.glob("/usr/lib/postgresql/*/bin/postgres"), reverse=True)), None)


@unittest.skipUnless(ENTRYPOINT and POSTGRES and hasattr(os, "geteuid") and os.geteuid() == 0, "needs the image's PostgreSQL, as root")
class TestTheSocket(unittest.TestCase):

    def test_only_root_and_postgres_connect_through_it(self):
        with open(ENTRYPOINT, encoding="utf-8") as f:
            permissions = re.search(r"(?m)^docker-entrypoint.sh postgres .* -c (unix_socket_permissions=\S+) ", f.read()).group(1)
        directory = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, directory)
        shutil.chown(directory, "postgres")
        # The directory is everyone's to enter, as /var/run/postgresql is
        os.chmod(directory, 0o755)
        data = os.path.join(directory, "data")
        as_postgres = {"user": "postgres", "group": "postgres", "extra_groups": [], "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        subprocess.run([os.path.join(os.path.dirname(POSTGRES), "initdb"), "--no-sync", "-A", "trust", "-U", "postgres", data], check=True,
                       cwd="/", **as_postgres)
        server = subprocess.Popen([POSTGRES, "-D", data, "-k", directory, "-p", "5499", "-c", "listen_addresses=", "-c", permissions], cwd="/",
                                  **as_postgres)
        self.addCleanup(server.wait)
        self.addCleanup(server.terminate)

        def connects_as(user):
            return subprocess.run(["psql", "-X", "-h", directory, "-p", "5499", "-U", "postgres", "-Atc", "SELECT 1"], user=user, extra_groups=[],
                                  capture_output=True, text=True, cwd="/")

        deadline = time.monotonic() + 30
        while connects_as("root").returncode != 0 and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual("1\n", connects_as("root").stdout)
        self.assertEqual("1\n", connects_as("postgres").stdout)
        refused = connects_as("nginx")
        self.assertNotEqual(0, refused.returncode)
        self.assertIn("Permission denied", refused.stderr)


if __name__ == "__main__":
    unittest.main()
