"""Exercise an exactly 8 MiB synthetic worker envelope producing a PDF."""
import base64
import json
import os
from pathlib import Path
import subprocess

from scripts.skill_sandbox import MAX_REQUEST, run_skill
from superharry.sandbox_limits import artifact_limit


def main():
    image = os.getenv("SKILL_TEST_IMAGE", "superharry-skill-worker:issue307-test")
    request = {
        "operation": "run", "entrypoint": "main.py", "output_protocol": "structured",
        "files": {"main.py": Path("superharry/skills/pdf/main.py").read_text(encoding="utf-8")},
        "input": json.dumps({"operation": "create", "filename": "hola_mundo.pdf", "text": "hola mundo"}),
        # Padding exercises the transport boundary; it is not user document content.
        "synthetic_padding": "", "output_max_bytes": artifact_limit(),
    }
    serialized = dict(request, execution_timeout=28)
    overhead = len(json.dumps(serialized, ensure_ascii=True).encode("utf-8"))
    request["synthetic_padding"] = "x" * (MAX_REQUEST - overhead)
    assert len(json.dumps(dict(request, execution_timeout=28), ensure_ascii=True).encode("utf-8")) == MAX_REQUEST
    result = run_skill(request, timeout=30, image=image)
    assert result["status"] == "complete", result
    artifact, = result["artifacts"]
    assert artifact["name"] == "hola_mundo.pdf"
    text = subprocess.check_output([
        "docker", "run", "--rm", "-i", "--network=none", "--read-only",
        "--entrypoint", "/opt/venv/bin/python", image, "-c",
        "import io,sys,pypdf; print(pypdf.PdfReader(io.BytesIO(sys.stdin.buffer.read())).pages[0].extract_text())",
    ], input=base64.b64decode(artifact["data"]), timeout=15)
    assert text.strip() == b"hola mundo"
    print("8 MiB synthetic envelope produced hola_mundo.pdf with verified text.")


if __name__ == "__main__":
    main()
