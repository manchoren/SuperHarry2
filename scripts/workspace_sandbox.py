"""Execute commands in reusable offline workspace containers."""

from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
import math
import os
import shutil
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

from superharry.sandbox_limits import docker_limits, workspace_transfer_bytes
from scripts.sandbox_disk import workspace_tmp_mount
from scripts.sandbox_slots import SandboxBusy, execution_slot


MAX_REQUEST = 32 * 1024
MAX_WORKER_OUTPUT = 64 * 1024
MAX_CANDIDATE_BYTES = 64 * 1024 * 1024
MAX_CANDIDATE_FILES = 1000
MAX_COMMAND_SECONDS = 150
WORKSPACE_IMAGE = "superharry-workspace-worker:local"
_CONTAINERS = {}
_CONTAINER_LOCK = threading.Lock()
_WORKSPACE_EXECUTION_LOCKS = {}
_WORKSPACE_EXECUTION_LOCKS_LOCK = threading.Lock()
_RECONCILED = False
_RECONCILE_LOCK = threading.Lock()


def get_workspace_container_limits():
    try:
        idle_seconds = float(os.environ.get("SUPERHARRY_WORKSPACE_IDLE_SECONDS", "300"))
    except (TypeError, ValueError):
        idle_seconds = 300.0
    if not math.isfinite(idle_seconds) or idle_seconds <= 0:
        idle_seconds = 300.0
    try:
        container_cap = int(os.environ.get("SUPERHARRY_WORKSPACE_CONTAINER_CAP", "4"))
    except (TypeError, ValueError):
        container_cap = 4
    if container_cap <= 0:
        container_cap = 1
    return idle_seconds, container_cap


def _opaque_id(value, label):
    if not isinstance(value, str) or not value.strip():
        return None
    if len(value) > 256 or value != value.strip():
        return None
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return None
    if "/" in value or "\\" in value or value in {".", ".."}:
        return None
    return value


def _container_name(identity):
    digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:20]
    return f"superharry-workspace-{digest}"


def workspace_container_name(job_id):
    try:
        opaque = str(UUID(str(job_id)))
    except (TypeError, ValueError, AttributeError):
        opaque = str(job_id)
    return _container_name(opaque)


def _failed(reason, cancelled=False, timed_out=False):
    return {
        "status": "cancelled" if cancelled else ("timeout" if timed_out else "failed"),
        "reason": reason,
        "stdout": "",
        "stderr": "",
        "exit_status": None,
        "truncated": False,
        "timed_out": timed_out,
        "cancelled": cancelled,
    }


def _validate_candidate(candidate):
    candidate = Path(candidate)
    try:
        resolved = candidate.resolve(strict=True)
    except (OSError, RuntimeError):
        return None
    if not resolved.is_dir():
        return None
    areas = {}
    total_bytes = 0
    total_files = 0
    for area_name in ("input", "working", "output"):
        area = resolved / area_name
        if not area.exists():
            areas[area_name] = area
            continue
        if area.is_symlink() or not area.is_dir():
            return None
        areas[area_name] = area
        for root, directories, names in __import__("os").walk(area, followlinks=False):
            root_path = Path(root)
            directories[:] = [
                name for name in directories
                if not (root_path / name).is_symlink()
                and stat.S_ISDIR((root_path / name).lstat().st_mode)
                and (root_path / name).resolve(strict=True).is_relative_to(resolved)
            ]
            for name in names:
                path = root_path / name
                try:
                    mode = path.lstat().st_mode
                    if not stat.S_ISREG(mode):
                        return None
                    payload_size = path.stat().st_size
                    payload_size = workspace_transfer_bytes(area_name, path.relative_to(area).as_posix(), payload_size)
                    path.resolve(strict=True).relative_to(resolved)
                except (OSError, RuntimeError, ValueError):
                    return None
                total_files += 1
                total_bytes += payload_size
                if total_files > MAX_CANDIDATE_FILES or total_bytes > MAX_CANDIDATE_BYTES:
                    return None
    return resolved


def _clean_directory(directory):
    if directory.exists():
        shutil.rmtree(directory)
    directory.mkdir(parents=True)


