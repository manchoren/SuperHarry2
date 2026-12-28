import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request


ROOT = Path(__file__).resolve().parent.parent
VISION_URL = "http://127.0.0.1:18085"
CHAT_URL = "http://127.0.0.1:18084"
PIXEL = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def request_json(method, url, payload=None, timeout=600, headers=None):
    request_headers = {"Content-Type": "application/json"}
    if headers:
        request_headers.update(headers)
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=body,
        headers=request_headers,
        method=method,
    )
    client = opener()
    with client.open(request, timeout=timeout) as response:
        raw = response.read()
        if not raw:
            return response.status, {}
        return response.status, json.loads(raw.decode("utf-8"))


def chat_model_id():
    status, payload = request_json("GET", CHAT_URL + "/v1/models", timeout=5)
    if status != 200:
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return None
    for model in data:
        if not isinstance(model, dict):
            continue
        state = model.get("status")
        if isinstance(state, dict) and state.get("value") not in (None, "unloaded"):
            return model.get("id")
    return data[0].get("id") if data and isinstance(data[0], dict) else None


def vision_request(request_id, max_tokens=64):
    payload = {
        "model": "qwen3.5:4b",
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": "Describe the synthetic image briefly."},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + PIXEL}},
            ],
        }],
        "stream": False,
        "max_tokens": max_tokens,
    }
    request = urllib.request.Request(
        VISION_URL + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "X-Vision-Request-ID": request_id,
        },
        method="POST",
    )
    try:
        with opener().open(request, timeout=60) as response:
            payload = json.loads(response.read().decode("utf-8"))
            choices = payload.get("choices") if isinstance(payload, dict) else None
            text = ""
            if choices and isinstance(choices[0], dict):
                message = choices[0].get("message") or {}
                text = message.get("content", "") if isinstance(message, dict) else ""
            return "ok", text
    except urllib.error.HTTPError as failure:
        return str(failure.code), ""
    except (OSError, urllib.error.URLError):
        return "unavailable", ""


