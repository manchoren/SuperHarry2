# Issue #319 validation

## Tested revision

- Revision: `8697b06` after the runtime and Windows launcher commits.
- Branch: `copilot/issue-319-prepare-a-separate-adaptive-local-vision-runtime-without-evicting-chat`.
- Environment: Docker Desktop host, Windows, NVIDIA GeForce RTX 2060 6144 MiB.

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

3. Adaptive placement and chat protection
   - Host VRAM before warm-up: 2282 MiB free, 3862 MiB used.
   - Adaptive selection reported 0 GPU layers because the chat reservation protected the main model.
   - The vision backend loaded the Qwen 3.5 4B GGUF and its Qwen 3.5 mmproj CPU-only.
   - The existing chat llama.cpp process remained resident and returned `MAIN_CHAT_OK` while vision returned a real image answer.

4. Bounded queue, concurrency, cancellation and idle cleanup
   - Unit tests cover concurrent start deduplication, 1 active slot, 16 configured queue capacity, cancellation release and idle cleanup.
   - The runtime status endpoint reports active/queued counts, idle timeout and backend health.
   - Idle cleanup and process recovery call only the dedicated vision backend; they do not stop chat.

## Exact commands and results

```text
$env:DJANGO_SETTINGS_MODULE="superharry.settings"
$env:DJANGO_SECRET_KEY="synthetic-test-key"
$env:DJANGO_DATABASE_PATH=":memory:"
python -m django test tests.test_local_vision_runtime tests.test_vision_policy tests.test_provision
Ran 31 tests in 1.634s
OK

python -m django check
System check identified no issues (0 tests).

python -m django makemigrations --check --dry-run
No changes detected

node --test tests/qwen_gateway_provision.test.cjs tests/vision_gateway_provision.test.cjs
pass: 2
fail: 0

python -m py_compile scripts/local_vision_runtime.py scripts/provision.py superharry/vision.py superharry/chat.py superharry/chat_turns.py superharry/gateway.py superharry/admin.py superharry/local_router.py
exit 0
```

Real host evidence:

```text
nvidia-smi --query-gpu=name,memory.used,memory.free --format=csv,noheader
NVIDIA GeForce RTX 2060, 3869 MiB used, 2087 MiB free

GET http://127.0.0.1:18085/status
{"ready":true,"active":0,"queued":0,"max_active":1,"max_queue":16,"idle_seconds":300,"gpu_layers":0,"backend":true}

POST http://127.0.0.1:18085/v1/chat/completions
Synthetic 1x1 PNG reply: "The visible image is black."

POST http://127.0.0.1:18084/v1/chat/completions
Synthetic main-chat reply: "MAIN_CHAT_OK"

Stop the host vision proxy:
- port 18085 stopped
- port 18086 process absent
- main chat llama-server processes remained resident
```

## Merge danger

- Door: two-way for application and runtime code before a release; destructive cleanup behavior is limited to the dedicated vision backend.
- Blast radius: Windows host startup, OmniRoute local model registration and chat cancellation/warm-up scheduling.
- Live hosted-provider, Docker deployment and production route acceptance remain separate from this controlled host evidence.