def _stage_candidate(staging, candidate):
    candidate = _validate_candidate(candidate)
    if candidate is None:
        return False
    for area_name in ("input", "working", "output"):
        target = staging / area_name
        _clean_directory(target)
        source = candidate / area_name
        if source.exists():
            for item in source.iterdir():
                destination = target / item.name
                if item.is_symlink() or not item.is_dir() and not item.is_file():
                    return False
                if item.is_dir():
                    shutil.copytree(item, destination, symlinks=False)
                else:
                    shutil.copy2(item, destination)
    return True


def _validate_staged_results(staging):
    total_bytes = 0
    total_files = 0
    for area_name in ("working", "output"):
        area = staging / area_name
        for root, directories, names in __import__("os").walk(area, followlinks=False):
            root_path = Path(root)
            directories[:] = [
                name for name in directories
                if not (root_path / name).is_symlink()
                and stat.S_ISDIR((root_path / name).lstat().st_mode)
            ]
            for name in names:
                path = root_path / name
                try:
                    mode = path.lstat().st_mode
                    if not stat.S_ISREG(mode):
                        return False
                    payload_size = path.stat().st_size
                    path.resolve(strict=True).relative_to(staging.resolve())
                except (OSError, RuntimeError, ValueError):
                    return False
                total_files += 1
                total_bytes += payload_size
                if total_files > MAX_CANDIDATE_FILES or total_bytes > MAX_CANDIDATE_BYTES:
                    return False
    return True


def _copy_back(staging, candidate):
    if not _validate_staged_results(staging):
        return False
    for area_name in ("working", "output"):
        source = staging / area_name
        target = candidate / area_name
        _clean_directory(target)
        for item in source.iterdir():
            destination = target / item.name
            if item.is_dir():
                shutil.copytree(item, destination, symlinks=False)
            elif item.is_file():
                shutil.copy2(item, destination)
    return True


def _inspect_running(name):
    try:
        result = subprocess.run(
            ["docker", "inspect", "--format={{.State.Running}}", name],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
            text=True,
        )
        return result.returncode == 0 and result.stdout.strip().lower() == "true"
    except (OSError, subprocess.SubprocessError):
        return False


def _inspect_container_state(name):
    try:
        result = subprocess.run(
            ["docker", "container", "inspect", "--format={{.State.Status}}", name],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
            text=True,
        )
        if result.returncode == 0:
            status = result.stdout.strip().lower()
            if status == "running":
                return "running"
            if status:
                return "stopped"
        stderr = result.stderr or ""
        if "no such" in stderr.lower() or "not found" in stderr.lower():
            return "absent"
        return "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def remove_workspace_container(job_id):
    identity = str(job_id)
    name = workspace_container_name(identity)
    with _CONTAINER_LOCK:
        record = _CONTAINERS.pop(identity, None)
        if record:
            staging = record["staging"]
            process = record.get("process")
            cancellation = record.get("cancellation")
            if cancellation is not None:
                cancellation.set()
            if process is not None:
                try:
                    process.kill()
                except (OSError, AttributeError):
                    pass
            shutil.rmtree(staging, ignore_errors=True)
    with _WORKSPACE_EXECUTION_LOCKS_LOCK:
        execution_lock = _WORKSPACE_EXECUTION_LOCKS.setdefault(identity, threading.RLock())
    with execution_lock:
        return _remove_container_name(name)


