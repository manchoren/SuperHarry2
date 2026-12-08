import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.test import SimpleTestCase


class WindowsSkillWorkerStartupTests(SimpleTestCase):
    def test_deployment_launches_worker_with_the_configured_spool(self):
        from scripts.deploy import windows_worker_command

        with TemporaryDirectory() as directory:
            spool = Path(directory).resolve()
            command = windows_worker_command(spool)

            self.assertEqual(command[-3:], ["scripts/run_skill_jobs.py", "--spool", str(spool)])

    def test_host_restart_registration_uses_onlogon_and_the_configured_spool(self):
        from scripts.deploy import install_windows_startup_task

        with TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            spool = (root / "spool").resolve()
            script = root / "scripts" / "start_windows_skill_worker.ps1"

            with patch("scripts.deploy.subprocess.run") as run:
                install_windows_startup_task(root, spool, script)

            command = run.call_args.args[0]
            scheduled_action = " ".join(command)
            self.assertIn("/SC", command)
            self.assertIn("ONLOGON", scheduled_action)
            self.assertIn(str(script), scheduled_action)
            self.assertIn(str(spool), scheduled_action)

    def test_duplicate_worker_startup_keeps_the_existing_spool_lock(self):
        from scripts.deploy import windows_worker_command
        from scripts.worker_lock import lock_spool

        with TemporaryDirectory() as directory:
            spool = Path(directory).resolve()
            command = windows_worker_command(spool)

            with lock_spool(spool):
                with self.assertRaises((OSError, BlockingIOError)):
                    with lock_spool(spool):
                        self.fail("duplicate startup acquired the existing spool lock")

            self.assertEqual(command[-1], str(spool))
