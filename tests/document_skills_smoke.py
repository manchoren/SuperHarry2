"""Verify repository document skills inside the real isolated Docker worker."""
import base64
import json
import io
import os
import zipfile
from pathlib import Path

from docx import Document
from reportlab.pdfgen import canvas

from scripts.skill_sandbox import run_skill


image = os.environ.get("SKILL_TEST_IMAGE", "superharry-docs-test:local")
root = Path(__file__).resolve().parent.parent / "superharry" / "skills"
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "superharry.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "document-skills-docker-smoke")

import django

django.setup()

from superharry.chat_turns import (
    SkillInvocationRejection,
    normalize_document_skill_invocation,
    validate_action_document_skill,
)


def invoke(name, request, files=()):
    source = (root / name / "main.py").read_text(encoding="utf-8")
    payload = {"operation": "run", "files": {"main.py": source}, "entrypoint": "main.py", "input": json.dumps(request),
               "dependencies": [], "wheels": {}, "output_protocol": "structured"}
    if files:
        payload["input_files"] = [{"id": index + 1, "name": filename, "data": base64.b64encode(content).decode()} for index, (filename, content) in enumerate(files)]
        payload["requires_file_inputs"] = True
    return run_skill(payload, timeout=30, image=image)


def main():
    cases = [
        ("pdf", {"operation": "create", "filename": "report.pdf", "text": "Synthetic información, año"}, "report.pdf"),
        ("docx", {"operation": "create", "filename": "report.docx", "title": "Synthetic title", "text": "Synthetic document content"}, "report.docx"),
        ("xlsx", {"operation": "create", "filename": "report.xlsx", "sheets": [{"name": "Data", "rows": [["Name", "Count"], ["Synthetic", 3]]}]}, "report.xlsx"),
    ]
    for name, request, filename in cases:
        created = invoke(name, request)
        assert created["status"] == "complete", (name, created)
        assert [item["name"] for item in created["artifacts"]] == [filename], created
        content = base64.b64decode(created["artifacts"][0]["data"])
        read = invoke(name, {"operation": "read"}, [(filename, content)])
        assert read["status"] == "complete" and "Synthetic" in read["output"], (name, read)
        if name == "pdf":
            assert "información, año" in read["output"], read
        assert not read.get("artifacts"), read
        unsupported = invoke(name, {"operation": "unsupported"})
        assert unsupported["status"] == "failed" and "Unsupported" in unsupported.get("message", ""), unsupported
        invalid = invoke(name, {"operation": "create", "filename": "../escape." + name, "text": "bad", "sheets": [{"name": "A", "rows": []}]})
        assert invalid["status"] == "failed" and not invalid.get("artifacts"), invalid
    canonical_create, normalized_create, operation = normalize_document_skill_invocation(
        "create-docx",
        json.dumps({"filename": "alias.docx", "title": "Alias title", "text": "Alias synthetic DOCX content"}),
    )
    assert canonical_create == "docx" and operation == "create"
    assert validate_action_document_skill(canonical_create, normalized_create) == "create"
    alias_created = invoke(canonical_create, json.loads(normalized_create))
    assert alias_created["status"] == "complete", alias_created
    alias_content = base64.b64decode(alias_created["artifacts"][0]["data"])
    canonical_read, normalized_read, operation = normalize_document_skill_invocation("read-docx", "{}")
    assert canonical_read == "docx" and operation == "read"
    alias_read = invoke(canonical_read, json.loads(normalized_read), [("alias.docx", alias_content)])
    assert alias_read["status"] == "complete" and "Alias synthetic DOCX content" in alias_read["output"], alias_read
    try:
        normalize_document_skill_invocation(
            "read-docx",
            json.dumps({"operation": "create", "text": "Wrong alias operation"}),
        )
    except SkillInvocationRejection as rejection:
        assert rejection.payload["error_code"] == "alias_conflict"
    else:
        raise AssertionError("DOCX read alias accepted a conflicting create operation")
    oversized_archive = io.BytesIO()
    with zipfile.ZipFile(oversized_archive, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("large.xml", b"0" * (33 * 1024 * 1024))
    for name in ("docx", "xlsx"):
        result = invoke(name, {"operation": "read"}, [(f"large.{name}", oversized_archive.getvalue())])
        assert result["status"] == "failed" and "expands beyond" in result.get("message", ""), result
    limited_docx = io.BytesIO()
    document = Document()
    for index in range(205):
        document.add_paragraph(f"Paragraph {index + 1}")
    for index in range(21):
        table = document.add_table(rows=1, cols=1)
        table.cell(0, 0).text = f"Table {index + 1}"
    document.save(limited_docx)
    limited = invoke("docx", {"operation": "read"}, [("limited.docx", limited_docx.getvalue())])
    assert limited["status"] == "complete", limited
    extracted = json.loads(limited["output"])
    assert len(extracted["paragraphs"]) == 200, extracted
    assert len(extracted["tables"]) == 20, extracted
    assert "Paragraph 200" in extracted["paragraphs"], extracted
    assert "Paragraph 201" not in extracted["paragraphs"], extracted
    invalid_docx = invoke("docx", {"operation": "create", "filename": "../escape.docx", "title": "T", "text": "Bad"})
    assert invalid_docx["status"] == "failed" and not invalid_docx.get("artifacts"), invalid_docx
    invalid_title = invoke("docx", {"operation": "create", "filename": "bad.docx", "title": "T" * 201, "text": "Bad"})
    assert invalid_title["status"] == "failed" and not invalid_title.get("artifacts"), invalid_title
    invalid_text = invoke("docx", {"operation": "create", "filename": "bad.docx", "title": "T", "text": "x" * 20001})
    assert invalid_text["status"] == "failed" and not invalid_text.get("artifacts"), invalid_text
    thirty_one_pages = io.BytesIO()
    document = canvas.Canvas(thirty_one_pages)
    for page_number in range(1, 32):
        document.drawString(72, 720, f"Synthetic page {page_number}")
        document.showPage()
    document.save()
    limited = invoke("pdf", {"operation": "read"}, [("limit.pdf", thirty_one_pages.getvalue())])
    assert limited["status"] == "complete", limited
    assert "Synthetic page 30" in limited["output"], limited
    assert "Synthetic page 31" not in limited["output"], limited
    print("Document skill Docker smoke passed")


if __name__ == "__main__":
    main()
