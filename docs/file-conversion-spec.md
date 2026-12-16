# File conversion skill

**Status:** Office-to-PDF and PDF-to-DOCX are implemented and have passed controlled Docker Desktop converter checks. See [milestones](milestones.md#remaining-acceptance-gates) for the remaining acceptance scope.

## Problem statement

The bundled document skills can read and create limited PDF, DOCX, and XLSX content. The repository-managed converter handles supported office formats to PDF and PDF-to-DOCX in the same fixed, isolated workflow, reporting failures clearly without exposing document content.

## User outcome

Users can explicitly ask the agent to convert selected office files to PDF or unprotected PDF files to DOCX. The agent invokes one repository-managed conversion skill with the selected file and supported options. Conversion is deterministic, bounded, isolated, and returns an owner-scoped downloadable artifact. Unsupported files and conversion failures produce a clear actionable message and a diagnostic ID without exposing tracebacks or document content. Conversion failures participate in the shared [Chat processing audit](chat-audit-spec.md), while this specification owns converter-specific error mappings. A protected PDF is rejected with guidance to create an unprotected copy outside SuperHarry2 and try again; the application never requests or accepts its password.

## User stories

1. As a user, I want to convert DOCX, XLSX, PPTX, ODT, ODS, and ODP files to PDF so that I can share them in a common format.
2. As a user, I want to convert a text-based PDF to DOCX so that I can edit its extracted content.
3. As a user, I want a scanned PDF converted to a DOCX containing page images so that its visual appearance is retained without claiming OCR or editable text.
4. As a user, I want a DOCX made from page images converted to PDF so that those images are preserved in the output.
5. As a user, I want a protected PDF to be rejected with safe guidance for producing an unprotected copy, without entering its password into SuperHarry2.
6. As an operator, I want the converter to run in the existing isolated, resource-bounded skill environment so that documents cannot access application credentials, the Docker socket, or the network.
7. As an operator, I want bounded parameters exposed for individual conversions so that the user can ask the agent to adjust output quality when a result needs improvement, without allowing generated code changes.
8. As a user, I want the agent to recover from choosing the wrong skill or sending invalid arguments so that I can get the requested file in the same chat turn.
9. As a user with saved skill references, I want those references to keep working after a rename so that existing workflows still run.

## Implementation decisions

- Advertise `read-docx`, `create-docx`, `read-pdf`, `create-pdf`, `read-xlsx`, and `create-xlsx` as separate capabilities. Resolve legacy `docx`, `pdf`, and `xlsx` references according to their existing read or create operation. Keep those aliases out of agent discovery.
- Include `convert` in discovery with the explicit `office-to-pdf` and `pdf-to-docx` operations and their bounded options. Configure the queue and converter worker in the supported Docker Desktop runtime. Discovery reports when a required worker is unavailable.
- Return skill invocation rejections to the agent as structured tool results with a stable error code, retryability, and safe corrective guidance. For example, a DOCX conversion requested through `read-docx` identifies `convert` and `office-to-pdf`, while an invalid conversion option identifies the field to correct. An unavailable worker is a runtime blocker. Ask the user only when required input is missing or ambiguous.
- Allow bounded recovery in the same Chat submission using the same authorized attachment. Reject identical retries within the turn. Once a job is accepted, track it by its job ID and avoid duplicate dispatch or output. Apply existing file authorization, limits, and worker isolation to every attempt.

- Create a repository-managed `convert` skill with a fixed Python entrypoint and a narrow documented operation and parameter schema. The agent may select a supported operation and parameters, but cannot provide or modify executable code.
- Support office-to-PDF for DOCX, XLSX, PPTX, ODT, ODS, and ODP using LibreOffice in a dedicated isolated converter worker. Support PDF-to-DOCX using pinned `pdf2docx` and PyMuPDF dependencies. Preserve their upstream license notices. `pdf2docx` is no longer actively maintained by Artifex, so pin its version and dependency set and own compatibility maintenance.
- Keep existing worker isolation and resource limits. The conversion runtime has no direct network, application credentials, or Docker socket. Bound input count and bytes, page count, expanded archive size, output count and bytes, execution time, CPU, and memory. Reject malformed, unsupported, encrypted-office, protected-PDF, corrupt, or over-limit inputs with structured errors. Protected PDFs fail without requesting or accepting a password. Tell authorized users to open the PDF in a trusted local application, use a password they are entitled to have, remove its protection or export an unrestricted copy, and retry with that copy. If they are not authorized, tell them to ask the document owner. Do not recommend uploading the password or PDF to an online unlocking service. Originals remain unchanged; outputs use normal owner-scoped artifacts and downloads.
- For a PDF with any scanned page, render every page to an image and place those images in the DOCX, including pages that also contain selectable text. This preserves a consistent visual document and does not perform OCR. For text PDFs, use `pdf2docx`; do not promise exact layout fidelity.
- Expose only operation-specific, bounded conversion parameters. The office-to-PDF operation accepts only the `filename` option documented in [Office-to-PDF conversion](office-conversion.md). PDF-to-DOCX accepts only its documented bounded parameters supported by the fixed converters. The agent can tune only the options documented for the selected operation; it cannot change the script or dependencies during a conversion.
- Define converter-specific errors and user guidance here. The shared Chat processing audit records the resulting normalized metadata and does not replace or reinterpret these conversion mappings. An unprotected PDF follows the selected conversion path, while a protected PDF returns `protected_pdf` with the approved local-unprotecting guidance. A genuinely unsupported operation returns `unsupported_operation`.
- Return user-facing errors that identify the unsupported input or failed operation. Do not expose raw tracebacks or file contents to users.
- License the project under GNU AGPLv3. Include the complete license text at the repository root and preserve third-party license notices. PyMuPDF's AGPL licensing is compatible with this project license; distribution and network-use source obligations must be met.
- Adapt the existing document-skill conventions and inspect relevant public skill implementations as references, but keep the local executable fixed and tailored to the worker. Do not import a broad arbitrary-code conversion workflow.

## Testing decisions

- Through authenticated Chat in Docker Desktop, use a scripted model and a synthetic DOCX to force a wrong-skill call. Verify that the model receives the structured rejection, switches to `convert`, and delivers one downloadable PDF from one queued job on the isolated worker. Exercise parameter correction, unavailable workers, exhausted retries, and legacy references through the same entry point. Verify tool activity and the final Chat processing audit outcome.

- Test external behavior through the public chat/skill path using synthetic files: explicit selection and ownership, supported format matrix, generated artifact contents and download, original preservation, unsupported and malformed input errors, limits, timeouts, and cleanup.
- Test PDF conversion with synthetic text, mixed text/scanned pages, all-scanned pages, and image-only DOCX fixtures. Verify that a mixed PDF produces page images for every page, while text PDFs use the editable conversion path; do not assert pixel-perfect layout for `pdf2docx` output.
- Test protected PDF rejection and assert that conversion returns `protected_pdf` with the approved local-unprotecting guidance and never requests, accepts, persists, logs, or returns a password. Test successful text, scanned, and mixed PDF conversion through the fixed worker.
- Exercise the real disposable converter worker with network disabled and existing resource limits. Verify bounded outputs and cleanup after success, failure, cancellation, and timeout.
- Prefer the existing Django skill invocation, isolated worker, artifact, and browser smoke seams. Add narrow converter unit tests only for format detection, scanned-page decisions, bounded options, and converter error mapping that are difficult to prove through the public flow.
- Use synthetic test inputs; never use user documents or real passwords as fixtures. Keep local, Docker, deployment, and production evidence distinct.

## Out of scope

- Video conversion and general image-format conversion.
- OCR, making scanned-page images editable, or claiming faithful conversion of complex PDF layouts.
- Arbitrary script editing, dynamic code generation, or user-provided executable conversion steps.
- Conversion formats beyond the listed office formats to PDF and PDF to DOCX.
- Password prompting, password handling, or conversion of protected PDFs.
- The Chat processing audit's general diagnostic IDs, administrator retrieval, terminal outcomes, and retention rules. This specification owns converter-specific error codes and user guidance; the audit adopts those values when recording conversion failures.

## Further notes

The [Telegram file retrieval specification](telegram-file-retrieval-spec.md) covers retrieving the original Input file or the existing Conversion artifact using conversion history.

- The `pdf2docx` project documents its inactive maintenance status. PyMuPDF documents page rendering with an explicit DPI parameter. LibreOffice documents headless command-line PDF export. These references inform the chosen fixed adapters:
  - [pdf2docx project status and license](https://github.com/ArtifexSoftware/pdf2docx)
  - [PyMuPDF page rendering](https://pymupdf.readthedocs.io/en/latest/page.html)
  - [LibreOffice PDF export parameters](https://help.libreoffice.org/latest/en-US/text/shared/guide/pdf_params.html)
- This specification records the approved conversion contract. Local and Docker runtime validation evidence is recorded with the implementation issues; deployment and production validation remain separate.
