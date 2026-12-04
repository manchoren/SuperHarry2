import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


SUPPORTED_SUFFIXES = frozenset({".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"})
MAX_EXPANDED_BYTES = 32 * 1024 * 1024
MAX_ARCHIVE_ENTRIES = 10_000
MAX_OUTPUT_PAGES = 200
MAX_PDF_INPUT_BYTES = 4 * 1024 * 1024
DEFAULT_PDF_DPI = 150
MIN_PDF_DPI = 72
MAX_PDF_DPI = 300


def emit(ok, message, error_code=None):
    result = {"ok": ok, "message": message}
    if error_code:
        result["error_code"] = error_code
    print(json.dumps(result, ensure_ascii=False))


def validate_pdf_parameters(parameters):
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise ValueError("PDF-to-DOCX parameters must be a JSON object.")
    unknown = set(parameters) - {"filename", "dpi"}
    if unknown:
        raise ValueError("Parameters may contain only filename and dpi.")
    dpi = parameters.get("dpi", DEFAULT_PDF_DPI)
    if isinstance(dpi, bool) or not isinstance(dpi, int):
        raise ValueError("DPI must be an integer.")
    if not MIN_PDF_DPI <= dpi <= MAX_PDF_DPI:
        raise ValueError("DPI must be between 72 and 300.")
    filename = parameters.get("filename")
    if filename is not None:
        if (
            not isinstance(filename, str)
            or not 1 <= len(filename) <= 120
            or Path(filename).name != filename
            or any(char in filename for char in "\\/\x00\r\n")
            or not filename.lower().endswith(".docx")
        ):
            raise ValueError("Choose a simple filename ending in .docx and at most 120 characters.")
    return {"filename": filename or None, "dpi": dpi}


def pdf_output_name(request, source_name):
    parameters = validate_pdf_parameters(request.get("parameters"))
    return parameters["filename"] or Path(source_name).stem + ".docx"


def classify_pdf_pages(page_details):
    pages = [
        "scanned" if not isinstance(page.get("text"), str) or not page["text"].strip() else "text"
        for page in page_details
    ]
    return {
        "pages": pages,
        "conversion": "images" if "scanned" in pages else "text",
    }


def classify_pdf_file(path):
    from pypdf import PdfReader
    reader = PdfReader(str(path), strict=True)
    if reader.is_encrypted:
        raise ValueError("The PDF is protected.")
    details = []
    for page in reader.pages:
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        details.append({"text": text})
    return classify_pdf_pages(details)


def validate_pdf_input(path, source_name):
    if path.stat().st_size > MAX_PDF_INPUT_BYTES:
        return {
            "code": "input_too_large",
            "message": "The PDF exceeds the 4 MiB input limit.",
        }
    if not path.is_file() or path.read_bytes()[:5] != b"%PDF-":
        return {
            "code": "malformed_pdf",
            "message": "The selected PDF is malformed or unsupported.",
        }
    try:
        from pypdf import PdfReader
        reader = PdfReader(str(path), strict=True)
        if reader.is_encrypted:
            return {
                "code": "protected_pdf",
                "message": "The PDF is protected. Create an unprotected copy in a trusted local application and try again.",
            }
        if len(reader.pages) > MAX_OUTPUT_PAGES:
            return {
                "code": "page_limit_exceeded",
                "message": "The PDF exceeds the 200-page limit.",
            }
        return None
    except Exception:
        return {
            "code": "malformed_pdf",
            "message": "The selected PDF is malformed or unsupported.",
        }


def convert_text_pdf_to_docx(source, target):
    try:
        from pdf2docx import Converter
        converter = Converter(str(source))
        try:
            converter.convert(str(target), start=0, end=None)
        finally:
            converter.close()
    except Exception:
        raise ValueError("The text PDF could not be converted.")
    if not target.is_file():
        raise ValueError("The text PDF conversion produced no DOCX.")
    if target.stat().st_size > 8 * 1024 * 1024:
        target.unlink(missing_ok=True)
        raise ValueError("The generated DOCX exceeds the 8 MiB output limit.")
    try:
        with zipfile.ZipFile(target) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ValueError("The text PDF conversion produced a malformed DOCX.")
    except (zipfile.BadZipFile, KeyError):
        target.unlink(missing_ok=True)
        raise ValueError("The text PDF conversion produced a malformed DOCX.")


