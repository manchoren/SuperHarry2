import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

from pypdf import PdfReader, PdfWriter
from reportlab.lib.pagesizes import letter
from reportlab.pdfgen import canvas


MODULE_PATH = Path(__file__).resolve().parents[1] / "superharry" / "skills" / "convert" / "main.py"
SPEC = importlib.util.spec_from_file_location("convert_main", MODULE_PATH)
convert_main = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(convert_main)


def synthetic_pdf(pages=1, text=True, encrypted=False):
    stream = io.BytesIO()
    writer = PdfWriter()
    for page_number in range(pages):
        page_stream = io.BytesIO()
        pdf = canvas.Canvas(page_stream, pagesize=letter)
        if text:
            pdf.drawString(72, 720, f"Synthetic text page {page_number + 1}")
        pdf.showPage()
        pdf.save()
        page_stream.seek(0)
        reader = PdfReader(page_stream)
        writer.add_page(reader.pages[0])
    if encrypted:
        writer.encrypt("synthetic-password")
    writer.write(stream)
    return stream.getvalue()


class ConvertPdfValidationTests(unittest.TestCase):
    def test_unsupported_operation_uses_stable_error_type(self):
        old_stdin = __import__("sys").stdin
        try:
            __import__("sys").stdin = io.StringIO(
                json.dumps({"operation": "unsupported-operation", "parameters": {}})
            )
            with self.assertRaises(convert_main.UnsupportedOperationError):
                convert_main.main()
        finally:
            __import__("sys").stdin = old_stdin

    def test_pdf_to_docx_options_accept_defaults_and_bounded_dpi(self):
        self.assertEqual(
            convert_main.pdf_output_name(
                {"operation": "pdf-to-docx", "parameters": {}}, "sample.pdf"
            ),
            "sample.docx",
        )
        self.assertEqual(
            convert_main.validate_pdf_parameters({"filename": "result.docx", "dpi": 150}),
            {"filename": "result.docx", "dpi": 150},
        )

    def test_pdf_to_docx_options_reject_unknown_range_type_and_filename(self):
        for parameters in (
            {"unknown": True},
            {"dpi": 71},
            {"dpi": 301},
            {"dpi": True},
            {"dpi": "150"},
            {"filename": "../result.docx"},
            {"filename": "result.pdf"},
        ):
            with self.subTest(parameters=parameters):
                with self.assertRaisesRegex(ValueError, "(Parameter|filename|DPI|contain)"):
                    convert_main.validate_pdf_parameters(parameters)

    def test_pdf_pages_are_classified_at_page_level_and_any_scan_selects_images(self):
        text = convert_main.classify_pdf_pages([{"text": "Editable text"}])
        mixed = convert_main.classify_pdf_pages([{"text": "Editable text"}, {"text": ""}])
        scanned = convert_main.classify_pdf_pages([{"text": ""}, {"text": ""}])
        self.assertEqual(text, {"pages": ["text"], "conversion": "text"})
        self.assertEqual(mixed, {"pages": ["text", "scanned"], "conversion": "images"})
        self.assertEqual(scanned, {"pages": ["scanned", "scanned"], "conversion": "images"})

    def test_synthetic_text_mixed_and_scanned_pdfs_classify_consistently(self):
        with tempfile.TemporaryDirectory() as directory:
            for name, pages, text in (
                ("text.pdf", 2, True),
                ("mixed.pdf", 2, True),
                ("scanned.pdf", 2, False),
            ):
                path = Path(directory) / name
                data = synthetic_pdf(pages=pages, text=text)
                path.write_bytes(data)
                if name == "mixed.pdf":
                    writer = PdfWriter()
                    for index, source_page in enumerate(PdfReader(io.BytesIO(data)).pages):
                        if index == 1:
                            blank_stream = io.BytesIO()
                            pdf = canvas.Canvas(blank_stream, pagesize=letter)
                            pdf.showPage()
                            pdf.save()
                            blank_stream.seek(0)
                            source_page = PdfReader(blank_stream).pages[0]
                        writer.add_page(source_page)
                    output = io.BytesIO()
                    writer.write(output)
                    path.write_bytes(output.getvalue())
                classification = convert_main.classify_pdf_file(path)
                if name == "text.pdf":
                    self.assertEqual(classification["conversion"], "text")
                else:
                    self.assertEqual(classification["conversion"], "images")

    def test_protected_pdf_is_mapped_without_password_handling(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "protected.pdf"
            path.write_bytes(synthetic_pdf(encrypted=True))
            error = convert_main.validate_pdf_input(path, "protected.pdf")
            self.assertEqual(error["code"], "protected_pdf")

    def test_corrupt_and_over_limit_pdfs_map_to_stable_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            corrupt = Path(directory) / "corrupt.pdf"
            corrupt.write_bytes(b"not a PDF")
            self.assertEqual(
                convert_main.validate_pdf_input(corrupt, "corrupt.pdf")["code"],
                "malformed_pdf",
            )
            oversized = Path(directory) / "oversized.pdf"
            oversized.write_bytes(b"%PDF-" + (b"x" * (4 * 1024 * 1024)))
            self.assertEqual(
                convert_main.validate_pdf_input(oversized, "oversized.pdf")["code"],
                "input_too_large",
            )


if __name__ == "__main__":
    unittest.main()
