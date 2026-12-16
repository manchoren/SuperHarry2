import json
import os
import tempfile
from pathlib import Path
from unittest import TestCase

from scripts.telegram_receiver import (
    ReceiverApiError,
    active_receiver_lock,
    load_polling_offset,
    save_polling_offset,
)


class FakeApi:
    def __init__(self, webhook_url=""):
        self.webhook_url = webhook_url

    def get_me(self):
        return {"ok": True, "result": {"id": 123, "username": "SuperHarryBot"}}

    def get_webhook_info(self):
        return {"ok": True, "result": {"url": self.webhook_url}}


class TelegramReceiverTests(TestCase):
    def test_load_and_save_polling_offset_survives_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "offset.json"
            self.assertIsNone(load_polling_offset(path))
            save_polling_offset(path, 294)
            self.assertEqual(load_polling_offset(path), 294)

    def test_atomic_lock_rejects_a_second_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver.lock"
            with active_receiver_lock(path):
                with self.assertRaises(ReceiverApiError):
                    with active_receiver_lock(path):
                        pass

    def test_atomic_lock_releases_a_crashed_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver.lock"
            path.write_text("99999999", encoding="ascii")
            with active_receiver_lock(path):
                self.assertTrue(path.exists())

    def test_polling_preflight_rejects_active_webhook(self):
        from scripts.telegram_receiver import preflight_receiver

        with self.assertRaises(ReceiverApiError):
            preflight_receiver(FakeApi("https://example.invalid/telegram/webhook"), "SuperHarryBot")

    def test_polling_preflight_accepts_no_webhook(self):
        from scripts.telegram_receiver import preflight_receiver

        result = preflight_receiver(FakeApi(), "SuperHarryBot")
        self.assertTrue(result["long_polling_allowed"])
        self.assertEqual(result["bot"]["username"], "SuperHarryBot")

    def test_webhook_mode_requires_private_validation_secret(self):
        from scripts.telegram_receiver import ReceiverApiError, configure_webhook

        os.environ["TELEGRAM_WEBHOOK_URL"] = "https://example.invalid/telegram/webhook"
        os.environ.pop("TELEGRAM_WEBHOOK_SECRET", None)
        os.environ.pop("TELEGRAM_WEBHOOK_SECRET_FILE", None)
        with self.assertRaises(ReceiverApiError):
            configure_webhook(FakeApi())

    def test_webhook_mode_reads_private_secret_file(self):
        from scripts.telegram_receiver import configure_webhook

        class RecordingApi(FakeApi):
            def set_webhook(self, url, secret):
                self.url = url
                self.secret = secret

        with tempfile.TemporaryDirectory() as directory:
            secret_path = Path(directory) / "webhook_secret"
            secret_path.write_text("private-secret\n", encoding="utf-8")
            os.environ["TELEGRAM_WEBHOOK_URL"] = "https://telegram.example.com/telegram/webhook/"
            os.environ["TELEGRAM_WEBHOOK_SECRET_FILE"] = str(secret_path)
            os.environ.pop("TELEGRAM_WEBHOOK_SECRET", None)
            api = RecordingApi()
            configure_webhook(api)
            self.assertEqual(api.secret, "private-secret")


class TelegramDeploymentTests(TestCase):
    def test_compose_manages_a_restartable_private_receiver_service(self):
        root = Path(__file__).resolve().parent.parent
        compose = (root / "compose.yaml").read_text(encoding="utf-8")
        self.assertIn("telegram-receiver:", compose)
        self.assertIn("restart: unless-stopped", compose)
        self.assertIn("telegram_bot_token", compose)
        self.assertIn("scripts.telegram_receiver", compose)
        self.assertIn("TELEGRAM_RECEIVER_MODE", compose)

    def test_compose_supports_public_https_and_private_webhook_secret_file(self):
        root = Path(__file__).resolve().parent.parent
        compose = (root / "compose.yaml").read_text(encoding="utf-8")
        env = (root / ".env.example").read_text(encoding="utf-8")
        self.assertIn("DJANGO_ALLOWED_HOSTS", compose)
        self.assertIn("TELEGRAM_WEBHOOK_URL", compose)
        self.assertIn("TELEGRAM_WEBHOOK_SECRET_FILE", compose)
        self.assertIn("telegram_webhook_secret", compose)
        self.assertIn("TELEGRAM_WEBHOOK_SECRET_PATH=", env)

