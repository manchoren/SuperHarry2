# Skills with multiple operations

## Completion and delivery

Apply the [sandbox resource contract](sandbox-resources.md). The web composer requests live skill results with `live_skills=1`. Each conversation owns its active turn. Explicit web retries also wait for live results. When a live turn ends or restart recovery marks it interrupted, cancel its unapproved browser requests. Leave dispatched work and independently approved tasks alone. An approval in one conversation leaves other chats available. Keep the stream open across dispatch and inline approval, publish run status immediately and return the terminal outcome to the agent in the same turn. Each call waits up to `DJANGO_SKILL_LIVE_WAIT_SECONDS` (default 600). Live browser consent and repository download approval can extend the wait by up to four hours. An unregistered HTTPS GET stays queued without occupying the sandbox or blocking other jobs. Identify SuperHarry2 with a User-Agent on mediated file downloads. Bind each decision to the exact request and consume it once. Report approval timeout, denial, invalid approval, network failure and invalid download separately. Never automatically retry a denied or expired approval. At expiry explain that the underlying job may still finish. Disconnecting does not guarantee automatic resumption.

Return the stage, reason and recovery guidance on failure. Allow changed inputs or a different skill within the three-invocation budget. Denial, cancellation, uncertain effects and owner-controlled sessions require a final explanation without further tools. Do not forward owner-controlled page data or append a second browser transcript. Ask the model to shorten interactive searches over 20 words before requesting consent. Distinguish empty search results from provider failures and suggest a changed query. Playwright accepts a single nested Playwright input envelope for compatibility. Prefer search_keywords or query over input before checking duplicate calls. Reject malformed envelopes before dispatch and stop tool use after a second malformed input in the turn. Plain `images: subject` requests search Wikimedia Commons through the host network mediator under the existing browsing consent policy. Only the canonical read-only Commons API query skips Chromium. Check consent before dispatch and before releasing results. Distinguish timeout, network, rate limit, HTTP, response parsing and empty results without exposing response bodies. Browser sessions report allowlisted launch, context and navigation stages without raw exceptions. Reject malformed download inputs before dispatch. On a recoverable image search failure, suggest a single specific subject and require a returned URL for download. Return up to four unverified JPEG or PNG links for separate mediated download. Image searches with validated candidate URLs return unverified references alongside opened-page citations directly. Only a completed download establishes delivery. An idle public screenshot session yields to queued jobs. Scheduled runs and clients without live support keep their asynchronous behavior. A rejected call that has not been dispatched can still be corrected. Document creation and conversion require a non-partial delivery of the expected file type before reporting success. A read operation can finish with text alone.

## Discovery and invocation

### Conversation permissions

Interactive is the default for both new and upgraded conversations. Full access preapproves public Playwright reads, downloads and mediated network calls from skills in this chat. Skills can send data or change external services, including through POST, PUT, PATCH and DELETE. The browser still requires separate owner control for sign-in and exact review for form submissions. Network isolation, destination checks, payload limits and cancellation remain in force.

Save mode changes with an owner-only CSRF-protected request. Recover a lost save response or expired CSRF token from the owner-only uncached permissions endpoint without reloading. On a conflicting send, synchronize the selector and keep the draft for review without resubmitting it. Capture the mode on each new chat prompt and recheck it before dispatch. A change affects future requests without retroactively approving pending work or undoing dispatched operations. Never promote an earlier public-read checkbox to write authorization. Scheduled work, preparation and standalone skill runs do not inherit the chat setting.

### Public downloads

Show pending public browsing and mediated network approvals in the owning chat. Focus the review heading once per request. Preserve the exact query or URL and network request details. Send decisions via same-origin POST with CSRF protection and retain the network request digest. Poll for changes without reloading the page or replacing a focused review. Expired or duplicate decisions must not dispatch a second request. Keep the run detail page for non-JavaScript clients, optional sign-in handoff and separately reviewed website changes.

The repository skill `download` accepts a JSON input string containing exactly `url` and `filename`. Send one public HTTPS GET through the skill mediator without credentials, custom headers, a request body or local files. Exact operator-registered resources retain their exemption. In Interactive mode, other requests require the owner's approval of the displayed request. Browser consent alone does not authorize a download. Block redirects and private or special network destinations. The response limit is 100 MiB.

Accept a flat ASCII filename with a PNG, JPEG, JPG, PDF, TXT, CSV or JSON extension. Decode and re-encode single-frame images up to four million pixels. Parse unencrypted PDFs and UTF-8 data according to the requested format. Apply the ordinary artifact quotas. Treat every file as untrusted. Format checks do not guarantee safe content.

Public Playwright reads and image searches may report up to four candidate HTTPS PNG or JPEG links without query strings or fragments. Keep them separate from verified citations and exclude owner handoff. Finding a link does not download it as an artifact.

For an interactive workspace command, `download_id` selects one complete download artifact owned by this account and conversation. Expose its bytes at `input/download` for that command only. Fail on name collisions. The command may persist derived files under `working/` or `output/`. Scheduled commands cannot select downloads.

### Conversation hints

With automatic discovery enabled, match whole skill names and keyword phrases across case, spaces, hyphens and underscores. Rank current matches first, giving priority to named skills. Fill remaining slots from earlier user requests and selections in the same conversation, most recent first, and available uploads. Recheck the current catalog on each turn. Keep at most three suggestions within 300 tokens and the remaining context budget. Explicit selection takes precedence. Suggestions never grant consent or trigger a run.

Each Chat submission allows 50 distinct skill invocations, including failed attempts, plus eight other tool rounds. Identical retries remain blocked.

When a suggestion fits, local Qwen receives `invoke_skill` alongside `request_tools` on its first call. Guide the model to use the dedicated browser worker for public browsing and skip dependency installation for supported tasks. The workspace remains offline. Preserve explicit installation requests and existing command restrictions.

Group related actions under one skill when they share a purpose and execution boundary. The catalog, chat mentions and agent discovery show one entry per family with a short description of supported actions. Keep existing single-purpose skills compatible. The first migration covers PDF, DOCX and XLSX. Conversion, image processing, browsing, CSV summaries and text summaries retain their own identities.

A multi-operation definition declares unique operation names, input requirements, allowed file selection and optional guidance per operation. The caller supplies one explicit `operation` in the existing JSON input. Django resolves the operation and checks eligibility, authorization, selected inputs and parameters before dispatch. A declaration can narrow host permissions only. Bind the validated operation to the skill run and preserve it through dispatch, recovery and outcome reporting. Reject missing, unknown, conflicting or unauthorized operations without starting work. Return structured errors with safe corrective guidance.

## Loading guidance

Keep shared constraints and routing in a short `SKILL.md`. Simple calls can proceed directly. When details are needed, the agent requests guidance by skill and operation before execution. Return only the shared instructions and that operation's declared reference from the eligible definition. Never accept caller-supplied paths. Bound the response, reject missing or unsafe declared references, and exclude unrelated files, upstream originals and licenses from model context. Looking up guidance neither starts nor authorizes a run. Playwright accepts `default` for its shared guidance while it has no named operations. Public browsing failures preserve the validated stage (including result extraction or publication) and a fixed error code without exposing page content.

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
