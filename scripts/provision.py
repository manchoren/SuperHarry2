import argparse
import json
import os
from pathlib import Path
import secrets
import shlex
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request


ROOT = Path(__file__).resolve().parent.parent
BASE = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.gateway.yaml"]
APP = BASE + ["-f", "compose.omniroute.yaml", "-f", "compose.omniroute-management.yaml"]
GATEWAY_SECRETS = {
    "omniroute_initial_password": "OMNIROUTE_INITIAL_PASSWORD_PATH",
    "omniroute_jwt_secret": "OMNIROUTE_JWT_SECRET_PATH",
    "omniroute_api_key_secret": "OMNIROUTE_API_KEY_SECRET_PATH",
}
PROVIDER_VARIABLES = {
    "openrouter": "OPENROUTER_API_KEY",
    "groq": "GROQ_API_KEY",
    "gemini": "GEMINI_API_KEY",
}
OLLAMA_API_URL = "http://127.0.0.1:11434"


def ensure_ollama_model(model, *, executable="ollama", api_url=OLLAMA_API_URL):
    """Pull the configured model on the host and confirm Ollama lists it."""
    model = (model or "").strip()
    if not model:
        return "disabled"
    if len(model) > 200 or any(character.isspace() for character in model):
        raise ValueError("OLLAMA_MODEL must be a single model name.")
    try:
        request = urllib.request.Request(f"{api_url.rstrip('/')}/api/tags")
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.load(response)
        installed = {
            item.get("name") for item in payload.get("models", [])
            if isinstance(item, dict)
        }
        if model not in installed:
            subprocess.run(
                [executable, "pull", model], check=True, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=3600,
            )
        request = urllib.request.Request(f"{api_url.rstrip('/')}/api/tags")
        with urllib.request.urlopen(request, timeout=5) as response:
            payload = json.load(response)
        installed = {
            item.get("name") for item in payload.get("models", [])
            if isinstance(item, dict)
        }
        if model not in installed:
            return "unavailable"
        subprocess.run(
            [executable, "run", model, "Reply with exactly: ready"],
            check=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=300,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unavailable"
    return "ready"


def ensure_ollama_models(models, *, executable="ollama", api_url=OLLAMA_API_URL):
    """Provision several host Ollama models and return an exact status map."""
    statuses = {}
    for model in models:
        model = (model or "").strip()
        if model:
            statuses[model] = ensure_ollama_model(model, executable=executable, api_url=api_url)
    return statuses


def read(path):
    return path.read_text(encoding="utf-8").strip() if path.is_file() else ""


def save(path, value):
    # Temporary files are created inside the private deployment directory.
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=path.parent, delete=False
    ) as handle:
        handle.write(value + "\n")
        temporary = Path(handle.name)
    try:
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def compose(command, env, **kwargs):
    if "input" not in kwargs:
        kwargs["stdin"] = subprocess.DEVNULL
    return subprocess.run(command, cwd=ROOT, env=env, text=True, check=True, **kwargs)


def provider_keys(env_file):
    keys = {}
    variables = {value: provider for provider, value in PROVIDER_VARIABLES.items()}
    if env_file is None:
        provider_env = sys.stdin.read()
    else:
        provider_env = env_file.read_text(encoding="utf-8-sig") if env_file.is_file() else ""
    for raw_line in provider_env.splitlines():
        name, separator, value = raw_line.partition("=")
        name = name.strip().removeprefix("export ").strip()
        if separator and name in variables:
            try:
                tokens = shlex.split(value, comments=True)
            except ValueError:
                raise RuntimeError(f"Invalid format for {name} in the provider file.") from None
            if len(tokens) == 1:
                keys[variables[name]] = tokens[0]
    for provider, name in PROVIDER_VARIABLES.items():
        if name in os.environ:
            keys[provider] = os.environ[name]
    return keys


def configured_value(env_file, name):
    if name in os.environ:
        return os.environ[name]
    if env_file is None or not env_file.is_file():
        return ""
    for raw_line in env_file.read_text(encoding="utf-8-sig").splitlines():
        variable, separator, value = raw_line.partition("=")
        if separator and variable.strip().removeprefix("export ").strip() == name:
            tokens = shlex.split(value, comments=True)
            return tokens[0] if len(tokens) == 1 else ""
    return ""


