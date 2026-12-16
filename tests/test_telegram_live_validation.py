import tempfile
import unittest
from pathlib import Path

from scripts.telegram_live_validation import (
    TelegramApiError,
    active_receiver_lock,
    evaluate_live_result,
    preflight_receiver,
)
from tests.telegram_retrieval_docker_smoke import validate_real_pdf_to_docx_conversion


class FakeTelegramApi:
    def __init__(self, webhook_url=""):
        self.webhook_url = webhook_url

    def get_me(self):
        return {"ok": True, "result": {"id": 123, "username": "SuperHarryBot"}}

    def get_webhook_info(self):
        return {"ok": True, "result": {"url": self.webhook_url}}


class TelegramLiveValidationTests(unittest.TestCase):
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
        result = validate_real_pdf_to_docx_conversion({
            "status": "complete",
            "artifacts": [{"name": "issue-286.docx", "data": "UEsDBA=="}],
        })
        self.assertTrue(result["real_conversion"])

    def test_preflight_accepts_no_webhook_for_one_long_poll_receiver(self):
        result = preflight_receiver(FakeTelegramApi())
        self.assertEqual(result["bot"]["username"], "SuperHarryBot")
        self.assertEqual(result["webhook_url"], "")
        self.assertTrue(result["long_polling_allowed"])

    def test_preflight_blocks_when_registered_webhook_is_active(self):
        with self.assertRaises(TelegramApiError):
            preflight_receiver(FakeTelegramApi("https://example.invalid/telegram/webhook"))

    def test_atomic_receiver_lock_is_owned_by_only_one_process(self):
        with tempfile.TemporaryDirectory() as directory:
            lock_path = Path(directory) / "telegram-live.lock"
            with active_receiver_lock(lock_path):
                with self.assertRaises(TelegramApiError):
                    with active_receiver_lock(lock_path):
                        pass
