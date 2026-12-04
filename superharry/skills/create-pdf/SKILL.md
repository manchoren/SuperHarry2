---
name: create-pdf
description: Create a simple text PDF in the isolated sandbox.
allowed-tools: [isolated-python]
---

Pass `{"operation":"create","filename":"report.pdf","text":"The document text"}`. Creation supports basic Latin-1 text, not complex layout or non-Latin scripts.
