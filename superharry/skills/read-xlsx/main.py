import json
import os
import sys
import zipfile


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": str(message)}, ensure_ascii=False))


def main():
    from openpyxl import load_workbook

    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.get("operation") != "read":
        raise ValueError("The read-xlsx skill only supports operation read.")
    files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
    if len(files) != 1 or not files[0]["name"].lower().endswith(".xlsx"):
        raise ValueError("Select exactly one XLSX file.")
    with zipfile.ZipFile(files[0]["path"]) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(item.file_size for item in entries) > 32 * 1024 * 1024:
            raise ValueError("The workbook expands beyond the supported limit.")
    with open(files[0]["path"], "rb") as source:
        workbook = load_workbook(source, read_only=True, data_only=False)
        sheets = []
        for sheet in workbook.worksheets[:5]:
            rows = [list(row) for row in sheet.iter_rows(max_row=1000, max_col=min(sheet.max_column or 1, 30), values_only=True)]
            sheets.append({"name": sheet.title, "rows": rows})
        workbook.close()
    return json.dumps({"sheets": sheets, "limits": "First 5 sheets, 1000 rows and 30 columns; formulas are not recalculated."}, ensure_ascii=False, default=str)


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, ImportError, zipfile.BadZipFile, json.JSONDecodeError) as error:
    emit(False, str(error) if isinstance(error, ValueError) else "Could not process the XLSX with the available tools.")
except Exception:
    emit(False, "Could not process the XLSX with the available tools.")