def convert_scanned_pdf_to_docx(source, target, dpi):
    try:
        import fitz
        from docx import Document
        document = fitz.open(str(source))
        page_count = len(document)
        if page_count > MAX_OUTPUT_PAGES:
            document.close()
            raise ValueError("The PDF exceeds the 200-page limit.")
        output = Document()
        scale = dpi / 72
        for index, page in enumerate(document):
            pixmap = page.get_pixmap(matrix=fitz.Matrix(scale, scale), alpha=False)
            if pixmap.width > 3508 or pixmap.height > 4961:
                pixmap = None
                document.close()
                output = None
                raise ValueError("A rendered PDF page exceeds the image dimension limit.")
            image_path = Path(os.environ["CONVERTER_TMPDIR"]) / f"page-{index + 1}.png"
            pixmap.save(str(image_path), output="png")
            if image_path.stat().st_size > 2 * 1024 * 1024:
                pixmap = None
                document.close()
                image_path.unlink(missing_ok=True)
                raise ValueError("A rendered PDF page exceeds the 2 MiB image limit.")
            output.add_picture(str(image_path))
            if index + 1 < len(document):
                output.add_page_break()
            image_path.unlink(missing_ok=True)
        document.close()
        output.save(str(target))
    except ValueError:
        raise
    except Exception:
        raise ValueError("The PDF could not be converted to a page-image DOCX.")
    if not target.is_file():
        raise ValueError("The scanned PDF conversion produced no DOCX.")
    if target.stat().st_size > 8 * 1024 * 1024:
        target.unlink(missing_ok=True)
        raise ValueError("The generated DOCX exceeds the 8 MiB output limit.")
    try:
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            if "word/document.xml" not in names:
                raise ValueError("The scanned PDF conversion produced a malformed DOCX.")
    except (zipfile.BadZipFile, KeyError):
        target.unlink(missing_ok=True)
        raise ValueError("The scanned PDF conversion produced a malformed DOCX.")


def output_name(request, source_name):
    parameters = request.get("parameters", {})
    if not isinstance(parameters, dict) or set(parameters) - {"filename"}:
        raise ValueError("Parameters may contain only filename.")
    name = parameters.get("filename", Path(source_name).stem + ".pdf")
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= 120
        or Path(name).name != name
        or any(char in name for char in "\\/\x00\r\n")
        or not name.lower().endswith(".pdf")
    ):
        raise ValueError("Choose a simple filename ending in .pdf and at most 120 characters.")
    return name


def validate_archive(path):
    with path.open("rb") as source:
        if source.read(8) == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
            raise ValueError("Encrypted office files are not supported.")
    with zipfile.ZipFile(path) as archive:
        entries = archive.infolist()
        if len(entries) > MAX_ARCHIVE_ENTRIES:
            raise ValueError("The office file has too many archive entries.")
        if sum(item.file_size for item in entries) > MAX_EXPANDED_BYTES:
            raise ValueError("The office file expands beyond the 32 MiB limit.")
        if any(item.flag_bits & 0x1 for item in entries):
            raise ValueError("Encrypted office files are not supported.")
        manifest = next((item for item in entries if item.filename == "META-INF/manifest.xml"), None)
        if manifest is not None and b"encryption-data" in archive.read(manifest):
            raise ValueError("Encrypted office files are not supported.")


