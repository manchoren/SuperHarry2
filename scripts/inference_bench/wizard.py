"""Interactive local inference benchmark. Python 3.10+, standard library only."""

import csv
import json
import os
import random
import shutil
import struct
import signal
import socket
import statistics
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

HOME = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "SuperHarry2" / "qwen4"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))
PROMPT = "Continue the sequence of integers, separated by spaces, up to 2000. "


def ask(label, default="", choices=None):
    while True:
        value = input(f"{label} [{default}] ").strip().strip('"') or str(default)
        if value and (choices is None or value in list(choices)):
            return value
        print("Choose one of", choices or "the available values.")


def number(label, default, low=0, high=1048576):
    while True:
        value = ask(label, default)
        if value.isdecimal() and low <= int(value) <= high:
            return int(value)
        print(f"Enter an integer from {low} to {high}.")


def request(port, body=None):
    route = "models" if body is None else "chat/completions"
    headers = {"Content-Type": "application/json"}
    if os.getenv("BENCH_API_KEY"):
        headers["Authorization"] = "Bearer " + os.environ["BENCH_API_KEY"]
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/{route}",
        data=None if body is None else json.dumps(body).encode(),
        headers=headers,
    )
    try:
        with HTTP.open(req, timeout=5 if body is None else 600) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        raise RuntimeError(
            f"HTTP {error.code}: {error.read(400).decode(errors='replace')}"
        ) from error


def models(port):
    return [item["id"] for item in request(port)["data"]]


def measure(port, model, tokens, repeats):
    rates, durations, counts = [], [], []
    for i in range(repeats + 1):
        # Different first user tokens limit prefix reuse. Same sequence for both engines.
        prefix = random.Random(i).randrange(100000, 999999)
        prompt = f"{prefix} (test ID). " + PROMPT + " ".join(map(str, range(1, 101)))
        body = dict(
            model=model,
            messages=[dict(role="user", content=prompt)],
            max_tokens=tokens,
            temperature=0,
            stream=False,
        )
        print("Warm-up..." if not i else f"Sample {i}/{repeats}...", flush=True)
        start = time.perf_counter()
        result = request(port, body)
        elapsed = time.perf_counter() - start
        count = result.get("usage", {}).get("completion_tokens", 0)
        if not count or result.get("error"):
            raise RuntimeError(
                "No completion token count. Check server response and model."
            )
        if i:
            rates.append(count / elapsed)
            durations.append(elapsed)
            counts.append(count)
            print(f"  {count} tokens in {elapsed:.2f}s ({rates[-1]:.2f} tok/s)")
    if min(counts) < tokens:
        print("Early stop. Different output lengths can bias comparisons.")
    return dict(
        tok_s=statistics.median(rates),
        seconds=statistics.median(durations),
        counts=json.dumps(counts),
        samples=json.dumps(rates),
    )


def strata_args(original, context, cache):
    args = list(original)
    for flags, value in [
        (("--max-context", "--max-ctx"), context),
        (("--expert-cache",), cache),
    ]:
        for i in reversed(range(len(args))):
            if args[i] in flags:
                del args[i : i + 2]
            elif args[i].startswith(tuple(flag + "=" for flag in flags)):
                del args[i]
        args.extend([flags[0], str(value)])
    return args


