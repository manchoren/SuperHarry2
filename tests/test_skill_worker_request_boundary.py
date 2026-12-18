import json
import os
from pathlib import Path
import subprocess
import sys
from unittest import TestCase


class SkillWorkerRequestBoundaryTests(TestCase):
    def test_worker_accepts_eight_mib_json_and_rejects_one_byte_more(self):
        root = Path(__file__).resolve().parents[1]
        env = dict(os.environ, PYTHONPATH=str(root / "superharry"))
        prefix = b'{"operation":"workspace-command","padding":"'
        suffix = b'"}'
        for size, parsed in ((8 * 1024 * 1024, True), (8 * 1024 * 1024 + 1, False)):
            request = prefix + b"x" * (size - len(prefix) - len(suffix)) + suffix + b"\n"
            process = subprocess.run([sys.executable, str(root / "skill_worker.py")], input=request,
                                     capture_output=True, env=env, timeout=30, check=True)
            result = json.loads(process.stdout)
            self.assertEqual("stdout" in result, parsed)
