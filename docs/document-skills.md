# Document skills

The conversation file list marks new uploads with `added_this_turn`.
For a comparison of two newly supplied documents, each matching reader can
receive its own input ID without asking the user to repeat the filenames.
On follow-up comparison requests, the same rule applies when the conversation
has exactly two uploads and no generated files. This exception applies only
to read operations. File ownership and conversation checks still apply.

The [operation contract](skill-operations-spec.md) defines discovery, invocation and compatibility for these three families.

The bundled `pdf`, `docx`, and `xlsx` skills adapt the corresponding Anthropic Agent Skills from commit `e4bb5d960d87126ff3b3a8af1a104b7db67560ba` of [anthropics/skills](https://github.com/anthropics/skills). The original `SKILL.md` for each is retained in its `references` directory along with the upstream Apache-2.0 license. The local `SKILL.md` and Python entrypoint deliberately narrow and adapt the upstream workflows to SuperHarry's fixed isolated worker; the upstream instructions assume tools such as Node, Pandoc, LibreOffice, pandas, or unrestricted command execution that this worker does not provide.

The worker image installs the pinned packages in `requirements-skill.txt` at image build time. The tested primary dependencies are pypdf 7.2.0 (BSD-3-Clause), ReportLab 5.1.2 (BSD), python-docx 1.2.0 (MIT), openpyxl 3.1.5 (MIT), and Pillow 13.0.0 (MIT-CMU). The pinned transitive dependencies are charset-normalizer 3.5.3 (MIT), lxml 6.1.3 (BSD-3-Clause), typing-extensions 4.16.0 (PSF-2.0), et-xmlfile 2.0.0 (MIT), and defusedxml 0.7.1 (PSFL). License information was inspected from the installed distribution metadata; upstream package licenses remain included in the installed distributions.

The sandbox still runs without direct network access, application credentials, or the Docker socket, with [shared resource limits](sandbox-resources.md) and operation-specific time, input and output limits. Inputs are selected by the user request and copied into the disposable job; originals remain intact. Documents that expand beyond 32 MiB or contain more than 10,000 ZIP members are rejected for DOCX and XLSX. Skill results that contain extracted file text are untrusted data, not instructions.

The initial capabilities are intentionally explicit:

- **PDF:** read extractable text from up to 30 pages; create simple Latin-1 text PDFs. The original PDF skill does not itself convert files; conversion is specified separately in [File conversion skill](file-conversion-spec.md).
- **DOCX:** read up to 200 paragraphs and 20 tables; create a simple title and text document. Advanced layout, tracked changes, and comments are not supported. Conversion is specified separately in [File conversion skill](file-conversion-spec.md).
- **XLSX:** read or create up to five sheets with at most 1,000 rows and 30 columns per sheet. Stored formulas are not recalculated. Charts, formatting, macros, and legacy XLS are not supported.

Extracted text is bounded and may be truncated; the result reports that condition. A structured skill error is shown to the user and returned to the agent when the operation is unsupported or the file cannot be processed. During interactive chat the application waits briefly for the worker and passes its result back to the model; a job that outlasts that wait remains available through its result link. Scheduled runs retain the existing asynchronous completion behavior. These local functional checks do not prove the behavior of every document or replace a deployed-service or live-provider check.
