"""Exercise workspace commands in disposable Docker containers."""

import subprocess
import tempfile
import threading
from pathlib import Path
from uuid import uuid4

from scripts.workspace_sandbox import (
    remove_workspace_container,
    run_workspace_command,
    workspace_container_name,
)


test_jobs = []


def run(candidate, command, timeout=10, cancelled=None, job_id=None):
    if job_id is None:
        job_id = uuid4()
    test_jobs.append(job_id)
    result = run_workspace_command(
        candidate,
        command,
        timeout=timeout,
        cancelled=cancelled,
        job_id=job_id,
    )
    return result


def main():
    with tempfile.TemporaryDirectory(prefix="workspace-smoke-") as directory:
        candidate = Path(directory)
        for area in ("input", "working", "output"):
            (candidate / area).mkdir()
        (candidate / "input" / "source.txt").write_text("readonly-source", encoding="utf-8")

        shared_job = uuid4()
        result = run(
            candidate,
            "python3 -c \"from pathlib import Path; print(Path('/work/input/source.txt').read_text()); Path('/work/output/result.txt').write_text('saved')\"",
            timeout=10,
            job_id=shared_job,
        )
        assert result["status"] == "complete", result
        assert result["stdout"].strip() == "readonly-source", result
        assert (candidate / "output" / "result.txt").read_text(encoding="utf-8") == "saved"
        first_container = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", workspace_container_name(shared_job)],
            text=True,
            timeout=15,
        ).strip()
        first_started = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.State.StartedAt}}", workspace_container_name(shared_job)],
            text=True,
            timeout=15,
        ).strip()

        result = run(
            candidate,
            "python3 -c \"open('/work/input/source.txt','w').write('changed')\"",
            timeout=10,
            job_id=shared_job,
        )
        assert result["status"] == "failed", result
        assert (candidate / "input" / "source.txt").read_text(encoding="utf-8") == "readonly-source"

        result = run(
            candidate,
            "python3 -c \"import socket; socket.create_connection(('192.0.2.1',80),timeout=1)\"",
            timeout=10,
            job_id=shared_job,
        )
        assert result["status"] == "failed", result
        final_container = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.Id}}", workspace_container_name(shared_job)],
            text=True,
            timeout=15,
        ).strip()
        final_started = subprocess.check_output(
            ["docker", "inspect", "-f", "{{.State.StartedAt}}", workspace_container_name(shared_job)],
            text=True,
            timeout=15,
        ).strip()
        assert first_container == final_container, (first_container, final_container)
        assert first_started == final_started, (first_started, final_started)

        result = run(
            candidate,
            "python3 -c \"import subprocess; subprocess.Popen(['sh','-c','sleep 60']); print('child-started')\"",
            timeout=10,
            job_id=shared_job,
        )
        assert result["status"] == "complete", result
        assert result["stdout"].strip() == "child-started", result
        result = run(
            candidate,
            "python3 -c \"print('descendants-clean')\"",
            timeout=10,
            job_id=shared_job,
        )
        assert result["status"] == "complete", result
        assert result["stdout"].strip() == "descendants-clean", result

        result = run(
            candidate,
            "python3 -c \"import os; print(open('/sys/fs/cgroup/cpu.max').read().strip()); print(open('/sys/fs/cgroup/memory.max').read().strip()); print(open('/sys/fs/cgroup/pids.max').read().strip())\"",
            timeout=10,
        )
        assert result["status"] == "complete", result
        assert "50000 100000" in result["stdout"], result
        assert "134217728" in result["stdout"], result
        assert "32" in result["stdout"], result

        result = run(
            candidate,
            "python3 -c \"data=bytearray(256*1024*1024); print('allocated')\"",
            timeout=10,
        )
        assert result["status"] == "failed", result

        result = run(
            candidate,
            "python3 -c \"import time; time.sleep(60)\"",
            timeout=2,
        )
        assert result["status"] == "timeout", result

        cancellation = threading.Event()
        cancellation.set()
        result = run(candidate, "python3 -c \"import time; time.sleep(60)\"", timeout=10, cancelled=cancellation)
        assert result["status"] == "cancelled", result

        (candidate / "working" / "flood.py").write_text("print('x'*20000)\n", encoding="utf-8")
        result = run(candidate, "python3 /work/working/flood.py", timeout=120)
        assert result["status"] == "complete", result
        assert result["truncated"] is True, result
        assert len(result["stdout"].encode("utf-8")) <= 8192, result

    for job_id in test_jobs:
        remove_workspace_container(job_id)

    containers = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", "name=superharry-workspace-", "--format", "{{.Names}}"],
        text=True,
        timeout=15,
    )
    remaining = set(containers.splitlines())
    assert not remaining.intersection(workspace_container_name(job_id) for job_id in test_jobs), remaining
    print("Workspace sandbox smoke passed.")


if __name__ == "__main__":
    main()
