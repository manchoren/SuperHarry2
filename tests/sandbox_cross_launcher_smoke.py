"""Check shared admission while an isolated synthetic skill is running."""
import os
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch
from uuid import uuid4
from pathlib import Path

from scripts.skill_sandbox import container_name, run_skill
from scripts.workspace_sandbox import remove_workspace_container, run_workspace_command, workspace_container_name


def main():
    image = os.environ.get("SKILL_TEST_IMAGE", "superharry-skill-worker:local")
    # Do not interfere with an existing deployment or another test.
    existing = subprocess.run(
        ["docker", "inspect", "superharry-execution-slot-0"], capture_output=True, check=False,
    )
    if existing.returncode == 0:
        raise RuntimeError("Sandbox slot already in use; retry when idle.")
    identifier = uuid4()
    outcome = {}

    def run_synthetic_skill():
        outcome["skill"] = run_skill({
            "files": {"main.py": "import time; time.sleep(15); print('finished')"},
            "entrypoint": "main.py", "input": "",
        }, timeout=45, job_id=identifier, image=image)

    with patch.dict(os.environ, {"SANDBOX_MAX_CONCURRENT": "1", "WORKSPACE_WORKER_URL": ""}):
        thread = threading.Thread(target=run_synthetic_skill)
        thread.start()
        try:
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and thread.is_alive():
                inspect = subprocess.run(
                    ["docker", "inspect", "--format", "{{.State.Running}}", container_name(identifier)],
                    capture_output=True, text=True, check=False,
                )
                if inspect.returncode == 0 and inspect.stdout.strip() == "true":
                    break
                time.sleep(.2)
            else:
                raise AssertionError(f"Skill container did not start: {outcome}")
            result = run_workspace_command(b"", "printf busy", timeout=10, job_id=uuid4())
            assert result.get("reason") == "worker_busy", result
        finally:
            thread.join(timeout=90)
        assert not thread.is_alive(), "Synthetic skill did not finish"
        assert outcome.get("skill", {}).get("status") == "complete", outcome
        remaining = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}"],
            capture_output=True, text=True, check=True,
        )
        assert container_name(identifier) not in remaining.stdout.splitlines(), "Skill container was not removed"
    print("Workspace admission rejected while skill held the shared slot.")

    workspace_id = uuid4()
    workspace_result = {}
    with tempfile.TemporaryDirectory(prefix="cross-launcher-") as directory:
        candidate = Path(directory)
        for area in ("input", "working", "output"):
            (candidate / area).mkdir()

        def run_synthetic_workspace():
            workspace_result["value"] = run_workspace_command(
                candidate, "python3 -c \"import time; time.sleep(15); print('finished')\"",
                timeout=45, job_id=workspace_id,
            )

        # This isolated smoke must not reconcile or remove deployment workspaces.
        with patch.dict(os.environ, {"SANDBOX_MAX_CONCURRENT": "1", "WORKSPACE_WORKER_URL": ""}), \
                patch("scripts.workspace_sandbox._RECONCILED", True):
            thread = threading.Thread(target=run_synthetic_workspace)
            thread.start()
            try:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and thread.is_alive():
                    inspect = subprocess.run(
                        ["docker", "inspect", "--format", "{{.State.Running}}", workspace_container_name(workspace_id)],
                        capture_output=True, text=True, check=False,
                    )
                    if inspect.returncode == 0 and inspect.stdout.strip() == "true":
                        break
                    time.sleep(.2)
                else:
                    raise AssertionError(f"Workspace container did not start: {workspace_result}")
                busy = run_skill({"files": {"main.py": "print('unexpected')"},
                                  "entrypoint": "main.py", "input": ""}, image=image)
                assert busy.get("reason") == "worker_busy", busy
            finally:
                thread.join(timeout=90)
                assert not thread.is_alive(), "Synthetic workspace did not finish"
                assert remove_workspace_container(workspace_id), "Workspace cleanup failed"
            assert workspace_result.get("value", {}).get("status") == "complete", workspace_result
    print("Skill admission rejected while workspace held the shared slot.")


if __name__ == "__main__":
    main()
