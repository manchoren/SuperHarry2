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


def emit(ok, message):
    print(json.dumps({"ok": ok, "message": message}, ensure_ascii=False))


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
    if request.get("operation") != "office-to-pdf":
        raise ValueError("Unsupported conversion operation. Use office-to-pdf.")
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


try:
    emit(True, main())
except (ValueError, KeyError, TypeError, OSError, zipfile.BadZipFile, json.JSONDecodeError):
    error = sys.exc_info()[1]
    emit(False, str(error) if isinstance(error, ValueError) else "The office file could not be converted.")
except Exception:
    emit(False, "The office file could not be converted.")
