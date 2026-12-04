import json
import os
import sys
from pathlib import Path


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": str(message)}, ensure_ascii=False))


def output_path(name):
    if not isinstance(name, str) or not name or len(name) > 120 or Path(name).name != name or any(c in name for c in "\\/\x00\r\n") or not name.lower().endswith(".docx"):
        raise ValueError("Choose a simple .docx filename.")
    return Path(os.environ["SKILL_OUTPUT_DIR"]) / name


def main():
    from docx import Document

    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.get("operation") != "create":
        raise ValueError("The create-docx skill only supports operation create.")
    text, title = request.get("text"), request.get("title", "")
    if not isinstance(text, str) or len(text) > 20000 or not isinstance(title, str) or len(title) > 200:
        raise ValueError("Provide a title up to 200 characters and text up to 20,000 characters.")
    target = output_path(request.get("filename", "document.docx"))
    document = Document()
    if title:
        document.add_heading(title, 0)
    for paragraph in text.splitlines() or [""]:
        document.add_paragraph(paragraph)
    document.save(target)
    return f"Created {target.name}."


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, ImportError, json.JSONDecodeError) as error:
    emit(False, str(error) if isinstance(error, ValueError) else "Could not process the DOCX with the available tools.")
except Exception:
    emit(False, "Could not process the DOCX with the available tools.")
