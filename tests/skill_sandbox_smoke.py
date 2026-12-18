"""Exercise the disposable skill sandbox on a Docker host."""
import base64
import io
import os
import subprocess
import tempfile
import zipfile
from pathlib import Path
from uuid import uuid4

from scripts.skill_sandbox import container_name, run_skill as execute_skill


test_jobs = []


def run_skill(request, timeout=30, **kwargs):
    job_id = uuid4()
    test_jobs.append(job_id)
    return execute_skill(request, timeout=timeout, job_id=job_id,
                         image=os.environ.get("SKILL_TEST_IMAGE", "superharry-skill-worker:local"), **kwargs)


def fixture_wheel(version="1.0"):
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as wheel:
        wheel.writestr("demo_skill_dep.py", "def value(): return 'dependency ready'\n")
        wheel.writestr(f"demo_skill_dep-{version}.dist-info/METADATA", f"Metadata-Version: 2.1\nName: demo-skill-dep\nVersion: {version}\n")
        wheel.writestr(f"demo_skill_dep-{version}.dist-info/WHEEL", "Wheel-Version: 1.0\nGenerator: smoke\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        wheel.writestr(f"demo_skill_dep-{version}.dist-info/RECORD", "")
    return base64.b64encode(archive.getvalue()).decode("ascii")


def main():
    prepared = run_skill({
        "operation": "prepare", "files": {"main.py": "raise RuntimeError('must not run')"},
        "entrypoint": "main.py", "input": "",
        "dependencies": ["demo-skill-dep==1.0"],
        "wheels": {"demo_skill_dep-1.0-py3-none-any.whl": fixture_wheel()},
    })
    assert prepared == {"status": "complete", "output": ""}, prepared
    result = run_skill({
        "files": {"main.py": "print(input().upper())"},
        "entrypoint": "main.py",
        "input": "hello",
    })
    assert result == {"status": "complete", "output": "HELLO\n"}, result
    result = run_skill({
        "files": {"main.py": "import json, os; from pathlib import Path; f=json.loads(os.environ['SKILL_INPUT_MANIFEST']); p=Path(f[0]['path']); print(f[0]['name'], p.read_text(), len(list(p.parent.iterdir()))); p.write_text('changed')"},
        "entrypoint": "main.py", "input": "", "requires_file_inputs": True,
        "input_files": [{"id": 7, "name": "selected.txt", "data": base64.b64encode(b"original").decode()}],
    })
    assert result == {"status": "complete", "output": "selected.txt original 1\n"}, result
    result = run_skill({"files": {"main.py": "print('unexpected')"}, "entrypoint": "main.py", "input": "", "requires_file_inputs": True})
    assert result["status"] == "failed", result
    for source, status in (
        ("from pathlib import Path; Path('/work/output/result.txt').write_text('done'); print('ok')", "complete"),
        ("from pathlib import Path; Path('/work/output/result.txt').write_text('partial'); raise ValueError()", "failed"),
        ("from pathlib import Path; import time; Path('/work/output/result.txt').write_text('partial'); time.sleep(20)", "timeout"),
    ):
        result = run_skill({"files": {"main.py": source}, "entrypoint": "main.py", "input": ""}, timeout=30, execution_timeout=3)
        assert result["status"] == status, result
        assert base64.b64decode(result["artifacts"][0]["data"]) == (b"done" if status == "complete" else b"partial"), result
    with tempfile.TemporaryDirectory(prefix="skill-output-") as directory:
        identifier = uuid4()
        test_jobs.append(identifier)
        captured = Path(directory) / "artifact"

        def persist_before_cleanup(files):
            running = subprocess.check_output(["docker", "inspect", "--format", "{{.State.Running}}", container_name(identifier)], text=True).strip()
            if running != "true":
                raise ValueError("Sandbox was removed before output persistence")
            captured.write_bytes(base64.b64decode(files[0]["data"]))

        result = execute_skill({"files": {"main.py": "from pathlib import Path; Path('/work/output/a.txt').write_text('saved')"}, "entrypoint": "main.py", "input": ""},
                               job_id=identifier, timeout=10, artifact_handler=persist_before_cleanup,
                               image=os.environ.get("SKILL_TEST_IMAGE", "superharry-skill-worker:local"))
        assert result["status"] == "complete" and captured.read_bytes() == b"saved", result
    for source, limits in (
        ("from pathlib import Path; Path('/work/output/a').write_bytes(b'12345')", {"output_max_bytes": 4}),
        ("from pathlib import Path; Path('/work/output/a').touch(); Path('/work/output/b').touch()", {"output_max_count": 1}),
        ("from pathlib import Path; Path('/work/output/link').symlink_to('/etc/passwd')", {}),
        ("from pathlib import Path; Path('/work/output').rmdir(); Path('/work/output').symlink_to('/etc')", {}),
    ):
        result = run_skill({"files": {"main.py": source}, "entrypoint": "main.py", "input": "", **limits})
        assert result["status"] == "failed" and not result.get("artifacts"), result
    result = run_skill({
        "files": {"main.py": "from demo_skill_dep import value; print(value())"},
        "entrypoint": "main.py", "input": "", "dependencies": ["demo-skill-dep==1.0"],
        "wheels": {"demo_skill_dep-1.0-py3-none-any.whl": fixture_wheel()},
    })
    assert result == {"status": "complete", "output": "dependency ready\n"}, result
    probe = """import os, socket
assert os.getuid() == 10001
assert not os.path.exists('/run/secrets')
assert not os.path.exists('/var/run/docker.sock')
assert not os.path.exists('/data/db.sqlite3')
assert not os.path.exists('/app')
assert set(os.listdir('/sys/class/net')) == {'lo'}
assert open('/sys/fs/cgroup/cpu.max').read().strip() == '200000 100000'
assert open('/sys/fs/cgroup/pids.max').read().strip() == '256'
assert open('/sys/fs/cgroup/memory.max').read().strip() == '4294967296'
try:
    open('/readonly-probe', 'w').write('forbidden')
except OSError:
    pass
else:
    raise RuntimeError('root filesystem writable')
try:
    socket.create_connection(('192.0.2.1', 80), timeout=1)
except OSError:
    pass
else:
    raise RuntimeError('network available')
print('isolated')
"""
    result = run_skill({"files": {"probe.py": probe}, "entrypoint": "probe.py", "input": ""})
    assert result == {"status": "complete", "output": "isolated\n"}, result
    # The cgroup values alone do not prove that the runtime enforces them.
    result = run_skill({
        "files": {"memory.py": "data = bytearray(16 * 1024 * 1024)\nprint('allocation succeeded')"},
        "entrypoint": "memory.py", "input": "",
    })
    assert result == {"status": "complete", "output": "allocation succeeded\n"}, result
    from unittest.mock import patch
    with patch.dict(os.environ, SANDBOX_MEMORY_LIMIT="128m"):
        result = run_skill({
            "files": {"memory.py": "data = bytearray(256 * 1024 * 1024)\nprint('allocation succeeded')"},
            "entrypoint": "memory.py", "input": "",
        })
    assert result == {"status": "failed", "stage": "execution", "reason": "execution_failed"}, result
    process_probe = """import errno, subprocess
children = []
try:
    for _ in range(300):
        children.append(subprocess.Popen(['sleep', '30']))
except OSError as error:
    if error.errno != errno.EAGAIN or not children:
        raise
    print('process limit enforced')
else:
    raise RuntimeError('process limit was not enforced')
finally:
    for child in children:
        child.terminate()
    for child in children:
        child.wait()
"""
    result = run_skill({"files": {"processes.py": process_probe}, "entrypoint": "processes.py", "input": ""})
    assert result == {"status": "complete", "output": "process limit enforced\n"}, result
    result = run_skill({"files": {"fail.py": "raise ValueError()"}, "entrypoint": "fail.py", "input": ""})
    assert result["status"] == "failed", result
    result = run_skill({"files": {"flood.py": "print('x' * 20000)"}, "entrypoint": "flood.py", "input": ""})
    assert result["status"] == "failed", result
    result = run_skill({
        "files": {"direct.py": "import os; fd = os.open('/proc/1/fd/1', os.O_WRONLY); os.write(fd, b'x' * 200000)"},
        "entrypoint": "direct.py", "input": "",
    }, timeout=8)
    assert result["status"] == "failed", result
    result = run_skill({"files": {"slow.py": "import time; time.sleep(60)"}, "entrypoint": "slow.py", "input": ""}, timeout=3)
    assert result["status"] == "timeout", result
    result = run_skill({
        "files": {"main.py": "print('unused')"}, "entrypoint": "main.py", "input": "",
        "dependencies": ["missing-package==1.0"], "wheels": {},
    })
    assert result["status"] == "failed", result
    assert result.get("stage") == "preparation", result
    assert result.get("reason") == "dependency_preparation_failed", result
    result = run_skill({
        "files": {"main.py": "print('unused')"}, "entrypoint": "main.py", "input": "",
        "dependencies": ["--index-url=https://example.invalid"], "wheels": {},
    })
    assert result.get("status") == "failed" and result.get("reason") == "invalid_request", result
    containers = subprocess.check_output(
        ["docker", "ps", "-a", "--filter", "name=superharry-skill-", "--format", "{{.Names}}"],
        text=True, timeout=15,
    )
    remaining = set(containers.splitlines())
    assert not remaining.intersection(container_name(job_id) for job_id in test_jobs), remaining
    print("Skill sandbox smoke passed.")


if __name__ == "__main__":
    main()
