# DOCX read operation

Select exactly one owned DOCX file. Pass `{"operation":"read"}`.

Reading returns at most 200 paragraphs and 20 tables. Table rows and cells are
bounded. Conversion, comments, tracked changes, and advanced layout are not
supported by this operation.
