import io
import json
import tempfile
import unittest
import zipfile
from base64 import b64encode
from io import BytesIO
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from scripts.telegram_live_validation import (
    TelegramBotApi,
    TelegramApiError,
    active_receiver_lock,
    evaluate_live_result,
    main,
    preflight_receiver,
    read_private_token,
)
from tests.telegram_retrieval_docker_smoke import validate_real_pdf_to_docx_conversion


class FakeTelegramApi:
    def __init__(self, webhook_url="", username="SuperHarryBot"):
        self.webhook_url = webhook_url
        self.username = username

    def get_me(self):
        return {"ok": True, "result": {"id": 123, "username": self.username}}

    def get_webhook_info(self):
        return {"ok": True, "result": {"url": self.webhook_url}}


class TelegramLiveValidationTests(unittest.TestCase):
    def structural_docx_payload(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", "<document/>")
        return output.getvalue()

    def test_main_returns_blocked_when_token_file_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing-token"
            output = io.StringIO()
            with redirect_stdout(output):
                status = main(["--token-file", str(missing)])
        payload = json.loads(output.getvalue())
        self.assertEqual(status, 2)
        self.assertEqual(payload["status"], "blocked")
        self.assertIn("missing or unreadable", payload["reason"])

    def test_read_private_token_blocks_when_token_file_is_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "missing-token"
            with self.assertRaises(TelegramApiError) as raised:
                read_private_token(missing)
        self.assertIn("missing or unreadable", str(raised.exception))

    def test_read_private_token_blocks_when_token_file_is_unreadable(self):
        with patch.object(Path, "read_text", side_effect=PermissionError("denied")):
            with self.assertRaises(TelegramApiError) as raised:
                read_private_token(Path("private-token"))
        self.assertIn("missing or unreadable", str(raised.exception))

    def test_api_errors_redact_the_private_token(self):
        token = "synthetic-private-token-value"
        api = TelegramBotApi(token)
        redacted = api._redact(f"request for bot{token}/getMe failed")
        self.assertNotIn(token, redacted)
        self.assertIn("[REDACTED]", redacted)

    def test_live_result_blocks_when_no_updates_were_observed(self):
        result = evaluate_live_result({"long_polling_allowed": True}, [], 0)
        self.assertEqual(result["status"], "blocked")
        self.assertEqual(result["matching_original_pdf_delivery_count"], 0)

    def test_live_result_fails_when_no_document_delivery_was_observed(self):
        result = evaluate_live_result({"long_polling_allowed": True}, [], 3)
        self.assertEqual(result["status"], "failed")
        self.assertIn("No Telegram document deliveries", result["reason"])

    def test_live_result_requires_matching_original_pdf_delivery(self):
        mismatch = evaluate_live_result({"long_polling_allowed": True}, [
            {"matches_original": False},
        ], 3)
        self.assertEqual(mismatch["status"], "failed")
        matching = evaluate_live_result({"long_polling_allowed": True}, [
            {"matches_original": True},
        ], 3)
        self.assertEqual(matching["status"], "live_polling_complete")

    def test_real_conversion_rejects_simulated_or_unavailable_results(self):
        self.assertFalse(validate_real_pdf_to_docx_conversion({"status": "complete", "artifacts": []})["real_conversion"])
        self.assertFalse(validate_real_pdf_to_docx_conversion({"status": "unavailable"})["real_conversion"])
        self.assertFalse(validate_real_pdf_to_docx_conversion(None)["real_conversion"])

    def test_real_conversion_requires_a_real_docx_zip_artifact(self):
        payload = b64encode(self.structural_docx_payload()).decode("ascii")
        result = validate_real_pdf_to_docx_conversion({
            "status": "complete",
            "artifacts": [{"name": "issue-286.docx", "data": payload}],
        })
        self.assertTrue(result["real_conversion"])

    def test_real_conversion_rejects_malformed_truncated_and_pk_only_payloads(self):
        valid = self.structural_docx_payload()
        rejected_payloads = {
            "malformed": b"not a zip",
            "truncated": valid[:-12],
            "pk-only": b"PK\x03\x04",
        }
        for label, payload in rejected_payloads.items():
            with self.subTest(label=label):
                result = validate_real_pdf_to_docx_conversion({
                    "status": "complete",
                    "artifacts": [{
                        "name": "issue-286.docx",
                        "data": b64encode(payload).decode("ascii"),
                    }],
                })
                self.assertFalse(result["real_conversion"])

    def test_real_conversion_rejects_docx_zip_with_a_path_outside_document_structure(self):
        output = BytesIO()
        with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("word/document.xml", "<document/>")
            archive.writestr("../outside.txt", "not DOCX structure")
        result = validate_real_pdf_to_docx_conversion({
            "status": "complete",
            "artifacts": [{
                "name": "issue-286.docx",
                "data": b64encode(output.getvalue()).decode("ascii"),
            }],
        })
        self.assertFalse(result["real_conversion"])

    def test_preflight_accepts_no_webhook_for_one_long_poll_receiver(self):
        result = preflight_receiver(FakeTelegramApi())
        self.assertEqual(result["bot"]["username"], "SuperHarryBot")
        self.assertEqual(result["webhook_url"], "")
        self.assertTrue(result["long_polling_allowed"])

    def test_preflight_blocks_when_registered_webhook_is_active(self):
        with self.assertRaises(TelegramApiError):
            preflight_receiver(FakeTelegramApi("https://example.invalid/telegram/webhook"))

    def test_preflight_accepts_exact_configured_bot_username(self):
        result = preflight_receiver(FakeTelegramApi(username="SuperHarryBot"), "SuperHarryBot")
        self.assertEqual(result["bot"]["username"], "SuperHarryBot")

    def test_preflight_blocks_when_configured_bot_username_is_wrong(self):
        with self.assertRaises(TelegramApiError) as raised:
            preflight_receiver(FakeTelegramApi(username="DifferentBot"), "SuperHarryBot")
        self.assertIn("wrong bot", str(raised.exception))

    def test_preflight_blocks_when_get_me_has_no_username(self):
        with self.assertRaises(TelegramApiError) as raised:
            preflight_receiver(FakeTelegramApi(username=None), "SuperHarryBot")
        self.assertIn("missing username", str(raised.exception))

    def test_atomic_receiver_lock_is_owned_by_only_one_process(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "telegram-live.lock"
            with active_receiver_lock(lock_path):
                with self.assertRaises(TelegramApiError):
                    with active_receiver_lock(lock_path):
                        pass
