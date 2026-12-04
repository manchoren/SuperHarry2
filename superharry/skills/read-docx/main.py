import json
import os
import sys
import zipfile


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": str(message)}, ensure_ascii=False))


def main():
    from docx import Document

    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.get("operation") != "read":
        raise ValueError("The read-docx skill only supports operation read.")
    files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
    if len(files) != 1 or not files[0]["name"].lower().endswith(".docx"):
        raise ValueError("Select exactly one DOCX file.")
    with zipfile.ZipFile(files[0]["path"]) as archive:
        entries = archive.infolist()
        if len(entries) > 10000 or sum(item.file_size for item in entries) > 32 * 1024 * 1024:
            raise ValueError("The document expands beyond the supported limit.")
    document = Document(files[0]["path"])
    paragraphs = [paragraph.text for paragraph in document.paragraphs[:200]]
    tables = [[[cell.text for cell in row.cells[:30]] for row in table.rows[:100]] for table in document.tables[:20]]
    return json.dumps({"paragraphs": paragraphs, "tables": tables, "limits": "First 200 paragraphs and 20 tables."}, ensure_ascii=False)


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, ImportError, zipfile.BadZipFile, json.JSONDecodeError) as error:
    emit(False, str(error) if isinstance(error, ValueError) else "Could not process the DOCX with the available tools.")
except Exception:
    emit(False, "Could not process the DOCX with the available tools.")
