# Chat processing audit

**Status:** Approved contract. Audit storage, diagnostics, authorized views, and retention are implemented. See [milestones](milestones.md#remaining-acceptance-gates) for outstanding conformance checks.

## Problem

Chat submissions and assistant attempts currently fail through several independent validation, gateway, tool, and skill paths. Those paths can collapse different causes into a generic response such as "The selected skill is unavailable or its input is invalid." Users cannot identify a failed attempt, and administrators cannot inspect a sanitized processing history without private conversation content.

The `convert` skill uses stable diagnostics for failures, including `protected_pdf` when a PDF is encrypted or password-protected.

## User outcome

Every chat submission and assistant attempt has a bounded processing record. Failed user-visible messages include a diagnostic ID. Superusers can inspect sanitized processing records for all accounts, while delegated Administrators can inspect their own records and records classified as regular at creation. The records help diagnose submission, gateway, and skill failures without exposing private conversation content.

## Domain terms

- **Chat processing audit record:** Retention-bounded metadata describing one submission or assistant attempt and its terminal processing outcome.
- **Diagnostic ID:** An opaque, generated identifier copied to a user-visible failure response and used by administrators to find the matching audit record.
- **Administrator detail-view audit:** A separate sanitized event recording an administrator opening a chat processing audit detail page.

## Requirements

### Capture and attempt identity

1. Create one new chat processing audit record for every received chat submission request, including local validation rejection, repeated delivery of the same idempotency key, explicit retry, scheduled attempt, and every assistant attempt created from a submission.
2. Do not deduplicate audit records because the submitted message, retry target, or idempotency key is reused. Multiple records may refer to the same conversation, prompt message, or submission key, but each delivery and each assistant attempt remains observable.
3. Give every record an opaque diagnostic ID. A retry or repeated delivery receives a new ID even when its earlier conversation and message identifiers are the same.
4. Store nullable conversation, submission, prompt-message, assistant-attempt, and selected-input identifiers. Validation can fail before these application objects exist; absence of an identifier must not prevent the audit record from being written.
5. Snapshot the owner identifier, username, and regular/administrator classification available at record creation. Sanitized snapshots may remain after the account, conversation, prompt, or assistant attempt is deleted.
6. Preserve a current stage and terminal outcome. Use distinct processing stages such as admission, validation, model gateway, tool dispatch, skill execution, and finalization so the origin of a failure is clear.

### Outcomes and errors

- For interactive skill recovery, use structured tool outcomes for activity and terminal Chat processing audit classification. A returned discovery catalog is a successful discovery even if a description contains words such as “cannot.” Record each tool attempt's actual state in Chat activity.
- A rejected skill call followed by successful recovery ends with a successful Chat processing audit outcome. If the turn ends in skill failure, record the normalized terminal error and show the diagnostic ID. An assistant reply containing failure guidance can still be persisted and displayed.

7. Normalize every terminal attempt into one stable outcome: `success`, `validation_rejected`, `gateway_failure`, `skill_failure`, `interrupted`, `cancelled`, or `timeout`.
8. Store a stable normalized error code, a safe exception class, and a bounded explanation for rejected or failed attempts. Error codes and explanations must come from explicit application mappings rather than raw exception text.
9. The minimum expected mapping includes:
   - unavailable or invalid selected skill: `skill_unavailable` or the more specific validation code established by the failing boundary;
   - unsupported conversion operation: `unsupported_operation`;
   - protected PDF input: `protected_pdf`;
   - gateway rejection or failure: a stable gateway-specific code;
   - malformed request: a stable validation-specific code;
   - cancellation, timeout, and interruption: their corresponding outcome-specific codes.
10. The [file conversion specification](file-conversion-spec.md) owns converter-specific error codes and user guidance. This audit adopts those values as normalized metadata and governs where the diagnostic record is stored, displayed, retained, and redacted.
11. Do not reject a supported conversion operation before it reaches the fixed converter. Normalize converter-specific errors using the mappings owned by the [file conversion specification](file-conversion-spec.md). A genuinely unsupported operation uses `unsupported_operation`; a protected PDF uses `protected_pdf`.

12. Return a failed submission's diagnostic ID and the mapped actionable explanation to the submitting user. The diagnostic ID is a lookup token, not authorization to view the detail.
13. Do not replace a useful validation response with an internal diagnostic-only response. The existing user workflow remains intact while the normalized diagnostic metadata is added.
14. A protected PDF must be recorded as a `validation_rejected` failure with `error_code: protected_pdf` and the mapped guidance: `The PDF is protected. Create an unprotected copy in a trusted local application and try again.` The record must not contain a password or original filename, and the application must never request or accept a password.
15. Finalization, restart recovery, cancellation, account deactivation, and cleanup paths must record an appropriate terminal outcome when they end an attempt. A completed audit write must not depend on later conversation content remaining present.

### Sanitized metadata

16. Allow only the following processing metadata:
    - owner and role snapshots;
    - diagnostic, conversation, submission, prompt-message, assistant-attempt, and selected-input IDs;
    - model;
    - selected skill;
    - operation and stage;
    - selected-input count, IDs, kinds, and a safe lowercase extension;
    - outcome;
    - normalized error code and allowlisted exception class;
    - bounded sanitized explanation;
    - creation, update, and terminal timestamps.
17. A safe extension is the final extension only, lowercased, normalized to a short allowlist-style character pattern, and stored without the original filename. Unrecognized or unsafe extensions are represented as an empty value or `unknown`.
18. Bound all free-form metadata at insertion. The explanation limit must be short enough for an audit table and detail page without truncation-dependent meaning.
19. Exclude prompts and assistant replies; filenames and file contents; raw tool names or arguments outside the selected skill and normalized operation; headers, credentials, passwords, and tokens; SQL and filesystem paths; raw tracebacks; and provider request or response bodies.
20. Exception class storage uses an allowlisted short class name. It does not include a module path, stack, local values, or representation of exception arguments.
21. Apply the same redaction rules at the audit storage boundary. Application and worker logs must not become an alternate source for excluded chat, file, or credential data through this feature.

### Administrator access

22. Add a read-only, paginated **Chat audit** page in the application. It is available to superusers and active members of the Administrators group and is not available to regular users.
23. Opening Chat audit from the application menu shows records created today. The superuser starts with their own records and the delegated Administrator starts with their own records and records classified as regular at creation. Today spans midnight inclusive to the next midnight exclusive in the configured Django timezone, based on the system date in that timezone.
    - The list filters by owner, time range, outcome, model, selected skill, and exact Diagnostic ID. Each blank field means all authorized values for that field. Populated filters are combined, including when a Diagnostic ID is supplied. Clearing both date fields searches across the retention period. Searches and pagination preserve the applied filters, including cleared defaults. Results are ordered by creation time, newest first.
    - The `Filters` disclosure starts collapsed, shows a visible summary of active filters, and remains keyboard-operable when there are no results.
    - `Reset filters` restores today's date and the role's initial owner scope.
24. The owner filter lets superusers select any owner or all owners, and lets delegated Administrators select themselves, regular owners, or all authorized owners. For delegated Administrators, allow records classified as regular at creation and records whose stored owner ID matches the viewer's account ID. Keep other privileged-owner records restricted to superusers. The initial selection in item 23 is a filter default. Enforce each role's allowed owner scope in the server-side list query and on direct detail URLs, regardless of the selected filters.
25. List rows show only useful bounded metadata. Opening a row shows the complete sanitized detail, but never links to or embeds the private conversation, prompt, assistant reply, files, or raw processing payload.
26. Record every successful Chat audit detail view in a separate append-only administrative access record containing the viewer ID and identity/role snapshots, viewed chat-audit-record ID, target owner snapshot, and time. A denied detail lookup is not recorded as a successful detail view.
27. Show the recorded administrator detail views to superusers from the sanitized Chat audit detail page, or provide an equivalent superuser-only audit view. No private chat or file data is copied into those access records.

### Retention and lifecycle

28. Keep Chat audit and administrator detail-view records for 30 days from their creation time.
29. Hide an expired record immediately in application queries, even if physical cleanup has not run. Expiry filtering is enforced server-side for lists, details, filters, and exports; this feature adds no export.
30. Add scheduled physical cleanup that deletes expired Chat audit and detail-view records. Cleanup must also be available through a manual Django management command for operators.
31. Use bounded deletion batches and report the number removed. A cleanup failure is explicit and must not be reported as successful.
32. Account, conversation, and message deletion use non-cascading identifiers or `SET_NULL` relationships plus snapshots so sanitized processing metadata survives until its retention deadline. This does not retain private content or create an undeletable private conversation dependency.

## Architecture impact

Amend the users-and-permissions architecture boundary to permit authorized administrators to inspect retention-bounded, sanitized chat-processing metadata. Continue to prohibit administrative access to conversation prompts, assistant replies, file contents, raw tool arguments, provider payloads, and credentials through this feature.

The audit storage and privacy boundary must remain separate from conversation display and from message storage. Do not implement the page by giving administrators broader conversation ownership.

## Acceptance criteria

- Every admitted, rejected, repeated, retried, scheduled, interrupted, cancelled, timed-out, gateway-failed, skill-failed, and successful attempt produces a terminal audit record, with a unique diagnostic ID and the applicable identifiers.
- Local validation can write an audit record without a conversation or message existing.
- The seven terminal outcomes and explicit normalized error mappings are covered by focused tests.
- Supported text and scanned PDF-to-DOCX requests reach the fixed converter and produce terminal success audits. A protected PDF produces `validation_rejected` with `protected_pdf`, retains no password or filename, and returns the same diagnostic ID with the mapped local-unprotecting guidance.
- A genuinely unsupported conversion operation uses the normalized `unsupported_operation` mapping and does not expose worker payloads or raw exception text.
- Audit records contain none of the excluded prompt, reply, filename, payload, argument, credential, path, SQL, traceback, header, or provider-body data, including through malicious or malformed exception text.
- The selected-input list stores bounded IDs, kinds, count, and safe extensions only.
- Regular users cannot access Chat audit, including direct list/detail URLs. Delegated Administrators can find and open their own retained records and records classified as regular at creation. They cannot find or open other privileged-owner records, while superusers can.
- The Chat audit page filters and paginates correctly, retains filter parameters in navigation, has an accessible empty state, and is usable at desktop and narrow widths in light and dark themes.
- Menu entry and filter reset show today's records in the role's initial owner scope. The collapsed `Filters` disclosure summarizes active filters and opens by keyboard even when the result list is empty. Blank fields allow all authorized values, including all retained dates when both date fields are blank. An exact Diagnostic ID lookup also applies every populated filter. Results appear newest first by creation time.
- The Chat audit detail page contains sanitized metadata only and never exposes or links to private conversation content.
- Every successful administrator detail view is recorded; a denied detail request is not.
- Expired records are excluded immediately at 30 days and are physically removable by both scheduled cleanup and a manual operator command.
- Deleting an account or conversation does not erase unexpired sanitized audit metadata and does not preserve prompts, replies, filenames, or file contents in the audit record.
- The operator command is idempotent, bounded, and reports explicit counts or failures.

## Test seams

- Use the authenticated Chat flow with a scripted model to verify that wrong-skill and invalid-parameter rejections reach the model. Assert that the activity shows the actual tool outcomes and that the Chat processing audit reflects the terminal result after successful recovery, unavailable workers, or exhausted retries. See the [file conversion specification](file-conversion-spec.md) for the Docker recovery scenario.

- **Model and recording tests:** unique records for every delivery/attempt, nullable pre-admission identifiers, owner/role snapshots, stable outcomes/codes, bounded metadata, safe extension extraction, malformed exception redaction, retry/repeat behavior, and deletion survival.
- **Chat-flow tests:** validation rejection, gateway failure, success, interruption, cancellation, timeout, skill validation failure, skill execution failure, unsupported conversion operation, restart recovery, and scheduled attempts through public or controlled chat seams.
- **Authorization and view tests:** regular-user denial, delegated-Administrator own and regular record access through list/filter/detail, exact Diagnostic ID lookup, denial of other privileged-owner records, superuser visibility, direct URL checks, pagination/filter preservation, no conversation links, and administrator detail-view recording.
- **Privacy regression tests:** synthetic canary values for prompts, replies, filenames, file contents, raw tool arguments, headers, credentials, passwords, SQL, paths, tracebacks, and provider bodies must not appear in the database record or rendered detail.
- **Retention tests:** boundary-at-30-days visibility, scheduled cleanup, manual command behavior, idempotence, bounded batches, explicit failure, and detail-view access retention.
- **Browser checks:** list/detail/filters/pagination/empty state with synthetic accounts and records at desktop and narrow widths in both themes, including keyboard focus and no horizontal overflow.
- **Initial view and filters browser flow:** enter Chat audit from the menu as each authorized role with synthetic records on both sides of system midnight in the configured Django timezone. Check the default owner scope and date, collapsed disclosure and visible summary, keyboard access on zero results, filter preservation across pages, exact diagnostic ID lookup with the date cleared, and restoration of role defaults with `Reset filters`.
- **Runtime checks:** verify controlled Docker chat and skill paths without provider, chat, or file-content exposure; keep local, Docker, deployment, and live-provider evidence distinct.

## Out of scope

- Giving administrators access to private conversations, message text, assistant replies, memories, uploaded files, generated files, or conversation navigation.
- Recording raw requests, raw tool payloads, provider bodies, request/response headers, SQL, filesystem paths, tracebacks, or secrets.
- A public diagnostic lookup endpoint or a guarantee that an exposed diagnostic ID itself grants access.
- OCR, conversion support, or password handling; those remain owned by the file-conversion specification.
- Indefinite audit retention, user-facing diagnostic history, downloadable audit exports, or replacement of existing account and file-access audits.
