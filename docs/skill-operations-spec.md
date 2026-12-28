# Skills with multiple operations

## Completion and delivery

Apply the [sandbox resource contract](sandbox-resources.md). Chat ends the current model turn when a dispatched interactive run fails or remains pending. A rejected call that has not been dispatched can still be corrected. Document creation and conversion require a non-partial delivery of the expected file type before reporting success. A read operation can finish with text alone.

## Discovery and invocation

With automatic discovery enabled, match whole skill names and keyword phrases across case, spaces, hyphens and underscores. Rank current matches first, giving priority to named skills. Fill remaining slots from earlier user requests and selections in the same conversation, most recent first, and available uploads. Recheck the current catalog on each turn. Keep at most three suggestions within 300 tokens and the remaining context budget. Explicit selection takes precedence. Suggestions never grant consent or trigger a run.

When a suggestion fits, local Qwen receives `invoke_skill` alongside `request_tools` on its first call. Guide the model to use the dedicated browser worker for public browsing and skip dependency installation for supported tasks. The workspace remains offline. Preserve explicit installation requests and existing command restrictions.

Group related actions under one skill when they share a purpose and execution boundary. The catalog, chat mentions and agent discovery show one entry per family with a short description of supported actions. Keep existing single-purpose skills compatible. The first migration covers PDF, DOCX and XLSX. Conversion, image processing, browsing, CSV summaries and text summaries retain their own identities.

A multi-operation definition declares unique operation names, input requirements, allowed file selection and optional guidance per operation. The caller supplies one explicit `operation` in the existing JSON input. Django resolves the operation and checks eligibility, authorization, selected inputs and parameters before dispatch. A declaration can narrow host permissions only. Bind the validated operation to the skill run and preserve it through dispatch, recovery and outcome reporting. Reject missing, unknown, conflicting or unauthorized operations without starting work. Return structured errors with safe corrective guidance.

## Loading guidance

Keep shared constraints and routing in a short `SKILL.md`. Simple calls can proceed directly. When details are needed, the agent requests guidance by skill and operation before execution. Return only the shared instructions and that operation's declared reference from the eligible definition. Never accept caller-supplied paths. Bound the response, reject missing or unsafe declared references, and exclude unrelated files, upstream originals and licenses from model context. Looking up guidance neither starts nor authorizes a run.

Use one entrypoint per family with optional separate implementation modules. Only declared handlers can run. Owners and administrators can prepare locally managed definitions with the same operation and guidance contract. Validate declarations during preparation and include declarations, references and handlers in the definition fingerprint. Changes require fresh preparation. Preserve existing sharing rules and owner-scoped results.

For local skills, declare operations as a JSON list or object. Each operation can name a handler file, a guidance file from the skill's files, payload fields, and file selection count and formats. A handler matching the operation name uses the prepared entrypoint; a handler naming a file runs that file. Guidance is available only while the definition is eligible and prepared. Editing the definition requires preparation again before execution or guidance lookup.

## Document migration

Expose `pdf`, `docx` and `xlsx`, each supporting `read` and `create`. Reading requires exactly one eligible owned file of the requested format. Creation uses the existing format-specific payload and delivers the generated artifact. Preserve existing document limits, sandbox isolation and error handling. Route conversion requests to the separate `convert` skill through corrective guidance. No additional document capabilities are implied.

Reserve the six former names (`read-pdf`, `create-pdf`, `read-docx`, `create-docx`, `read-xlsx`, `create-xlsx`) as hidden aliases. An alias fixes the operation and rejects a contradictory selection. Existing mentions and saved calls remain usable under current permissions. Preserve historical run records. Remove duplicate executable definitions as each family migrates.

## Acceptance

- Verify one visible entry per migrated family across the catalog, mentions and provider requests. Exercise both operations and legacy calls for every format with synthetic files in Docker.
- Inspect captured model requests for a direct call and a guided call. Verify unrelated guidance is absent and guidance lookup creates no run.
- Verify malformed inputs, unauthorized files, unsafe references and operation conflicts fail before dispatch. Confirm cancellation, recovery, artifact ownership and conversion guidance remain intact.
- Prepare and run a local two-operation skill, change its guidance and verify stale preparation cannot run. Confirm an existing single-purpose skill still works.
