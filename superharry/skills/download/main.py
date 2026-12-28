"""Fetch one file through the worker's existing owner-reviewed network channel."""
import csv
import io
import json
import os
from pathlib import Path
import re
import sys

from PIL import Image
from pypdf import PdfReader

from browser_tasks import validate_browser_handoff_url
from skill_network_client import request_bytes

MAX_BYTES = 100 * 1024 * 1024


def checked_bytes(data, suffix):
    if not data or len(data) > MAX_BYTES:
        raise ValueError
    if suffix in ("png", "jpg", "jpeg"):
        expected = "PNG" if suffix == "png" else "JPEG"
        with Image.open(io.BytesIO(data), formats=[expected]) as image:
            if image.width * image.height > 4_000_000 or getattr(image, "n_frames", 1) != 1:
                raise ValueError
            clean = image.convert("RGBA" if expected == "PNG" else "RGB")
            clean.info.clear()
            output = io.BytesIO()
            clean.save(output, format=expected)
            return output.getvalue()
    if suffix == "pdf":
        pdf = PdfReader(io.BytesIO(data), strict=True)
        if pdf.is_encrypted or not pdf.pages:
            raise ValueError
    else:
        text = data.decode("utf-8-sig")
        if any(ord(c) < 32 and c not in "\r\n\t" for c in text):
            raise ValueError
        if suffix == "json":
            json.loads(text)
        if suffix == "csv":
            rows = csv.reader(io.StringIO(text), strict=True)
            width = len(next(rows))
            if not width or any(row and len(row) != width for row in rows):
                raise ValueError
    return data


def download(request):
    if not isinstance(request, dict) or set(request) != {"url", "filename"}:
        raise ValueError
    name = request["filename"]
    if not isinstance(name, str) or not re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}\.(?:png|jpe?g|pdf|csv|json|txt)", name, re.I | re.ASCII
    ):
        raise ValueError
    url = validate_browser_handoff_url(request["url"])
    data = checked_bytes(request_bytes("GET", url, max_bytes=MAX_BYTES), name.rsplit(".", 1)[1].lower())
    (Path(os.environ["SKILL_OUTPUT_DIR"]) / name).write_bytes(data)
    return {"ok": True, "message": f"Downloaded {name} ({len(data)} bytes)."}


if __name__ == "__main__":
    try:
        result = download(json.load(sys.stdin))
    except PermissionError:
        result = {"ok": False, "message": "The mediated download failed or was denied."}
    except Exception:
        result = {"ok": False, "message": "Check the direct public HTTPS URL, file format, filename and 100 MiB limit."}
    print(json.dumps(result))
