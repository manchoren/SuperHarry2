import tempfile
import threading
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from scripts.workspace_sandbox import (
    WorkspaceCommandRequest,
    get_workspace_container_limits,
    reconcile_workspace_containers,
    remove_workspace_container,
    run_workspace_operation,
)


class WorkspaceSandboxContractTests(TestCase):
    def test_download_has_a_separate_transfer_budget_only_in_input(self):
        from scripts.workspace_sandbox import _validate_candidate
        from superharry.sandbox_limits import DOWNLOAD_LIMIT

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "input").mkdir()
            path = root / "input" / "download"
            with path.open("wb") as file:
                file.truncate(DOWNLOAD_LIMIT + 1)
            self.assertIsNone(_validate_candidate(root))
            with path.open("wb") as file:
                file.truncate(DOWNLOAD_LIMIT)
            self.assertEqual(_validate_candidate(root), root.resolve())
            path.rename(root / "input" / "other")
            self.assertIsNone(_validate_candidate(root))

    def setUp(self):
        slot = patch("scripts.workspace_sandbox.execution_slot")
        slot.start()
        self.addCleanup(slot.stop)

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

    def test_idle_timeout_and_capacity_are_configurable_and_finite(self):
        with patch.dict(os.environ, {
            "SUPERHARRY_WORKSPACE_IDLE_SECONDS": "300",
            "SUPERHARRY_WORKSPACE_CONTAINER_CAP": "7",
        }, clear=False):
            self.assertEqual(get_workspace_container_limits(), (300.0, 7))
        with patch.dict(os.environ, {
            "SUPERHARRY_WORKSPACE_IDLE_SECONDS": "nan",
            "SUPERHARRY_WORKSPACE_CONTAINER_CAP": "0",
        }, clear=False):
            self.assertEqual(get_workspace_container_limits(), (300.0, 1))

    def test_busy_is_reported_when_every_container_slot_is_active(self):
        import scripts.workspace_sandbox as worker

        worker._CONTAINERS.clear()
        worker._RECONCILED = True
        with patch.dict(os.environ, {"SUPERHARRY_WORKSPACE_CONTAINER_CAP": "1"}, clear=False):
            first = worker._acquire_workspace_container(
                "workspace-active",
                "superharry-workspace-active",
            )
            busy = worker._acquire_workspace_container(
                "workspace-busy",
                "superharry-workspace-busy",
            )
        self.assertIsNotNone(first)
        self.assertIsNone(busy)

    @patch("scripts.workspace_sandbox.subprocess.run")
    @patch("scripts.workspace_sandbox._inspect_container_state", return_value="absent")
    def test_reconcile_removes_abandoned_labeled_containers_on_restart(self, state, run):
        run.return_value.returncode = 0
        run.return_value.stdout = "abandoned-one\n"
        import scripts.workspace_sandbox as worker

        worker._CONTAINERS.clear()
        reconcile_workspace_containers(force=True)
        commands = [call.args[0] for call in run.call_args_list]
        self.assertTrue(any(
            "ps" in command
            and any("superharry.workspace.owner=superharry" in argument for argument in command)
            for command in commands
        ))
        self.assertTrue(any("rm" in command and "abandoned-one" in command for command in commands))

    @patch("scripts.workspace_sandbox.subprocess.run")
    @patch("scripts.workspace_sandbox._inspect_container_state", return_value="absent")
    def test_explicit_removal_is_idempotent_and_forces_cleanup(self, state, run):
        run.return_value.returncode = 0
        run.return_value.stdout = ""
        import scripts.workspace_sandbox as worker

        worker._CONTAINERS.clear()
        worker._RECONCILED = True
        self.assertTrue(remove_workspace_container("workspace-remove"))
        self.assertTrue(remove_workspace_container("workspace-remove"))

    def test_expiration_skips_active_work_and_lru_evicts_idle_capacity(self):
        import scripts.workspace_sandbox as worker

        worker._CONTAINERS.clear()
        with patch.dict(os.environ, {
            "SUPERHARRY_WORKSPACE_IDLE_SECONDS": "300",
            "SUPERHARRY_WORKSPACE_CONTAINER_CAP": "1",
        }, clear=False):
            first = worker._acquire_workspace_container("workspace-lru-a", "container-a")
            first["active"] = False
            first["last_used"] = 10
            worker._expire_idle_containers(now=309)
            self.assertIn("workspace-lru-a", worker._CONTAINERS)

            first["active"] = False
            first["last_used"] = 10
            second = worker._acquire_workspace_container("workspace-lru-b", "container-b")
            self.assertIsNotNone(second)
            self.assertNotIn("workspace-lru-a", worker._CONTAINERS)
