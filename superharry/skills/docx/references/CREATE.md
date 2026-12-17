# DOCX create operation

Pass `{"operation":"create","filename":"report.docx","title":"Title","text":"Document text"}`.

The filename must be a simple `.docx` name. Text is limited to 20,000 characters
and the title to 200 characters. Use this operation only for basic text and a
single title; advanced layout, comments, tracked changes, and conversion are
not supported.