def _remove_container_name(name):
    for _ in range(3):
        try:
            removed = subprocess.run(
                ["docker", "rm", "-f", name],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            state = _inspect_container_state(name)
            if removed.returncode == 0 and state == "absent":
                return True
        except (OSError, subprocess.SubprocessError):
            pass
        time.sleep(0.1)
    return False


def reconcile_workspace_containers(force=False):
    global _RECONCILED
    with _RECONCILE_LOCK:
        if _RECONCILED and not force:
            return True
        try:
            listed = subprocess.run(
                [
                    "docker", "ps", "-a",
                    "--filter", "label=superharry.workspace.owner=superharry",
                    "--format", "{{.Names}}",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=30,
                check=False,
                text=True,
            )
            if listed.returncode != 0:
                return False
            names = [line.strip() for line in listed.stdout.splitlines() if line.strip()]
            with _CONTAINER_LOCK:
                for record in list(_CONTAINERS.values()):
                    names.append(record["name"])
            for name in dict.fromkeys(names):
                if not _remove_container_name(name):
                    return False
            with _CONTAINER_LOCK:
                for record in list(_CONTAINERS.values()):
                    shutil.rmtree(record["staging"], ignore_errors=True)
                _CONTAINERS.clear()
            _RECONCILED = True
            return True
        except (OSError, subprocess.SubprocessError):
            return False


@dataclass(frozen=True)
class WorkspaceCommandRequest:
    workspace_identity: str
    operation_id: str
    committed_revision: int
    candidate: object
    command: str
    deadline: object
    cancellation: object


def _start_container(name, staging, identity, image):
    container_managed = bool(__import__("os").environ.get("WORKSPACE_WORKER_IN_CONTAINER"))
    if _inspect_running(name):
        expected_hash = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        try:
            inspected = subprocess.run(
                ["docker", "inspect", "--format={{json .Config.Labels}}|{{json .Mounts}}", name],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
                text=True,
            )
            if inspected.returncode == 0:
                label_text, mounts_text = inspected.stdout.strip().split("|", 1)
                labels = json.loads(label_text)
                mounts = json.loads(mounts_text)
                mounted_sources = {Path(mount["Source"]).resolve() for mount in mounts if isinstance(mount, dict)}
                if (labels.get("superharry.workspace.sha256") == expected_hash
                        and labels.get("superharry.workspace.owner") == "superharry"
                        and labels.get("superharry.workspace.identity.sha256") == expected_hash
                        and (container_managed or staging.resolve() in mounted_sources)):
                    return True
        except (OSError, subprocess.SubprocessError, json.JSONDecodeError, ValueError):
            pass
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    elif subprocess.run(
        ["docker", "container", "inspect", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    ).returncode == 0:
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    try:
        tmp_mount = workspace_tmp_mount()
    except OSError:
        return False
    command = [
        "docker", "create", "--pull=never",
        "--name", name,
        "--entrypoint", "/bin/sh",
        "--network=none", "--ipc=none",
        *docker_limits(),
        "--read-only", "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--user=10001:10001", "--log-driver=none",
        *tmp_mount,
        "--env", "PATH=/usr/bin:/bin:/usr/local/bin",
        "--env", "HOME=/tmp",
        "--env", "TMPDIR=/tmp",
        "--label", "superharry.workspace.owner=superharry",
        "--label", f"superharry.workspace.identity={identity}",
        "--label", f"superharry.workspace.identity.sha256={hashlib.sha256(identity.encode('utf-8')).hexdigest()}",
        "--label", f"superharry.workspace.sha256={hashlib.sha256(identity.encode('utf-8')).hexdigest()}",
        image,
        "-c", "exec sleep infinity",
    ]
    if not container_managed:
        command[command.index(image)-2:command.index(image)-2] = [
            "--mount", f"type=bind,source={staging.resolve()},target=/work",
            "--mount", f"type=bind,source={(staging/'input').resolve()},target=/work/input,readonly",
        ]
    else:
        command[command.index(image)-2:command.index(image)-2] = [
            "--tmpfs=/work:rw,nosuid,nodev,size=64m,mode=1777",
        ]
    try:
        created = subprocess.run(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
        )
        if created.returncode != 0:
            return False
        started = subprocess.run(
            ["docker", "start", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
            check=False,
        )
        return started.returncode == 0 and _inspect_running(name)
    except (OSError, subprocess.SubprocessError):
        return False


def _copy_candidate_to_container(name, staging):
    if not __import__("os").environ.get("WORKSPACE_WORKER_IN_CONTAINER"):
        return True
    try:
        cleared = subprocess.run(
            ["docker", "exec", name, "/bin/sh", "-c",
             "rm -rf /work/input /work/working /work/output; mkdir -p /work/input /work/working /work/output"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=15,
            check=False,
        )
        if cleared.returncode != 0:
            print("workspace candidate transfer failed: clear", flush=True)
            return False
        for area_name in ("input", "working", "output"):
            source = staging / area_name
            if not any(source.iterdir()):
                continue
            copied = subprocess.run(
                ["docker", "cp", f"{source}/.", f"{name}:/work/{area_name}/"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
            if copied.returncode != 0:
                print(f"workspace candidate transfer failed: copy:{area_name}", flush=True)
                return False
        subprocess.run(
            ["docker", "exec", name, "/bin/sh", "-c",
             "chmod 0555 /work/input; find /work/input -type d -exec chmod 0555 {} +; find /work/input -type f -exec chmod 0444 {} +"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _copy_container_results_to_staging(name, staging):
    if not __import__("os").environ.get("WORKSPACE_WORKER_IN_CONTAINER"):
        return True
    try:
        for area_name in ("working", "output"):
            target = staging / area_name
            shutil.rmtree(target, ignore_errors=True)
            target.mkdir()
            probe = subprocess.run(
                ["docker", "exec", name, "/bin/sh", "-c",
                 f"test -n \"$(find /work/{area_name} -mindepth 1 -print -quit)\""],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
            )
            if probe.returncode != 0:
                continue
            copied = subprocess.run(
                ["docker", "cp", f"{name}:/work/{area_name}/.", f"{target}/"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=15,
                check=False,
            )
            if copied.returncode != 0:
                print(f"workspace result transfer failed: copy:{area_name}", flush=True)
                return False
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _discard_container(name, staging):
    try:
        subprocess.run(
            ["docker", "rm", "-f", name],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        pass
    shutil.rmtree(staging, ignore_errors=True)
    if staging.exists():
        return False
    state = _inspect_container_state(name)
    return state == "absent"


def _expire_idle_containers(now=None):
    idle_seconds, _ = get_workspace_container_limits()
    now = time.time() if now is None else now
    with _CONTAINER_LOCK:
        for identity, record in list(_CONTAINERS.items()):
            if not record.get("active") and now - record["last_used"] >= idle_seconds:
                if _discard_container(record["name"], record["staging"]):
                    _CONTAINERS.pop(identity, None)
                else:
                    return False
    return True


def _acquire_workspace_container(identity, name):
    _, container_cap = get_workspace_container_limits()
    if not _expire_idle_containers():
        return "cleanup_failed"
    with _CONTAINER_LOCK:
        record = _CONTAINERS.get(identity)
        if record is not None:
            record["active"] = True
            record["last_used"] = time.time()
            record["cancellation"] = None
            return record
        if len(_CONTAINERS) >= container_cap:
            idle_records = [
                (record["last_used"], identity_key, record)
                for identity_key, record in _CONTAINERS.items()
                if not record.get("active")
            ]
            if not idle_records:
                return None
            _, evicted_identity, evicted = min(idle_records, key=lambda item: item[0])
            if not _discard_container(evicted["name"], evicted["staging"]):
                return "cleanup_failed"
            _CONTAINERS.pop(evicted_identity, None)
        staging = Path(tempfile.mkdtemp(prefix=f"workspace-{name}-"))
        for area_name in ("input", "working", "output"):
            (staging / area_name).mkdir()
        record = {
            "name": name,
            "staging": staging,
            "image": WORKSPACE_IMAGE,
            "active": True,
            "last_used": time.time(),
            "process": None,
            "cancellation": None,
        }
        _CONTAINERS[identity] = record
    return record


def _run_workspace_operation_locked(workspace_identity, operation_id, committed_revision,
                                    candidate, command, deadline, cancellation):
    identity = _opaque_id(workspace_identity, "workspace_identity")
    if identity is None:
        return _failed("invalid_workspace_identity")
    operation = _opaque_id(operation_id, "operation_id")
    if operation is None:
        return _failed("invalid_operation_id")
    if not isinstance(committed_revision, int) or isinstance(committed_revision, bool) or committed_revision < 0:
        return _failed("invalid_committed_revision")
    if not isinstance(command, str) or not command.strip() or len(command.encode("utf-8")) > MAX_REQUEST:
        return _failed("invalid_command")
    if not isinstance(cancellation, threading.Event):
        return _failed("invalid_cancellation")
    candidate = _validate_candidate(candidate)
    if candidate is None:
        return _failed("invalid_candidate")

    if isinstance(deadline, datetime):
        deadline_epoch = deadline.timestamp()
    elif isinstance(deadline, (int, float)) and not isinstance(deadline, bool):
        deadline_epoch = float(deadline)
    else:
        return _failed("invalid_deadline")
    remaining = deadline_epoch - time.time()
    if not 0.1 <= remaining <= MAX_COMMAND_SECONDS:
        return _failed("invalid_deadline")

    try:
        daemon = subprocess.run(
            ["docker", "info"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        if daemon.returncode != 0:
            return _failed("worker_unavailable")
        image = subprocess.run(
            ["docker", "image", "inspect", WORKSPACE_IMAGE],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=False,
        )
        if image.returncode != 0:
            return _failed("image_unavailable")
    except (OSError, subprocess.SubprocessError):
        return _failed("worker_unavailable")

    name = _container_name(identity)
    if not reconcile_workspace_containers():
        return _failed("container_reconciliation_failed")
    record = _acquire_workspace_container(identity, name)
    if record == "cleanup_failed":
        return _failed("container_cleanup_failed")
    if record is None:
        return _failed("worker_busy")
    if record["name"] != name:
        return _failed("workspace_container_conflict")
    with _CONTAINER_LOCK:
        record["cancellation"] = cancellation
    staging = record["staging"]

    if not _start_container(name, staging, identity, record["image"]):
        with _CONTAINER_LOCK:
            _CONTAINERS.pop(identity, None)
        shutil.rmtree(staging, ignore_errors=True)
        return _failed("container_start_failed")

    if not _stage_candidate(staging, candidate):
        _discard_container(name, staging)
        with _CONTAINER_LOCK:
            _CONTAINERS.pop(identity, None)
        return _failed("invalid_candidate")
    if not _copy_candidate_to_container(name, staging):
        _discard_container(name, staging)
        with _CONTAINER_LOCK:
            _CONTAINERS.pop(identity, None)
        return _failed("cleanup_unverified")

    payload = json.dumps({
        "operation": "workspace-command",
        "workspace_identity": identity,
        "operation_id": operation,
        "committed_revision": committed_revision,
        "command": command,
        "execution_timeout": remaining,
        "deadline": deadline_epoch,
    }, ensure_ascii=True).encode("utf-8")

    docker_command = [
        "docker", "exec", "-i", name,
        "/usr/bin/python3", "-EsB", "/skill_worker.py",
    ]
    process = None
    stopped = threading.Event()

    def watch_cancellation():
        while not stopped.is_set():
            if cancellation.is_set():
                stopped.set()
                try:
                    process.kill()
                except (OSError, AttributeError):
                    pass
                return
            stopped.wait(0.05)

    try:
        process = subprocess.Popen(
            docker_command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        with _CONTAINER_LOCK:
            record["process"] = process
        process.stdin.write(payload + b"\n")
        process.stdin.flush()
        process.stdin.close()
        watcher = threading.Thread(target=watch_cancellation, daemon=True)
        watcher.start()
        try:
            stdout, stderr = process.communicate(timeout=remaining + 2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate(timeout=5)
            stopped.set()
            watcher.join(timeout=1)
            cleanup_verified = _discard_container(name, staging)
            with _CONTAINER_LOCK:
                _CONTAINERS.pop(identity, None)
            if not cleanup_verified:
                return _failed("cleanup_unverified")
            return _failed("execution_timeout", timed_out=True)
        stopped.set()
        watcher.join(timeout=1)
        if cancellation.is_set():
            cleanup_verified = _discard_container(name, staging)
            with _CONTAINER_LOCK:
                _CONTAINERS.pop(identity, None)
            if not cleanup_verified:
                return _failed("cleanup_unverified")
            return _failed("cancelled", cancelled=True)
        if len(stdout) > MAX_WORKER_OUTPUT:
            _discard_container(name, staging)
            with _CONTAINER_LOCK:
                _CONTAINERS.pop(identity, None)
            bounded = _failed("worker_output_limit")
            bounded["truncated"] = True
            return bounded
        result = None
        for line in stdout.splitlines():
            try:
                parsed = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            if isinstance(parsed, dict):
                required = {"status", "stdout", "stderr", "exit_status", "truncated", "timed_out", "cancelled"}
                if required.issubset(parsed) and parsed["status"] in ("complete", "failed", "timeout", "cancelled"):
                    result = parsed
                    break
        if result is None:
            result = _failed("invalid_worker_result")
        if result.get("reason") in ("cleanup_unverified", "worker_output_limit"):
            _discard_container(name, staging)
            with _CONTAINER_LOCK:
                _CONTAINERS.pop(identity, None)
        if result["status"] == "complete":
            if not _copy_container_results_to_staging(name, staging):
                _discard_container(name, staging)
                with _CONTAINER_LOCK:
                    _CONTAINERS.pop(identity, None)
                return _failed("cleanup_unverified")
            if not _copy_back(staging, candidate):
                _discard_container(name, staging)
                with _CONTAINER_LOCK:
                    _CONTAINERS.pop(identity, None)
                return _failed("invalid_candidate")
        for area_name in ("input", "working", "output"):
            _clean_directory(staging / area_name)
        return result
    except (OSError, ValueError, subprocess.SubprocessError):
        _discard_container(name, staging)
        with _CONTAINER_LOCK:
            _CONTAINERS.pop(identity, None)
        return _failed("execution_failed")
    finally:
        with _CONTAINER_LOCK:
            if _CONTAINERS.get(identity) is record:
                record["active"] = False
                record["last_used"] = time.time()
                record["process"] = None
                record["cancellation"] = None
        if process is not None and process.poll() is None:
            process.kill()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass


def run_workspace_operation(workspace_identity, operation_id, committed_revision,
                            candidate, command, deadline, cancellation,
                            image=None):
    del image
    identity = _opaque_id(workspace_identity, "workspace_identity")
    if identity is None:
        return _failed("invalid_workspace_identity")
    with _WORKSPACE_EXECUTION_LOCKS_LOCK:
        execution_lock = _WORKSPACE_EXECUTION_LOCKS.setdefault(identity, threading.RLock())
    try:
        with execution_lock, execution_slot(WORKSPACE_IMAGE):
            return _run_workspace_operation_locked(
                workspace_identity, operation_id, committed_revision,
                candidate, command, deadline, cancellation,
            )
    except SandboxBusy:
        return _failed("worker_busy")
    except (OSError, subprocess.SubprocessError):
        return _failed("worker_unavailable")


def run_workspace_command(candidate, command, timeout=30, cancelled=None,
                          job_id=None, image=None, workspace_identity=None,
                          operation_id=None, committed_revision=None):
    import os
    if os.environ.get("WORKSPACE_WORKER_URL"):
        from scripts.workspace_transport import run_workspace_transport
        identity = workspace_identity or str(job_id if job_id is not None else uuid4())
        operation = operation_id or uuid4().hex
        revision = committed_revision if isinstance(committed_revision, int) and not isinstance(committed_revision, bool) else 0
        return run_workspace_transport(
            candidate,
            command,
            timeout,
            cancelled,
            workspace_identity=identity,
            operation_id=operation,
            committed_revision=revision,
        )
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0.1 <= timeout <= MAX_COMMAND_SECONDS:
        return _failed("invalid_timeout")
    identity = str(job_id if job_id is not None else uuid4())
    operation_id = uuid4().hex
    cancellation = cancelled if isinstance(cancelled, threading.Event) else threading.Event()
    return run_workspace_operation(
        workspace_identity=identity,
        operation_id=operation_id,
        committed_revision=0,
        candidate=candidate,
        command=command,
        deadline=time.time() + timeout,
        cancellation=cancellation,
        image=image,
    )

