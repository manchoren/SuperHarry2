# XLSX read operation

Reading an XLSX workbook requires exactly one owned `.xlsx` input. The reader
handles up to 5 sheets, 1,000 rows and 30 columns per sheet. Formulas are
returned as stored formulas; the reader does not recalculate them. Formatting,
charts and macros are not document-processing capabilities. Legacy `.xls`
files are unsupported.

Select exactly one owned XLSX file. Pass `{"operation":"read"}`.

When direct office-to-PDF conversion is requested, use the separate `convert`
skill instead of `xlsx`.
