# Issue 308 validation

## Acceptance mapping

- Catalog, chat mentions and provider requests: the catalog and mentions expose one `pdf`, `docx`, and `xlsx` family and hide all six legacy names. Direct calls omit guidance; guided calls return only the selected operation.
- Docker operations: PDF, DOCX, and XLSX run `read` and `create`; all six hidden aliases normalize to their canonical family and operation. A synthetic local skill runs `read` and `create` through Django preparation and `request_execution` dispatch in Docker, with stale refresh and fresh eligibility verified. Saved calls and alias history remain compatible.
- Pre-dispatch and lifecycle: malformed payloads, conflicts, unauthorized files, unsafe references, stale preparation, cancellation, recovery, sandbox isolation, conversion guidance, and artifact ownership are covered by the targeted Django and Docker suites.
- Environment evidence: local and Docker results are recorded below. Deployment and live-provider runs are explicitly unverified.

## Reproducible checks

### Final post-rebase validation

Provider declaration/family capture:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-provider-exact'
python -m django test tests.test_chat.ChatTests.test_provider_capture_exposes_exact_document_families_without_aliases
```

Result: passed, 1 test. Captured provider discovery exposes exactly `pdf`, `docx`, and `xlsx` as document families and excludes `read-pdf`, `create-pdf`, `read-docx`, `create-docx`, `read-xlsx`, and `create-xlsx`. Captured create invocations use only the three canonical family names.

Local two-operation Django/Docker seam:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-local-docker'
$env:SKILL_NETWORK_DOCKER_SMOKE='1'
$env:SKILL_TEST_IMAGE='superharry-skill-worker:local'
python -m django test tests.test_agent_skill_docker.AgentSkillDockerTests.test_local_two_operation_skill_prepares_dispatches_and_refreshes_in_docker
```

Result: passed, 1 real-Docker test. A synthetic local skill declares `read` and `create`, is prepared through Django, is dispatched through `request_preparation` and `request_execution`, executes both operations in the isolated Docker worker, rejects stale preparation, and becomes eligible after refreshing the guidance and preparation fingerprint.

The post-rebase Docker smoke also passed:

```powershell
$env:SKILL_TEST_IMAGE='superharry-docs-test:local'
python -m tests.document_skills_smoke
```

Result: `Document skill Docker smoke passed`.

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-final-targeted'
python -m django test tests.test_chat.ChatTests.test_provider_capture_for_document_families_separates_direct_and_guided_context tests.test_chat.ChatTests.test_conversion_guidance_is_dedicated_and_starts_no_run tests.test_skill_lifecycle.SkillLifecycleRecoveryTests.test_single_purpose_local_skill_still_accepts_plain_text tests.test_skill_lifecycle.SkillLifecycleStatusTests.test_retry_execution_preserves_saved_calls_for_all_document_aliases
```

Result: passed, 4 tests.

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-final-lifecycle'
python -m django test tests.test_account_lifecycle.AccountLifecycleTests.test_skill_cancellation_waits_for_worker_confirmation_and_keeps_external_uncertainty tests.test_skills.SkillCatalogTests.test_recovery_preserves_a_result_published_before_worker_interruption tests.test_skill_artifacts.SkillArtifactTests.test_imports_results_once_and_enforces_owner
```

Result: passed, 3 tests.

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-final-isolation'
$env:SKILL_NETWORK_DOCKER_SMOKE='1'
$env:SKILL_TEST_IMAGE='superharry-skill-worker:local'
python -m django test tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_passes_only_selected_conversation_file_to_real_sandbox tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_creates_and_reads_repository_documents_in_real_sandbox tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_creates_and_reads_legacy_document_aliases_in_real_sandbox
```

Result: passed, 3 real-Docker tests.

### Local

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-test'
python -m django test tests.test_chat_turns.CoordinatedTurnTests.test_document_catalog_mentions_and_aliases_expose_one_family_each
```

Result: passed, 1 test.

Provider-capture check:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-provider-capture'
python -m django test tests.test_chat.ChatTests.test_provider_capture_for_document_families_separates_direct_and_guided_context
```

Result: passed, 1 test covering PDF, DOCX, and XLSX direct and guided captured provider calls.

Guided create and conversion guidance checks:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-guided-create'
python -m django test tests.test_chat.ChatTests.test_provider_capture_for_document_families_separates_direct_and_guided_context tests.test_chat.ChatTests.test_conversion_guidance_is_dedicated_and_starts_no_run
```

Result: passed, 2 tests. Captured provider context covers direct/guided read and guided create for PDF, DOCX, and XLSX. The conversion-guidance command rejects DOCX conversion guidance and starts no Skill run.

Single-purpose local skill check:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-single-purpose'
python -m django test tests.test_skill_lifecycle.SkillLifecycleRecoveryTests.test_single_purpose_local_skill_still_accepts_plain_text
```

Result: passed, 1 test. The existing `plain` local skill accepts plain text and remains operation-free.

Saved-call/history check:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-history'
python -m django test tests.test_skill_lifecycle.SkillLifecycleStatusTests.test_retry_execution_preserves_saved_calls_for_all_document_aliases
```

Result: passed, 1 test covering read/create aliases for PDF, DOCX, and XLSX.

Additional lifecycle check:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-lifecycle'
python -m django test tests.test_skill_lifecycle.SkillLifecycleStatusTests tests.test_skill_lifecycle.OperationDispatchTests tests.test_account_lifecycle.AccountLifecycleTests.test_skill_cancellation_waits_for_worker_confirmation_and_keeps_external_uncertainty
```

Result: passed, 16 tests.

### Individual lifecycle evidence

Cancellation:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-cancellation'
python -m django test tests.test_account_lifecycle.AccountLifecycleTests.test_skill_cancellation_waits_for_worker_confirmation_and_keeps_external_uncertainty
```

Result: passed, 1 test.

Recovery:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-recovery'
python -m django test tests.test_skills.SkillCatalogTests.test_recovery_preserves_a_result_published_before_worker_interruption
```

Result: passed, 1 test.

Artifact ownership:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-artifacts'
python -m django test tests.test_skill_artifacts.SkillArtifactTests.test_imports_results_once_and_enforces_owner
```

Result: passed, 1 test.

Sandbox isolation and cross-owner delivery:

```powershell
$env:DJANGO_SETTINGS_MODULE='superharry.settings'
$env:DJANGO_SECRET_KEY='issue-308-isolation'
$env:SKILL_NETWORK_DOCKER_SMOKE='1'
$env:SKILL_TEST_IMAGE='superharry-skill-worker:local'
python -m django test tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_passes_only_selected_conversation_file_to_real_sandbox
```

Result: passed, 1 Docker test. It verifies only the selected Conversation file reaches the isolated worker, the other input is absent, generated artifact ownership is owner-scoped, and cross-owner download is denied.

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

The real Docker chat paths were also checked:

```powershell
$env:SKILL_NETWORK_DOCKER_SMOKE='1'
$env:SKILL_TEST_IMAGE='superharry-docs-test:local'
python -m django test tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_creates_and_reads_repository_documents_in_real_sandbox tests.test_agent_skill_docker.AgentSkillDockerTests.test_agent_creates_and_reads_legacy_document_aliases_in_real_sandbox
```

Result: passed, 2 Docker tests.

### Deployment

Not run. No deployment credentials or target were supplied, so deployment acceptance remains **unverified**.

### Live provider

Not run. Provider calls are validated through a synthetic local gateway; no live OmniRoute credentials or live-provider request was used. Live-provider acceptance remains **unverified**.