def ollama_reachable_from_gateway(env, model, *, compose_command=None):
    if not model:
        return False
    script = (
        "fetch('http://host.docker.internal:11434/api/tags', {signal: AbortSignal.timeout(5000)})"
        ".then(async r=>{if(!r.ok)throw 0;const j=await r.json();"
        + "process.exit(j.models.some(m=>m.name===" + json.dumps(model)
        + ")?0:1)}).catch(()=>process.exit(1))"
    )
    result = subprocess.run(
        (compose_command or BASE) + ["exec", "-T", "omniroute", "node", "-e", script],
        cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return result.returncode == 0


def start_windows_qwen4_task(launcher):
    """Install the logon task and start it if the host port is offline."""
    task_script = r"""
$ErrorActionPreference = 'Stop'
$name = 'SuperHarry2-Qwen4'
$launcher = $env:SUPERHARRY_QWEN4_LAUNCHER
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$powershell = (Get-Command powershell.exe).Source
$arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if (!$task -or $task.Actions.Execute -ne $powershell -or $task.Actions.Arguments -ne $arguments) {
    $action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    $task = Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force
}
if ($env:SUPERHARRY_QWEN4_ONLINE -ne '1' -and $task.State -ne 'Running') {
    Start-ScheduledTask -TaskName $name
}
"""
    try:
        with socket.create_connection(("127.0.0.1", 18084), timeout=1):
            online = "1"
    except OSError:
        online = "0"
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", task_script],
        env={**os.environ, "SUPERHARRY_QWEN4_LAUNCHER": str(launcher), "SUPERHARRY_QWEN4_ONLINE": online},
        stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"Could not start the SuperHarry2-Qwen4 task: {result.stderr.strip()}")


