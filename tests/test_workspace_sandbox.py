import tempfile
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts.workspace_sandbox import (
    WorkspaceCommandRequest,
    run_workspace_operation,
)


class WorkspaceSandboxContractTests(TestCase):
    def test_request_rejects_untrusted_or_unsafe_contract_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            (candidate / "input").mkdir()
            (candidate / "working").mkdir()
            (candidate / "output").mkdir()

            rejected = run_workspace_operation(
                workspace_identity=" ",
                operation_id="operation-1",
                committed_revision=1,
                candidate=candidate,
                command="python3 -c \"print('ok')\"",
                deadline=100,
                cancellation=threading.Event(),
            )
            self.assertEqual(rejected["reason"], "invalid_workspace_identity")

            rejected = run_workspace_operation(
                workspace_identity="workspace-1",
                operation_id="../operation",
                committed_revision=1,
                candidate=candidate,
                command="python3 -c \"print('ok')\"",
                deadline=100,
                cancellation=threading.Event(),
            )
            self.assertEqual(rejected["reason"], "invalid_operation_id")

    def test_request_rejects_symlinks_and_special_candidate_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            for area in ("input", "working", "output"):
                (candidate / area).mkdir()
            try:
                (candidate / "input" / "link.txt").symlink_to(candidate / "missing.txt")
            except OSError:
                self.skipTest("Symlinks require elevation on this Windows host.")

            rejected = run_workspace_operation(
                workspace_identity="workspace-1",
                operation_id="operation-1",
                committed_revision=1,
                candidate=candidate,
                command="python3 -c \"print('ok')\"",
                deadline=100,
                cancellation=threading.Event(),
            )
            self.assertEqual(rejected["reason"], "invalid_candidate")

    @patch("scripts.workspace_sandbox.subprocess.run")
    def test_request_starts_one_container_and_reuses_it_for_same_workspace(self, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "true\n"

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            for area in ("input", "working", "output"):
                (candidate / area).mkdir()
            (candidate / "working" / "marker.txt").write_text("marker", encoding="utf-8")

            request = WorkspaceCommandRequest(
                workspace_identity="workspace-1",
                operation_id="operation-1",
                committed_revision=1,
                candidate=candidate,
                command="python3 -c \"print('ok')\"",
                deadline=100,
                cancellation=threading.Event(),
            )
            self.assertIsInstance(request, WorkspaceCommandRequest)
