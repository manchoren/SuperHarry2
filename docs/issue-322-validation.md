# Issue #322 validation

## Tested revision

- Revision: `aef0dd0205a19c8aab71d65057826c5ecb877260`
- Environment: Docker Desktop 4.100.1, Docker Engine 29.9.3
- Runtime: Linux containers on Windows
- Docker OCR image: `issue-318-ocr-worker:latest`
- Image identity: `sha256:44b1d49d3d50aac21a73fb96d55424efbf5ba8318170cb9dd864e1a08f4f2282`

## Docker OCR evidence

The current checkout rebuilt the pinned OCR worker:

```text
docker compose -f compose.yaml build ocr-worker
docker tag superharry2-ocr-worker:latest issue-318-ocr-worker:latest
```

The exact disposable command passed in isolation:

```text
docker run --rm -e DJANGO_SECRET_KEY=ocr-smoke-only -e DJANGO_DATABASE_PATH=/tmp/ocr-smoke.sqlite3 -e HOME=/opt/paddleocr -e PADDLEX_HOME=/opt/paddleocr -e PADDLEOCR_HOME=/opt/paddleocr issue-318-ocr-worker:latest python scripts/ocr_docker_smoke.py
```

Exact asserted evidence:

```text
OCR_DOCKER_EVIDENCE=[('english', 'complete', '', 'Hello from PaddleOCR'), ('spanish', 'complete', '', 'Hola desde PaddleOCR'), ('rotated', 'complete', '', 'Texto girado'), ('blank', 'blank', '', ''), ('malformed', 'failed', 'malformed_input', ''), ('unavailable_weights', 'failed', 'unavailable_weights', ''), ('pixel_limit', 'failed', 'pixel_limit', ''), ('timeout', 'failed', 'timeout', '')]
```

An initial rerun concurrent with Django suites produced an English timeout. A subsequent rerun of the exact command without concurrent test load passed, so the retained evidence is the isolated rerun. OCR remains a synthetic Docker acceptance result, not live-provider or deployment acceptance.

## Application and routing evidence

```text
python -m django test tests.test_ocr tests.test_vision_policy
Ran 62 tests
OK

python -m django test tests.test_local_vision_runtime
Ran 8 tests
OK
```

The OCR and vision suite covers saved-image scheduling, bounded OCR context, text routes without image bytes, recent-source follow-ups, native and remote route rechecks, and local/remote dispatch boundaries. The runtime suite covers adaptive placement and bounded coordinator behavior.

## Host inference gate

```text
python -m tests.local_vision_host_smoke
exit 2
```

Observed status:

```text
{"status":"incomplete","main_chat_model":"large","vision_ready":false,"vision_inference":"not-run","main_chat_reply":"not-run","cancellation":"not-run","coexistence":"not-verified","capacity_state":"chat-capacity-unknown","reason":"local vision backend could not become healthy or fit CPU/GPU safely"}
```

Live local projector inference, GPU/CPU coexistence, cancellation, idle release and bounded concurrency are therefore incomplete on this host. This is a separate gate from Docker OCR and controlled routing evidence.

## Remaining acceptance gates

- Exercise composer and Files-panel browser flows against an isolated Django/Docker deployment.
- Verify real local vision backend health and main-chat coexistence on an equipped host.
- Demonstrate local failure without auxiliary egress and controlled explicit remote opt-in/revocation.
- Separate synthetic OmniRoute evidence from real hosted-provider and production deployment acceptance.
- Preserve deployment and live-provider evidence under their own revisions and environments.
