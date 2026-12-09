import base64
import json
import os
import subprocess
import threading
import time
import unittest
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from docx import Document
from django.contrib.auth import get_user_model
from django.test import TransactionTestCase, override_settings
from openpyxl import Workbook
from pptx import Presentation
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table
from reportlab.pdfgen import canvas

from scripts.skill_sandbox import run_skill
from scripts.skill_sandbox import container_name


@unittest.skipUnless(
    os.environ.get("OFFICE_CONVERTER_DOCKER_TEST") == "1",
    "Requires the isolated office converter test image",
)
class OfficeConversionDockerTests(unittest.TestCase):
    image = os.environ.get(
        "OFFICE_CONVERTER_TEST_IMAGE",
        "superharry-skill-converter-worker:local",
    )

    @staticmethod
    def office_file(suffix):
        stream = BytesIO()
        if suffix == ".docx":
            document = Document()
            document.add_heading("Synthetic conversion", 0)
            document.add_paragraph("Text that LibreOffice converts.")
            document.save(stream)
        elif suffix == ".xlsx":
            workbook = Workbook()
            workbook.active["A1"] = "Synthetic conversion"
            workbook.active["A2"] = "Text that LibreOffice converts."
            workbook.save(stream)
        elif suffix == ".pptx":
            presentation = Presentation()
            slide = presentation.slides.add_slide(presentation.slide_layouts[1])
            slide.shapes.title.text = "Synthetic conversion"
            slide.placeholders[1].text = "Text that LibreOffice converts."
            presentation.save(stream)
        elif suffix in {".odt", ".ods", ".odp"}:
            mimetype = {
                ".odt": "application/vnd.oasis.opendocument.text",
                ".ods": "application/vnd.oasis.opendocument.spreadsheet",
                ".odp": "application/vnd.oasis.opendocument.presentation",
            }[suffix]
            body = {
                ".odt": (
                    '<office:text><text:h text:outline-level="1">Synthetic conversion</text:h>'
                    "<text:p>Text that LibreOffice converts.</text:p></office:text>"
                ),
                ".ods": (
                    '<office:spreadsheet><table:table table:name="Sheet1">'
                    '<table:table-row><table:table-cell office:value-type="string">'
                    "<text:p>Synthetic conversion</text:p></table:table-cell></table:table-row>"
                    '<table:table-row><table:table-cell office:value-type="string">'
                    "<text:p>Text that LibreOffice converts.</text:p></table:table-cell></table:table-row>"
                    "</table:table></office:spreadsheet>"
                ),
                ".odp": (
                    '<office:presentation><draw:page draw:name="page1" draw:master-page-name="Default">'
                    '<draw:frame presentation:class="title" svg:x="1cm" svg:y="1cm" svg:width="20cm" svg:height="2cm">'
                    '<draw:text-box><text:p>Synthetic conversion</text:p></draw:text-box></draw:frame>'
                    '<draw:frame presentation:class="outline" svg:x="1cm" svg:y="4cm" svg:width="20cm" svg:height="10cm">'
                    '<draw:text-box><text:p>Text that LibreOffice converts.</text:p></draw:text-box></draw:frame>'
                    "</draw:page></office:presentation>"
                ),
            }[suffix]
            content = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<office:document-content xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
                'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
                'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
                'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
                'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0" '
                'xmlns:svg="urn:oasis:names:tc:opendocument:xmlns:svg-compatible:1.0" '
                'office:version="1.2"><office:automatic-styles/><office:body>'
                f"{body}</office:body></office:document-content>"
            )
            manifest = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" '
                'manifest:version="1.2"><manifest:file-entry manifest:full-path="/" '
                f'manifest:media-type="{mimetype}"/><manifest:file-entry manifest:full-path="content.xml" '
                'manifest:media-type="text/xml"/></manifest:manifest>'
            )
            with zipfile.ZipFile(stream, "w") as archive:
                archive.writestr("mimetype", mimetype, compress_type=zipfile.ZIP_STORED)
                archive.writestr("content.xml", content)
                archive.writestr("META-INF/manifest.xml", manifest)
        else:
            raise AssertionError(f"Unhandled fixture suffix {suffix}")
        return stream.getvalue()

    def invoke(
        self,
        request,
        name="selected.docx",
        data=None,
        *,
        job_id=None,
        timeout=120,
        cancelled=None,
        output_max_bytes=2 * 1024 * 1024,
    ):
        if data is None:
            data = self.office_file(".docx")
        payload = {
            "runtime": "office-converter",
            "operation": "run",
            "input": json.dumps(request),
            "input_files": [{
                "id": 1,
                "name": name,
                "data": base64.b64encode(data).decode("ascii"),
            }],
            "requires_file_inputs": True,
            "output_protocol": "structured",
            "output_max_count": 1,
            "output_max_bytes": output_max_bytes,
        }
        return run_skill(
            payload,
            timeout=timeout,
            job_id=job_id,
            image=self.image,
            cancelled=cancelled,
        )

    def test_converts_a_synthetic_docx_with_real_libreoffice(self):
        outcome = self.invoke({
            "operation": "office-to-pdf",
            "parameters": {"filename": "converted.pdf"},
        })

        self.assertEqual(outcome["status"], "complete", outcome)
        self.assertEqual([item["name"] for item in outcome["artifacts"]], ["converted.pdf"])
        content = base64.b64decode(outcome["artifacts"][0]["data"])
        self.assertTrue(content.startswith(b"%PDF-"))
        self.assertIn("Text that LibreOffice converts.", "".join(
            page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages
        ))

    def test_image_only_docx_round_trip_preserves_page_images(self):
        source = Document()
        first = BytesIO()
        second = BytesIO()
        from PIL import Image
        Image.new("RGB", (120, 80), "white").save(first, "PNG")
        Image.new("RGB", (120, 80), "black").save(second, "PNG")
        source.add_picture(first)
        source.add_page_break()
        source.add_picture(second)
        stream = BytesIO()
        source.save(stream)

        outcome = self.invoke(
            {"operation": "office-to-pdf", "parameters": {"filename": "round-trip.pdf"}},
            name="images.docx",
            data=stream.getvalue(),
        )

        self.assertEqual(outcome["status"], "complete", outcome)
        pdf = PdfReader(BytesIO(base64.b64decode(outcome["artifacts"][0]["data"])))
        self.assertEqual(len(pdf.pages), 2)

    def test_converts_a_synthetic_text_pdf_to_downloadable_docx(self):
        source = BytesIO()
        styles = getSampleStyleSheet()
        pdf = SimpleDocTemplate(source)
        table = Table(
            [["Synthetic heading", "Synthetic value"], ["Synthetic row", "Synthetic table data"]],
            style=[
                ("BACKGROUND", (0, 0), (-1, 0), colors.lightgrey),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.black),
            ],
        )
        pdf.build([
            Paragraph("Synthetic first page heading", styles["Heading1"]),
            Paragraph("Synthetic first page paragraph", styles["BodyText"]),
            table,
            Paragraph("Synthetic second page heading", styles["Heading1"]),
            Paragraph("Synthetic second page paragraph", styles["BodyText"]),
        ])

        outcome = self.invoke(
            {
                "operation": "pdf-to-docx",
                "parameters": {"filename": "converted.docx", "dpi": 150},
            },
            name="selected.pdf",
            data=source.getvalue(),
        )

        self.assertEqual(outcome["status"], "complete", outcome)
        self.assertEqual([item["name"] for item in outcome["artifacts"]], ["converted.docx"])
        content = base64.b64decode(outcome["artifacts"][0]["data"])
        document = Document(BytesIO(content))
        text = "\n".join(paragraph.text for paragraph in document.paragraphs)
        table_text = "\n".join(
            cell.text
            for table in document.tables
            for row in table.rows
            for cell in row.cells
        )
        self.assertIn("Synthetic first page", text)
        self.assertIn("Synthetic second page", text)
        self.assertIn("Synthetic table data", table_text)

    def test_rejects_corrupt_pdf_with_sanitized_error(self):
        outcome = self.invoke(
            {
                "operation": "pdf-to-docx",
                "parameters": {"dpi": 150},
            },
            name="corrupt.pdf",
            data=b"not a PDF",
        )
        self.assertEqual(outcome["status"], "failed", outcome)
        self.assertEqual(outcome["reason"], "skill_reported_error")
        self.assertIn("malformed or unsupported", outcome["message"])
        self.assertEqual(outcome.get("artifacts", []), [])

    def test_protected_pdf_error_code_survives_the_isolated_worker_boundary(self):
        source = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.encrypt("synthetic-password")
        writer.write(source)

        outcome = self.invoke(
            {"operation": "pdf-to-docx", "parameters": {"filename": "protected.docx"}},
            name="private-source.pdf",
            data=source.getvalue(),
        )

        self.assertEqual(outcome["status"], "failed", outcome)
        self.assertEqual(outcome.get("error_code"), "protected_pdf", outcome)
        self.assertIn(
            "Create an unprotected copy in a trusted local application",
            outcome.get("message", ""),
        )
        self.assertNotIn("synthetic-password", json.dumps(outcome))
        self.assertNotIn("private-source.pdf", json.dumps(outcome))

    def test_converts_an_all_scanned_pdf_to_page_images(self):
        source = BytesIO()
        pdf = canvas.Canvas(source)
        pdf.drawString(72, 720, "")
        pdf.showPage()
        pdf.drawString(72, 720, "")
        pdf.showPage()
        pdf.save()
        original = source.getvalue()

        outcome = self.invoke(
            {
                "operation": "pdf-to-docx",
                "parameters": {"filename": "scanned.docx", "dpi": 72},
            },
            name="scanned.pdf",
            data=original,
        )

        self.assertEqual(outcome["status"], "complete", outcome)
        content = base64.b64decode(outcome["artifacts"][0]["data"])
        document = Document(BytesIO(content))
        self.assertEqual(len(document.inline_shapes), 2)
        self.assertEqual(original, source.getvalue())

    def test_mixed_pdf_renders_every_page_in_source_order(self):
        source = BytesIO()
        pdf = canvas.Canvas(source)
        pdf.drawString(72, 720, "Selectable text page")
        pdf.showPage()
        pdf.showPage()
        pdf.save()

        outcome = self.invoke(
            {
                "operation": "pdf-to-docx",
                "parameters": {"filename": "mixed.docx", "dpi": 72},
            },
            name="mixed.pdf",
            data=source.getvalue(),
        )

        self.assertEqual(outcome["status"], "complete", outcome)
        content = base64.b64decode(outcome["artifacts"][0]["data"])
        document = Document(BytesIO(content))
        self.assertEqual(len(document.inline_shapes), 2)

    def test_converts_every_supported_office_format_and_preserves_content(self):
        for suffix in (".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"):
            with self.subTest(suffix=suffix):
                outcome = self.invoke(
                    {"operation": "office-to-pdf"},
                    name=f"selected{suffix}",
                    data=self.office_file(suffix),
                )
                self.assertEqual(outcome["status"], "complete", outcome)
                artifact = outcome["artifacts"][0]
                self.assertEqual(artifact["name"], "selected.pdf")
                content = base64.b64decode(artifact["data"])
                text = "".join(page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages)
                self.assertIn("Text that LibreOffice converts.", text)

    def test_rejects_unsupported_malformed_encrypted_and_overexpanded_inputs(self):
        unsupported = self.invoke(
            {"operation": "office-to-pdf"},
            name="selected.pdf",
            data=b"%PDF-1.7 synthetic",
        )
        self.assertEqual(unsupported["status"], "failed", unsupported)
        self.assertIn("DOCX, XLSX, PPTX, ODT, ODS, or ODP", unsupported["message"])

        malformed = self.invoke(
            {"operation": "office-to-pdf"},
            name="broken.docx",
            data=b"not an office archive",
        )
        self.assertEqual(malformed["status"], "failed", malformed)
        self.assertIn("could not be converted", malformed["message"].lower())

        encrypted = bytearray(self.office_file(".docx"))
        local = encrypted.find(b"PK\x03\x04")
        central = encrypted.find(b"PK\x01\x02")
        self.assertNotEqual(local, -1)
        self.assertNotEqual(central, -1)
        encrypted[local + 6] |= 1
        encrypted[central + 8] |= 1
        protected = self.invoke(
            {"operation": "office-to-pdf"},
            name="protected.docx",
            data=bytes(encrypted),
        )
        self.assertEqual(protected["status"], "failed", protected)
        self.assertIn("Encrypted office files", protected["message"])

        cfb = self.invoke(
            {"operation": "office-to-pdf"},
            name="protected.docx",
            data=b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 128,
        )
        self.assertEqual(cfb["status"], "failed", cfb)
        self.assertIn("Encrypted office files", cfb["message"])

        odf = BytesIO()
        with zipfile.ZipFile(odf, "w") as files:
            files.writestr("mimetype", "application/vnd.oasis.opendocument.text")
            files.writestr(
                "META-INF/manifest.xml",
                '<manifest:encryption-data xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0"/>',
            )
            files.writestr("content.xml", "<office:document-content/>")
        encrypted_odf = self.invoke(
            {"operation": "office-to-pdf"},
            name="protected.odt",
            data=odf.getvalue(),
        )
        self.assertEqual(encrypted_odf["status"], "failed", encrypted_odf)
        self.assertIn("Encrypted office files", encrypted_odf["message"])

        archive = BytesIO()
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as files:
            files.writestr("content.xml", b"0" * (33 * 1024 * 1024))
        expanded = self.invoke(
            {"operation": "office-to-pdf"},
            name="expanded.odt",
            data=archive.getvalue(),
        )
        self.assertEqual(expanded["status"], "failed", expanded)
        self.assertIn("32 MiB", expanded["message"])

    def test_rejects_unbounded_input_and_agent_supplied_schema_extensions(self):
        oversized = self.invoke(
            {"operation": "office-to-pdf"},
            name="too-large.docx",
            data=b"0" * (4 * 1024 * 1024 + 1),
        )
        self.assertEqual(oversized["status"], "failed", oversized)
        self.assertEqual(oversized["reason"], "input_limit_exceeded")
        self.assertIn("4 MiB", oversized["message"])

        extended = self.invoke({
            "operation": "office-to-pdf",
            "parameters": {"filename": "custom.pdf"},
            "code": "import os",
        })
        self.assertEqual(extended["status"], "failed", extended)
        self.assertIn("JSON operation", extended["message"])

        null_parameters = self.invoke({
            "operation": "office-to-pdf",
            "parameters": None,
        })
        self.assertEqual(null_parameters["status"], "failed", null_parameters)
        self.assertIn("only filename", null_parameters["message"])

    def test_image_pins_converter_imports_and_preserves_notices(self):
        packages = subprocess.check_output(
            [
                "docker", "run", "--rm", "--network=none",
                "--entrypoint", "/bin/sh", self.image, "-ec",
                "dpkg-query -W -f='${Package} ${Version}\\n' "
                "libreoffice-common libreoffice-core-nogui libreoffice-writer-nogui "
                "libreoffice-calc-nogui libreoffice-impress-nogui; "
                "/opt/venv/bin/python -c 'import pypdf; print(\"pypdf \" + pypdf.__version__)'; "
                "/opt/venv/bin/python -c 'from importlib.metadata import version; print(\"pdf2docx \" + version(\"pdf2docx\"))'; "
                "/opt/venv/bin/python -c 'import fitz; print(\"PyMuPDF \" + fitz.VersionBind)'; "
                "test -s /opt/converter/notices/LIBREOFFICE-COPYRIGHT; "
                "test -s /opt/converter/notices/MPL-2.0.txt; "
                "test -s /opt/converter/notices/Apache-2.0.txt; "
                "test -s /opt/converter/notices/PDF2DOCX-LICENSE.txt; "
                "test -s /opt/converter/notices/PYMUPDF-LICENSE.txt; "
                "test -s /opt/converter/notices/NOTICE.txt",
            ],
            text=True,
            timeout=30,
        )
        self.assertIn("libreoffice-common 4:26.8.3.1-3", packages)
        self.assertIn("libreoffice-core-nogui 4:26.8.3.1-3+b3", packages)
        self.assertIn("libreoffice-writer-nogui 4:26.8.3.1-3+b3", packages)
        self.assertIn("libreoffice-calc-nogui 4:26.8.3.1-3+b3", packages)
        self.assertIn("libreoffice-impress-nogui 4:26.8.3.1-3+b3", packages)
        self.assertIn("pypdf 7.2.0", packages)
        self.assertIn("pdf2docx 0.5.8", packages)
        self.assertIn("PyMuPDF 1.26.0", packages)

    def test_real_container_denies_network_and_secrets_with_bounded_resources(self):
        identifier = uuid4()
        result = []
        stream = BytesIO()
        document = Document()
        document.add_paragraph("Isolation page 1")
        for page in range(2, 51):
            document.add_page_break()
            document.add_paragraph(f"Isolation page {page}")
        document.save(stream)

        def convert():
            result.append(self.invoke(
                {"operation": "office-to-pdf"},
                job_id=identifier,
                data=stream.getvalue(),
            ))

        worker = threading.Thread(target=convert)
        worker.start()
        name = container_name(identifier)
        inspection = None
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                inspection = json.loads(subprocess.check_output(
                    ["docker", "inspect", name],
                    stderr=subprocess.DEVNULL,
                    text=True,
                    timeout=15,
                ))[0]
                break
            except subprocess.CalledProcessError:
                time.sleep(.05)
        self.assertIsNotNone(inspection, "converter container was not observable")
        host = inspection["HostConfig"]
        self.assertEqual(host["NetworkMode"], "none")
        self.assertEqual(host["IpcMode"], "none")
        self.assertTrue(host["ReadonlyRootfs"])
        self.assertEqual(host["Memory"], 512 * 1024 * 1024)
        self.assertEqual(host["MemorySwap"], 512 * 1024 * 1024)
        self.assertEqual(host["NanoCpus"], 1_000_000_000)
        self.assertEqual(host["PidsLimit"], 64)
        self.assertIn("ALL", host["CapDrop"])
        self.assertIn("no-new-privileges", host["SecurityOpt"])
        self.assertFalse(host["Binds"])
        self.assertIn("/work", host["Tmpfs"])
        self.assertIn("/tmp", host["Tmpfs"])
        environment = "\n".join(inspection["Config"]["Env"] or ())
        for forbidden in ("DJANGO_", "OMNIROUTE_", "SKILL_SPOOL", "SECRET", "TOKEN"):
            self.assertNotIn(forbidden, environment)
        no_socket = subprocess.run(
            [
                "docker", "exec", name, "/bin/sh", "-ec",
                "test ! -e /var/run/docker.sock; test ! -e /app/db.sqlite3; "
                "test -z \"$(find /data -mindepth 1 -maxdepth 1 -print -quit)\"",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        self.assertEqual(no_socket.returncode, 0)
        network = subprocess.run(
            [
                "docker", "exec", name, "/opt/venv/bin/python", "-c",
                "import socket; socket.create_connection(('192.0.2.1', 443), 0.5)",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
        )
        self.assertNotEqual(network.returncode, 0)
        worker.join(timeout=150)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result[0]["status"], "complete", result)
        remaining = subprocess.check_output(
            ["docker", "ps", "-a", "--format", "{{.Names}}"],
            text=True,
            timeout=15,
        ).splitlines()
        self.assertNotIn(name, remaining)

    def test_real_container_cleans_up_after_failure_timeout_and_cancellation(self):
        cases = []
        failure_id = uuid4()
        failure = self.invoke(
            {"operation": "office-to-pdf"},
            name="broken.docx",
            data=b"not an office archive",
            job_id=failure_id,
        )
        cases.append((failure_id, failure))

        timeout_id = uuid4()
        timeout = self.invoke(
            {"operation": "office-to-pdf"},
            job_id=timeout_id,
            timeout=2,
        )
        cases.append((timeout_id, timeout))

        cancellation_id = uuid4()
        cancelled = threading.Event()
        cancellation_result = []

        def cancellable_conversion():
            cancellation_result.append(self.invoke(
                {"operation": "office-to-pdf"},
                job_id=cancellation_id,
                cancelled=cancelled,
            ))

        worker = threading.Thread(target=cancellable_conversion)
        worker.start()
        deadline = time.monotonic() + 15
        running = False
        while worker.is_alive() and time.monotonic() < deadline:
            running = subprocess.run(
                ["docker", "inspect", container_name(cancellation_id)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
            ).returncode == 0
            if running:
                break
            time.sleep(.05)
        self.assertTrue(running, "cancellable converter container was not observed")
        cancelled.set()
        worker.join(timeout=30)
        self.assertFalse(worker.is_alive())
        cases.append((cancellation_id, cancellation_result[0]))

        self.assertEqual(cases[0][1]["status"], "failed")
        self.assertEqual(cases[1][1]["status"], "timeout")
        self.assertEqual(cases[2][1]["reason"], "interrupted")
        remaining = set(subprocess.check_output(
            ["docker", "ps", "-a", "--format", "{{.Names}}"],
            text=True,
            timeout=15,
        ).splitlines())
        for identifier, _ in cases:
            self.assertNotIn(container_name(identifier), remaining)

    def test_rejects_pdf_over_the_page_limit(self):
        stream = BytesIO()
        document = Document()
        document.add_paragraph("Page 1")
        for page in range(2, 202):
            document.add_page_break()
            document.add_paragraph(f"Page {page}")
        document.save(stream)

        outcome = self.invoke(
            {"operation": "office-to-pdf"},
            data=stream.getvalue(),
        )
        self.assertEqual(outcome["status"], "failed", outcome)
        self.assertIn("200-page limit", outcome["message"])

    def test_rejects_pdf_over_the_output_byte_limit(self):
        outcome = self.invoke(
            {"operation": "office-to-pdf"},
            output_max_bytes=10 * 1024,
        )
        self.assertEqual(outcome["status"], "failed", outcome)
        self.assertEqual(outcome["reason"], "output_limit_or_invalid")
        self.assertNotIn("artifacts", outcome)


@unittest.skipUnless(
    os.environ.get("OFFICE_CONVERTER_DOCKER_TEST") == "1",
    "Requires the isolated office converter test image",
)
class OfficeConversionPublicDockerTests(TransactionTestCase):
    serialized_rollback = True

    def test_public_chat_skill_path_converts_every_office_format_for_its_owner(self):
        from scripts.run_skill_jobs import process_queue
        from superharry.models import ChatInput, Conversation, Message, SkillArtifact, SkillRun

        invocation = [None]

        class Gateway(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": [
                    {"id": "test/converter", "capabilities": {
                        "supportsThinking": False, "thinking": False,
                    }},
                ]}).encode())

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if any(message.get("role") == "assistant" and message.get("tool_calls")
                       for message in payload["messages"]):
                    event = {"choices": [{"delta": {"content": "Conversion complete."}}]}
                else:
                    event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
                        "name": "invoke_skill",
                        "arguments": json.dumps(invocation[0]),
                    }}]}}]}
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                self.wfile.write(
                    b"data: " + json.dumps(event).encode("utf-8") + b"\n\ndata: [DONE]\n\n"
                )

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server_thread.join)
        self.addCleanup(server.shutdown)

        owner = get_user_model().objects.create_user(username="office-public-owner")
        other = get_user_model().objects.create_user(username="office-public-other")
        self.client.force_login(owner)
        image = os.environ.get(
            "OFFICE_CONVERTER_TEST_IMAGE",
            "superharry-skill-converter-worker:local",
        )
        requested_suffix = os.environ.get("OFFICE_CONVERTER_PUBLIC_SUFFIX")
        suffixes = (requested_suffix,) if requested_suffix else (
            ".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp",
        )
        fixtures = OfficeConversionDockerTests()

        with TemporaryDirectory() as directory, override_settings(
            SKILL_SPOOL=directory,
            OMNIROUTE_URL=f"http://127.0.0.1:{server.server_port}",
            OMNIROUTE_API_KEY="synthetic",
            CHAT_MODEL="test/converter",
            SKILL_INTERACTIVE_WAIT_SECONDS=45,
        ):
            stop = threading.Event()
            errors = []

            def pump():
                try:
                    while not stop.is_set():
                        process_queue(Path(directory), converter_image=image)
                        stop.wait(.1)
                except Exception as error:
                    errors.append(error)

            worker = threading.Thread(target=pump, daemon=True)
            worker.start()
            try:
                for suffix in suffixes:
                    with self.subTest(suffix=suffix):
                        conversation = Conversation.objects.create(owner=owner, title=f"Convert {suffix}")
                        prompt = Message.objects.create(
                            conversation=conversation,
                            role="user",
                            content="Earlier attachment",
                        )
                        original = fixtures.office_file(suffix)
                        selected = ChatInput.objects.create(
                            owner=owner,
                            message=prompt,
                            name=f"selected{suffix}",
                            media_type="application/octet-stream",
                            payload=original,
                        )
                        invocation[0] = {
                            "name": "convert",
                            "input": json.dumps({"operation": "office-to-pdf"}),
                            "input_ids": [selected.pk],
                        }
                        response = self.client.post(
                            f"/chat/{conversation.pk}/send/",
                            {"message": f"Convert selected{suffix} to PDF"},
                        )
                        body = "".join(
                            json.loads(chunk).get("text", "")
                            for chunk in response.streaming_content
                        )
                        self.assertIn("Conversion complete.", body)
                        run = SkillRun.objects.get(
                            owner=owner,
                            skill_name="convert",
                            reply__conversation=conversation,
                        )
                        deadline = time.monotonic() + 30
                        artifact = SkillArtifact.objects.filter(run=run).first()
                        while artifact is None and time.monotonic() < deadline:
                            self.client.get(f"/skill-runs/{run.job_id}/artifacts/")
                            time.sleep(.1)
                            artifact = SkillArtifact.objects.filter(run=run).first()
                        spool_files = [
                            (path.name, path.read_text(encoding="utf-8")[:1000])
                            for path in Path(directory).glob(f"{run.job_id}.*")
                            if path.is_file()
                        ]
                        self.assertIsNotNone(artifact, (errors, spool_files))
                        pdf = self.client.get(f"/skill-artifacts/{artifact.pk}/download/").content
                        self.assertTrue(pdf.startswith(b"%PDF-"))
                        text = "".join(
                            page.extract_text() or "" for page in PdfReader(BytesIO(pdf)).pages
                        )
                        self.assertIn("Text that LibreOffice converts.", text)
                        selected.refresh_from_db()
                        self.assertEqual(bytes(selected.payload), original)
                        other_client = self.client_class()
                        other_client.force_login(other)
                        self.assertEqual(
                            other_client.get(f"/skill-artifacts/{artifact.pk}/download/").status_code,
                            404,
                        )
                self.assertFalse(errors)
            finally:
                stop.set()
                worker.join(timeout=30)
                self.assertFalse(worker.is_alive())
