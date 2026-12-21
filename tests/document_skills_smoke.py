"""Verify repository document skills inside the real isolated Docker worker."""
import base64
import json
import io
import os
import zipfile
from pathlib import Path

from docx import Document
from openpyxl import Workbook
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
        ("xlsx", {"operation": "create", "filename": "report.xlsx", "sheets": [{"name": "Data", "rows": [["Name", "Count"], ["Synthetic", 3], ["Formula", "=1+1"]]}]}, "report.xlsx"),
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
        if name == "xlsx":
            assert "=1+1" in read["output"], read
        assert not read.get("artifacts"), read
        unsupported = invoke(name, {"operation": "unsupported"})
        assert unsupported["status"] == "failed" and "Unsupported" in unsupported.get("message", ""), unsupported
        invalid = invoke(name, {"operation": "create", "filename": "../escape." + name, "text": "bad", "sheets": [{"name": "A", "rows": []}]})
        assert invalid["status"] == "failed" and not invalid.get("artifacts"), invalid
        if name == "xlsx":
            extra = invoke(name, {"operation": "create", "filename": "extra.xlsx", "sheets": [{"name": "Data", "rows": []}], "unexpected": "bad"})
            assert extra["status"] == "failed" and not extra.get("artifacts"), extra
    alias_cases = (
        ("create-pdf", "pdf", "read-pdf", "alias.pdf", {"operation": "create", "filename": "alias.pdf", "text": "Synthetic alias PDF content"}, "Synthetic alias PDF content"),
        ("create-docx", "docx", "read-docx", "alias.docx", {"operation": "create", "filename": "alias.docx", "title": "Alias title", "text": "Synthetic alias DOCX content"}, "Synthetic alias DOCX content"),
        ("create-xlsx", "xlsx", "read-xlsx", "alias.xlsx", {"operation": "create", "filename": "alias.xlsx", "sheets": [{"name": "Alias", "rows": [["Synthetic alias XLSX", 308]]}]}, "Synthetic alias XLSX"),
    )
    for create_alias, family, read_alias, filename, payload, expected in alias_cases:
        canonical_create, normalized_create, operation = normalize_document_skill_invocation(create_alias, json.dumps(payload))
        assert canonical_create == family and operation == "create"
        alias_created = invoke(canonical_create, json.loads(normalized_create))
        assert alias_created["status"] == "complete", alias_created
        alias_content = base64.b64decode(alias_created["artifacts"][0]["data"])
        canonical_read, normalized_read, operation = normalize_document_skill_invocation(read_alias, "{}")
        assert canonical_read == family and operation == "read"
        alias_read = invoke(canonical_read, json.loads(normalized_read), [(filename, alias_content)])
        assert alias_read["status"] == "complete" and expected in alias_read["output"], alias_read
        try:
            normalize_document_skill_invocation(
                read_alias,
                json.dumps({"operation": "create", "text": "Wrong alias operation"}),
            )
        except SkillInvocationRejection as rejection:
            assert rejection.payload["error_code"] == "alias_conflict"
        else:
            raise AssertionError(f"{read_alias} accepted a conflicting create operation")
        try:
            normalize_document_skill_invocation(
                create_alias,
                json.dumps({"operation": "read", "text": "Wrong create alias operation"}),
            )
        except SkillInvocationRejection as rejection:
            assert rejection.payload["error_code"] == "alias_conflict"
        else:
            raise AssertionError(f"{create_alias} accepted a conflicting read operation")

    local_source = r'''
import json
import os
import sys
from pathlib import Path

request = json.load(sys.stdin)
operation = request.get("operation")
if operation == "create":
    filename = request.get("filename", "synthetic.txt")
    target = Path(os.environ["SKILL_OUTPUT_DIR"]) / filename
    target.write_text(request.get("text", ""), encoding="utf-8")
    print(json.dumps({"ok": True, "message": "Created " + filename}))
elif operation == "read":
    files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
    if len(files) != 1:
        print(json.dumps({"ok": False, "message": "Select exactly one input."}))
    else:
        print(json.dumps({"ok": True, "message": Path(files[0]["path"]).read_text(encoding="utf-8")}))
else:
    print(json.dumps({"ok": False, "message": "Unsupported local operation."}))
'''
    local_payload = {"operation": "run", "files": {"main.py": local_source}, "entrypoint": "main.py", "input": json.dumps({"operation": "create", "filename": "synthetic.txt", "text": "Synthetic local two-operation skill"}), "dependencies": [], "wheels": {}, "output_protocol": "structured"}
    local_create = run_skill(local_payload, timeout=30, image=image)
    assert local_create["status"] == "complete", local_create
    assert [item["name"] for item in local_create["artifacts"]] == ["synthetic.txt"], local_create
    local_payload["input"] = json.dumps({"operation": "read"})
    local_payload["input_files"] = [{"id": 1, "name": "synthetic.txt", "data": base64.b64encode(b"Synthetic local two-operation skill").decode()}]
    local_payload["requires_file_inputs"] = True
    local_read = run_skill(local_payload, timeout=30, image=image)
    assert local_read["status"] == "complete", local_read
    assert "Synthetic local two-operation skill" in local_read["output"], local_read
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

    invalid_xlsx_payloads = (
        {"operation": "create", "filename": "too-many.xlsx", "sheets": [{"name": f"Sheet{i}", "rows": []} for i in range(6)]},
        {"operation": "create", "filename": "too-many-rows.xlsx", "sheets": [{"name": "Data", "rows": [["value"]] * 1001}]},
        {"operation": "create", "filename": "too-many-columns.xlsx", "sheets": [{"name": "Data", "rows": [["value"] * 31]}]},
    )
    for payload in invalid_xlsx_payloads:
        invalid_xlsx = invoke("xlsx", payload)
        assert invalid_xlsx["status"] == "failed" and not invalid_xlsx.get("artifacts"), invalid_xlsx

    oversized_workbook = io.BytesIO()
    workbook = Workbook()
    workbook.remove(workbook.active)
    for sheet_number in range(6):
        worksheet = workbook.create_sheet(title=f"Sheet{sheet_number + 1}")
        for row_number in range(1001):
            worksheet.append([f"row-{row_number}-col-{column_number}" for column_number in range(31)])
    workbook.save(oversized_workbook)
    limited_xlsx = invoke("xlsx", {"operation": "read"}, [("limited.xlsx", oversized_workbook.getvalue())])
    assert limited_xlsx["status"] == "complete", limited_xlsx
    assert "Sheet1" in limited_xlsx["output"]
    assert "Sheet6" not in limited_xlsx["output"]
    assert "row-1000-col-0" not in limited_xlsx["output"]
    assert "row-0-col-30" not in limited_xlsx["output"]
    print("Document skill Docker smoke passed")


if __name__ == "__main__":
    main()
