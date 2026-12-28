"""Deploy the existing SuperHarry Compose installation, optionally watching for changes."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parent.parent
COMPOSE_FILES = (
    "compose.yaml",
    "compose.gateway.yaml",
    "compose.omniroute.yaml",
    "compose.omniroute-management.yaml",
)
BUILD_FILES = ("Dockerfile", ".dockerignore", "requirements.txt", "requirements-skill.txt", "SOUL.md", "skill_worker.py", *COMPOSE_FILES,
               "compose.csv.yaml", "compose.skill.yaml")
BUILD_DIRECTORIES = ("superharry", "locale", "scripts", "tests")
POLL_SECONDS = 1
WINDOWS_STARTUP_TASK = "SuperHarry2-SkillWorker"


def deployment_environment():
    env = os.environ.copy()
    env.setdefault("OMNIROUTE_URL", "http://omniroute:20128")
    if not env.get("CHAT_MODEL"):
        route_path = ROOT / ".secrets" / "omniroute_default_route"
        try:
            env["CHAT_MODEL"] = route_path.read_text(encoding="utf-8").strip()
        except OSError:
            raise RuntimeError("Set CHAT_MODEL or provision the existing gateway first (python scripts/provision.py).") from None
    if not env["CHAT_MODEL"]:
        raise RuntimeError("CHAT_MODEL must not be empty.")
    if not env.get("AUTO_CHAT_MODEL"):
        auto_route_path = ROOT / ".secrets" / "omniroute_auto_route"
        try:
            env["AUTO_CHAT_MODEL"] = auto_route_path.read_text(encoding="utf-8").strip()
        except OSError:
            env["AUTO_CHAT_MODEL"] = env["CHAT_MODEL"]
    return env


def compose_command(env):
    command = ["docker", "compose"]
    for name in COMPOSE_FILES:
        command.extend(("-f", name))
    if env.get("CSV_SPOOL_DIRECTORY"):
        command.extend(("-f", "compose.csv.yaml"))
    if env.get("SKILL_SPOOL_DIRECTORY"):
        command.extend(("-f", "compose.skill.yaml"))
    return command


def windows_worker_command(spool):
    return [sys.executable, "scripts/run_skill_jobs.py", "--spool", str(spool)]


def install_windows_startup_task(root, spool, script=None):
    script = script or (root / "scripts" / "start_windows_skill_worker.ps1")
    powershell = shutil.which("powershell.exe") or "powershell.exe"
    task_arguments = (
        '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass '
        f'-File "{script}" -SpoolDirectory "{spool}"'
    )
    registration = """
$ErrorActionPreference = 'Stop'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$action = New-ScheduledTaskAction -Execute $env:SUPERHARRY_TASK_EXECUTABLE -Argument $env:SUPERHARRY_TASK_ARGUMENTS
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $env:SUPERHARRY_TASK_NAME -Action $action -Trigger $trigger -Principal $principal -Force |
    Out-Null
