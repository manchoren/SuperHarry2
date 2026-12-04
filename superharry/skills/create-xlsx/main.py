import json
import os
import sys
from pathlib import Path


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": str(message)}, ensure_ascii=False))


def output_path(name):
    if not isinstance(name, str) or not name or len(name) > 120 or Path(name).name != name or any(c in name for c in "\\/\x00\r\n") or not name.lower().endswith(".xlsx"):
        raise ValueError("Choose a simple .xlsx filename.")
    return Path(os.environ["SKILL_OUTPUT_DIR"]) / name


def main():
    from openpyxl import Workbook

    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.get("operation") != "create":
        raise ValueError("The create-xlsx skill only supports operation create.")
    sheets = request.get("sheets")
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= 5:
        raise ValueError("Provide between one and five sheets.")
    workbook = Workbook()
    workbook.remove(workbook.active)
    names = set()
    for sheet in sheets:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("name"), str) or not isinstance(sheet.get("rows"), list) or len(sheet["rows"]) > 1000:
            raise ValueError("Provide sheet names and at most 1,000 rows per sheet.")
        if not 1 <= len(sheet["name"]) <= 31 or any(char in sheet["name"] for char in r'\/*?:[]') or sheet["name"].casefold() in names:
            raise ValueError("Sheet names must be unique, valid and at most 31 characters.")
        names.add(sheet["name"].casefold())
        worksheet = workbook.create_sheet(title=sheet["name"])
        for row in sheet["rows"]:
            if not isinstance(row, list) or len(row) > 30 or any(not isinstance(value, (str, int, float, bool, type(None))) for value in row):
                raise ValueError("Rows may contain up to 30 scalar values.")
            worksheet.append(row)
    target = output_path(request.get("filename", "workbook.xlsx"))
    workbook.save(target)
    return f"Created {target.name}. Formulas, if present, are not recalculated."


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, ImportError, json.JSONDecodeError) as error:
    emit(False, str(error) if isinstance(error, ValueError) else "Could not process the XLSX with the available tools.")
except Exception:
    emit(False, "Could not process the XLSX with the available tools.")
