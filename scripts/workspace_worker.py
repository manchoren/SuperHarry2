"""Private HTTP entry point for the dedicated conversation workspace worker."""

import base64
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from superharry.sandbox_limits import DOWNLOAD_LIMIT, envelope_limit, workspace_transfer_bytes

from scripts.workspace_sandbox import (
    remove_workspace_container,
    run_workspace_operation,
)


MAX_REQUEST = 64 * 1024 * 1024
MAX_CANDIDATE_FILES = 1000
ACTIVE_CANCELLATIONS = {}
ACTIVE_LOCK = threading.Lock()


def _token():
    path = os.environ.get("WORKSPACE_WORKER_TOKEN_FILE", "")
    if path:
        try:
            return Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            return ""
    return os.environ.get("WORKSPACE_WORKER_TOKEN", "")


def _safe_relative(name):
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 255:
        return False
    if "\\" in name or "\x00" in name or name in {".", ".."}:
        return False
    return all(part not in {"", ".", ".."} for part in name.split("/"))


def _decode_candidate(directory, candidate):
    if not isinstance(candidate, dict) or set(candidate) != {"input", "working", "output"}:
        return False
    total = 0
    count = 0
    try:
        for area in ("input", "working", "output"):
            payload = candidate[area]
            if not isinstance(payload, dict):
                return False
            area_root = directory / area
            area_root.mkdir(parents=True)
            for relative, encoded in payload.items():
                if not _safe_relative(relative) or not isinstance(encoded, str):
                    return False
                data = base64.b64decode(encoded.encode("ascii"), validate=True)
                count += 1
                total += workspace_transfer_bytes(area, relative, len(data))
                if count > MAX_CANDIDATE_FILES or total > MAX_REQUEST:
                    return False
                target = area_root / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
    except (OSError, ValueError, TypeError):
        return False
    return True


def _encode_area(area):
    payload = {}
    total = 0
    count = 0
    for path in sorted(area.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_symlink():
            return None
        if path.is_dir():
            continue
        if not stat.S_ISREG(path.lstat().st_mode):
            return None
        relative = path.relative_to(area).as_posix()
        if not _safe_relative(relative):
            return None
        data = path.read_bytes()
        count += 1
        total += len(data)
        if count > MAX_CANDIDATE_FILES or total > MAX_REQUEST:
            return None
        payload[relative] = base64.b64encode(data).decode("ascii")
    return payload


def _failed(reason, cancelled=False, timed_out=False):
    return {
        "status": "cancelled" if cancelled else ("timeout" if timed_out else "failed"),
        "reason": reason,
        "stdout": "",
        "stderr": "",
        "exit_status": None,
        "truncated": False,
        "timed_out": timed_out,
        "cancelled": cancelled,
    }


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        return

    def _authorized(self):
        token = _token()
        if not token:
            return False
        return self.headers.get("Authorization") == "Bearer " + token

    def _json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/healthz":
            self._json(200, {"status": "complete"})
            return
        self._json(404, _failed("worker_unavailable"))

    def do_POST(self):
        if not self._authorized():
            self._json(401, _failed("worker_unavailable"))
            return
        length = int(self.headers.get("Content-Length", "0"))
        limit = envelope_limit(MAX_REQUEST + DOWNLOAD_LIMIT) + 1024 * 1024 if self.path == "/v1/workspace/execute" else MAX_REQUEST
        if length <= 0 or length > limit:
            self._json(413, _failed("invalid_request"))
            return
        try:
            body = json.loads(self.rfile.read(length))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            self._json(400, _failed("invalid_request"))
            return
        if not isinstance(body, dict):
            self._json(400, _failed("invalid_request"))
            return

        if self.path == "/v1/workspace/cancel":
            identity = body.get("workspace_identity")
            operation = body.get("operation_id")
            if not isinstance(identity, str) or not isinstance(operation, str):
                self._json(400, _failed("invalid_request"))
                return
            with ACTIVE_LOCK:
                record = ACTIVE_CANCELLATIONS.get((identity, operation))
            if record is not None:
                record.set()
            self._json(200, {"status": "complete"})
            return

        if self.path == "/v1/workspace/cleanup":
            identity = body.get("workspace_identity")
            if not isinstance(identity, str):
                self._json(400, _failed("invalid_request"))
                return
            with ACTIVE_LOCK:
                records = [
                    record for (active_identity, _), record in ACTIVE_CANCELLATIONS.items()
                    if active_identity == identity
                ]
            for record in records:
                record.set()
            removed = remove_workspace_container(identity)
            if not removed:
                self._json(503, _failed("cleanup_unverified"))
                return
            self._json(200, {"status": "complete"})
            return

        if self.path != "/v1/workspace/execute":
            self._json(404, _failed("worker_unavailable"))
            return

        identity = body.get("workspace_identity")
        operation = body.get("operation_id")
        revision = body.get("committed_revision")
        command = body.get("command")
        timeout = body.get("timeout")
        if (not isinstance(identity, str) or not identity or len(identity) > 256
                or not isinstance(operation, str) or not operation or len(operation) > 256
                or not isinstance(revision, int) or isinstance(revision, bool) or revision < 0
                or not isinstance(command, str) or not command or len(command.encode("utf-8")) > 32 * 1024
                or not isinstance(timeout, (int, float)) or isinstance(timeout, bool)
                or not 0.1 <= timeout <= 150):
            self._json(400, _failed("invalid_request"))
            return

        directory = Path(tempfile.mkdtemp(prefix="workspace-worker-request-"))
        cancellation = threading.Event()
        key = (identity, operation)
        with ACTIVE_LOCK:
            ACTIVE_CANCELLATIONS[key] = cancellation
        try:
            if not _decode_candidate(directory, body.get("candidate")):
                self._json(400, _failed("invalid_candidate"))
                return
            result = run_workspace_operation(
                workspace_identity=identity,
                operation_id=operation,
                committed_revision=revision,
                candidate=directory,
                command=command,
                deadline=time.time() + timeout,
                cancellation=cancellation,
            )
            if result.get("status") == "complete":
                working = _encode_area(directory / "working")
                output = _encode_area(directory / "output")
                if working is None or output is None:
                    result = _failed("invalid_candidate")
                else:
                    result["candidate_files"] = {"working": working, "output": output}
            if result.get("reason") in {"worker_unavailable", "image_unavailable", "cleanup_unverified"}:
                self._json(503 if result["reason"] != "cleanup_unverified" else 500, result)
                return
            self._json(200, result)
        finally:
            with ACTIVE_LOCK:
                ACTIVE_CANCELLATIONS.pop(key, None)
            shutil.rmtree(directory, ignore_errors=True)


def main():
    host = os.environ.get("WORKSPACE_WORKER_HOST", "0.0.0.0")
    port = int(os.environ.get("WORKSPACE_WORKER_PORT", "8081"))
    if not 0 <= port <= 65535:
        raise SystemExit("Invalid workspace worker port.")
    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    server.serve_forever(poll_interval=0.25)


if __name__ == "__main__":
    main()
