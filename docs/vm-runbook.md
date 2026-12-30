# Docker and deployment runbook

The current working environment is Docker Desktop on Windows. Do not request or start the old VM for this project. Earlier VM results are historical and do not prove the current deployment; see [milestones](milestones.md#3-skills-and-isolated-execution) for current acceptance criteria.

## Start the Django recovery service

Put a random Django signing key and an initial recovery password in separate UTF-8 text files. The default paths are `.secrets/django_secret_key` and `.secrets/recovery_password`. Keep the directory private. On Linux, make the files readable by the container user (UID 10001). Set `DJANGO_SECRET_KEY_PATH` and `RECOVERY_PASSWORD_PATH` if the files are elsewhere.

Run `docker compose up --build -d` and open `http://127.0.0.1:8000/admin/` on the Docker host. The initial username is `recovery`. Set `SUPERHARRY_PORT` to use a different host port. For a remote Linux VM, forward the guest loopback port over SSH.

Django applies migrations and creates the recovery account on first start. Compose stores SQLite in the `django_data` volume. Restarting Django preserves the account and its current password. Keep the signing key stable across restarts.

Run `python -m tests.compose_smoke` on a host with Docker Compose and Python to verify login, static assets, the closed registration URL, and persistence across a restart. The test uses disposable credentials, a random localhost port, and an isolated Compose project.

The scheduler serializes processing with an operating-system lock file alongside the SQLite database. All scheduler processes for a database must use the same database path and a shared filesystem that supports these locks. After a process stops, the next scheduler invocation recovers unsubmitted occurrences and marks submitted, unfinished replies incomplete without resubmitting them. Django's chat recovery leaves scheduled attempts to the scheduler.

## Connect chat to an existing OmniRoute gateway

Set `OMNIROUTE_URL` to the gateway base URL reachable from Django's container and `CHAT_MODEL` to the canonical route ID shown by that gateway. Put the inference key in `.secrets/omniroute_api_key` or set `OMNIROUTE_API_KEY_PATH` to its file path. Use an inference credential.

Run `docker compose -f compose.yaml -f compose.omniroute.yaml up --build -d` and visit `http://127.0.0.1:8000/`. Sign in with an account created in Django admin. Run the commands from the same Compose project directory so both startup modes use the same SQLite volume.

To enable model-entry administration, create a separate OmniRoute Access Token with `write` scope and save it in `.secrets/omniroute_management_token`. Set `OMNIROUTE_MANAGEMENT_TOKEN_PATH` if the file is elsewhere. Keep the inference key free of management permissions. Add `-f compose.omniroute-management.yaml` after the other Compose files when starting Django.

Open **Chat routes** in Django admin to list routes visible to the inference key, test a route with a short inference request, and set the saved default used by chat. The saved selection overrides `CHAT_MODEL`. Add or update model entries by selecting an existing provider connection. OmniRoute stores these entries at provider level. Keep provider-account management, upstream credentials, OAuth, and fallback configuration in OmniRoute. Keep paid fallback disabled there.

Open **Vision and auxiliary model policy** in Django admin to configure image inspection. The default is local `qwen3.5:4b`, CPU PaddleOCR, adaptive placement, automatic preparation, one active inspection, and 300 idle seconds. Staff Settings can also load/save the policy at `/settings/vision-policy/`. Remote opt-in is disabled until a concrete OmniRoute route ID is present in the live catalog with confirmed vision metadata. Free and Auto aliases are not accepted. Revoke remote opt-in or staff access to fail closed at dispatch. Provider credentials remain in OmniRoute; Django stores only route/policy data.

On Windows, the dedicated local vision runtime uses the separate `SuperHarry2-Vision` ONLOGON task. It starts a bounded host coordinator on `127.0.0.1:18085`, which owns the llama.cpp vision backend on `127.0.0.1:18086`. It does not start, switch or unload the chat router on `127.0.0.1:18084`. OmniRoute exposes the backend only as `superharry-vision/qwen3.5:4b`; this route is never inserted into chat Free or Auto fallback.

Start or restart it with `& 'C:\SuperHarry2\scripts\start_local_vision.ps1'` only for a prepared host checkout. Check `Invoke-RestMethod http://127.0.0.1:18085/status`, warm with `Invoke-RestMethod -Method Post http://127.0.0.1:18085/warm -ContentType 'application/json' -Body '{}'`, and inspect `Get-CimInstance Win32_Process | Where-Object Name -eq 'llama-server.exe'`. The runtime reports `gpu_layers`, active/queued counts and backend health. Stop the task or process only after active inspection finishes; the host runtime stops its vision backend during idle cleanup and on recovery and leaves the chat process untouched.

Placement reports `capacity_state=process-specific` only when exact chat-process GPU memory is available. If it reports `chat-capacity-unknown`, the runtime does not guess GPU headroom or use a fixed chat reservation. Run `python -m tests.local_vision_host_smoke` for reproducible host pressure/coexistence evidence. Exit `0` means real vision and main-chat coexistence passed; exit `2` means the host smoke is incomplete and must be reported rather than treated as acceptance.

In Django admin, **Chat limits** controls the global daily submission allowance and maximum number of characters per reply. **User chat limits** overrides either value for an individual account. A blank override inherits the global value. A daily allowance of zero disables chat submissions for the applicable accounts.

Daily limits reset at midnight in `DJANGO_TIME_ZONE`, which defaults to `America/Guayaquil`. A submission counts when Django attempts to send it to OmniRoute. An explicit retry is a new submission. Repeated delivery of the same browser form uses the original submission ID and reopens its conversation.

## Provision

Run `python scripts/provision.py` from the checkout on the Docker Compose host. Use `python3` where appropriate. The script starts the pinned OmniRoute image on the Compose network without a published port, starts Django on host loopback, and stores gateway and SQLite state in separate volumes.

The script accepts `OPENROUTER_API_KEY`, `GROQ_API_KEY`, and `GEMINI_API_KEY` from the process environment or an installer-only `.env` file. Use `--provider-env-file` for another file path or `--provider-env-file -` to read assignments from standard input. Provider keys go directly to OmniRoute. OpenRouter's `google/gemma-4-26b-a4b-it:free` is the initial route candidate. The script reports whether that canonical route appears in the gateway catalog and leaves live verification pending if it cannot resolve it.

The installer generates local deployment secrets, including the recovery password, under `.secrets` by default. Use `--secrets-dir` to choose another private directory. It provisions distinct inference and management credentials, applies migrations, and reports the effective Django route. Reruns keep persistent data, existing provider connections, and the administrator's saved default. A provider outage or missing provider key leaves the services available.

For an already provisioned installation, run `python scripts/deploy.py` from the checkout to rebuild and restart Django and the scheduler. The script uses `.secrets/omniroute_default_route` unless `CHAT_MODEL` is set and keeps the existing Compose volumes. It waits until Django responds and both services are running. For a non-default gateway set `OMNIROUTE_URL`; set `CSV_SPOOL_DIRECTORY` before running it if the installation uses the CSV spool overlay.

Run `python scripts/deploy.py --watch` to deploy once and then redeploy whenever the application, tests, Dockerfile, requirements, or Compose files change. Stop the watcher with Ctrl+C. Every deployment restarts Django and can interrupt active replies; use this mode when that behavior is appropriate.

### CSV summaries and previous results

CSV summaries run through the skill worker described below. Attach a UTF-8 CSV in chat and explicitly request a summary. The saved reply links to the owner-only result. Preserve the existing `CSV_SPOOL_DIRECTORY` and Compose overlay if the installation has previously delivered CSV results; they remain accessible from the chat sidebar. The legacy CSV worker is no longer used for new runs.

### Isolated skill preparation and execution

The built-in Playwright browser is a read-only public browsing exception with owner approval per job. When skill spool support is enabled, build both worker targets: `skill-worker` and `skill-browser-worker` (tagged `superharry-skill-browser-worker:local`). The browser container remains `--network=none`; its GET requests go through the host mediator. See [the browser runtime boundary](playwright-browser.md).

On a Docker host, use a dedicated skill spool directory accessible only to the application container and the host operator. On Linux, allow Django's UID 10001 to access it; on Windows, restrict the directory using Windows access controls. The spool contains skill source, dependency wheels, inputs, and results; do not share it with other users or services. Set `SKILL_SPOOL_DIRECTORY` to its absolute path; the provisioner and deployment helper include the skill overlay and build the disposable worker image when it is set. For manual Compose commands add `-f compose.skill.yaml` and build the worker with `docker build --target skill-worker -t superharry-skill-worker:local .`. Run `python3 scripts/run_skill_jobs.py --spool "$SKILL_SPOOL_DIRECTORY"` on Linux, or `python scripts/run_skill_jobs.py --spool $env:SKILL_SPOOL_DIRECTORY` in PowerShell, as a host operator with Docker access. Django itself does not receive the Docker socket.

Windows deployment starts the host worker with `--replace` so it loads the same protocol as the rebuilt images. After runtime validation the successor writes a generation marker and waits for the previous worker to drain its queue and release the spool lock. For the first upgrade from a worker without generation support, stop the old host process once idle and verify that the successor updates `.skill-worker-heartbeat`. Ordinary logon startup retains duplicate protection.

On Windows with Docker Desktop, set `SKILL_SPOOL_DIRECTORY` in the provisioning or deployment process environment. `python scripts/provision.py` and `python scripts/deploy.py` register the `SuperHarry2-SkillWorker` ONLOGON task and start the host worker after Compose is ready. The task waits for Docker Desktop, reruns the supported Compose deployment, and starts the worker with the same configured spool. Repeated deployment or task startup uses the existing `.skill-worker.lock`; only one worker can consume the spool. If Docker Desktop or the task is unavailable, the deployment reports the worker offline until it can restart; do not start the legacy VM or QEMU setup.

Owners or administrators can select a Python entrypoint and optionally supply offline Python wheel files on an application-managed skill's details page. The current interface labels these local definitions “VM skills”; no separate VM is required. Dependency declarations accept package names and exact `==` versions. When no wheels are supplied, preparation can retrieve binary wheels and transitive dependencies from PyPI through the host mediator without an installation approval. When supplying wheels, include all transitive dependencies; preparation stays offline. It retains the selected wheels in the restricted spool so each subsequent execution uses that prepared set offline. A failed preparation can be retried; if the retained wheels are missing, prepare the skill again. Prepared skills can be run by signed-in users, with output visible only to the user who submitted that run. Changing a skill requires a new preparation.

The sandbox itself remains network-isolated. A skill can call `from skill_network_client import request`, then `request(method, url, body, headers)` for a UTF-8 response; use `request_bytes` for a binary response. The body and headers are optional. Supported methods are GET, POST, PUT, PATCH, and DELETE, the body is UTF-8 text, and header values are printable ASCII. Exact, operator-registered public resources can be fetched with an empty GET without custom headers or user approval; the default is `https://docs.python.org/3/`. The operator may add a separately verified exact HTTPS URL by repeating `--public-resource <URL>` when starting the host worker. Register only fixed public URLs that carry no user data and have no external effect. All other requests, including GET requests with an unknown effect or data in the URL, require the run owner's approval on the run result page. The page shows the method, destination, headers, and data before a single-use approval or denial; it refreshes while waiting for a request. Repository downloads allow four hours for a decision before starting a container. Other in-sandbox network requests wait up to two minutes. Rejection, timeout, interruption, invalid traffic, private or special destination addresses, and redirects fail closed; interrupted work is not automatically resubmitted.

Updating a skill stops its active executions and restarts eligible ones with their original input and the updated files. If the updated dependency set needs new wheels, the worker prepares them through the package mediator before the restart. If a run has requested an external action, it stops without automatically repeating the action; its owner can see the notice and run link in the skills catalog. Deleting a skill stops active runs and notifies their owners, while already delivered results remain available. An in-progress preparation must finish before editing or deleting its skill. New independent runs still require preparation of the updated skill.

Lifecycle requests are committed in Django before publication to the restricted spool; the scheduler republishes missing requests. The host worker checks for lifecycle requests during execution, verifies container cleanup before restarting, and preserves a durable marker before an external action is mediated. If a lifecycle control file is invalid, the worker fails closed; inspect the spool and use the recovery command after resolving the underlying problem. Do not treat a requested stop as verified until the worker has reported its final result.

When upgrading from a worker version without lifecycle controls, stop that worker before enabling the updated Django application, then start the updated worker and let it recover interrupted containers. A legacy run already in progress has no reliable action history, so it is stopped without automatic repetition when that history cannot be established. Pending legacy jobs that have not started can retain their original input.

The scheduler retries committed skill jobs whose delivery has not started. If publication was interrupted after it was claimed and no queue or result file proves its outcome, the application displays the job UUID and reports delivery as uncertain. It does not automatically publish that job again. Allow an active publisher to finish first. An operator can then verify Docker is reachable, inspect `docker ps -a --format '{{.Names}}'` for `superharry-skill-` followed by the UUID without hyphens, and inspect the dedicated spool for the same UUID. If the container is present, or the outcome cannot be established, leave the job unresolved. Once the operator confirms the container is absent, run the following in the configured Django container, replacing the UUID with the one displayed:

```text
python -m django recover_skill_dispatch --mark-uncertain-failed <UUID> --confirm-no-running-container
```

The command refuses to resolve a queued or running job, coordinates with any publisher through the database, and preserves an existing result. When no result exists it records a failure; it never reexecutes the uncertain job. A user may explicitly submit a new preparation or run after reviewing that outcome. The flag is an operator assertion, not an automatic Docker inspection.

On a Docker test host, build the worker and run `python3 -m tests.skill_sandbox_smoke` and `python3 -m tests.skill_preparation_smoke`. For isolated network tests, build a separate image with `docker build --target skill-worker -t superharry-skill-network-test:local .`, run `python -m tests.skill_network_sandbox_smoke`, and set `SKILL_NETWORK_DOCKER_SMOKE=1` when running `python -m django test tests.test_skill_network_docker` with test Django settings. On Docker Desktop, `python -m tests.skill_desktop_smoke` additionally checks the shared spool between a disposable Django container and the host worker. These use synthetic inputs and a disposable Django database. The preparation, network integration, and Desktop smoke tests enforce the worker's runtime gate by default. For functional diagnosis only, setting `SKILL_SMOKE_UNSUPPORTED_RUNTIME=1` bypasses that gate inside the test process; it does not change the operational worker or establish isolation acceptance.

The host skill worker applies the same [runtime policy](runtime-policy.md): conservative minimums of runc `1.4.3` and containerd `2.3.6`, with an explicit rejection of the affected containerd `2.4.0`. A runtime failure leaves queued jobs unprocessed; inspect the installed Docker runtime before restarting the worker.

## Verify saved-image OCR

Build the pinned OCR runtime and run the synthetic CPU fixture:

```text
docker compose -f compose.yaml build ocr-worker
docker run --rm -e HOME=/opt/paddleocr -e PADDLEX_HOME=/opt/paddleocr -e PADDLEOCR_HOME=/opt/paddleocr issue-318-ocr-worker:latest python scripts/ocr_docker_smoke.py
```

The build provisions PaddleOCR `3.3.2`, PaddlePaddle `3.1.1`, PP-OCRv5 English and Latin recognition weights, `/opt/paddleocr/weights.json`, and `/opt/paddleocr/provisioned-v1`. It uses the centralized `superharry/ocr_config.py` profile: canonical `en` and `es-419` language identifiers for application parameters and matching runtime codes `en` and `es` for PaddleOCR. The shared manifest builder records both mappings plus the shared Latin recognition model, cache file identities, and SHA-256 digests when available. Smoke fixtures cover English, Spanish, rotated text, blank images, malformed input, unavailable weights, pixel limits, and a process timeout. A passing smoke verifies the configured runtime and synthetic fixtures only; it does not prove hosted deployment or OCR accuracy beyond those fixtures.

Record an exact disposable result by running `docker run --rm -e DJANGO_SECRET_KEY=ocr-smoke-only -e DJANGO_DATABASE_PATH=/tmp/ocr-smoke.sqlite3 -e HOME=/opt/paddleocr -e PADDLEX_HOME=/opt/paddleocr -e PADDLEOCR_HOME=/opt/paddleocr issue-318-ocr-worker:latest python scripts/ocr_docker_smoke.py`. The controlled run is retained only if it asserts English `Hello from PaddleOCR`, Spanish `Hola desde PaddleOCR`, rotated `Texto girado`, blank text, `malformed_input`, `unavailable_weights`, `pixel_limit`, and `timeout` exactly. Never record a build-only or initialization-only result as OCR acceptance.

For a live Django/worker lifecycle check, start the normal Compose project on an unused host port, migrate, then run `python -m django process_ocr` in the Django or OCR worker container. The command processes pending claims and purges expired terminal results. Use the owner-authenticated `/inputs/<id>/ocr/` endpoint only through an isolated synthetic account.

## Verify

1. Run the Docker test suite with its controlled gateway fixture.
2. Against the selected deployment, sign in as a regular user and an administrator. Verify conversation persistence after restarting Django and change the default through Django admin. Confirm that the inference credential cannot call management endpoints.
3. Run `docker exec <django-container> python -m tests.live_chat_smoke` against the provisioned deployment, substituting the actual Django container name. It signs in over HTTP using the mounted recovery secret and sends a synthetic prompt only when the chat shows the seeded OpenRouter free route. Exit status `0` means the streamed text appeared as the assistant reply in the reopened conversation. Exit status `2` records an unavailable route and a saved incomplete reply. Keep live completion pending in that case.
4. Rerun provisioning after an administrator changes the default and verify that the configured route and persistent state survive. Run sandbox checks with isolated test data on the current Docker host and record results against the [milestone criteria](milestones.md#3-skills-and-isolated-execution).

See [milestones and acceptance](milestones.md) for the complete checks and [architecture](architecture.md) for role and credential boundaries.
