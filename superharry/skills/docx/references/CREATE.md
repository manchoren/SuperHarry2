# Create DOCX

Invoke `operation: "create"` with a simple `.docx` filename, an optional plain-text title of at most 200 characters, and plain text of at most 20,000 characters.

Pass `{"operation":"create","filename":"report.docx","title":"Title","text":"Document text"}`.
Use newline-separated text for simple paragraphs.

Use this operation only for basic text and a single title. Advanced layout,
charts, comments, tracked changes, exact-formatted pages, and conversion are not
supported.
