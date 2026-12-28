# Issue #319 validation

## Tested revision

- Code revision: `296f16f` after the process-specific capacity, remote warmup and host-smoke fixes.
- Branch: `copilot/issue-319-prepare-a-separate-adaptive-local-vision-runtime-without-evicting-chat`.
- Environment: Docker Desktop host, Windows, NVIDIA GeForce RTX 2060 6144 MiB.
- Live status: incomplete. The reproducible smoke ran, but this host could not prove vision GPU/CPU fit safely: chat VRAM remained `chat-capacity-unknown` and the backend did not become healthy. Docker, live-provider and deployment acceptance remain separate.

## Acceptance evidence

1. Dedicated host process and local-only OmniRoute route
   - `scripts/start_local_vision.ps1` launches the separate `127.0.0.1:18085` coordinator and `127.0.0.1:18086` llama.cpp backend.
   - OmniRoute provisioning registers `superharry-vision/qwen3.5:4b` at `http://host.docker.internal:18085/v1`.
   - The Node gateway test observed `visionRoute: superharry-vision/qwen3.5:4b` and no change to `autoRoute`.
   - The main chat router remains on `127.0.0.1:18084`.

2. Async warm-up and route recheck
   - `warm_local_vision_async` deduplicates source starts and rechecks the live route catalog in the worker.
   - `should_warm_local_vision` rejects native-only, remote-approved and automatic-preparation-disabled cases.
   - Saved image uploads in chat schedule the warm-up; chat route execution rechecks native/remote dispatch.
   - Public saved-source uploads pass `remote_vision_approval` and do not submit a local warm-up for remote-approved requests.
   - `dispatch_local_vision_request` resolves the concrete `superharry-vision/` route, rechecks `/health`, warms an unhealthy backend, and forwards image inspection through OmniRoute without replacing the selected chat route.

3. Adaptive placement and chat protection
   - GPU placement uses exact numeric `nvidia-smi --query-compute-apps` chat-process usage when that source is available.
   - Windows WDDM in this environment returned unavailable/N/A process memory, so live placement reports `chat-capacity-unknown` and returns 0 GPU layers rather than guessing or reserving a fixed chat amount.
   - CPU-fit is measured from model and projector file sizes, the configured 8192-token context cost and live available physical memory.
   - There is no fixed chat MiB reservation; unknown chat capacity never permits speculative GPU offload.

4. Bounded queue, concurrency, cancellation and idle cleanup
   - Unit tests cover concurrent start deduplication, 1 active slot, 16 configured queue capacity, cancellation release and idle cleanup.
   - The runtime status endpoint reports active/queued counts, idle timeout and backend health.
   - Idle cleanup and process recovery call only the dedicated vision backend; they do not stop chat.
   - Cancellation aborts the registered upstream response handle and returns HTTP 499 for the bounded request.
   - `python -m tests.local_vision_host_smoke` is the reproducible Windows pressure/coexistence entrypoint.

## Exact commands and results

```text
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
$env:DJANGO_DATABASE_PATH=":memory:"
python -m django test tests.test_local_vision_runtime tests.test_vision_policy tests.test_provision tests.test_chat_turns.CoordinatedTurnTests
Ran 76 tests in 2.614s
OK

python -m django check
System check identified no issues (0 tests).

python -m django makemigrations --check --dry-run
No changes detected

python -m tests.local_vision_host_smoke
exit 2
{"status":"incomplete","main_chat_model":"large","vision_ready":false,
"main_chat_reply":"not-run","coexistence":"not-verified",
"capacity_state":"chat-capacity-unknown",
"reason":"local vision backend could not become healthy or fit CPU/GPU safely"}

node --test tests/qwen_gateway_provision.test.cjs tests/vision_gateway_provision.test.cjs
pass: 2
fail: 0

python -m py_compile scripts/local_vision_runtime.py scripts/provision.py superharry/vision.py superharry/chat.py superharry/chat_turns.py superharry/gateway.py superharry/admin.py superharry/local_router.py
exit 0
```

## Merge danger

- Door: two-way for application and runtime code before a release; destructive cleanup behavior is limited to the dedicated vision backend.
- Blast radius: Windows host startup, OmniRoute local model registration and chat cancellation/warm-up scheduling.
- Live hosted-provider, Docker deployment and production route acceptance remain separate from this controlled host evidence.
