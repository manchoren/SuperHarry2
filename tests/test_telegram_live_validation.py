import tempfile
import unittest
from pathlib import Path

from scripts.telegram_live_validation import (
    TelegramApiError,
    active_receiver_lock,
    preflight_receiver,
)


class FakeTelegramApi:
    def __init__(self, webhook_url=""):
        self.webhook_url = webhook_url

    def get_me(self):
        return {"ok": True, "result": {"id": 123, "username": "SuperHarryBot"}}

    def get_webhook_info(self):
        return {"ok": True, "result": {"url": self.webhook_url}}


class TelegramLiveValidationTests(unittest.TestCase):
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
