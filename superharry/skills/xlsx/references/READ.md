# XLSX read operation

Select exactly one owned XLSX file. Pass `{"operation":"read"}`.

Reading inspects at most five sheets, 1,000 rows per sheet, and 30 columns per
row. Formulas are read but are not recalculated. This operation does not support
legacy XLS files, macros, formatting, or charts.