@contextmanager
def server(settings, context, amount):
    exe, source, axis, extra = settings
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryFile() as log:
        if axis == "expert_cache":
            cfg = json.loads(source.read_text(encoding="utf-8-sig"))
            cfg.update(
                host="127.0.0.1",
                port=port,
                args=strata_args(cfg["args"], context, amount),
            )
            profile = Path(folder) / "benchmark.json"
            profile.write_text(json.dumps(cfg), encoding="utf-8")
            cmd = [exe, "serve", "--profile", str(profile), "--port", str(port)]
        else:
            placement = (
                ["--gpu-layers", str(amount)]
                if axis == "gpu_layers"
                else ["--gpu-layers", "999", "--n-cpu-moe", str(amount)]
            )
            cmd = [
                exe,
                "--model",
                str(source),
                "--alias",
                "bench",
                "--host",
                "127.0.0.1",
                "--port",
                str(port),
                "--ctx-size",
                str(context),
                "--parallel",
                "1",
                "--fit",
                "off",
                *placement,
                *extra,
            ]
        print("Starting local server on port", port, flush=True)
        proc = subprocess.Popen(
            cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=os.name != "nt"
        )
        try:
            deadline = time.monotonic() + 600
            while proc.poll() is None and time.monotonic() < deadline:
                try:
                    ids = models(port)
                    if ids:
                        break
                except (OSError, RuntimeError, ValueError, KeyError):
                    pass
                time.sleep(1)
            else:
                log.seek(max(0, log.seek(0, 2) - 1200))
                raise RuntimeError(
                    "Startup failed or timed out. "
                    + log.read().decode(errors="replace")
                )
            yield port, ids[0]
        finally:
            if proc.poll() is None:
                if os.name == "nt":
                    subprocess.run(
                        ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        check=True,
                    )
                else:
                    os.killpg(proc.pid, signal.SIGTERM)
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        proc.kill()
                    else:
                        os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


def layer_count(path):
    # GGUF uint32 metadata hint only. Never map model tensors into the wizard.
    with path.open("rb") as stream:
        header = stream.read(1024 * 1024)
    marker = b".block_count" + struct.pack("<I", 4)
    _, found, tail = header.partition(marker)
    if found and len(tail) >= 4:
        count = struct.unpack_from("<I", tail)[0]
        if 0 < count < 10000:
            return count
    return None


def configure(engine):
    llama = engine == "llama"
    binary = "llama-server" if llama else "strata"
    found = sorted(HOME.glob("llama.cpp-*/llama-server.exe")) if llama else []
    exe = ask("Executable", shutil.which(binary) or (found[-1] if found else binary))
    if not shutil.which(exe):
        raise ValueError(
            "Executable not found. Install the engine or provide its full path."
        )
    if not llama:
        path = Path(
            ask("Trusted Strata Qwen4 run config JSON (absolute model paths)")
        ).resolve()
        return (exe, path, "expert_cache", []), 8192, 128
    files = sorted(HOME.glob("*/*00001-of-*.gguf"))
    path = Path(ask("Local GGUF (first shard)", files[0] if files else "")).resolve(
        strict=True
    )
    local = path.parent.parent == HOME and path.name.startswith("Qwen4-35B-A3B")
    mode = ask(
        "Tune first N CPU MoE layers (m) or GPU layers (g)", "m" if local else "g", "mg"
    )
    count = layer_count(path)
    if count:
        print(
            f"GGUF block count: {count}. GPU offload may include an extra output layer."
        )
    extra = []
    if (
        local
        and ask(
            "Use SuperHarry2 Qwen4 mmap, lazy loading and reasoning settings? y/n",
            "y",
            "yn",
        )
        == "y"
    ):
        extra = [
            "--load-mode",
            "mmap",
            "--lazy-mode",
            "on",
            "--override-tensor",
            "per_layer_token_embd=CPU",
            "--reasoning",
            "off",
            "--no-mmproj",
            "--min-p",
            "0.01",
            "--presence-penalty",
            "1.5",
        ]
    return (
        (exe, path, "cpu_moe_layers" if mode == "m" else "gpu_layers", extra),
        65536 if local else 8192,
        (count or 0) if mode == "m" else 0,
    )


def suggest(history, steps, minimum, maximum):
    # Explore untested neighbors of the fastest successful point, one axis at a time.
    center = max(history, key=history.get)
    for dim in (1, 0):
        for direction in (1, -1):
            candidate = list(center)
            candidate[dim] += direction * steps[dim]
            if (
                minimum <= candidate[0] <= 1048576
                and 0 <= candidate[1] <= maximum
                and tuple(candidate) not in history
            ):
                return tuple(candidate)
    return center


