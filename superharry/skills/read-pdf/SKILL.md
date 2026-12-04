---
name: read-pdf
description: Read text from one PDF in the isolated sandbox.
allowed-tools: [isolated-python]
---

Select exactly one PDF via `input_ids` or `artifact_ids` and pass `{"operation":"read"}`. Reading is limited to 30 pages and does not perform OCR or extract tables.
