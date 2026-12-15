"""
A wipe (/internal/clean) whose install is cut off by a deadlock or the lock timeout, as when a service that connects again after the Postgres reboot
takes a lock the install needs, reboots Postgres and installs JAAQL again, up to three times in all, and says so on stderr; any other error, and
the third conflict, still fail the request as before.

    python -m unittest jaaql.test.test_clean_retry

Needs only the package's requirements: the reboot, the install and the restart that follows a wipe in a container are mocks.
"""
import io
import unittest
from contextlib import redirect_stderr
from unittest import mock

import psycopg

from jaaql.exceptions.http_status_exception import HttpStatusException
from jaaql.mvc import model as model_module
from jaaql.mvc.model import JAAQLModel

DEADLOCK = ("deadlock detected\nDETAIL:  Process 812 waits for AccessExclusiveLock on relation 16702 of database 16384; blocked by process 799.\n"
            "Process 799 waits for AccessShareLock on relation 16690 of database 16384; blocked by process 812.")


class Clean(unittest.TestCase):
    def wipe(self, install_outcomes):
        """Runs clean in a container with an install that raises (or returns) install_outcomes in turn; returns the reboots, installs and stderr"""
        jaaql_model = object.__new__(JAAQLModel)
        jaaql_model.is_container = True
        jaaql_model.vault = mock.Mock()
        jaaql_model.vault.get_obj.return_value = True
        installs = []

        def install(*args):
            outcome = install_outcomes[len(installs)]
            installs.append(args)
            if isinstance(outcome, BaseException):
                raise outcome

        jaaql_model.install = install
        err = io.StringIO()
        with mock.patch.object(JAAQLModel, "is_super_admin"), \
                mock.patch.object(model_module.subprocess, "call") as call, \
                mock.patch.object(model_module.DBPGInterface, "close_all_pools"), \
                mock.patch.object(model_module.DBPGInterface, "check_all_pools"), \
                mock.patch.object(model_module.os, "unlink"), \
                mock.patch.object(model_module.threading, "Thread") as restart, \
                redirect_stderr(err):
            try:
                jaaql_model.clean(mock.Mock())
                raised = None
            except Exception as ex:
                raised = ex
        reboots = [c for c in call.call_args_list if c.args == ("./pg_reboot.sh",)]
        return len(reboots), len(installs), err.getvalue(), raised, restart

    def test_a_deadlock_is_wiped_again(self):
        reboots, installs, err, raised, restart = self.wipe([HttpStatusException(DEADLOCK, 422), None])
        self.assertIsNone(raised)
        self.assertEqual((reboots, installs), (2, 2))
        self.assertIn("The wipe met a deadlock in attempt 1 of 3, so it reboots Postgres and installs JAAQL again", err)
        restart.assert_called_once()

    def test_psycopgs_deadlock_and_the_lock_timeout(self):
        reboots, installs, err, raised, _ = self.wipe([psycopg.errors.DeadlockDetected("deadlock detected"),
                                                       psycopg.errors.LockNotAvailable("canceling statement due to lock timeout"), None])
        self.assertIsNone(raised)
        self.assertEqual((reboots, installs), (3, 3))
        self.assertIn("met the lock timeout in attempt 2 of 3", err)

    def test_three_deadlocks_fail_the_wipe(self):
        reboots, installs, _, raised, restart = self.wipe([HttpStatusException(DEADLOCK, 422)] * 3)
        self.assertIsInstance(raised, HttpStatusException)
        self.assertEqual((reboots, installs), (3, 3))
        restart.assert_not_called()

    def test_another_error_fails_at_once(self):
        reboots, installs, err, raised, _ = self.wipe([HttpStatusException("relation \"account\" does not exist", 422), None])
        self.assertIsInstance(raised, HttpStatusException)
        self.assertEqual((reboots, installs, err), (1, 1, ""))


if __name__ == "__main__":
    unittest.main()
