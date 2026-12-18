# XLSX create operation

Pass `{"operation":"create","filename":"table.xlsx","sheets":[{"name":"Sheet1","rows":[["Name","Count"],["Example",2]]}]}`.

Creation requires 1 to 5 sheets. Each sheet needs a unique Excel-compatible name
of at most 31 characters, at most 1,000 rows and at most 30 scalar values per
row. Scalar values may be text, numbers, booleans or null.

Pass `{"operation":"create","filename":"table.xlsx","sheets":[{"name":"Sheet1","rows":[["Name","Count"],["Example",2]]}]}`.

Use a simple `.xlsx` filename. The workbook may contain stored formulas as string
values, but stored formulas are not recalculated. Formatting, charts, macros
and legacy XLS output are unsupported.
