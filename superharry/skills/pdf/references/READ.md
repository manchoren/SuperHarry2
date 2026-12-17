# PDF read operation

Select exactly one owned PDF file. Pass `{"operation":"read"}`.

Reading extracts selectable text from at most 30 pages. It does not perform OCR,
extract tables, or support encrypted PDFs. For PDF conversion to DOCX, use the
separate `convert` skill with `pdf-to-docx`; do not attempt conversion through
this skill.
