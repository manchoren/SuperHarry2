# Milestones and acceptance

This document owns current acceptance scope and retained validation evidence. Use the [runbook](vm-runbook.md) for commands. Keep local, Docker, deployment, and live-provider evidence separate; a result from one environment does not accept another.

## 1. Chat and administration

- For the [Windows Qwen profile](architecture.md#model-gateway), verify a single resident model when switching Qwen 3.5 to Qwen 4 and back through Django, a 65,536-token window in the server and gateway catalog, and a provider timeout of at least 600 seconds. Check explicit selection and Auto limits independently. Exercise near-capacity recall without truncation directly and a streamed follow-up beyond 8K through Django. Record cache reuse independently of latency.

- The installer-created recovery superuser can manage regular and delegated administrator accounts. Regular users cannot access privileged settings or another owner's data.
- Chat streams and persists through OmniRoute, retains interrupted partial replies, and supports explicit retry without automatic resubmission.
- For [assistant response formatting](assistant-response-design.md), verify that streamed, refreshed and reopened answers render consistently across model routes. Raw view and Copy response must preserve the original Markdown, including interrupted answers. User messages, reasoning, tool activity and Telegram delivery remain unchanged.
- Check tables, highlighted code, KaTeX and Mermaid in both themes and on narrow screens. Verify code copying, diagram controls and SVG and PNG downloads. An incomplete Mermaid fence stays readable as source until closed.
- Issue #333 keeps Mermaid SVG and PNG exports self-contained and inert; controlled Chromium evidence downloads and reopens both formats in light and dark themes and verifies no external requests.
- Verify local rendering with external requests blocked. Unsafe content must remain inert in the transcript and exported diagrams. Malformed or oversized blocks must leave their source and the surrounding response usable.
- Administrators can list, test, maintain, and select gateway routes. Inference and management credentials remain separate.
- Daily limits, response caps, per-user overrides, and one active response per conversation apply. Local rejection is free and idempotent redelivery counts once.
- Current model selection, reasoning, context compaction, favorites, and per-user defaults follow [the model gateway contract](architecture.md#model-gateway).

## 2. Saved memory and files

- Users can create, inspect, edit, and delete only their own memories.
- New conversations default to memory use; the choice can be disabled before the first message and is immutable after the conversation starts.
- Web and Telegram conversations receive a short title from the first user message through the same model route in the account's interface language. Verify reply completion before title generation finishes, automatic sidebar refresh, one retry on timeout, fallback on repeated failure and no regeneration on later messages.
- Uploaded and generated files remain owner-scoped except for the documented administrator file-history exception. Downloads, individual deletion, period deletion, and audit visibility enforce server-side authorization.
- Common image and video attachments preview in the browser; office files and other formats remain downloadable. Exercise the Input detail and PDF preview spacing in desktop and narrow browser viewports according to the [UI contribution guide](ui-contribution.md).
- Saved PNG and JPEG Conversation sources schedule idempotent OCR after persistence only. Composer and Files-panel uploads preserve PNG/JPEG media types, resolve message-backed attachments through their Conversation, and never create a reply or Chat submission from upload alone.
- OCR acceptance requires pinned CPU PaddleOCR weight/cache identities, consistent `en`/`es-419` interface and `en`/`es` runtime provisioning with the shared Latin recognition model, bounded process execution and decoding, and Docker evidence for English, Latin American Spanish, rotated text, blank images, malformed input, unavailable weights, pixel limits, and timeout limits. Local fixture tests do not establish deployment acceptance.
- OCR results are owner and Conversation scoped, reuse only matching source revision, payload identity, and engine parameters, reauthorize reads and writes, revalidate media type and payload identity before writing, clean up deleted or mismatched sources, replace stale terminal/pending work for the current revision through the public scheduler, and apply text/block/storage/count/retention caps immediately during scheduling and processing. Running, pending, and terminal rows participate in storage/count accounting. OCR text remains available through the approved inspection endpoint and is not silently added to model context.

## 3. Skills and isolated execution

- Repository and locally managed skills are discovered dynamically. Local skill management, preparation, execution, transition, cancellation, and recovery use one skill lifecycle boundary.
- Verify [skill operations](skill-operations-spec.md) across discovery, selective guidance, authorization and isolated execution. Cover document aliases, local preparation and single-purpose compatibility.
- Jobs run in disposable containers without direct network, application credentials, or a Docker socket. Resource limits, bounded outputs, cleanup, owner-scoped results, and approved network mediation are required.
- CSV summary, document, image, conversion, and browser skills run only from an explicit eligible user request with the selected owned inputs.
- Browser runtime and consent boundaries follow [the Playwright runtime contract](playwright-browser.md).
- Conversation workspace files persist across commands. Each command in the current runtime uses a disposable offline container. [Workspace validation (#222)](issue-222-validation.md)

## 4. File conversion

### 4A. Office to PDF

- The agent can invoke the implemented fixed converter for DOCX, XLSX, PPTX, ODT, ODS, and ODP to PDF. Video and general image conversion remain deferred.
- Synthetic-file checks cover conversion behavior, ownership, artifacts/downloads, worker isolation, limits, and cleanup. Record Docker and deployment evidence separately.

### 4B. PDF to DOCX

- The agent can invoke the same fixed converter for unprotected PDF to DOCX. Text PDFs use the pinned text converter; scanned or mixed PDFs produce a DOCX with an image of every page. This does not perform OCR.
- Protected PDFs are rejected. The failure does not request or accept a password and tells authorized users to create an unprotected copy in a trusted local application before retrying; users without authorization are directed to the document owner.
- Synthetic-file checks cover conversion behavior, mixed and all-scanned PDFs, protected-PDF rejection and guidance, ownership, artifacts/downloads, password absence, worker isolation, limits, and cleanup. Record local, Docker, deployment, and production evidence separately.
- Conversion failures participate in the shared Chat processing audit: user-visible failures provide a diagnostic ID, and sanitized records are visible only to administrators and expire after 30 days.

## 5. Telegram file retrieval

- Implementation is present and controlled Django/Docker evidence is passing. Link a private chat to a dedicated test account and retrieve the original PDF of a web conversion through the registered SuperHarry bot in Docker.
- Controlled evidence covers cross-account isolation, ambiguity, cancellation, restart recovery, review holds, and uncertain delivery through simulated Telegram transport. Live bot acceptance remains separate. See the [Telegram file retrieval specification](telegram-file-retrieval-spec.md).

## 6. Telegram conversations

- Pending implementation and acceptance. Run Telegram messages through the regular SuperHarry2 conversation pipeline. Verify conversation and model controls, `/reset`, account policy, duplicate updates, recovery, and delivery.
- Record live bot evidence for conversation context, reset, file delivery, and a tool approval through the web app. See the [Telegram conversations specification](telegram-conversations-design.md).

## Current evidence

### Issue #329 original response view

The Django history seam verifies independent Rendered / Raw Markdown controls and the exact Unicode, HTML and whitespace source available to Copy response. The Chromium smoke `python tests/ui_assistant_response_view_smoke.py` verifies two responses toggle independently, raw source remains exact, and clipboard confirmation reports success. Windows browser evidence normalizes returned clipboard line endings to CRLF, while the source passed to the clipboard retains its original whitespace.

### Issue #334 integrated assistant response formatting

The integrated lifecycle has open draft component PR heads, but approved and integrated heads must be combined into one deterministic browser-test revision before acceptance:

- #327: PR [#337](https://github.com/manchoren/SuperHarry2/pull/337)
- #328: PR [#340](https://github.com/manchoren/SuperHarry2/pull/340)
- #329: PR [#335](https://github.com/manchoren/SuperHarry2/pull/335)
- #330: PR [#342](https://github.com/manchoren/SuperHarry2/pull/342)
- #331: PR [#336](https://github.com/manchoren/SuperHarry2/pull/336)
- #332: PR [#339](https://github.com/manchoren/SuperHarry2/pull/339)
- #333: PR [#341](https://github.com/manchoren/SuperHarry2/pull/341)

No approved or integrated component head was present at the `8ebd801218ce70a295e81f5578ddc621ff3009c3` evidence revision. This classification is independent of whether a component PR is open, draft, approved, or merged; integrated browser acceptance requires the selected component heads to be present in the tested main revision.

The focused Django stream and interruption seams passed at revision `8ebd801218ce70a295e81f5578ddc621ff3009c3`:

```text
python -m django test tests.test_chat_turns.CoordinatedTurnTests.test_turn_streams_events_in_order_and_persists_completion tests.test_chat_turns.CoordinatedTurnTests.test_early_close_preserves_partial_reply_and_releases_submission
```

Result: 2 tests passed in `0.044s`.

Environment status:

- Docker Desktop Engine `29.9.3`: compose smoke setup is blocked before acceptance because `/run/secrets/workspace_worker_token` resolves to a directory (`IsADirectoryError: [Errno 21]`).
- Deployment and live-provider boundaries remain unresolved.
- The broad Django chat/turn suite does not pass on this host/revision and is not formatting acceptance evidence.

### Issue #332 Mermaid diagram viewer

Controlled Chromium coverage verifies independent diagram instances, fullscreen dialog controls, zoom, keyboard and pointer pan/reset, exact source copying with feedback, source/diagram toggling, Escape and close-button focus return, narrow layouts, and theme changes. The public browser seam is `window.MermaidDiagramViewer.setup(root)` and the viewer script is locally bundled with the chat page.

### Issue #328 code blocks

The live and saved chat code-block smoke verifies known and unknown fenced languages, incomplete-fence readability, exact code-only clipboard text, keyboard copy confirmation, both themes, narrow-layout containment and horizontal scrolling within code blocks.

Exact command:

```text
python tests/ui_mermaid_viewer_smoke.py
python tests/issue328_code_blocks_smoke.py
```

Result: passed in Chromium at 1440×900 and 375×812, covering the independent-viewer, zoom/pan/reset, source/copy, keyboard/Escape, focus-return, narrow and theme checks.

### Issue #330 mathematical formulas

Controlled browser evidence on Docker-compatible local Django and Chromium:

```text
python -m tests.ui_issue330_math_smoke
PASS: local KaTeX, reload, split streaming, invalid formulas, code literals, themes, narrow, no external requests
```

The smoke used a locally bundled KaTeX build and fonts, replayed completed and split formulas, verified malformed expressions, kept code literals out of rendering, exercised light/dark themes at 390 px, and blocked all non-local browser requests.

### Issue #318 OCR

On Docker Desktop, the latest real disposable-image rerun passed `scripts/ocr_docker_smoke.py` with exact command:

```text
docker run --rm -e DJANGO_SECRET_KEY=ocr-smoke-only -e DJANGO_DATABASE_PATH=/tmp/ocr-smoke.sqlite3 -e HOME=/opt/paddleocr -e PADDLEX_HOME=/opt/paddleocr -e PADDLEOCR_HOME=/opt/paddleocr issue-318-ocr-worker:latest python scripts/ocr_docker_smoke.py
```

Exact asserted evidence:

```text
OCR_DOCKER_EVIDENCE=[('english', 'complete', '', 'Hello from PaddleOCR'), ('spanish', 'complete', '', 'Hola desde PaddleOCR'), ('rotated', 'complete', '', 'Texto girado'), ('blank', 'blank', '', ''), ('malformed', 'failed', 'malformed_input', ''), ('unavailable_weights', 'failed', 'unavailable_weights', ''), ('pixel_limit', 'failed', 'pixel_limit', ''), ('timeout', 'failed', 'timeout', '')]
```

The build uses PaddleOCR `3.3.2`, PaddlePaddle `3.1.1`, PP-OCRv5, and a pinned Python `3.12-slim` digest. `/opt/paddleocr/weights.json` records package identities and SHA-256 cache-file identities; startup and dispatch reject missing or changed cache identities.

Controlled development coverage is checked in as executable tests and Docker/browser smoke suites. The active operator commands and environment boundaries are in the [runbook](vm-runbook.md).

- Django tests cover chat, model routing, memory consent, ownership, account lifecycle, files, schedules, skill lifecycle, conversion, and the browser policy boundaries.
- Docker Desktop smokes cover sandbox isolation, preparation, mediation, cleanup, interruption/recovery, CSV, document/image conversion, browser navigation, sign-in handoff, and owner-approved action review using synthetic data.
- Issue #135 validated the real `skill-converter-worker` on Docker Desktop with synthetic DOCX, XLSX, PPTX, ODT, ODS, ODP, text PDF, mixed PDF, scanned PDF, image-only DOCX, protected PDF, malformed, corrupt, encrypted-office, over-limit, timeout, cancellation, and failure fixtures. The public Django chat/skill seam verified owned-file selection, source preservation, generated downloads, and cross-owner denial. Browser automation, deployment, and live/production acceptance remain pending.
- Browser smokes cover representative user-facing screens, narrow layouts, light/dark themes, keyboard focus, reduced motion, overflow, and accessibility samples.
- The [Chat audit implementation PR (#158)](https://github.com/manchoren/SuperHarry2/pull/158) records focused Django tests, a Docker test for protected PDF rejection, and historical browser coverage. Follow-up PRs [#256](https://github.com/manchoren/SuperHarry2/pull/256) and [#255](https://github.com/manchoren/SuperHarry2/pull/255) record Docker Desktop Django evidence for delegated access, role-specific owner and date defaults, reset, and search filters. Issues [#253](https://github.com/manchoren/SuperHarry2/issues/253) and [#252](https://github.com/manchoren/SuperHarry2/issues/252) are closed.
- On Docker Desktop Engine 29.9.3, `python -m django test tests.test_chat_audit_views tests.test_chat_audit` passed all 21 tests on the `bb396e1` checkout with the Chat audit follow-up changes and an isolated in-memory database. Coverage includes exact Diagnostic ID search for a delegated Administrator's retained record and denial for another privileged owner.
- On the same checkout, `python tests/ui_chat_audit_smoke.py` passed in Chromium against an isolated Django container on Docker Desktop, with data from `tests/chat_audit_browser_smoke_seed.py`. The smoke covers role-specific menu defaults and reset, retained records on either side of midnight, combined filters, pagination, keyboard access to the collapsed filter disclosure, the visible summary, and responsive light and dark layouts.
- Controlled gateway tests do not establish live-provider availability. The isolated Ollama/OmniRoute Docker run observed a local reply and a successful Auto request. It did not inject a Free-route failure or identify the effective model for Auto. Directly observed failover and deployment acceptance remain separate.
- Mwmbl's anonymous availability and contractual terms are not a deployment guarantee. Search remains disabled unless the operator configures the required shared host-side ledger.

## Remaining acceptance gates

- Implement and verify the [English and Latin American Spanish interface specification (#260)](https://github.com/manchoren/SuperHarry2/issues/260), including profile persistence, sign-in, draft and stream preservation, and compiled catalogs in the Docker Desktop image.
- Complete deployment smoke tests for the current revision and preserve their revision and environment with the release evidence.
- Verify the selected live hosted route separately from controlled and local model checks.
- Conversion issue [#135](https://github.com/manchoren/SuperHarry2/issues/135) is closed. Browser automation for the full conversion scope, deployment, and production acceptance remain pending.
- Reconcile Chat audit coverage for send and retry requests that return 404 before a processing record is created.
- The [chat history and cancellation specification (#233)](https://github.com/manchoren/SuperHarry2/issues/233) has open implementation and verification tickets for [persistent reasoning (#234)](https://github.com/manchoren/SuperHarry2/issues/234), [per-tool details (#235)](https://github.com/manchoren/SuperHarry2/issues/235), [immediate first send (#236)](https://github.com/manchoren/SuperHarry2/issues/236), and [composer cancellation (#237)](https://github.com/manchoren/SuperHarry2/issues/237).
- The [reusable workspace specification (#232)](https://github.com/manchoren/SuperHarry2/issues/232) has open tickets for [worker execution (#238)](https://github.com/manchoren/SuperHarry2/issues/238), [container lifecycle (#239)](https://github.com/manchoren/SuperHarry2/issues/239), [Django integration (#240)](https://github.com/manchoren/SuperHarry2/issues/240), and [Docker Desktop and chat acceptance (#241)](https://github.com/manchoren/SuperHarry2/issues/241). Evidence from the disposable runner applies to the current implementation.
- Revalidate the browser worker, mediator, and shared search ledger before enabling live web search in a deployment.

## Historical records

The following links pin the original records to a published revision. Each record describes its own tested snapshot and environment.

### Validation records

- [#26 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-26-validation.md)
- [#27 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-27-validation.md)
- [#28 docker evidence](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-28-docker-evidence.md)
- [#31 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-31-validation.md)
- [#33 integration validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-33-integration-validation.md)
- [#58 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-58-validation.md)
- [#61 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-61-validation.md)
- [#62 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-62-validation.md)
- [#63 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-63-validation.md)
- [#64 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-64-validation.md)
- [#65 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-65-validation.md)
- [#66 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-66-validation.md)
- [#67 mwmbl provider](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-67-mwmbl-provider.md)
- [#68 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-68-validation.md)
- [#69 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-69-validation.md)
- [#70 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-70-validation.md)
- [#71 72 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-71-72-validation.md)
- [#73 validation](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/issue-73-validation.md)

### Completed specifications and reviews

- [SuperHarry2 product specification](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/spec.md)
- [Chat, model selection, and conversation management](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/chat-models-and-conversation-management-spec.md)
- [File history screen refresh](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/file-history-ui-spec.md)
- [Input downloads and conversation attachments](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/input-attachments-spec.md)
- [Local model routing and context management](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/local-model-routing-spec-draft.md)
- [Proposed tickets for issue #73](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/local-model-ticket-breakdown.md)
- [Application UI review against the component catalog](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/ui-components/review-2026-11.md)
- [Complete screen catalog and reusable UI patterns](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/ui-components/screen-library-expansion-spec.md)
- [Composer and table visual polish](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/ui-polish-spec.md)
- [SuperHarry interface refresh](https://github.com/manchoren/SuperHarry2/blob/28fd18c42a86b9d69a5dd0d3b345ad0922e2e890/docs/ui-refresh.md)