def run(engine):
    print(f"{engine} | Median output tokens/s including prompt processing and HTTP.")
    live = (
        ask("Measure running server (r) or tune isolated launches (t)", "r", "rt")
        == "r"
    )
    if live:
        port = number("Local port", 18084 if engine == "llama" else 8080, 1, 65535)
        ids = models(port)
        if not ids:
            raise ValueError("No models advertised.")
        print("Models:", ", ".join(ids))
        model = ask("Model ID", ids[0], ids)
        source, axis, context, amount = model, "server_default", "", ""
    else:
        print(
            "Stop competing inference servers first. Each trial loads a separate model."
        )
        settings, context, amount = configure(engine)
        _, source, axis, _ = settings
        print(
            "Use the model's actual layer count for all CPU MoE layers."
            if axis == "cpu_moe_layers"
            else "Higher values request more GPU memory."
        )
        context = number("Starting context", context, 512)
        count = layer_count(source) if engine == "llama" else None
        maximum = count + int(axis == "gpu_layers") if count else 1048576
        if axis == "cpu_moe_layers":
            print(
                "Decrease CPU layers to put more experts on GPU. Zero requests full GPU offload."
            )
        amount = number("Starting " + axis, amount, 0, maximum)
        steps = (
            number("Context step", 2048, 1),
            number(axis + " step", 32 if engine == "strata" else 1, 1),
        )
    tokens = number(
        "Output token limit", 64, 1, min(8192, context - 384) if context else 8192
    )
    repeats = number("Measured requests per trial", 3, 1, 100)
    output = Path(f"{engine}-{datetime.now():%Y%m%d-%H%M%S-%f}.csv").resolve()
    print("Report:", output)
    history = {}
    previous = None
    while True:
        if axis == "cpu_moe_layers" and count:
            print(
                f"MoE placement request: first {amount} blocks on CPU, remaining {count - amount} eligible for GPU."
            )
        print(f"Context {context or 'server default'}, {axis} {amount}")
        try:
            if live:
                stats = measure(port, model, tokens, repeats)
            else:
                with server(settings, context, amount) as (port, model):
                    stats = measure(port, model, tokens, repeats)
        except (OSError, ValueError, RuntimeError, KeyError) as error:
            print("Trial failed:", error)
            if live or ask("Retry with other settings? y/n", "y", "yn") == "n":
                break
            context = number("Context", max(tokens + 384, context // 2), tokens + 384)
            amount = number(axis, amount, 0, maximum)
            continue
        speed = stats["tok_s"]
        delta = 100 * (speed / previous - 1) if previous else None
        previous = speed
        history[context, amount] = speed
        row = dict(
            engine=engine,
            source=source.name if isinstance(source, Path) else source,
            context=context,
            control=axis,
            value=amount,
            max_tokens=tokens,
            change_pct=delta if delta is not None else "",
            **stats,
        )
        with output.open("a", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=row)
            if not stream.tell():
                writer.writeheader()
            writer.writerow(row)
        print(
            f"Median {speed:.2f} tok/s",
            f"({delta:+.2f}% vs previous)" if delta is not None else "(baseline)",
        )
        if live:
            break
        best = max(history, key=history.get)
        print(f"Best: {history[best]:.2f} tok/s at context {best[0]}, {axis} {best[1]}")
        candidate = suggest(history, steps, tokens + 384, maximum)
        print(
            f"Suggested test from best: context {candidate[0]}, {axis} {candidate[1]}"
        )
        if axis == "cpu_moe_layers" and candidate[1] != best[1]:
            print(
                "Move more experts to GPU."
                if candidate[1] < best[1]
                else "Move more experts to CPU."
            )
        action = ask(
            "Test suggestion (s), edit both (e), quit (q)",
            "s" if candidate not in history else "q",
            "seq",
        )
        if action == "q":
            break
        if action == "s":
            context, amount = candidate
        else:
            context = number("Context", context, tokens + 384)
            amount = number(axis, amount, 0, maximum)


def main(engine):
    try:
        run(engine)
    except (EOFError, KeyboardInterrupt):
        print("Stopped.")
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        raise SystemExit(str(error)) from error
