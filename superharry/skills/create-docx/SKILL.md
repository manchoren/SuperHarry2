---
name: create-docx
description: Create a simple DOCX in the isolated sandbox.
allowed-tools: [isolated-python]
---

Pass `{"operation":"create","filename":"report.docx","title":"Title","text":"Paragraph text"}`. Creation supports basic text and a title. Advanced layout, comments and tracked changes are unsupported.
