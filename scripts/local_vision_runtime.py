"""Adaptive host runtime coordinator for the separate local vision process."""

import argparse
from collections import OrderedDict
from concurrent.futures import CancelledError, Future, ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import threading
import time
import urllib.error
import urllib.request
import ctypes


def choose_vision_gpu_layers(
    free_vram_mib,
    chat_usage_mib=None,
    total_vram_mib=None,
):
    """Choose GPU offload from live chat usage and GPU headroom."""
    if type(free_vram_mib) is not int or free_vram_mib < 0:
        return 0
    if type(chat_usage_mib) is int and chat_usage_mib >= 0:
        usable = free_vram_mib
        if type(total_vram_mib) is int and total_vram_mib > 0:
            usable = max(0, total_vram_mib - chat_usage_mib)
            usable = min(usable, free_vram_mib)
    else:
        return 0
    if usable < 2048:
        return 0
    if usable < 4096:
        return 12
    return 24


def nvidia_smi_free_vram_mib():
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.free",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode:
        return None
    try:
        values = [int(value.strip()) for value in result.stdout.splitlines() if value.strip()]
    except ValueError:
        return None
    return max(values) if values else None


def nvidia_smi_gpu_memory():
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=memory.total,memory.used,memory.free",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return None
    if result.returncode:
        return None
    try:
        total, used, free = [
            int(value.strip())
            for value in result.stdout.strip().split(",", 2)
        ]
    except (ValueError, AttributeError):
        return None
    return {"total_mib": total, "used_mib": used, "free_mib": free}


