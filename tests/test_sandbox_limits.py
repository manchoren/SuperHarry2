import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import patch

from scripts.sandbox_disk import _wsl, disk_budget, serve_workspace_disks
from scripts.skill_sandbox import run_skill
from superharry.sandbox_limits import GIB, MIB, artifact_limit, docker_limits


class SandboxLimitsTests(TestCase):
    def test_disk_commands_do_not_open_console_windows(self):
        stop = Event()
        with TemporaryDirectory() as directory, patch("scripts.sandbox_disk.subprocess.run") as run:
            queue = Path(directory)
            (queue / ("a" * 32 + ".ready")).touch()
            run.return_value.stdout = b"ok"
            self.assertEqual(_wsl("echo", "ok"), "ok")
            run.return_value.stdout = ""
            with patch("scripts.sandbox_disk.time.sleep", side_effect=lambda _: stop.set()):
                serve_workspace_disks(queue, stop)
            self.assertEqual([call.args[0][0] for call in run.call_args_list], ["wsl.exe", "docker"])
            for call in run.call_args_list:
                self.assertEqual(call.kwargs["creationflags"], subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    def test_default_limits_and_actual_free_space(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(docker_limits(), [
                "--cpus=2", "--memory=4294967296", "--memory-swap=4294967296", "--pids-limit=256",
            ])
            self.assertEqual(artifact_limit(), 256 * MIB)
            self.assertEqual(disk_budget(500 * GIB, 700 * GIB), 256 * GIB)
            self.assertEqual(disk_budget(150 * GIB, 700 * GIB), 130 * GIB)
            self.assertEqual(disk_budget(700 * GIB, 90 * GIB), 70 * GIB)
            with self.assertRaises(OSError):
                disk_budget(20 * GIB, 900 * GIB)

    def test_concurrent_slots_share_available_capacity(self):
        with patch.dict(os.environ, SANDBOX_MAX_CONCURRENT="2", SANDBOX_MIN_FREE_DISK="10g"):
            self.assertEqual(disk_budget(110 * GIB, 500 * GIB), 50 * GIB)

    def test_lower_operator_limit_is_applied_before_dispatch(self):
        with patch.dict(os.environ, SANDBOX_MAX_ARTIFACT_SIZE="8m", DJANGO_SKILL_OUTPUT_MAX_BYTES="4194304"):
            self.assertEqual(artifact_limit(), 4 * MIB)
            result = run_skill({"output_max_bytes": 8 * MIB})
            self.assertEqual(result["reason"], "invalid_output_limits")
            self.assertIn("4194304", result["message"])
