# File conversion skill

**Status:** Approved design; the #131 office-to-PDF subset is implemented. PDF-to-DOCX, password handling, and conversion diagnostics remain deferred.

## Problem statement

The bundled document skills can read and create limited PDF, DOCX, and XLSX content, but cannot convert uploaded files. A request such as converting a DOCX to PDF currently fails with a generic unavailable-skill or invalid-input message. Users need a fixed, isolated conversion workflow and enough diagnostic information to report failures without exposing document content.

## User outcome

Users can explicitly ask the agent to convert selected office files to PDF or PDF files to DOCX. The agent invokes one repository-managed conversion skill with the selected file and supported options. Conversion is deterministic, bounded, isolated, and returns an owner-scoped downloadable artifact. Unsupported files and conversion failures produce a clear actionable message and diagnostic ID.

## User stories

1. As a user, I want to convert DOCX, XLSX, PPTX, ODT, ODS, and ODP files to PDF so that I can share them in a common format.
2. As a user, I want to convert a text-based PDF to DOCX so that I can edit its extracted content.
3. As a user, I want a scanned PDF converted to a DOCX containing page images so that its visual appearance is retained without claiming OCR or editable text.
4. As a user, I want a DOCX made from page images converted to PDF so that those images are preserved in the output.
5. As a user, I want an explicit password prompt for a protected PDF so that I can convert it without putting the password in chat.
6. As a user, I want conversion failures to explain the problem and provide a diagnostic ID so that I can report the issue.
7. As an administrator, I want sanitized conversion diagnostics available for 30 days so that I can investigate failures without accessing document contents or secrets.
8. As an administrator, I want diagnostics deleted after their retention period so that failure metadata is not kept indefinitely.
9. As an operator, I want the converter to run in the existing isolated, resource-bounded skill environment so that documents cannot access application credentials, the Docker socket, or the network.
10. As an operator, I want bounded parameters exposed for individual conversions so that the user can ask the agent to adjust output quality when a result needs improvement, without allowing generated code changes.

## Implementation decisions

- Create a repository-managed `convert` skill with a fixed Python entrypoint and a narrow documented operation and parameter schema. The agent may select a supported operation and parameters, but cannot provide or modify executable code. Future video and general image conversion are explicitly deferred.
- Support office-to-PDF for DOCX, XLSX, PPTX, ODT, ODS, and ODP using LibreOffice in a dedicated isolated converter worker. Support PDF-to-DOCX using pinned `pdf2docx` and PyMuPDF dependencies. Preserve their upstream license notices. `pdf2docx` is no longer actively maintained by Artifex, so pin its version and dependency set and own compatibility maintenance.
- Keep existing worker isolation and resource limits. The conversion runtime has no direct network, application credentials, or Docker socket. Bound input count and bytes, page count, expanded archive size, output count and bytes, execution time, CPU, and memory. Reject malformed, unsupported, encrypted-office, corrupt, or over-limit inputs with structured errors. Originals remain unchanged; outputs use normal owner-scoped artifacts and downloads.
- For a PDF with any scanned page, render every page to an image and place those images in the DOCX, including pages that also contain selectable text. This preserves a consistent visual document and does not perform OCR. For text PDFs, use `pdf2docx`; do not promise exact layout fidelity.
- Expose only bounded conversion parameters, including page-render DPI and relevant output quality/layout options supported by the fixed converters. The agent can tune these parameters when the user asks. It cannot change the script or dependencies during a conversion.
- When a password-protected PDF requires a password, request it in a dedicated private, one-use field bound to the conversion job. Keep it in process memory only; do not put it in the conversation, model context, normal job outbox, logs, artifacts, or diagnostics. Expire and clear it on completion, failure, cancellation, or timeout. If retry is needed, ask again.
- Return user-facing errors that identify the unsupported input or failed operation and include a diagnostic ID. Do not expose raw tracebacks or file contents to users.
- Record structured diagnostics for conversion failures, available only to administrators and retained for 30 days. Include a diagnostic ID, time, job/skill and converter versions, operation, bounded sanitized parameters, exception type, and a bounded sanitized traceback. Exclude prompts, file contents, raw arguments, passwords, secrets, and sensitive paths. Expire records automatically after 30 days. Apply the same redaction rules to application and worker logs.
- License the project under GNU AGPLv3. Include the complete license text at the repository root and preserve third-party license notices. PyMuPDF's AGPL licensing is compatible with this project license; distribution and network-use source obligations must be met.
- Adapt the existing document-skill conventions and inspect relevant public skill implementations as references, but keep the local executable fixed and tailored to the worker. Do not import a broad arbitrary-code conversion workflow.

## Testing decisions

- Test external behavior through the public chat/skill path using synthetic files: explicit selection and ownership, supported format matrix, generated artifact contents and download, original preservation, unsupported and malformed input errors, limits, timeouts, and cleanup.
- Test PDF conversion with synthetic text, mixed text/scanned pages, all-scanned pages, and image-only DOCX fixtures. Verify that a mixed PDF produces page images for every page, while text PDFs use the editable conversion path; do not assert pixel-perfect layout for `pdf2docx` output.
- Test the private password prompt and successful/failed password attempts. Assert that the secret never appears in saved messages, model requests, database/outbox payloads, application or worker logs, artifacts, or diagnostics; assert clearing on all terminal paths and re-prompt on retry.
- Test diagnostics via the user-visible failure response and administrator-only retrieval boundary. Assert schema, redaction, 30-day expiry, bounded traceback and parameter sizes, and absence of file content and secrets.
- Exercise the real disposable converter worker with network disabled and existing resource limits. Verify bounded outputs and cleanup after success, failure, cancellation, and timeout.
- Prefer the existing Django skill invocation, isolated worker, artifact, and browser smoke seams. Add narrow converter unit tests only for format detection, scanned-page decisions, bounded options, and converter error mapping that are difficult to prove through the public flow.
- Use synthetic test inputs; never use user documents or real passwords as fixtures. Keep local, Docker, deployment, and production evidence distinct.

## Out of scope

- Video conversion and general image-format conversion.
- OCR, making scanned-page images editable, or claiming faithful conversion of complex PDF layouts.
- Arbitrary script editing, dynamic code generation, or user-provided executable conversion steps.
- Conversion formats beyond the listed office formats to PDF and PDF to DOCX.
- Storing PDF passwords for later retry or reuse.

## Further notes

- The `pdf2docx` project documents its inactive maintenance status and supports passing a password to its converter. PyMuPDF documents page rendering with an explicit DPI parameter. LibreOffice documents headless command-line PDF export. These references inform the chosen fixed adapters:
  - [pdf2docx project status and license](https://github.com/ArtifexSoftware/pdf2docx)
  - [pdf2docx password conversion](https://github.com/ArtifexSoftware/pdf2docx/blob/master/docs/quickstart.convert.rst)
  - [PyMuPDF page rendering](https://pymupdf.readthedocs.io/en/latest/page.html)
  - [LibreOffice PDF export parameters](https://help.libreoffice.org/latest/en-US/text/shared/guide/pdf_params.html)
- This specification records approved design; it does not claim implementation or runtime validation.
