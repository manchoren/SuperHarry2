# Milestones and acceptance

This document owns current acceptance scope and retained validation evidence. Use the [runbook](vm-runbook.md) for commands. Keep local, Docker, deployment, and live-provider evidence separate; a result from one environment does not accept another.

## 1. Chat and administration

- The installer-created recovery superuser can manage regular and delegated administrator accounts. Regular users cannot access privileged settings or another owner's data.
- Chat streams and persists through OmniRoute, retains interrupted partial replies, and supports explicit retry without automatic resubmission.
- Administrators can list, test, maintain, and select gateway routes. Inference and management credentials remain separate.
- Daily limits, response caps, per-user overrides, and one-active-response enforcement apply. Local rejection is free and idempotent redelivery counts once.
- Current model selection, reasoning, context compaction, favorites, and per-user defaults follow [the chat specification](chat-models-and-conversation-management-spec.md).

## 2. Saved memory and files

- Users can create, inspect, edit, and delete only their own memories.
- New conversations default to memory use; the choice can be disabled before the first message and is immutable after the conversation starts.
- Uploaded and generated files remain owner-scoped except for the documented administrator file-history exception. Downloads, individual deletion, period deletion, and audit visibility enforce server-side authorization.
- Common image and video attachments preview in the browser; office files and other formats remain downloadable.

## 3. Skills and isolated execution

- Repository and locally managed skills are discovered dynamically. Local skill management, preparation, execution, transition, cancellation, and recovery use one skill lifecycle boundary.
- Jobs run in disposable containers without direct network, application credentials, or a Docker socket. Resource limits, bounded outputs, cleanup, owner-scoped results, and approved network mediation are required.
- CSV summary, document, image, conversion, and browser skills run only from an explicit eligible user request with the selected owned inputs.
- Browser runtime and consent boundaries follow [the Playwright runtime contract](playwright-browser.md).

## 4. File conversion

- Office-to-PDF is implemented for DOCX, XLSX, PPTX, ODT, ODS, and ODP through the fixed isolated converter. PDF-to-DOCX remains pending under [the conversion specification](file-conversion-spec.md).
- Protected PDF, password handling, OCR, image conversion, and video conversion remain outside the implemented office-to-PDF operation.
- The approved [chat processing audit](chat-audit-spec.md) is not implemented. Current conversion failures do not yet receive diagnostic IDs or 30-day audit records.

## Current evidence

Controlled development coverage is checked in as executable tests and Docker/browser smoke suites. The active operator commands and environment boundaries are in the [runbook](vm-runbook.md).

- Django tests cover chat, model routing, memory consent, ownership, account lifecycle, files, schedules, skill lifecycle, conversion, and the browser policy boundaries.
- Docker Desktop smokes cover sandbox isolation, preparation, mediation, cleanup, interruption/recovery, CSV, document/image conversion, browser navigation, sign-in handoff, and owner-approved action review using synthetic data.
- Browser smokes cover representative user-facing screens, narrow layouts, light/dark themes, keyboard focus, reduced motion, overflow, and accessibility samples.
- Controlled gateway tests do not establish live-provider availability. Current Ollama/OmniRoute Docker checks establish local compatibility only; a production failover test and deployment acceptance remain separate.
- Mwmbl's anonymous availability and contractual terms are not a deployment guarantee. Search remains disabled unless the operator configures the required shared host-side ledger.

## Remaining acceptance gates

- Complete deployment smoke tests for the current revision and preserve their revision and environment with the release evidence.
- Verify the selected live hosted route separately from controlled and local model checks.
- Implement PDF-to-DOCX and the chat processing audit against their active specifications.
- Revalidate the browser worker, mediator, and shared search ledger before enabling live web search in a deployment.