def llama_context_window(command, env, model):
    """Read the live context or the configured preset for an unloaded router model."""
    probe = (
        "fetch('http://host.docker.internal:18084/v1/models', {signal: AbortSignal.timeout(3000)})"
        ".then(async r=>{if(!r.ok)throw 0;const j=await r.json();"
        + "const id=" + json.dumps(model) + ";"
        "const m=j.data.find(m=>m.id===id||m.aliases?.includes(id));"
        "const args=m.status?.args||[];const i=args.indexOf('--ctx-size');"
        "const n=m.meta?.n_ctx??(i>=0?Number(args[i+1]):0);"
        "if(!Number.isSafeInteger(n)||n<=0)throw 0;"
        "console.log(n)}).catch(()=>process.exit(1))"
    )

    def context_window():
        result = subprocess.run(
            command + [probe], cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        return int(result.stdout.strip()) if result.returncode == 0 else None

    available = context_window()
    if os.name == "nt" and model in ("qwen4:35b-a3b-ud-iq1_s", "qwen3.5:4b"):
        local_app_data = os.getenv("LOCALAPPDATA")
        launcher = Path(local_app_data) / "SuperHarry2" / "qwen4" / "Start-Qwen4.ps1" if local_app_data else None
        if launcher and launcher.is_file():
            start_windows_qwen4_task(launcher)
            if not available:
                for _ in range(30):
                    if available := context_window():
                        break
                    time.sleep(1)
    return available


def llama_vision_context_window(command, env, model):
    """Read the dedicated host vision process context from the OmniRoute container."""
    probe = (
        "fetch('http://host.docker.internal:18085/warm', {method:'POST',headers:{'Content-Type':'application/json'},"
        "body:'{}',signal:AbortSignal.timeout(600000)})"
        ".then(r=>r.ok?fetch('http://host.docker.internal:18085/v1/models',"
        "{signal:AbortSignal.timeout(3000)}):Promise.reject(0))"
        ".then(async r=>{if(!r.ok)throw 0;const j=await r.json();"
        + "const id=" + json.dumps(model) + ";"
        "const m=j.data.find(m=>m.id===id||m.aliases?.includes(id));"
        "const n=m?.meta?.n_ctx||8192;"
        "if(!Number.isSafeInteger(n)||n<=0)throw 0;"
        "console.log(n)}).catch(()=>process.exit(1))"
    )
    result = subprocess.run(
        command + [probe],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    if result.returncode:
        return None
    try:
        value = int(result.stdout.strip())
    except ValueError:
        return None
    return value if value > 0 else None


def start_windows_vision_task(launcher):
    """Install the logon task and start the dedicated local vision runtime."""
    task_script = r"""
$ErrorActionPreference = 'Stop'
$name = 'SuperHarry2-Vision'
$launcher = $env:SUPERHARRY_VISION_LAUNCHER
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$powershell = (Get-Command powershell.exe).Source
$arguments = '-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File "' + $launcher + '"'
$task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
if (!$task -or $task.Actions.Execute -ne $powershell -or $task.Actions.Arguments -ne $arguments) {
    $action = New-ScheduledTaskAction -Execute $powershell -Argument $arguments
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
    $principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew `
        -AllowStartIfOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Force |
        Out-Null
    $task = Get-ScheduledTask -TaskName $name
}
if ($task.State -ne 'Running') {
    Start-ScheduledTask -TaskName $name
}
"""
    result = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", task_script],
        env={**os.environ, "SUPERHARRY_VISION_LAUNCHER": str(launcher)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=30,
    )
    if result.returncode:
        raise RuntimeError(f"Could not start the SuperHarry2-Vision task: {result.stderr.strip()}")


def ensure_omniroute_ready(command, env):
    compose(command + ["up", "-d", "omniroute"], env)
    health_check = (
        "fetch('http://127.0.0.1:20128/api/health', {signal: AbortSignal.timeout(3000)})"
        ".then(r=>process.exit(r.ok?0:1),()=>process.exit(1))"
    )
    for _ in range(60):
        health = subprocess.run(
            command + ["exec", "-T", "omniroute", "node", "-e", health_check],
            cwd=ROOT, env=env, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        if health.returncode == 0:
            break
        time.sleep(2)
    else:
        raise RuntimeError("OmniRoute did not become healthy.")


def provision_llama_cpp(directory, env_file, env, *, compose_command=None):
    command = (compose_command or BASE) + ["exec", "-T", "omniroute", "node", "-e"]
    model = configured_value(env_file, "LLAMA_CPP_MODEL").strip()
    fallback = configured_value(env_file, "LLAMA_CPP_FALLBACK").strip()
    vision_model = configured_value(env_file, "LLAMA_CPP_VISION").strip() or "qwen3.5:4b"
    available = llama_context_window(command, env, model) if model else None
    if model and not available:
        if fallback:
            raise RuntimeError(f"llama.cpp model unavailable from Docker: {model}")
        print(f"llama.cpp model unavailable from Docker: {model}", flush=True)
        model = ""
    fallback_config = llama_fallback_config(command, env, fallback) if fallback else None

    vision_available = None
    if os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA")
        model_directory = Path(local_app_data) / "SuperHarry2" / "qwen4" if local_app_data else None
        vision_model_file = model_directory / "Qwen3.5-4B.gguf" if model_directory else None
        vision_projector_file = model_directory / "Qwen3.5-mmproj.gguf" if model_directory else None
        if vision_model_file and vision_model_file.is_file() and vision_projector_file and vision_projector_file.is_file():
            start_windows_vision_task(ROOT / "scripts" / "start_local_vision.ps1")
            for _ in range(30):
                vision_available = llama_vision_context_window(command, env, vision_model)
                if vision_available:
                    break
                time.sleep(1)
    if vision_available is None:
        vision_available = llama_vision_context_window(command, env, vision_model)
    if not model and not fallback_config and not vision_available:
        return

    result = compose(command + [
        (ROOT / "scripts" / "bootstrap-gateway.cjs").read_text(encoding="utf-8"),
    ], env, input=json.dumps({
        "password": read(directory / "omniroute_initial_password"),
        "inference": read(directory / "omniroute_api_key"),
        "management": read(directory / "omniroute_management_token"),
        "llamaCppModel": model,
        "llamaOnly": True,
        "llamaCppContextWindow": available,
        "llamaFallback": fallback_config,
        "llamaVisionModel": vision_model if vision_available else "",
        "llamaVisionContextWindow": vision_available,
    }), capture_output=True)
    payload = json.loads(result.stdout)
    local_route = payload.get("localRoute")
    vision_route = payload.get("visionRoute")
    if model and not local_route:
        raise RuntimeError(f"OmniRoute did not list the llama.cpp model: {model}")
    if vision_available and not vision_route:
        raise RuntimeError(f"OmniRoute did not list the local vision model: {vision_model}")
    if local_route:
        print(f"llama.cpp route: {local_route}", flush=True)
    if vision_route:
        print(f"llama.cpp vision route: {vision_route}", flush=True)


def llama_fallback_config(command, env, fallback):
    if not fallback:
        return None
    window = llama_context_window(command, env, fallback)
    if not window:
        raise RuntimeError(f"llama.cpp fallback unavailable from Docker: {fallback}")
    return {"name": fallback, "contextWindow": window}


def provision(directory, env_file, ollama_model=None):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name != "nt":
        directory.chmod(0o700)
    upstream = provider_keys(env_file)
    ollama_model = (ollama_model or configured_value(env_file, "OLLAMA_MODEL")).strip()
    fallback = configured_value(env_file, "LLAMA_CPP_FALLBACK").strip()
    if not fallback and not ollama_model and sys.stdin.isatty():
        ollama_model = input("Ollama model to provision (blank to skip): ").strip()
    extra_models_value = configured_value(env_file, "OLLAMA_EXTRA_MODELS")
    extra_models = [
        item.strip()
        for item in extra_models_value.replace(";", ",").split(",")
        if item.strip()
    ]
    ollama_models = []
    for model in [ollama_model, *extra_models]:
        if model and model not in ollama_models:
            ollama_models.append(model)
    if fallback and ollama_models:
        raise ValueError("Choose either LLAMA_CPP_FALLBACK or the Ollama local routes.")
    ollama_statuses = ensure_ollama_models(ollama_models)
    env = dict(os.environ, OMNIROUTE_URL="http://omniroute:20128", COMPOSE_DISABLE_ENV_FILE="1")
    app = APP + (["-f", "compose.csv.yaml"] if env.get("CSV_SPOOL_DIRECTORY") else [])
    if env.get("SKILL_SPOOL_DIRECTORY"):
        app += ["-f", "compose.skill.yaml"]
    for name in PROVIDER_VARIABLES.values():
        env.pop(name, None)
    if env.get("SKILL_SPOOL_DIRECTORY"):
        compose(["docker", "build", "--target", "skill-worker", "-t", "superharry-skill-worker:local", "."], env)
        compose(["docker", "build", "--target", "skill-browser-worker", "-t", "superharry-skill-browser-worker:local", "."], env)
        compose(["docker", "build", "--target", "skill-converter-worker", "-t", "superharry-skill-converter-worker:local", "."], env)
    local_secrets = {
        **GATEWAY_SECRETS,
        "django_secret_key": "DJANGO_SECRET_KEY_PATH",
        "recovery_password": "RECOVERY_PASSWORD_PATH",
    }
    for filename, variable in local_secrets.items():
        path = directory / filename
        if not read(path):
            save(path, secrets.token_urlsafe(48))
        env[variable] = str(path)

    ensure_omniroute_ready(BASE, env)
    ollama_available = {}
    for model in ollama_models:
        ollama_available[model] = (
            ollama_statuses.get(model) == "ready"
            and ollama_reachable_from_gateway(env, model)
        )

    result = compose(BASE + [
        "exec", "-T", "omniroute", "node", "-e",
        (ROOT / "scripts" / "bootstrap-gateway.cjs").read_text(encoding="utf-8"),
    ], env, input=json.dumps({
        "password": read(directory / "omniroute_initial_password"),
        "inference": read(directory / "omniroute_api_key"),
        "management": read(directory / "omniroute_management_token"),
        "providers": upstream,
        "llamaFallback": llama_fallback_config(BASE + ["exec", "-T", "omniroute", "node", "-e"], env, fallback),
        "ollama": {
            "model": ollama_model,
            "available": ollama_available.get(ollama_model, False),
            "models": [
                {"name": model, "available": ollama_available.get(model, False)}
                for model in ollama_models
            ],
        },
    }), capture_output=True)
    values = json.loads(result.stdout)
    for name, variable in (
        ("inference", "OMNIROUTE_API_KEY_PATH"),
        ("management", "OMNIROUTE_MANAGEMENT_TOKEN_PATH"),
    ):
        filename = "omniroute_api_key" if name == "inference" else "omniroute_management_token"
        path = directory / filename
        if read(path) != values[name]:
            save(path, values[name])
        env[variable] = str(path)
    provision_llama_cpp(directory, env_file, env)
    save(directory / "omniroute_default_route", values["route"])
    auto_route = values.get("autoRoute") or values["route"]
    save(directory / "omniroute_auto_route", auto_route)
    env["CHAT_MODEL"] = values["route"]
    env["AUTO_CHAT_MODEL"] = auto_route
    compose(app + ["up", "--build", "-d", "django", "scheduler"], env)
    for _ in range(30):
        report = subprocess.run(app + [
            "exec", "-T", "django", "python", "-m", "django", "shell", "-c",
            (
                "from urllib.request import urlopen; "
                "from superharry.models import ChatRoute; "
                "urlopen('http://127.0.0.1:8000/login/', timeout=3).close(); "
                "print(ChatRoute.active_id())"
            ),
        ], cwd=ROOT, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
        if report.returncode == 0:
            print(f"Active route: {report.stdout.strip().splitlines()[-1]}")
            break
        time.sleep(2)
    else:
        raise RuntimeError("Django did not finish provisioning.")
    if env.get("SKILL_SPOOL_DIRECTORY"):
        from scripts.deploy import integrate_windows_skill_worker
        integrate_windows_skill_worker(env)
    statuses = ", ".join(f"{name}={value}" for name, value in values["provisioning"].items())
    local_route = values.get("localRoute") or "unavailable"
    print(f"Provider configuration: {statuses}; canonical route verified: {values['verified']}; local={local_route}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--secrets-dir", type=Path, default=ROOT / ".secrets")
    parser.add_argument("--provider-env-file", type=Path, default=ROOT / ".env")
    parser.add_argument("--ollama-model", default="", help="Named Ollama model; defaults to OLLAMA_MODEL or the interactive prompt")
    args = parser.parse_args()
    directory = args.secrets_dir.resolve()
    try:
        env_file = None if args.provider_env_file == Path("-") else args.provider_env_file.resolve()
        provision(directory, env_file, args.ollama_model)
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.CalledProcessError) as error:
        if isinstance(error, RuntimeError):
            parser.exit(1, f"{error}\n")
        parser.exit(1, "Provisioning failed. Check Docker service status and local configuration.\n")
