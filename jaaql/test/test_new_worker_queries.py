"""
A gunicorn worker made after a deploy's cache flush answers with the queries.json on disk, not with the one the master loaded when it booted
(docker/gunicorn_config.py, post_worker_init): the flush reaches the workers there are, never the master, and a worker made later, in place
of one that died, is a copy of the master. Every signed-in read it took ran the query of the version before.

    python -m unittest jaaql.test.test_new_worker_queries

The test of the container itself (a worker killed behind nginx) is not here
"""
import base64
import contextlib
import copy
import importlib.util
import io
import json
import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from jaaql.mvc import base_model
from jaaql.mvc.base_model import BaseJAAQLModel

GUNICORN_CONFIG = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docker", "gunicorn_config.py")


class Model(BaseJAAQLModel):
    """The model as far as its queries go: how it reads them and tells whether they are old is BaseJAAQLModel's own"""

    def __init__(self):
        self.query_caches, self.query_caches_mtime, self.db_cache = {}, None, None
        self.told, self.loads = 0, 0

    def set_jaaql_lookup_connection(self):
        pass

    def keep_jaaql_database_secured(self):
        pass

    def on_query_cache_loaded(self):
        self.told += 1

    def reload_cache(self, notify: bool = True):
        self.loads += 1
        super().reload_cache(notify)


@unittest.skipUnless(os.path.isfile(GUNICORN_CONFIG), "needs docker/gunicorn_config.py")
class TestNewWorkerQueries(unittest.TestCase):

    def setUp(self):
        spec = importlib.util.spec_from_file_location("jaaql_test_gunicorn_config", GUNICORN_CONFIG)
        self.config = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.config)
        directory = tempfile.TemporaryDirectory(prefix="jaaql-queries-")
        self.addCleanup(directory.cleanup)
        self.path = os.path.join(directory.name, "queries.json")
        for patch in (mock.patch.object(base_model, "PATH__query_cache", self.path), mock.patch("gevent.signal_handler")):
            patch.start()
            self.addCleanup(patch.stop)
        self.written = 1_790_000_000

    def write(self, sql: str, cut: bool = False):
        text = json.dumps({"application": "app", "queries": {"frame": [base64.b64encode(sql.encode("utf-8")).decode("ascii")]}})
        with open(self.path, "w", encoding="utf-8") as file:
            file.write(text[:-20] if cut else text)
        self.written += 60
        os.utime(self.path, (self.written, self.written))

    def booted_master(self) -> Model:
        master = Model()
        with contextlib.redirect_stdout(io.StringIO()):
            master.reload_cache(notify=False)
        master.loads = 0
        return master

    def worker_of(self, master: Model) -> Model:
        # What the fork gives a worker, then gunicorn's hook
        model = copy.copy(master)
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.config.post_worker_init(SimpleNamespace(wsgi=SimpleNamespace(model=model)))
        return model

    def test_a_worker_made_after_a_deploy_answers_with_the_new_queries(self):
        self.write("SELECT old")
        master = self.booted_master()
        self.write("SELECT new")
        worker = self.worker_of(master)
        self.assertEqual(["SELECT new"], worker.query_caches["queries"]["frame"])
        self.assertFalse(worker.query_cache_is_stale())
        # The deploy's flush has brought the anonymous account's rights up to date
        self.assertEqual((1, 0), (worker.loads, worker.told))
        self.assertEqual(["SELECT old"], master.query_caches["queries"]["frame"])

    def test_a_worker_made_while_the_master_s_queries_are_those_on_disk_loads_nothing(self):
        self.write("SELECT old")
        worker = self.worker_of(self.booted_master())
        self.assertEqual((["SELECT old"], 0), (worker.query_caches["queries"]["frame"], worker.loads))

    def test_a_worker_of_a_box_without_an_application_loads_nothing(self):
        worker = self.worker_of(self.booted_master())
        self.assertEqual(({}, 0), (worker.query_caches, worker.loads))

    def test_a_file_only_half_written_leaves_the_worker_the_master_s_queries(self):
        self.write("SELECT old")
        master = self.booted_master()
        self.write("SELECT new", cut=True)
        worker = self.worker_of(master)
        self.assertEqual(["SELECT old"], worker.query_caches["queries"]["frame"])
        # Still old, so the flush that follows the whole file, or a query it lacks, loads it
        self.assertTrue(worker.query_cache_is_stale())


if __name__ == "__main__":
    unittest.main()
