"""Serialize active commands across the Windows launcher and Compose worker."""
from contextlib import contextmanager
import os
import subprocess


class SandboxBusy(Exception):
    pass


@contextmanager
def execution_slot(image):
    # Docker reserves container names atomically across both launchers. A bounded
    # lifetime releases an orphaned slot after either launcher crashes.
    count = int(os.environ.get("SANDBOX_MAX_CONCURRENT", "1"))
    if not 1 <= count <= 32:
        raise ValueError("Expected 1 to 32 sandbox slots")
    for index in range(count):
        lease = subprocess.run([
            "docker", "run", "--detach", "--rm", "--pull=never", "--network=none",
            "--read-only", "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
            "--memory=16m", "--pids-limit=4", "--log-driver=none",
            "--name", f"superharry-execution-slot-{index}", "--entrypoint", "/bin/sleep",
            image, "600",
        ], capture_output=True, timeout=15, text=True)
        if lease.returncode == 0:
            try:
                yield
            finally:
                subprocess.run(["docker", "rm", "-f", lease.stdout.strip()],
                               capture_output=True, timeout=15, check=True)
            return
        if "already in use" not in lease.stderr:
            raise OSError("Sandbox slot unavailable")
    raise SandboxBusy
