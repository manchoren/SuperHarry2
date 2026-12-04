---
name: read-xlsx
description: Read one XLSX workbook in the isolated sandbox.
allowed-tools: [isolated-python]
---

Select exactly one XLSX via `input_ids` or `artifact_ids` and pass `{"operation":"read"}`. Reading is limited to five sheets, 1,000 rows and 30 columns.
