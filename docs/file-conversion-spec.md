# File conversion skill

**Status:** Approved design; the #131 office-to-PDF subset is implemented. PDF-to-DOCX is approved and pending implementation.

## Problem statement

The bundled document skills can read and create limited PDF, DOCX, and XLSX content. The repository-managed converter handles supported office formats to PDF, but a PDF-to-DOCX request still lacks an implementation. Users need the PDF-to-DOCX path to use the same fixed, isolated conversion workflow and report failures clearly without exposing document content.

## User outcome

Users can explicitly ask the agent to convert selected office files to PDF or, once implemented, unprotected PDF files to DOCX. The agent invokes one repository-managed conversion skill with the selected file and supported options. Conversion is deterministic, bounded, isolated, and returns an owner-scoped downloadable artifact. Unsupported files and conversion failures produce a clear actionable message without exposing tracebacks or document content. The approved [Chat processing audit](chat-audit-spec.md) is not yet implemented; after it is integrated, conversion failures will receive diagnostic IDs and sanitized, retention-bounded audit records. This specification owns converter-specific error mappings. A protected PDF is rejected with guidance to create an unprotected copy outside SuperHarry2 and try again; the application never requests or accepts its password.

## User stories

1. As a user, I want to convert DOCX, XLSX, PPTX, ODT, ODS, and ODP files to PDF so that I can share them in a common format.
2. As a user, I want to convert a text-based PDF to DOCX so that I can edit its extracted content.
3. As a user, I want a scanned PDF converted to a DOCX containing page images so that its visual appearance is retained without claiming OCR or editable text.
4. As a user, I want a DOCX made from page images converted to PDF so that those images are preserved in the output.
5. As a user, I want a protected PDF to be rejected with safe guidance for producing an unprotected copy, without entering its password into SuperHarry2.
6. As an operator, I want the converter to run in the existing isolated, resource-bounded skill environment so that documents cannot access application credentials, the Docker socket, or the network.
7. As an operator, I want bounded parameters exposed for individual conversions so that the user can ask the agent to adjust output quality when a result needs improvement, without allowing generated code changes.

## Implementation decisions

- Create a repository-managed `convert` skill with a fixed Python entrypoint and a narrow documented operation and parameter schema. The agent may select a supported operation and parameters, but cannot provide or modify executable code.
- Support office-to-PDF for DOCX, XLSX, PPTX, ODT, ODS, and ODP using LibreOffice in a dedicated isolated converter worker. Support PDF-to-DOCX using pinned `pdf2docx` and PyMuPDF dependencies. Preserve their upstream license notices. `pdf2docx` is no longer actively maintained by Artifex, so pin its version and dependency set and own compatibility maintenance.
- Keep existing worker isolation and resource limits. The conversion runtime has no direct network, application credentials, or Docker socket. Bound input count and bytes, page count, expanded archive size, output count and bytes, execution time, CPU, and memory. Reject malformed, unsupported, encrypted-office, protected-PDF, corrupt, or over-limit inputs with structured errors. Protected PDFs fail without requesting or accepting a password. Tell authorized users to open the PDF in a trusted local application, use a password they are entitled to have, remove its protection or export an unrestricted copy, and retry with that copy. If they are not authorized, tell them to ask the document owner. Do not recommend uploading the password or PDF to an online unlocking service. Originals remain unchanged; outputs use normal owner-scoped artifacts and downloads.
- For a PDF with any scanned page, render every page to an image and place those images in the DOCX, including pages that also contain selectable text. This preserves a consistent visual document and does not perform OCR. For text PDFs, use `pdf2docx`; do not promise exact layout fidelity.
- Expose only operation-specific, bounded conversion parameters. The implemented office-to-PDF operation accepts only the `filename` option documented in [Office-to-PDF conversion](office-conversion.md). Future PDF-to-DOCX support may additionally expose page-render DPI and relevant output quality/layout options supported by the fixed converters. The agent can tune only the options documented for the selected operation; it cannot change the script or dependencies during a conversion.
- Define converter-specific errors and user guidance here. The shared Chat processing audit records the resulting normalized metadata and does not replace or reinterpret these conversion mappings. While PDF-to-DOCX is unimplemented, any request for that operation returns `unsupported_operation` before input-specific validation. After implementation, an unprotected PDF follows the selected conversion path, while a protected PDF returns `protected_pdf` with the approved local-unprotecting guidance.
- Return user-facing errors that identify the unsupported input or failed operation. Do not expose raw tracebacks or file contents to users.
- License the project under GNU AGPLv3. Include the complete license text at the repository root and preserve third-party license notices. PyMuPDF's AGPL licensing is compatible with this project license; distribution and network-use source obligations must be met.
- Adapt the existing document-skill conventions and inspect relevant public skill implementations as references, but keep the local executable fixed and tailored to the worker. Do not import a broad arbitrary-code conversion workflow.

## Testing decisions

- Test external behavior through the public chat/skill path using synthetic files: explicit selection and ownership, supported format matrix, generated artifact contents and download, original preservation, unsupported and malformed input errors, limits, timeouts, and cleanup.
- Test PDF conversion with synthetic text, mixed text/scanned pages, all-scanned pages, and image-only DOCX fixtures. Verify that a mixed PDF produces page images for every page, while text PDFs use the editable conversion path; do not assert pixel-perfect layout for `pdf2docx` output.
- While PDF-to-DOCX remains unimplemented, test that the operation-level `unsupported_operation` response takes precedence. After implementation, test rejection of protected PDFs and assert that conversion returns `protected_pdf` with the approved local-unprotecting guidance and never requests, accepts, persists, logs, or returns a password.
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

- The `pdf2docx` project documents its inactive maintenance status. PyMuPDF documents page rendering with an explicit DPI parameter. LibreOffice documents headless command-line PDF export. These references inform the chosen fixed adapters:
  - [pdf2docx project status and license](https://github.com/ArtifexSoftware/pdf2docx)
  - [PyMuPDF page rendering](https://pymupdf.readthedocs.io/en/latest/page.html)
  - [LibreOffice PDF export parameters](https://help.libreoffice.org/latest/en-US/text/shared/guide/pdf_params.html)
- This specification records approved design. It does not claim PDF-to-DOCX implementation or runtime validation; the office-to-PDF status is tracked separately by #131.