def main():
    request = json.load(sys.stdin)
    if not isinstance(request, dict) or set(request) - {"operation", "parameters"}:
        raise ValueError("Expected an office-to-pdf JSON operation.")
    operation = request.get("operation")
    if operation == "pdf-to-docx":
        validate_pdf_parameters(request.get("parameters"))
        files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
        if len(files) != 1:
            raise ValueError("Select exactly one PDF file.")
        source = Path(files[0]["path"])
        name = files[0]["name"]
        if Path(name).suffix.lower() != ".pdf":
            raise ValueError("Choose a PDF file.")
        validation_error = validate_pdf_input(source, name)
        if validation_error:
            return {
                "_error": validation_error["code"],
                "_message": validation_error["message"],
            }
        classification = classify_pdf_file(source)
        parameters = validate_pdf_parameters(request.get("parameters"))
        target = Path(os.environ["SKILL_OUTPUT_DIR"]) / pdf_output_name(request, name)
        if classification["conversion"] == "text":
            convert_text_pdf_to_docx(source, target)
        else:
            convert_scanned_pdf_to_docx(source, target, parameters["dpi"])
        return f"Created {target.name}."
    if operation != "office-to-pdf":
        raise UnsupportedOperationError(
            "Unsupported conversion operation. Use office-to-pdf or pdf-to-docx."
        )
    files = json.loads(os.environ.get("SKILL_INPUT_MANIFEST", "[]"))
    if len(files) != 1:
        raise ValueError("Select exactly one office file to convert.")
    source = Path(files[0]["path"])
    name = files[0]["name"]
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        raise ValueError("Choose a DOCX, XLSX, PPTX, ODT, ODS, or ODP file.")
    validate_archive(source)
    target = Path(os.environ["SKILL_OUTPUT_DIR"]) / output_name(request, name)
    temporary = Path(tempfile.mkdtemp(prefix="output-", dir=os.environ["CONVERTER_TMPDIR"]))
    completed = subprocess.run(
        [
            "libreoffice",
            "--headless",
            "--nologo",
            "--nodefault",
            "--nolockcheck",
            "--nofirststartwizard",
            "-env:UserInstallation=file:///work/converter/profile",
            "--convert-to",
            "pdf",
            "--outdir",
            str(temporary),
            str(source),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=90,
        check=False,
        env={
            "HOME": "/work",
            "PATH": "/usr/bin:/bin",
            "TMPDIR": os.environ["CONVERTER_TMPDIR"],
            "USER": "app",
            "SAL_USE_VCLPLUGIN": "svp",
        },
    )
    if completed.returncode != 0:
        raise ValueError(f"LibreOffice could not convert this office file (exit {completed.returncode}).")
    converted = temporary / (source.stem + ".pdf")
    if not converted.is_file():
        candidates = list(temporary.glob("*.pdf"))
        if len(candidates) != 1:
            raise ValueError("LibreOffice did not produce one PDF.")
        converted = candidates[0]
    if converted.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("The generated PDF exceeds the 2 MiB output limit.")
    header = converted.read_bytes()[:5]
    if header != b"%PDF-":
        raise ValueError("LibreOffice produced an invalid PDF.")
    from pypdf import PdfReader
    try:
        reader = PdfReader(str(converted), strict=True)
        if reader.is_encrypted:
            raise ValueError("LibreOffice produced an encrypted PDF.")
        if len(reader.pages) > MAX_OUTPUT_PAGES:
            raise ValueError("The generated PDF exceeds the 200-page limit.")
    except ValueError:
        raise
    except Exception:
        raise ValueError("LibreOffice produced a malformed PDF.")
    shutil.move(str(converted), target)
    return f"Created {target.name}."


class UnsupportedOperationError(ValueError):
    pass


if __name__ == "__main__":
    try:
        result = main()
        if isinstance(result, dict) and "_error" in result:
            emit(False, result["_message"], result["_error"])
        else:
            emit(True, result)
    except UnsupportedOperationError as error:
        emit(False, str(error), "unsupported_operation")
    except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, json.JSONDecodeError) as error:
        if isinstance(error, ValueError):
            emit(False, str(error), "invalid_request")
        else:
            emit(False, "The file could not be converted.", "conversion_failed")
    except Exception:
        emit(False, "The file could not be converted.", "conversion_failed")