"""
    env = {
        **os.environ,
        "SUPERHARRY_TASK_NAME": WINDOWS_STARTUP_TASK,
        "SUPERHARRY_TASK_EXECUTABLE": powershell,
        "SUPERHARRY_TASK_ARGUMENTS": task_arguments,
    }
    result = subprocess.run(
        [powershell, "-NoProfile", "-NonInteractive", "-Command", registration],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    if result.returncode:
        detail = result.stderr.strip() or f"PowerShell exited with status {result.returncode}."
        raise RuntimeError(f"Could not register {WINDOWS_STARTUP_TASK}: {detail}")


def integrate_windows_skill_worker(env, root=ROOT):
    if os.name != "nt" or not env.get("SKILL_SPOOL_DIRECTORY"):
        return
    spool = Path(env["SKILL_SPOOL_DIRECTORY"]).resolve()
    spool.mkdir(mode=0o700, parents=True, exist_ok=True)
    install_windows_startup_task(root, spool)
    subprocess.Popen(
        windows_worker_command(spool) + ["--replace"],
        cwd=root,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                      | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
    )


def fingerprint():
    """Track additions, deletions and modifications to files used by the build."""
    paths = [ROOT / name for name in BUILD_FILES]
    for name in BUILD_DIRECTORIES:
        directory = ROOT / name
        if directory.is_dir():
            paths.extend(path for path in directory.rglob("*") if path.is_file() and "__pycache__" not in path.parts)
    result = {}
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        result[str(path.relative_to(ROOT))] = (stat.st_mtime_ns, stat.st_size)
    return result


def check_docker_engine(env):
    try:
        result = subprocess.run(
            ["docker", "version", "--format", "{{.Server.Version}}"],
            cwd=ROOT, env=env, capture_output=True, text=True, errors="replace",
        )
    except FileNotFoundError:
        raise RuntimeError("Docker CLI was not found. Install Docker and make sure it is on PATH.") from None

    if result.returncode == 0:
        return

    detail = result.stderr.strip() or result.stdout.strip() or f"Docker exited with status {result.returncode}."
    if "dockerdesktoplinuxengine" in detail.lower():
        raise RuntimeError(
            "Docker Desktop's Linux engine is unavailable. Open Docker Desktop and wait for the engine to start. "
            "Run `docker version` and confirm it shows a Server section, then rerun `python scripts/deploy.py`."
            f"\nDocker reported: {detail}"
        )
    raise RuntimeError(f"Could not reach the Docker engine. Check that Docker is running and retry.\nDocker reported: {detail}")


def deploy(env):
    check_docker_engine(env)
    if __package__:
        from .provision import ensure_omniroute_ready, provision_llama_cpp
    else:
        from provision import ensure_omniroute_ready, provision_llama_cpp

    command = compose_command(env)
    ensure_omniroute_ready(command, env)
    provision_llama_cpp(ROOT / ".secrets", ROOT / ".env", env, compose_command=command)
    if env.get("SKILL_SPOOL_DIRECTORY"):
        subprocess.run(["docker", "build", "--target", "skill-worker", "-t", "superharry-skill-worker:local", "."],
                       cwd=ROOT, env=env, check=True)
        subprocess.run(["docker", "build", "--target", "skill-browser-worker", "-t", "superharry-skill-browser-worker:local", "."],
                       cwd=ROOT, env=env, check=True)
        subprocess.run(["docker", "build", "--target", "skill-converter-worker", "-t", "superharry-skill-converter-worker:local", "."],
                       cwd=ROOT, env=env, check=True)
    config = subprocess.run(
        command + ["config", "--format", "json"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=True,
    )
    receiver = json.loads(config.stdout)["services"]["telegram-receiver"]
    receiver_mode = receiver["environment"]["TELEGRAM_RECEIVER_MODE"].strip().lower()
    services = ["django", "scheduler"]
    if receiver_mode in {"polling", "webhook"}:
        services.append("telegram-receiver")
    elif receiver_mode not in {"", "disabled"}:
        raise RuntimeError("TELEGRAM_RECEIVER_MODE must be polling, webhook, or disabled.")
    else:
        subprocess.run(command + ["stop", "telegram-receiver"], cwd=ROOT, env=env, check=True)
    subprocess.run(command + ["up", "--build", "-d", "--no-deps", *services],
                   cwd=ROOT, env=env, check=True)
    probe = (
        "from urllib.request import urlopen; "
        "urlopen('http://127.0.0.1:8000/login/', timeout=3).close()"
    )
    for _ in range(60):
        result = subprocess.run(
            command + ["exec", "-T", "django", "python", "-m", "django", "shell", "-c", probe],
            cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if result.returncode == 0:
            running = subprocess.run(command + ["ps", "--status", "running", "--services"],
                                     cwd=ROOT, env=env, capture_output=True, text=True, check=True)
            if set(services).issubset(running.stdout.splitlines()):
                integrate_windows_skill_worker(env)
                print(f"Deployment ready: {', '.join(services)} are running.", flush=True)
                return
        time.sleep(1)
    raise RuntimeError("Django or the scheduler did not become ready; inspect the Compose logs.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--watch", action="store_true", help="Redeploy when application or build files change.")
    args = parser.parse_args()
    env = deployment_environment()
    previous = fingerprint()
    deploy(env)
    if not args.watch:
        return
    print("Watching application and build files. Press Ctrl+C to stop.", flush=True)
    while True:
        time.sleep(POLL_SECONDS)
        current = fingerprint()
        if current == previous:
            continue
        # Wait for a quiet interval so a group of editor saves causes one build.
        time.sleep(POLL_SECONDS)
        current = fingerprint()
        print("Changes detected; deploying again.", flush=True)
        try:
            deploy(env)
        except (OSError, subprocess.CalledProcessError, RuntimeError) as error:
            print(f"Deployment failed: {error}", file=sys.stderr, flush=True)
        previous = current


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped watching.")
    except (OSError, subprocess.CalledProcessError, RuntimeError) as error:
        print(f"Deployment failed: {error}", file=sys.stderr)
        sys.exit(1)
