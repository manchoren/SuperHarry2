"""Disposable sparse ext4 scratch disks on the Windows Docker Desktop host."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from uuid import uuid4

from superharry.sandbox_limits import GIB, MIB, size

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _wsl(*args):
    return subprocess.run(["wsl.exe", "-d", "docker-desktop", "-u", "root", "--", *args],
                          check=True, capture_output=True, timeout=30,
                          creationflags=_NO_WINDOW).stdout.decode().strip()


def _exists(path, *command):
    try:
        _wsl(*(command or ("test", "-d")), path)
    except subprocess.CalledProcessError as error:
        if error.returncode == 1:
            return False
        raise
    return True


def disk_budget(host_free, engine_free):
    reserve = size(os.getenv("SANDBOX_MIN_FREE_DISK", "20g"))
    limit = size(os.getenv("SANDBOX_DISK_LIMIT", "256g"))
    slots = int(os.getenv("SANDBOX_MAX_CONCURRENT", "1"))
    if not 1 <= slots <= 32:
        raise ValueError("Expected 1 to 32 sandbox slots")
    budget = min(limit, (min(host_free, engine_free) - reserve) // slots)
    if budget < 32 * MIB:
        raise OSError("Insufficient sandbox disk space")
    return budget // MIB * MIB


@contextmanager
def scratch_mount(token=None):
    if os.name != "nt":
        # Other engines have no verified disk backend. Keep scratch memory bounded.
        limit = min(size(os.getenv("SANDBOX_DISK_LIMIT", "256g")), GIB)
        yield [f"--tmpfs=/work:rw,nosuid,nodev,size={limit},mode=1777"]
        return
    root = "/mnt/docker-desktop-disk"
    host = os.getenv("SANDBOX_STORAGE_DRIVE", os.environ["LOCALAPPDATA"])
    free = int(_wsl("df", "-Pk", root).splitlines()[-1].split()[3]) * 1024
    budget = disk_budget(shutil.disk_usage(host).free, free)
    token = token or uuid4().hex
    if not re.fullmatch("[0-9a-f]{32}", token):
        raise ValueError("Invalid scratch identifier")
    directory = f"{root}/superharry-{token}"
    image = directory + "/disk"
    mount = directory + "/mnt"
    _wsl("mkdir", "-m", "700", directory)
    try:
        _wsl("mkdir", mount)
        _wsl("truncate", "-s", str(budget), image)
        _wsl("mkfs.ext4", "-q", "-F", "-m", "0", "-T", "largefile", "-E",
             "lazy_itable_init=1,lazy_journal_init=1", image)
        _wsl("mount", "-o", "loop,nodev,nosuid", image, mount)
        try:
            _wsl("mkdir", mount + "/work")
            _wsl("chown", "10001:10001", mount + "/work")
            yield ["--mount", f"type=bind,src={mount}/work,dst=/work"]
        finally:
            _wsl("umount", mount)
    finally:
        # Never recurse into a mount. Leave a busy filesystem for operator recovery.
        _wsl("rmdir", mount)
        _wsl("rm", "-f", image)
        _wsl("rmdir", directory)


def workspace_tmp_mount():
    """Request a disk from the Windows launcher without exposing WSL to a container."""
    queue = os.environ.get("SANDBOX_SCRATCH_QUEUE")
    if not queue:
        return ["--tmpfs=/tmp:rw,nosuid,nodev,size=16m,mode=1777"]
    token = uuid4().hex
    request = Path(queue) / (token + ".request")
    ready = request.with_suffix(".ready")
    request.touch(exist_ok=False)
    try:
        until = time.monotonic() + 15
        while time.monotonic() < until:
            if ready.exists():
                source = f"/mnt/docker-desktop-disk/superharry-{token}/mnt/work"
                return ["--mount", f"type=bind,src={source},dst=/tmp",
                        "--label", f"superharry.scratch={token}"]
            if not request.exists():
                break
            time.sleep(.1)
        raise OSError("Workspace scratch unavailable")
    finally:
        request.unlink(missing_ok=True)


def serve_workspace_disks(queue, stop=None):
    """Keep each private disk mounted for the lifetime of its reusable container."""
    queue.mkdir(exist_ok=True)
    active = {
        marker.stem: (None, time.monotonic() + 45)
        for marker in queue.glob("*.ready")
        if re.fullmatch("[0-9a-f]{32}", marker.stem)
    }
    next_check = 0
    while stop is None or not stop.is_set():
        try:
            for request in queue.glob("*.request"):
                token = request.stem
                if token in active or not re.fullmatch("[0-9a-f]{32}", token):
                    continue
                if len(active) >= 32 or time.time() - request.stat().st_mtime > 20:
                    request.unlink(missing_ok=True)
                    continue
                disk = scratch_mount(token)
                try:
                    disk.__enter__()
                except (OSError, subprocess.SubprocessError):
                    request.unlink(missing_ok=True)
                    continue
                active[token] = (disk, time.monotonic() + 45)
                request.with_suffix(".ready").touch(exist_ok=False)
            if active and time.monotonic() >= next_check:
                next_check = time.monotonic() + 5
                listing = subprocess.run([
                    "docker", "ps", "-a", "--filter", "label=superharry.scratch",
                    "--format", '{{.Label "superharry.scratch"}}',
                ], capture_output=True, text=True, check=True, timeout=10, creationflags=_NO_WINDOW)
                mounted = set(listing.stdout.splitlines())
                for token, (disk, deadline) in list(active.items()):
                    if token in mounted:
                        active[token] = (disk, 0)
                    elif deadline <= time.monotonic():
                        if disk is None:
                            # Reconcile markers after a host worker restart. The only
                            # variable part of the host path is a validated UUID.
                            root = f"/mnt/docker-desktop-disk/superharry-{token}"
                            if _exists(root):
                                if _exists(root + "/mnt"):
                                    if _exists(root + "/mnt", "mountpoint", "-q"):
                                        _wsl("umount", root + "/mnt")
                                    _wsl("rmdir", root + "/mnt")
                                _wsl("rm", "-f", root + "/disk")
                                _wsl("rmdir", root)
                        else:
                            active[token] = (None, 0)
                            disk.__exit__(None, None, None)
                        (queue / (token + ".ready")).unlink(missing_ok=True)
                        del active[token]
        except (OSError, subprocess.SubprocessError):
            # A daemon outage is not evidence that any disk can be released.
            pass
        time.sleep(.25)