def main(argv=None):
    parser = argparse.ArgumentParser(description="Real Windows local vision coexistence smoke")
    parser.add_argument(
        "--model-directory",
        default=os.environ.get("LOCALAPPDATA", "")
        and str(Path(os.environ["LOCALAPPDATA"]) / "SuperHarry2" / "qwen4"),
    )
    arguments = parser.parse_args(argv)
    if os.name != "nt":
        print(json.dumps({"status": "incomplete", "reason": "Windows host smoke required"}))
        return 2

    model_directory = Path(arguments.model_directory)
    model = model_directory / "Qwen3.5-4B.gguf"
    projector = model_directory / "Qwen3.5-mmproj.gguf"
    server = model_directory / "llama.cpp-b13146" / "llama-server.exe"
    if not model.is_file() or not projector.is_file() or not server.is_file():
        print(json.dumps({
            "status": "incomplete",
            "reason": "compatible local vision weights or llama.cpp server unavailable",
        }))
        return 2

    chat_model = None
    try:
        chat_model = chat_model_id()
    except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        pass
    if not chat_model:
        print(json.dumps({
            "status": "incomplete",
            "reason": "main chat llama.cpp host is unavailable",
        }))
        return 2

    log_file = ROOT / "host-vision-pressure.log"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "scripts.local_vision_runtime",
            "--host", "127.0.0.1",
            "--port", "18085",
            "--backend-port", "18086",
            "--model", str(model),
            "--mmproj", str(projector),
            "--llama-server", str(server),
            "--context-window", "8192",
            "--max-active", "1",
            "--max-queue", "16",
            "--idle-seconds", "300",
            "--log-file", str(log_file),
        ],
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    evidence = {
        "status": "incomplete",
        "main_chat_model": chat_model,
        "vision_ready": False,
        "vision_inference": "not-run",
        "main_chat_reply": "not-run",
        "cancellation": "not-run",
        "coexistence": "not-verified",
        "capacity_state": "unknown",
    }
    try:
        warm_ready = False
        for _ in range(30):
            try:
                _, status = request_json("GET", VISION_URL + "/status", timeout=5)
                if status.get("backend") is True:
                    warm_ready = True
                    evidence["capacity_state"] = status.get("capacity_state")
                    break
            except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
                pass
            time.sleep(1)
        if not warm_ready:
            try:
                status_code, warm = request_json(
                    "POST",
                    VISION_URL + "/warm",
                    payload={},
                    timeout=60,
                )
                warm_ready = status_code == 200 and warm.get("ready") is True
                if warm_ready:
                    _, status = request_json("GET", VISION_URL + "/status", timeout=5)
                    evidence["capacity_state"] = status.get("capacity_state")
            except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
                warm_ready = False
        evidence["vision_ready"] = warm_ready
        if not warm_ready:
            try:
                _, status = request_json("GET", VISION_URL + "/status", timeout=5)
                evidence["capacity_state"] = status.get("capacity_state")
            except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
                pass
            evidence["reason"] = "local vision backend could not become healthy or fit CPU/GPU safely"
            return 2

        vision_outcome, vision_text = vision_request("host-smoke-primary", max_tokens=64)
        evidence["vision_inference"] = vision_outcome
        evidence["vision_text"] = vision_text[:500]

        chat_payload = {
            "model": chat_model,
            "messages": [{"role": "user", "content": "Reply with exactly: MAIN_CHAT_OK"}],
            "stream": False,
            "max_tokens": 16,
        }
        try:
            _, chat_reply = request_json(
                "POST",
                CHAT_URL + "/v1/chat/completions",
                payload=chat_payload,
                timeout=60,
            )
            choices = chat_reply.get("choices") if isinstance(chat_reply, dict) else None
            text = ""
            if choices and isinstance(choices[0], dict):
                message = choices[0].get("message") or {}
                text = message.get("content", "") if isinstance(message, dict) else ""
            evidence["main_chat_reply"] = text.strip()
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
            evidence["main_chat_reply"] = "unavailable"

        first = threading.Thread(
            target=lambda: evidence.__setitem__("cancel_first", vision_request("host-smoke-cancel-first", 128)[0])
        )
        second = threading.Thread(
            target=lambda: evidence.__setitem__("cancel_second", vision_request("host-smoke-cancel-second", 128)[0])
        )
        first.daemon = True
        first.start()
        time.sleep(0.25)
        second.daemon = True
        second.start()
        time.sleep(0.25)
        try:
            _, status = request_json("GET", VISION_URL + "/status", timeout=5)
            evidence["pressure_status"] = {
                "active": status.get("active"),
                "queued": status.get("queued"),
                "max_active": status.get("max_active"),
                "max_queue": status.get("max_queue"),
            }
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
            evidence["pressure_status"] = "unavailable"
        try:
            _, cancellation = request_json(
                "POST",
                VISION_URL + "/cancel",
                payload={"request_id": "host-smoke-cancel-first"},
                timeout=5,
            )
            evidence["cancellation"] = cancellation
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
            evidence["cancellation"] = "unavailable"
        try:
            _, cancellation_second = request_json(
                "POST",
                VISION_URL + "/cancel",
                payload={"request_id": "host-smoke-cancel-second"},
                timeout=5,
            )
            evidence["cancellation_second"] = cancellation_second
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
            evidence["cancellation_second"] = "unavailable"
        first.join(timeout=30)
        second.join(timeout=30)

        try:
            _, stopped = request_json("POST", VISION_URL + "/stop", payload={}, timeout=10)
            evidence["stop"] = stopped
        except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
            evidence["stop"] = "unavailable"

        evidence["coexistence"] = (
            "verified"
            if evidence["main_chat_reply"].strip() == "MAIN_CHAT_OK"
            and vision_outcome == "ok"
            else "incomplete"
        )
        if evidence["coexistence"] == "verified":
            evidence["status"] = "verified"
            return 0
        evidence["reason"] = "one or more live coexistence observations were unavailable"
        return 2
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        try:
            log_file.unlink(missing_ok=True)
        except OSError:
            pass
        print(json.dumps(evidence, ensure_ascii=False))


if __name__ == "__main__":
    raise SystemExit(main())
