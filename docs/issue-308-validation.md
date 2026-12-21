# Issue 308 validation

## Acceptance mapping

- Catalog, chat mentions and provider requests: the catalog and mentions expose one `pdf`, `docx`, and `xlsx` family and hide all six legacy names. Direct calls omit guidance; guided calls return only the selected operation.
- Docker operations: PDF, DOCX, and XLSX run `read` and `create`; all six hidden aliases normalize to their canonical family and operation. A synthetic local skill runs `read` and `create`. Saved calls and alias history remain compatible.
- Pre-dispatch and lifecycle: malformed payloads, conflicts, unauthorized files, unsafe references, stale preparation, cancellation, recovery, sandbox isolation, conversion guidance, and artifact ownership are covered by the targeted Django and Docker suites.
- Environment evidence: local and Docker results are recorded below. Deployment and live-provider runs are explicitly unverified.

## Reproducible checks

### Local

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-test'
python -m django test tests.test_chat_turns.CoordinatedTurnTests.test_document_catalog_mentions_and_aliases_expose_one_family_each
```

Result: passed, 1 test.

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-test'
python -m django test tests.test_chat_turns.CoordinatedTurnTests tests.test_local_skill_guidance.LocalSkillGuidanceTests tests.test_skill_lifecycle.OperationDispatchTests
```

This suite is the local guided-call, stale-guidance, dispatch, and operation-contract check.

### Docker

```powershell
docker build --target skill-worker -t superharry-skill-worker:local .
docker tag superharry-skill-worker:local superharry-docs-test:local
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-docker'
$env:SKILL_TEST_IMAGE='superharry-docs-test:local'
python -m tests.document_skills_smoke
```

Result: `Document skill Docker smoke passed`.

The smoke creates and reads synthetic PDF, DOCX, and XLSX files, exercises all six hidden aliases, rejects alias conflicts, and runs a synthetic local skill with `create` and `read` operations.

### Deployment

Not run. No deployment credentials or target were supplied, so deployment acceptance remains **unverified**.

### Live provider

Not run. Provider calls are validated through a synthetic local gateway; no live OmniRoute credentials or live-provider request was used. Live-provider acceptance remains **unverified**.
