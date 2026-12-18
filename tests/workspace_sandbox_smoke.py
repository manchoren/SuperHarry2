"""Exercise workspace commands in disposable Docker containers."""

import subprocess
import tempfile
import threading
import os
import time
from pathlib import Path
from uuid import uuid4

from scripts.workspace_sandbox import (
    remove_workspace_container,
    reconcile_workspace_containers,
    run_workspace_command,
    workspace_container_name,
)


test_jobs = []


def _container_exists(name):
    result = subprocess.run(
        ["docker", "container", "inspect", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    return result.returncode == 0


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
        image_before = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Id}}", "superharry-workspace-worker:local"],
            text=True,
            timeout=15,
        ).strip()
        cold_started = time.perf_counter()
        result = run(
            candidate,
            "python3 -c \"from pathlib import Path; print(Path('/work/input/source.txt').read_text()); Path('/work/output/result.txt').write_text('saved')\"",
            timeout=10,
            job_id=shared_job,
        )
        cold_elapsed = time.perf_counter() - cold_started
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

        warm_started = time.perf_counter()
        result = run(
            candidate,
            "python3 -c \"open('/work/input/source.txt','w').write('changed')\"",
            timeout=10,
            job_id=shared_job,
        )
        warm_readonly_elapsed = time.perf_counter() - warm_started
        assert result["status"] == "failed", result
        assert (candidate / "input" / "source.txt").read_text(encoding="utf-8") == "readonly-source"

        warm_started = time.perf_counter()
        result = run(
            candidate,
            "python3 -c \"import socket; socket.create_connection(('192.0.2.1',80),timeout=1)\"",
            timeout=10,
            job_id=shared_job,
        )
        warm_offline_elapsed = time.perf_counter() - warm_started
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
        image_after = subprocess.check_output(
            ["docker", "image", "inspect", "-f", "{{.Id}}", "superharry-workspace-worker:local"],
            text=True,
            timeout=15,
        ).strip()
        assert image_before == image_after
        print(
            "Workspace Docker reuse evidence: "
            f"container={first_container} cold={cold_elapsed:.3f}s "
            f"warm_readonly={warm_readonly_elapsed:.3f}s "
            f"warm_offline={warm_offline_elapsed:.3f}s "
            "three_sequential_calls=true one_start=true no_pull=true no_build=true"
        )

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

        previous_idle = os.environ.get("SUPERHARRY_WORKSPACE_IDLE_SECONDS")
        previous_cap = os.environ.get("SUPERHARRY_WORKSPACE_CONTAINER_CAP")
        os.environ["SUPERHARRY_WORKSPACE_IDLE_SECONDS"] = "0.5"
        os.environ["SUPERHARRY_WORKSPACE_CONTAINER_CAP"] = "1"
        try:
            expiry_job = uuid4()
            result = run(
                candidate,
                "python3 -c \"open('/work/working/expiry.txt','w').write('committed')\"",
                timeout=10,
                job_id=expiry_job,
            )
            assert result["status"] == "complete", result
            first_expiry_container = subprocess.check_output(
                ["docker", "inspect", "-f", "{{.Id}}", workspace_container_name(expiry_job)],
                text=True,
                timeout=15,
            ).strip()
            threading.Event().wait(0.8)
            result = run(
                candidate,
                "python3 -c \"print(open('/work/working/expiry.txt').read())\"",
                timeout=10,
                job_id=expiry_job,
            )
            assert result["status"] == "complete", result
            assert result["stdout"].strip() == "committed", result
            replacement_container = subprocess.check_output(
                ["docker", "inspect", "-f", "{{.Id}}", workspace_container_name(expiry_job)],
                text=True,
                timeout=15,
            ).strip()
            assert replacement_container != first_expiry_container

            reconcile_workspace_containers(force=True)
            result = run(
                candidate,
                "python3 -c \"print(open('/work/working/expiry.txt').read())\"",
                timeout=10,
                job_id=expiry_job,
            )
            assert result["status"] == "complete", result
            assert result["stdout"].strip() == "committed", result

            active_job = uuid4()
            active_result = {}

            def hold_active():
                active_result["value"] = run(
                    candidate,
                    "python3 -c \"import time; time.sleep(2); print('active')\"",
                    timeout=10,
                    job_id=active_job,
                )

            thread = threading.Thread(target=hold_active)
            thread.start()
            for _ in range(50):
                if _container_exists(workspace_container_name(active_job)):
                    break
                threading.Event().wait(0.1)
            assert _container_exists(workspace_container_name(active_job))
            busy = run(candidate, "python3 -c \"print('busy')\"", timeout=10)
            assert "reason" in busy, busy
            assert busy["reason"] == "worker_busy", busy
            thread.join(timeout=12)
            assert active_result["value"]["status"] == "complete", active_result

            removed_job = uuid4()
            removal_result = {}

            def hold_for_removal():
                removal_result["value"] = run(
                    candidate,
                    "python3 -c \"import time; time.sleep(10); print('late')\"",
                    timeout=10,
                    job_id=removed_job,
                )

            removal_thread = threading.Thread(target=hold_for_removal)
            removal_thread.start()
            for _ in range(20):
                if _container_exists(workspace_container_name(removed_job)):
                    break
                threading.Event().wait(0.1)
            assert remove_workspace_container(removed_job) is True
            removal_thread.join(timeout=20)
            assert removal_result["value"]["status"] in {"cancelled", "failed", "timeout"}, removal_result
            assert not _container_exists(workspace_container_name(removed_job))

            lru_first = uuid4()
            lru_second = uuid4()
            result = run(candidate, "python3 -c \"print('lru-first')\"", timeout=10, job_id=lru_first)
            assert result["status"] == "complete", result
            first_name = workspace_container_name(lru_first)
            result = run(candidate, "python3 -c \"print('lru-second')\"", timeout=10, job_id=lru_second)
            assert result["status"] == "complete", result
            assert not _container_exists(first_name)
        finally:
            if previous_idle is None:
                os.environ.pop("SUPERHARRY_WORKSPACE_IDLE_SECONDS", None)
            else:
                os.environ["SUPERHARRY_WORKSPACE_IDLE_SECONDS"] = previous_idle
            if previous_cap is None:
                os.environ.pop("SUPERHARRY_WORKSPACE_CONTAINER_CAP", None)
            else:
                os.environ["SUPERHARRY_WORKSPACE_CONTAINER_CAP"] = previous_cap

        result = run(
            candidate,
            "python3 -c \"import os; print(open('/sys/fs/cgroup/cpu.max').read().strip()); print(open('/sys/fs/cgroup/memory.max').read().strip()); print(open('/sys/fs/cgroup/pids.max').read().strip())\"",
            timeout=10,
        )
        assert result["status"] == "complete", result
        assert "200000 100000" in result["stdout"], result
        assert "4294967296" in result["stdout"], result
        assert "256" in result["stdout"], result

        result = run(
            candidate,
            "python3 -c \"data=bytearray(256*1024*1024); print('allocated')\"",
            timeout=10,
        )
        assert result["status"] == "complete" and "allocated" in result["stdout"], result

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
