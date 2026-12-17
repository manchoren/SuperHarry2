# XLSX create operation

Pass `{"operation":"create","filename":"table.xlsx","sheets":[{"name":"Sheet1","rows":[["Name","Count"],["Example",2]]}]}`.

Use between one and five sheets, at most 1,000 rows per sheet, and up to 30
scalar values per row. Sheet names must be unique and valid. Formulas are stored
but not recalculated. Formatting, charts, macros, and legacy XLS files are not
supported.
