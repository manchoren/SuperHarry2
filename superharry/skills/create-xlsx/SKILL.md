---
name: create-xlsx
description: Create a basic XLSX workbook in the isolated sandbox.
allowed-tools: [isolated-python]
---

Pass `{"operation":"create","filename":"table.xlsx","sheets":[{"name":"Sheet1","rows":[["Name","Count"],["Example",2]]}]}`. Creation supports at most five sheets, 1,000 rows and 30 columns per sheet.
