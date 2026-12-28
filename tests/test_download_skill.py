import io
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PIL import Image
from pypdf import PdfWriter

from scripts.run_skill_jobs import append_image_candidates
from scripts.skill_network import NetworkMediator
from superharry import browser_tasks
from superharry.sandbox_limits import DOWNLOAD_LIMIT, MIB


class DownloadTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.output = Path(directory.name)
        self.enterContext(patch.dict(os.environ, SKILL_OUTPUT_DIR=directory.name))
        self.fetch = self.enterContext(patch("skill_network_client.request_bytes"))
        with patch.dict(sys.modules, browser_tasks=browser_tasks):
            self.download = runpy.run_path("superharry/skills/download/main.py")["download"]
        self.url = "https://example.org/file"

    def test_supported_formats(self):
        pdf = PdfWriter()
        pdf.add_blank_page(width=100, height=100)
        buffer = io.BytesIO()
        pdf.write(buffer)
        files = {"pdf": buffer.getvalue(), "json": b'{"ok": true}', "csv": b"a,b\n1,2", "txt": b"Hello"}
        for fmt in ("PNG", "JPEG"):
            buffer = io.BytesIO()
            Image.new("RGB", (3, 3)).save(buffer, fmt)
            files[fmt.lower()] = buffer.getvalue()
        for suffix, data in files.items():
            self.fetch.reset_mock()
            self.fetch.return_value = data
            name = "test." + suffix
            self.assertTrue(self.download({"url": self.url, "filename": name})["ok"])
            self.fetch.assert_called_once_with("GET", self.url, max_bytes=DOWNLOAD_LIMIT)
            self.assertTrue((self.output / name).stat().st_size)

    def test_rejects_invalid_requests_and_payloads(self):
        for url, name in [(self.url, "../x.txt"), (self.url, "x.exe"), ("http://example.org", "x.txt"),
                          ("https://user:secret@example.org/", "x.png")]:
            with self.assertRaises(ValueError):
                self.download({"url": url, "filename": name})
        self.fetch.assert_not_called()
        for name, data in [("x.txt", b"x" * (DOWNLOAD_LIMIT + 1)), ("x.png", b"not an image"), ("x.json", b"invalid")]:
            self.fetch.return_value = data
            with self.assertRaises((ValueError, OSError)):
                self.download({"url": self.url, "filename": name})
        self.fetch.side_effect = PermissionError
        with self.assertRaises(PermissionError):
            self.download({"url": self.url, "filename": "x.txt"})
        self.assertEqual(list(self.output.iterdir()), [])

    def test_download_budget_is_specific_to_unadorned_get(self):
        self.assertEqual(DOWNLOAD_LIMIT, 104857600)
        action = {"method": "GET", "url": self.url, "body": ""}
        for download, limit in [(True, DOWNLOAD_LIMIT), (False, MIB)]:
            mediator = NetworkMediator({self.url}, download=download)
            with patch.object(mediator, "_send") as send:
                mediator.dispatch(action)
                self.assertEqual(send.call_args.kwargs["limit"], limit)
                mediator.dispatch_approved(action)
                self.assertEqual(send.call_args.kwargs["limit"], limit)
                mediator.dispatch_approved(dict(action, method="POST"))
                self.assertEqual(send.call_args.kwargs["limit"], MIB)

    def test_image_references_are_bounded_and_separate_from_citations(self):
        url = "https://example.org/dog.jpg"
        result = append_image_candidates("Answer [1]", [url, url, url + "?secret=x", "https://example.org/delete/x.png"])
        self.assertEqual(result, "Answer [1]\n\nUnverified image candidates (not sources):\n" + url)
        self.assertEqual(append_image_candidates("x" * 16384, [url]), "x" * 16384)