def nvidia_smi_compute_apps():
    try:
        result = subprocess.run(
            [
                "nvidia-smi",
                "--query-compute-apps=pid,used_gpu_memory",
                "--format=csv,noheader,nounits",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {}
    if result.returncode:
        return {}
    applications = {}
    for line in result.stdout.splitlines():
        try:
            pid_text, memory_text = (value.strip() for value in line.split(",", 1))
            applications[int(pid_text)] = int(memory_text)
        except (ValueError, AttributeError):
            continue
    return applications


def windows_process_commands():
    if os.name != "nt":
        return {}
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-CimInstance Win32_Process | "
                "Select-Object ProcessId,CommandLine | ConvertTo-Json -Compress",
            ],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return {}
    if result.returncode:
        return {}
    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError:
        return {}
    rows = payload if isinstance(payload, list) else [payload] if isinstance(payload, dict) else []
    commands = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        pid = row.get("ProcessId")
        command = row.get("CommandLine")
        if type(pid) is int and isinstance(command, str):
            commands[pid] = command
    return commands


def chat_router_has_resident_model(chat_port=18084):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(f"http://127.0.0.1:{chat_port}/v1/models", timeout=3) as response:
            payload = json.load(response)
    except (OSError, urllib.error.URLError, urllib.error.HTTPError, json.JSONDecodeError):
        return False
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return False
    return any(
        isinstance(model, dict)
        and isinstance(model.get("status"), dict)
        and model["status"].get("value") not in (None, "unloaded")
        for model in data
    )


def live_chat_vram_mib(chat_port=18084, vision_port=18086):
    gpu = nvidia_smi_gpu_memory()
    if gpu is None:
        return None
    if not chat_router_has_resident_model(chat_port):
        return None
    applications = nvidia_smi_compute_apps()
    if not applications:
        return None
    commands = windows_process_commands()
    chat_usage = 0
    matched = False
    for pid, usage in applications.items():
        command = commands.get(pid, "")
        lowered = command.lower()
        is_chat = (
            f"--port {chat_port}" in lowered
            or "router-active.ini" in lowered
            or "ud-iq1_s" in lowered
            or ("qwen3.5-4b.gguf" in lowered and "mmproj" not in lowered)
        )
        is_vision = (
            f"--port {vision_port}" in lowered
            or "vision.log" in lowered
            or "qwen3.5-mmproj.gguf" in lowered
        )
        if is_chat and not is_vision:
            chat_usage += usage
            matched = True
    return chat_usage if matched else None


def windows_available_physical_mib():
    if os.name != "nt":
        try:
            page_size = os.sysconf("SC_PAGE_SIZE")
            available = os.sysconf("SC_AVPHYS_PAGES")
            return int(page_size * available / (1024 * 1024))
        except (AttributeError, OSError, ValueError):
            return None
    class MemoryStatus(ctypes.Structure):
        _fields_ = [
            ("length", ctypes.c_ulong),
            ("memory_load", ctypes.c_ulong),
            ("total_phys", ctypes.c_ulonglong),
            ("avail_phys", ctypes.c_ulonglong),
            ("total_page_file", ctypes.c_ulonglong),
            ("avail_page_file", ctypes.c_ulonglong),
            ("total_virtual", ctypes.c_ulonglong),
            ("avail_virtual", ctypes.c_ulonglong),
            ("avail_extended_virtual", ctypes.c_ulonglong),
        ]

    status = MemoryStatus()
    status.length = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return None
    return int(status.avail_phys / (1024 * 1024))


def vision_cpu_fit(
    model_path,
    mmproj_path,
    *,
    context_window=8192,
    available_mib=None,
):
    model_path = Path(model_path)
    mmproj_path = Path(mmproj_path)
    try:
        model_mib = model_path.stat().st_size / (1024 * 1024)
        mmproj_mib = mmproj_path.stat().st_size / (1024 * 1024)
    except OSError:
        return False
    context_mib = max(2048, int(context_window) // 4)
    estimated_mib = model_mib + mmproj_mib + context_mib
    available = windows_available_physical_mib() if available_mib is None else available_mib
    if type(available) is not int or available < 0:
        return False
    return available - 2048 >= estimated_mib


class AdaptiveVisionRuntime:
    def __init__(
        self,
        *,
        max_active_inspections=1,
        max_queue=16,
        idle_seconds=300,
        process_starter=None,
        process_stop=None,
        process_health=None,
        clock=None,
    ):
        if type(max_active_inspections) is not int or not 1 <= max_active_inspections <= 16:
            raise ValueError("max_active_inspections must be between 1 and 16")
        if type(max_queue) is not int or not 1 <= max_queue <= 64:
            raise ValueError("max_queue must be between 1 and 64")
        if type(idle_seconds) is not int or not 1 <= idle_seconds <= 86400:
            raise ValueError("idle_seconds must be between 1 and 86400")
        self.max_active_inspections = max_active_inspections
        self.max_queue = max_queue
        self.idle_seconds = idle_seconds
        self.process_starter = process_starter
        self.process_stop = process_stop
        self.process_health = process_health
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._ready = False
        self._starting = False
        self._active = 0
        self._pending = OrderedDict()
        self._jobs = {}
        self._aborters = {}
        self._executor = ThreadPoolExecutor(
            max_workers=max_active_inspections,
            thread_name_prefix="superharry-local-vision",
        )
        self._last_use = None

    def warm(self):
        with self._lock:
            if self._ready and (
                self.process_health is None or self.process_health()
            ):
                return True
            if self._ready:
                self._ready = False
            if self._starting:
                return False
            self._starting = True
        ready = False
        try:
            ready = True if self.process_starter is None else bool(self.process_starter())
            if ready and self.process_health is not None:
                ready = bool(self.process_health())
        finally:
            with self._lock:
                self._starting = False
                self._ready = ready
                if ready:
                    self._last_use = self._clock()
        return ready

    def submit(self, request_id, callback):
        if not isinstance(request_id, str) or not request_id:
            raise ValueError("request_id is required")
        if not callable(callback):
            raise TypeError("callback must be callable")
        with self._lock:
            if request_id in self._jobs:
                raise RuntimeError("request_id is already active")
            if len(self._pending) >= self.max_queue:
                raise RuntimeError("local vision queue is full")
            cancel_event = threading.Event()
            future = Future()
            self._jobs[request_id] = (cancel_event, future)
            self._pending[request_id] = (callback, future)
            self._drain_locked()
            self._last_use = self._clock()
            return future

    def register_abort(self, request_id, aborter):
        if not callable(aborter):
            return False
        with self._lock:
            if request_id not in self._jobs:
                return False
            self._aborters[request_id] = aborter
            return True

    def _drain_locked(self):
        while self._active < self.max_active_inspections and self._pending:
            request_id, (callback, future) = self._pending.popitem(last=False)
            if future.cancelled() or future.done():
                continue
            cancel_event, _ = self._jobs[request_id]
            self._active += 1
            self._executor.submit(
                self._run,
                request_id,
                callback,
                cancel_event,
                future,
            )

    def _run(self, request_id, callback, cancel_event, future):
        try:
            value = callback(cancel_event)
            if not future.cancelled():
                future.set_result(value)
        except BaseException as failure:
            if not future.cancelled():
                future.set_exception(failure)
        finally:
            with self._lock:
                self._active = max(0, self._active - 1)
                self._jobs.pop(request_id, None)
                self._aborters.pop(request_id, None)
                self._last_use = self._clock()
                self._drain_locked()

    def cancel(self, request_id):
        aborter = None
        with self._lock:
            job = self._jobs.get(request_id)
            if job is None:
                return False
            cancel_event, future = job
            cancel_event.set()
            aborter = self._aborters.pop(request_id, None)
            if request_id in self._pending:
                pending_future = self._pending.pop(request_id)[1]
                pending_future.cancel()
                self._jobs.pop(request_id, None)
        if aborter is not None:
            try:
                aborter()
            except (OSError, RuntimeError):
                pass
        return True

    def idle_cleanup(self, now=None):
        stop = False
        with self._lock:
            if self._ready and self.process_health is not None and not self.process_health():
                if self._active or self._pending or self._starting:
                    return False
                self._ready = False
                self._last_use = None
                stop = True
            elif not self._ready or self._active or self._pending or self._starting:
                return False
            else:
                current = self._clock() if now is None else now
                if self._last_use is not None and current - self._last_use >= self.idle_seconds:
                    stop = True
                    self._ready = False
                    self._last_use = None
        if stop and self.process_stop is not None:
            self.process_stop()
        return stop

    def stop(self):
        with self._lock:
            if self._active or self._pending or self._starting:
                return False
            self._ready = False
            self._last_use = None
            stop = self.process_stop
        if stop is not None:
            stop()
        return True

    def status(self):
        if self.process_health is not None:
            try:
                healthy = bool(self.process_health())
            except (OSError, RuntimeError):
                healthy = False
            if not healthy:
                with self._lock:
                    self._ready = False
        with self._lock:
            return {
                "ready": self._ready,
                "starting": self._starting,
                "active": self._active,
                "queued": len(self._pending),
                "max_active": self.max_active_inspections,
                "max_queue": self.max_queue,
                "idle_seconds": self.idle_seconds,
            }


class VisionLlamaBackend:
    def __init__(
        self,
        *,
        server,
        model,
        mmproj,
        host="127.0.0.1",
        port=18086,
        context_window=8192,
        log_file=None,
    ):
        self.server = str(server)
        self.model = str(model)
        self.mmproj = str(mmproj)
        self.host = host
        self.port = port
        self.context_window = context_window
        self.log_file = str(log_file or "local-vision.log")
        self.process = None
        self.gpu_layers = 0
        self.lock = threading.RLock()

    def base_url(self):
        return f"http://{self.host}:{self.port}"

    def healthy(self):
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(self.base_url() + "/health", timeout=2) as response:
                return response.status == 200
        except (OSError, urllib.error.URLError, urllib.error.HTTPError):
            return False

    def capacity_status(self):
        gpu = nvidia_smi_gpu_memory()
        chat_usage = live_chat_vram_mib()
        if gpu is None:
            gpu = {}
        if type(chat_usage) is int and chat_usage >= 0:
            capacity_state = "process-specific"
        else:
            capacity_state = "chat-capacity-unknown"
        return {
            "total_vram_mib": gpu.get("total_mib"),
            "free_vram_mib": gpu.get("free_mib"),
            "chat_vram_mib": chat_usage,
            "capacity_state": capacity_state,
            "cpu_available_mib": windows_available_physical_mib(),
            "cpu_fit": vision_cpu_fit(
                self.model,
                self.mmproj,
                context_window=self.context_window,
            ),
        }

    def command(self, gpu_layers):
        command = [
            self.server,
            "--host", self.host,
            "--port", str(self.port),
            "--model", self.model,
            "--ctx-size", str(self.context_window),
            "--parallel", "1",
            "--reasoning", "off",
            "--jinja",
            "--no-mmproj-auto",
            "--n-gpu-layers", str(gpu_layers),
            "--log-file", self.log_file,
        ]
        if self.mmproj:
            command.extend(("--mmproj", self.mmproj, "--no-mmproj-offload"))
        if gpu_layers:
            command.extend(("--device", "CUDA0"))
        return command

    def _launch(self, gpu_layers):
        with open(self.log_file, "ab", buffering=0) as log:
            process = subprocess.Popen(
                self.command(gpu_layers),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )
        for _ in range(90):
            if process.poll() is not None:
                return None
            if self.healthy():
                self.process = process
                self.gpu_layers = gpu_layers
                return process
            time.sleep(1)
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        return None

    def start_adaptive(self):
        with self.lock:
            if self.process is not None and self.process.poll() is None and self.healthy():
                return True
            self.stop()
            gpu = nvidia_smi_gpu_memory()
            free = gpu.get("free_mib") if gpu else nvidia_smi_free_vram_mib()
            total = gpu.get("total_mib") if gpu else None
            chat_usage = live_chat_vram_mib()
            gpu_layers = choose_vision_gpu_layers(
                free,
                chat_usage_mib=chat_usage,
                total_vram_mib=total,
            )
            if gpu_layers and self._launch(gpu_layers) is not None:
                return True
            if gpu_layers:
                self.stop()
            if not vision_cpu_fit(
                self.model,
                self.mmproj,
                context_window=self.context_window,
            ):
                return False
            return self._launch(0) is not None

    def stop(self):
        with self.lock:
            process = self.process
            self.process = None
            if process is not None:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=5)


def _json_bytes(payload):
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def run_vision_http_service(
    *,
    host="127.0.0.1",
    port=18085,
    backend=None,
    max_active_inspections=1,
    max_queue=16,
    idle_seconds=300,
):
    runtime = AdaptiveVisionRuntime(
        max_active_inspections=max_active_inspections,
        max_queue=max_queue,
        idle_seconds=idle_seconds,
        process_starter=backend.start_adaptive,
        process_stop=backend.stop,
        process_health=backend.healthy,
    )

    class Handler(BaseHTTPRequestHandler):
        server_version = "SuperHarryLocalVision/1"

        def log_message(self, format, *args):
            return

        def _send(self, status, body=b"", content_type="application/json", extra_headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            if extra_headers:
                for name, value in extra_headers.items():
                    self.send_header(name, value)
            self.end_headers()
            if body:
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

        def _body(self):
            length = int(self.headers.get("Content-Length", "0"))
            if length > 10 * 1024 * 1024:
                raise ValueError("vision request body is too large")
            return self.rfile.read(length)

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == "/health":
                status = runtime.status()
                status["backend"] = backend.healthy()
                self._send(200 if status["backend"] else 503, _json_bytes(status))
                return
            if path == "/status":
                status = runtime.status()
                status["gpu_layers"] = backend.gpu_layers
                status["backend"] = backend.healthy()
                status.update(backend.capacity_status())
                self._send(200, _json_bytes(status))
                return
            if path == "/v1/models":
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open(backend.base_url() + "/v1/models", timeout=5) as response:
                        body = response.read()
                        self._send(response.status, body, response.headers.get("Content-Type", "application/json"))
                except (OSError, urllib.error.URLError, urllib.error.HTTPError) as failure:
                    self._send(503, _json_bytes({"error": "local vision is unavailable"}))
                return
            self._send(404, _json_bytes({"error": "not found"}))

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path == "/warm":
                ready = runtime.warm()
                self._send(200 if ready else 503, _json_bytes({"ready": ready, "status": runtime.status()}))
                return
            if path == "/idle":
                cleaned = runtime.idle_cleanup()
                self._send(200, _json_bytes({"cleaned": cleaned, "status": runtime.status()}))
                return
            if path == "/stop":
                stopped = runtime.stop()
                self._send(200, _json_bytes({"stopped": stopped, "status": runtime.status()}))
                return
            if path == "/cancel":
                try:
                    payload = json.loads(self._body())
                except (json.JSONDecodeError, UnicodeDecodeError, ValueError):
                    self._send(400, _json_bytes({"error": "invalid cancellation"}))
                    return
                request_id = payload.get("request_id") if isinstance(payload, dict) else None
                cancelled = runtime.cancel(request_id)
                self._send(200, _json_bytes({"cancelled": cancelled}))
                return
            if path != "/v1/chat/completions":
                self._send(404, _json_bytes({"error": "not found"}))
                return
            if not runtime.status()["ready"]:
                if not runtime.warm():
                    self._send(503, _json_bytes({"error": "local vision unavailable"}))
                    return

            try:
                body = self._body()
            except ValueError as failure:
                self._send(413, _json_bytes({"error": str(failure)}))
                return
            request_id = self.headers.get("X-Vision-Request-ID")
            if not request_id:
                try:
                    parsed_body = json.loads(body)
                    request_id = parsed_body.get("user") if isinstance(parsed_body, dict) else None
                except json.JSONDecodeError:
                    request_id = None
            request_id = request_id or f"vision-{time.time_ns()}"

            def forward(cancel_event):
                if cancel_event.is_set():
                    return {"status": 499, "body": b"", "content_type": "application/json"}
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                request = urllib.request.Request(
                    backend.base_url() + "/v1/chat/completions",
                    data=body,
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                response = None
                def abort_response():
                    if response is not None:
                        try:
                            response.close()
                        except (OSError, RuntimeError):
                            pass
                try:
                    with opener.open(request, timeout=600) as response:
                        runtime.register_abort(request_id, abort_response)
                        if cancel_event.is_set():
                            try:
                                response.close()
                            except (OSError, RuntimeError):
                                pass
                            return {"status": 499, "body": b"", "content_type": "application/json"}
                        chunks = []
                        while True:
                            if cancel_event.is_set():
                                return {"status": 499, "body": b"", "content_type": "application/json"}
                            chunk = response.read(65536)
                            if not chunk:
                                break
                            chunks.append(chunk)
                        content_type = response.headers.get("Content-Type", "application/json")
                        return {"status": response.status, "body": b"".join(chunks), "content_type": content_type}
                except urllib.error.HTTPError as failure:
                    if cancel_event.is_set():
                        return {"status": 499, "body": b"", "content_type": "application/json"}
                    payload = failure.read(10 * 1024 * 1024)
                    return {"status": failure.code, "body": payload, "content_type": "application/json"}
                except (OSError, urllib.error.URLError):
                    if cancel_event.is_set():
                        return {"status": 499, "body": b"", "content_type": "application/json"}
                    return {"status": 503, "body": _json_bytes({"error": "local vision inference unavailable"}), "content_type": "application/json"}

            try:
                future = runtime.submit(request_id, forward)
                try:
                    result = future.result(timeout=600)
                except CancelledError:
                    self._send(499, b"", "application/json", {"X-Vision-Request-ID": request_id})
                    return
                except TimeoutError:
                    runtime.cancel(request_id)
                    self._send(504, _json_bytes({"error": "local vision inference timed out"}))
                    return
            except RuntimeError as failure:
                self._send(503, _json_bytes({"error": str(failure)}))
                return
            status = result["status"]
            if status == 499:
                self._send(499, b"", "application/json", {"X-Vision-Request-ID": request_id})
                return
            self._send(
                status,
                result["body"],
                result["content_type"],
                {"X-Vision-Request-ID": request_id},
            )

    server = ThreadingHTTPServer((host, port), Handler)

    def idle_loop():
        while True:
            time.sleep(30)
            runtime.idle_cleanup()

    threading.Thread(target=idle_loop, daemon=True, name="superharry-local-vision-idle").start()
    server.serve_forever(poll_interval=0.25)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run the separate SuperHarry2 local vision process")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18085)
    parser.add_argument("--backend-port", type=int, default=18086)
    parser.add_argument("--model", required=True)
    parser.add_argument("--mmproj", required=True)
    parser.add_argument("--llama-server", required=True)
    parser.add_argument("--context-window", type=int, default=8192)
    parser.add_argument("--max-active", type=int, default=1)
    parser.add_argument("--max-queue", type=int, default=16)
    parser.add_argument("--idle-seconds", type=int, default=300)
    parser.add_argument("--policy-file")
    parser.add_argument("--log-file")
    arguments = parser.parse_args(argv)

    if arguments.policy_file:
        policy_path = Path(arguments.policy_file)
        if policy_path.is_file():
            policy = json.loads(policy_path.read_text(encoding="utf-8"))
            if type(policy.get("max_active")) is int:
                arguments.max_active = policy["max_active"]
            if type(policy.get("idle_seconds")) is int:
                arguments.idle_seconds = policy["idle_seconds"]

    model = Path(arguments.model)
    mmproj = Path(arguments.mmproj)
    server = Path(arguments.llama_server)
    if not model.is_file():
        raise SystemExit(f"Local vision model is missing: {model}")
    if not mmproj.is_file():
        raise SystemExit(f"Local vision projector is missing: {mmproj}")
    if not server.is_file():
        raise SystemExit(f"llama.cpp server is missing: {server}")

    backend = VisionLlamaBackend(
        server=server,
        model=model,
        mmproj=mmproj,
        host=arguments.host,
        port=arguments.backend_port,
        context_window=arguments.context_window,
        log_file=arguments.log_file or str(model.parent / "vision.log"),
    )
    try:
        run_vision_http_service(
            host=arguments.host,
            port=arguments.port,
            backend=backend,
            max_active_inspections=arguments.max_active,
            max_queue=arguments.max_queue,
            idle_seconds=arguments.idle_seconds,
        )
    except KeyboardInterrupt:
        pass
    finally:
        backend.stop()


if __name__ == "__main__":
    main()
