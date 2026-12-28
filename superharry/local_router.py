"""Share only the two local model preferences with the Windows launcher."""
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import ProxyHandler, Request, build_opener

from .gateway import NoRedirect


def export_policy(limits):
    directory = os.environ.get("LOCAL_ROUTER_DIRECTORY")
    if not directory:
        return
    policy = {"startup": limits.local_startup_model, "minutes": limits.local_idle_minutes}
    with NamedTemporaryFile(dir=directory, mode="w", delete=False) as temp:
        json.dump(policy, temp)
    try:
        os.replace(temp.name, Path(directory) / "policy.json")
    finally:
        Path(temp.name).unlink(missing_ok=True)


def export_vision_policy(policy):
    directory = os.environ.get("LOCAL_VISION_DIRECTORY")
    if directory:
        target = Path(directory)
    else:
        target = Path(__file__).resolve().parent.parent / ".local-vision"
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    payload = {
        "max_active": policy.max_active_inspections,
        "idle_seconds": policy.idle_seconds,
        "automatic_preparation": policy.automatic_preparation,
    }
    with NamedTemporaryFile(dir=target, mode="w", delete=False) as temp:
        json.dump(payload, temp)
    try:
        os.replace(temp.name, target / "policy.json")
    finally:
        Path(temp.name).unlink(missing_ok=True)


def preload_if_empty(startup):
    if startup not in ("large", "small"):
        return
    base = "http://host.docker.internal:18084"
    client = build_opener(ProxyHandler({}), NoRedirect())
    with client.open(base + "/v1/models", timeout=3) as response:
        models = json.load(response)["data"]
    expected = {"large": "qwen4:35b-a3b-ud-iq1_s", "small": "qwen3.5:4b"}
    if not any(m["id"] == startup and expected[startup] in m.get("aliases", []) for m in models):
        return
    if any(m.get("status", {}).get("value") != "unloaded" for m in models):
        return
    request = Request(base + "/models/load", data=json.dumps({"model": startup}).encode(),
                      headers={"Content-Type": "application/json"})
    with client.open(request, timeout=5):
        pass
