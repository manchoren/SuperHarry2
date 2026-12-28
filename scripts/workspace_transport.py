"""Private authenticated HTTP transport for the conversation workspace worker."""

import base64
import json
import os
import stat
import threading
import urllib.error
import urllib.request
from pathlib import Path

from django.conf import settings
from superharry.sandbox_limits import workspace_transfer_bytes


MAX_REQUEST = 64 * 1024 * 1024
MAX_CANDIDATE_FILES = 1000


def _failed(reason):
    return {
        "status": "failed",
        "reason": reason,
        "stdout": "",
        "stderr": "",
        "exit_status": None,
        "truncated": False,
        "timed_out": False,
        "cancelled": False,
    }


def _safe_relative(name):
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 255:
        return False
    if "\\" in name or "\x00" in name or name in {".", ".."}:
        return False
    parts = name.split("/")
    return all(part not in {"", ".", ".."} for part in parts)


def _encode_candidate(candidate):
    candidate = Path(candidate)
    payload = {"input": {}, "working": {}, "output": {}}
    total = 0
    count = 0
    try:
        root = candidate.resolve(strict=True)
        for area in payload:
            area_root = root / area
            if area_root.is_symlink() or not area_root.is_dir():
                return None
            for path in sorted(area_root.rglob("*"), key=lambda item: item.as_posix()):
                if path.is_symlink():
                    return None
                if path.is_dir():
                    continue
                if not stat.S_ISREG(path.lstat().st_mode):
                    return None
                relative = path.relative_to(area_root).as_posix()
                if not _safe_relative(relative):
                    return None
                data = path.read_bytes()
                count += 1
                total += workspace_transfer_bytes(area, relative, len(data))
                if count > MAX_CANDIDATE_FILES or total > MAX_REQUEST:
                    return None
                payload[area][relative] = base64.b64encode(data).decode("ascii")
    except (OSError, RuntimeError, ValueError):
        return None
    return payload


def _apply_candidate(candidate, candidate_files):
    candidate = Path(candidate)
    if not isinstance(candidate_files, dict):
        return False
    if set(candidate_files) != {"working", "output"}:
        return False
    try:
        root = candidate.resolve(strict=True)
        for area in ("working", "output"):
            area_payload = candidate_files.get(area, {})
            if not isinstance(area_payload, dict):
                return False
            area_root = root / area
            if area_root.exists():
                import shutil
                shutil.rmtree(area_root)
            area_root.mkdir(parents=True)
            total = 0
            count = 0
            for relative, encoded in area_payload.items():
                if not _safe_relative(relative) or not isinstance(encoded, str):
                    return False
                data = base64.b64decode(encoded.encode("ascii"), validate=True)
                count += 1
                total += len(data)
                if count > MAX_CANDIDATE_FILES or total > MAX_REQUEST:
                    return False
                target = area_root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    except (OSError, ValueError, RuntimeError, TypeError):
        return False
    return True


def _base_url():
    return str(getattr(settings, "WORKSPACE_WORKER_URL", "") or "").rstrip("/")


def _token():
    return str(getattr(settings, "WORKSPACE_WORKER_TOKEN", "") or "")


def _post(path, body, timeout):
    url = _base_url()
    token = _token()
    if not url or not token:
        return _failed("worker_unavailable")
    try:
        request = urllib.request.Request(
            url + path,
            data=json.dumps(body, ensure_ascii=True).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(MAX_REQUEST + 1)
            if len(raw) > MAX_REQUEST:
                return _failed("uncertain_worker_result")
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                return _failed("invalid_worker_result")
            if parsed.get("status") not in {"complete", "failed", "timeout", "cancelled"}:
                return _failed("invalid_worker_result")
            if not isinstance(parsed.get("reason", ""), str):
                return _failed("invalid_worker_result")
            return parsed
    except urllib.error.HTTPError as error:
        try:
            parsed = json.loads(error.read(MAX_REQUEST + 1))
            reason = parsed.get("reason") if isinstance(parsed, dict) else None
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            reason = None
        if error.code == 503:
            return _failed(reason or "worker_unavailable")
        if error.code == 404:
            return _failed("worker_unavailable")
        return _failed("uncertain_worker_result")
    except TimeoutError:
        return _failed("uncertain_worker_result")
    except urllib.error.URLError:
        return _failed("worker_unavailable")
    except json.JSONDecodeError:
        return _failed("invalid_worker_result")
    except UnicodeDecodeError:
        return _failed("invalid_worker_result")
    except OSError:
        return _failed("worker_unavailable")


def run_workspace_transport(candidate, command, timeout, cancelled,
                            workspace_identity=None, operation_id=None,
                            committed_revision=None):
    if not isinstance(workspace_identity, str) or not workspace_identity:
        return _failed("invalid_workspace_identity")
    if not isinstance(operation_id, str) or not operation_id:
        return _failed("invalid_operation_id")
    if not isinstance(committed_revision, int) or isinstance(committed_revision, bool):
        return _failed("invalid_committed_revision")
    candidate_payload = _encode_candidate(candidate)
    if candidate_payload is None:
        return _failed("invalid_candidate")
    body = {
        "workspace_identity": workspace_identity,
        "operation_id": operation_id,
        "committed_revision": committed_revision,
        "command": command,
        "timeout": timeout,
        "candidate": candidate_payload,
    }

    if cancelled is not None and isinstance(cancelled, threading.Event):
        dispatch_finished = threading.Event()
        def send_cancellation():
            while not dispatch_finished.is_set():
                if cancelled.is_set():
                    _post(
                        "/v1/workspace/cancel",
                        {"workspace_identity": workspace_identity, "operation_id": operation_id},
                        timeout=2,
                    )
                    return
                cancelled.wait(0.05)
        threading.Thread(target=send_cancellation, daemon=True).start()

    result = _post("/v1/workspace/execute", body, timeout=timeout + 5)
    if cancelled is not None and isinstance(cancelled, threading.Event):
        dispatch_finished.set()
    if result.get("status") == "complete":
        candidate_files = result.pop("candidate_files", None)
        if candidate_files is not None and not _apply_candidate(candidate, candidate_files):
            return _failed("invalid_worker_result")
    return result


def request_workspace_cleanup(workspace_identity):
    if not isinstance(workspace_identity, str) or not workspace_identity:
        return False
    result = _post(
        "/v1/workspace/cleanup",
        {"workspace_identity": workspace_identity},
        timeout=5,
    )
    return result.get("status") == "complete"
