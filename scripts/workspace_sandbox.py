"""Run one conversation workspace command in a disposable Docker container."""

import json
import subprocess
import threading
from pathlib import Path
from uuid import UUID, uuid4


MAX_REQUEST = 32 * 1024
MAX_WORKER_OUTPUT = 64 * 1024


def workspace_container_name(job_id):
    return f"superharry-workspace-{UUID(str(job_id)).hex}"


def remove_workspace_container(job_id):
    name = workspace_container_name(job_id)
    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        remaining = subprocess.run(
            ["docker", "ps", "-a", "--format", "{{.Names}}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
            text=True,
        )
        return name not in remaining.stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return False


def run_workspace_command(candidate, command, timeout=30, cancelled=None,
                          job_id=None, image="superharry-workspace-worker:local"):
    candidate = Path(candidate)
    if not isinstance(command, str) or not command.strip() or len(command.encode("utf-8")) > MAX_REQUEST:
        return {
            "status": "failed", "reason": "invalid_command",
            "stdout": "", "stderr": "", "exit_status": None,
            "truncated": False, "timed_out": False, "cancelled": False,
        }
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0.1 <= timeout <= 150:
        return {
            "status": "failed", "reason": "invalid_timeout",
            "stdout": "", "stderr": "", "exit_status": None,
            "truncated": False, "timed_out": False, "cancelled": False,
        }

    job_id = uuid4() if job_id is None else UUID(str(job_id))
    name = workspace_container_name(job_id)
    areas = {
        "input": candidate / "input",
        "working": candidate / "working",
        "output": candidate / "output",
    }
    for area in areas.values():
        area.mkdir(parents=True, exist_ok=True)

    payload = json.dumps({
        "operation": "workspace-command",
        "command": command,
        "execution_timeout": timeout,
    }, ensure_ascii=True).encode("utf-8")

    docker_command = [
        "docker", "run", "--rm", "--interactive", "--pull=never",
        "--name", name,
        "--network=none", "--ipc=none",
        "--cpus=0.5", "--memory=128m", "--memory-swap=128m",
        "--pids-limit=32",
        "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=10001:10001", "--log-driver=none",
        "--tmpfs=/tmp:rw,nosuid,nodev,size=16m,mode=1777",
        "--tmpfs=/work:rw,nosuid,nodev,size=16m,mode=1777",
        "--mount", f"type=bind,source={areas['input'].resolve()},target=/work/input,readonly",
        "--mount", f"type=bind,source={areas['working'].resolve()},target=/work/working",
        "--mount", f"type=bind,source={areas['output'].resolve()},target=/work/output",
        "--env", "PATH=/usr/bin:/bin:/usr/local/bin",
        "--env", "HOME=/tmp",
        "--env", "TMPDIR=/tmp",
        image,
    ]

    process = None
    cancellation = threading.Event() if cancelled is None else cancelled
    try:
        process = subprocess.Popen(
            docker_command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        process.stdin.write(payload + b"\n")
        process.stdin.flush()
        process.stdin.close()
        stopped = threading.Event()

        def watch_cancellation():
            while not stopped.is_set():
                if cancellation.is_set():
                    process.kill()
                    stopped.set()
                    return
                stopped.wait(0.05)

        watcher = threading.Thread(target=watch_cancellation, daemon=True)
        watcher.start()
        try:
            stdout, _ = process.communicate(timeout=timeout + 2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
            stopped.set()
            watcher.join(timeout=1)
            remove_workspace_container(job_id)
            return {
                "status": "timeout", "reason": "execution_timeout",
                "stdout": "", "stderr": "", "exit_status": None,
                "truncated": False, "timed_out": True, "cancelled": False,
            }
        stopped.set()
        watcher.join(timeout=1)
        if cancellation.is_set():
            remove_workspace_container(job_id)
            return {
                "status": "cancelled", "reason": "cancelled",
                "stdout": "", "stderr": "", "exit_status": None,
                "truncated": False, "timed_out": False, "cancelled": True,
            }
        if len(stdout) > MAX_WORKER_OUTPUT:
            return {
                "status": "failed", "reason": "worker_output_limit",
                "stdout": "", "stderr": "", "exit_status": None,
                "truncated": True, "timed_out": False, "cancelled": False,
            }
        for line in stdout.splitlines():
            if not line.strip():
                continue
            try:
                result = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if not isinstance(result, dict):
                continue
            required = {"status", "stdout", "stderr", "exit_status", "truncated", "timed_out", "cancelled"}
            if required.issubset(result):
                if result["status"] in ("complete", "failed", "timeout", "cancelled"):
                    return result
        return {
            "status": "failed", "reason": "invalid_worker_result",
            "stdout": "", "stderr": "", "exit_status": None,
            "truncated": False, "timed_out": False, "cancelled": False,
        }
    except (OSError, ValueError, subprocess.SubprocessError):
        return {
            "status": "failed", "reason": "execution_failed",
            "stdout": "", "stderr": "", "exit_status": None,
            "truncated": False, "timed_out": False, "cancelled": False,
        }
    finally:
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        remove_workspace_container(job_id)
