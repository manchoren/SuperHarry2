# Office-to-PDF conversion

The repository-managed `convert` skill converts one explicitly selected office
file in a dedicated isolated Docker worker. The agent chooses the operation and
bounded options but cannot provide executable code, an entrypoint, commands, or
dependencies.

## Public operation contract

Select exactly one owned conversation file with `input_ids` or `artifact_ids`,
then invoke `convert` with:

```json
{
  "operation": "office-to-pdf",
  "parameters": {
    "filename": "result.pdf"
  }
}
```

`parameters` is optional. The only supported parameter is `filename`; it must
be a simple basename ending in `.pdf` and no longer than 120 characters. With
no filename, the worker keeps the selected file's basename and changes its
extension to `.pdf`. Future PDF-to-DOCX parameters, including page-render DPI
and output quality/layout options, are outside this implemented operation and
must be documented before they are exposed. The original remains unchanged.

Supported input formats:

- DOCX
- XLSX
- PPTX
- ODT
- ODS
- ODP

PDF-to-DOCX accepts the bounded operation contract below. Scanned-page
conversion and OCR behavior follow the file-conversion specification. All-text
PDFs use the pinned `pdf2docx` adapter and do not promise pixel-perfect layout
fidelity. Password handling, video conversion, and general image conversion are
not exposed.

```json
{
  "operation": "pdf-to-docx",
  "parameters": {
    "filename": "result.docx",
    "dpi": 150
  }
}
```

`parameters` is optional. `filename` is a simple `.docx` basename of at most 120
characters. `dpi` is an integer from 72 through 300 and defaults to 150.
Unknown parameters, wrong types, and out-of-range values are rejected. Protected,
malformed, unsupported, and over-limit PDFs use stable sanitized error codes.
When a PDF contains any page without sufficient selectable text, every source
page is rendered as an image in the DOCX at the bounded DPI. This path does not
perform OCR and does not add editable text from scanned pages.
An image-only DOCX can be converted back to PDF through `office-to-pdf`;
LibreOffice is given the fixed isolated worker and original page images are
preserved in the resulting PDF.

## Runtime boundary

The fixed entrypoint is copied read-only to `/opt/converter/main.py`; it is not
present in the agent-controlled job payload. Django selects owned files and the
host worker runs LibreOffice in a disposable `--network=none` container with no
Docker socket, application credentials, or database. The converter image has a
read-only root filesystem, no added capabilities or privileges, and bounded
CPU, memory, processes, temporary storage, and execution time.

Current bounds:

- one input file and 4 MiB total input;
- 10,000 archive entries and 32 MiB expanded office-archive data;
- one PDF output and 2 MiB output data;
- 200 output pages;
- 90 seconds inside the converter, with the host container timeout enforcing
  termination;
- [shared sandbox defaults](sandbox-resources.md) of two CPUs, 4 GiB memory and 256 processes
- sparse `/work` storage up to 256 GiB and a separate 64 MiB `/tmp` temporary filesystem.

Encrypted office files, malformed archives, unsupported extensions, invalid
schemas, page/output/input limit failures, and LibreOffice failures return
structured failures without artifacts. The normal skill artifact service
imports successful PDFs and keeps downloads owner-scoped.

## Pinned dependencies and notices

The worker pins LibreOffice `4:26.8.3.1` Debian packages in the
`skill-converter-worker` Docker stage and the Python packages in
`requirements-skill.txt`, including `pypdf`, `pdf2docx==0.5.8`, and
`PyMuPDF==1.26.0` with their resolved transitive dependencies. The LibreOffice
Debian copyright record, MPL-2.0 text, Apache-2.0 text, pdf2docx GPL-3.0 text,
PyMuPDF AGPL-3.0 notice, and a short runtime notice are preserved beside the
skill and copied into the image under `/opt/converter/notices/`.
