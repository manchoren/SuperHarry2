"""Exercise private disk quotas, global admission and PDF delivery on Docker Desktop."""
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
from unittest.mock import patch

from scripts.sandbox_disk import serve_workspace_disks, workspace_tmp_mount
from scripts.sandbox_slots import SandboxBusy, execution_slot
from scripts.skill_sandbox import run_skill


def main():
    image = os.getenv("SKILL_TEST_IMAGE", "superharry-skill-worker:local")
    with patch.dict(os.environ, SANDBOX_MAX_CONCURRENT="1"), execution_slot(image):
        try:
            with execution_slot(image):
                raise AssertionError("concurrent admission")
        except SandboxBusy:
            pass
    request = {
        "operation": "run", "entrypoint": "main.py", "output_protocol": "structured",
        "files": {"main.py": Path("superharry/skills/pdf/main.py").read_text()},
        "input": json.dumps({"operation": "create", "filename": "hola_mundo.pdf", "text": "hola mundo"}),
    }
    for limit in (8, 256):
        outcome = run_skill(dict(request, output_max_bytes=limit * 1024 ** 2), image=image)
        assert outcome["status"] == "complete", outcome.get("reason")
        artifact, = outcome["artifacts"]
        assert artifact["name"] == "hola_mundo.pdf"
        text = subprocess.check_output([
            "docker", "run", "--rm", "-i", "--network=none", "--read-only",
            "--entrypoint", "/opt/venv/bin/python", image, "-c",
            "import io,sys,pypdf; print(pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages[0].extract_text())",
        ], input=base64.b64decode(artifact["data"]), timeout=15)
        assert text.strip() == b"hola mundo"
    if os.name != "nt":
        raise RuntimeError("Windows Docker Desktop required for sparse disk validation")
    with tempfile.TemporaryDirectory() as folder, patch.dict(
        os.environ, SANDBOX_SCRATCH_QUEUE=folder, SANDBOX_DISK_LIMIT="64m",
    ):
        stop = threading.Event()
        broker = threading.Thread(target=serve_workspace_disks, args=(Path(folder), stop), daemon=True)
        broker.start()
        try:
            mount = workspace_tmp_mount()
            subprocess.run([
                "docker", "run", "--rm", "--read-only", "--network=none", "--user=10001:10001",
                "--cap-drop=ALL", *mount, "--entrypoint", "/bin/sh", image, "-ec",
                "df -h /tmp; dd if=/dev/zero of=/tmp/small bs=1M count=4; "
                "dd if=/dev/zero of=/tmp/large bs=1M count=70 2>&1 | grep 'No space left on device'",
            ], check=True, timeout=20)
            until = time.monotonic() + 60
            while list(Path(folder).glob("*.ready")) and time.monotonic() < until:
                time.sleep(.25)
            assert not list(Path(folder).glob("*.ready"))
        finally:
            stop.set()
            broker.join(10)
    print("Sandbox defaults, PDF delivery, admission and disk quota passed.")


if __name__ == "__main__":
    main()
