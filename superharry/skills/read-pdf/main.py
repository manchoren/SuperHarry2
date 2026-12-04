import json
import os
import sys
from pathlib import Path


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": str(message)}, ensure_ascii=False))


def main():
    from pypdf import PdfReader

    request = json.load(sys.stdin)
    if not isinstance(request, dict) or request.get("operation") != "read":
        raise ValueError("The read-pdf skill only supports operation read.")
    files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
    if len(files) != 1 or not files[0]["name"].lower().endswith(".pdf"):
        raise ValueError("Select exactly one PDF file.")
    reader = PdfReader(files[0]["path"])
    if reader.is_encrypted:
        raise ValueError("Encrypted PDFs are not supported.")
    parts = [(page.extract_text() or "") for page in reader.pages[:30]]
    text = "\n".join(parts)
    if not text.strip():
        return "No extractable text was found. Scanned PDFs require OCR, which this skill does not provide."
    return f"Extracted text from up to 30 pages (document has {len(reader.pages)} pages):\n{text}"


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, ImportError, json.JSONDecodeError) as error:
    emit(False, str(error) if isinstance(error, ValueError) else "Could not process the PDF with the available tools.")
except Exception:
    emit(False, "Could not process the PDF with the available tools.")
