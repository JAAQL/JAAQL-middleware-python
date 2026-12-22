"""
The private keys the container makes at every start for its calls to the identity server (docker/generate_jwks.py) are root's alone: they are
in /tmp, where up to 5.3.43 every user of the container could read them.

    python -m unittest jaaql.test.test_generate_jwks
"""
import importlib.util
import os
import stat
import tempfile
import unittest
from unittest import mock

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "..", "docker", "generate_jwks.py")


@unittest.skipUnless(os.name == "posix" and os.path.isfile(SCRIPT), "needs docker/generate_jwks.py and a POSIX system")
class TestPrivateKeys(unittest.TestCase):

    def test_only_their_owner_reads_them(self):
        spec = importlib.util.spec_from_file_location("generate_jwks", SCRIPT)
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        with tempfile.TemporaryDirectory() as directory:
            paths = {name: os.path.join(directory, name) for name in ("KEY_FILE", "ENCRYPTION_KEY_FILE", "JWKS_FILE")}
            # One left by an older image in a container that is started again
            with open(paths["KEY_FILE"], "w") as f:
                f.write("an older key, longer than the new one" * 100)
            os.chmod(paths["KEY_FILE"], 0o644)
            with mock.patch.multiple(script, **paths):
                script.generate_and_store_keys()
            for name in ("KEY_FILE", "ENCRYPTION_KEY_FILE"):
                with self.subTest(name):
                    self.assertEqual(0o600, stat.S_IMODE(os.stat(paths[name]).st_mode))
                    with open(paths[name]) as f:
                        self.assertRegex(f.read(), r"\A-----BEGIN (RSA )?PRIVATE KEY-----\n[\s\S]+-----END (RSA )?PRIVATE KEY-----\n\Z")


if __name__ == "__main__":
    unittest.main()
