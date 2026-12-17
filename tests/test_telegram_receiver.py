import json
import os
import tempfile
import threading
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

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

    def test_atomic_lock_is_visible_only_with_complete_pid_content(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver.lock"
            with active_receiver_lock(path):
                content = path.read_text(encoding="ascii").strip()
                self.assertEqual(int(content), os.getpid())

    def test_atomic_lock_allows_exactly_one_concurrent_receiver(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "receiver.lock"
            entered = []
            barrier = threading.Barrier(6)

            def acquire(index):
                barrier.wait()
                try:
                    with active_receiver_lock(path):
                        entered.append(index)
                        threading.Event().wait(0.05)
                except ReceiverApiError:
                    pass

            threads = [threading.Thread(target=acquire, args=(index,)) for index in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(len(entered), 1)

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

    def test_polling_preflight_requires_configured_bot_username(self):
        from scripts.telegram_receiver import preflight_receiver

        old = os.environ.pop("TELEGRAM_BOT_USERNAME", None)
        try:
            with self.assertRaises(ReceiverApiError):
                preflight_receiver(FakeApi())
        finally:
            if old is not None:
                os.environ["TELEGRAM_BOT_USERNAME"] = old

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
            os.environ["DJANGO_ALLOWED_HOSTS"] = "telegram.example.com"
            os.environ["TELEGRAM_BOT_USERNAME"] = "SuperHarryBot"
            os.environ.pop("TELEGRAM_WEBHOOK_SECRET", None)
            api = RecordingApi()
            configure_webhook(api)
            self.assertEqual(api.secret, "private-secret")

    def test_webhook_contract_rejects_http_private_and_unconfigured_hosts(self):
        from scripts.telegram_receiver import validate_webhook_contract

        allowed = {"telegram.example.com"}
        for url in (
            "http://telegram.example.com/telegram/webhook/",
            "https://localhost/telegram/webhook/",
            "https://127.0.0.1/telegram/webhook/",
            "https://10.0.0.8/telegram/webhook/",
            "https://other.example.com/telegram/webhook/",
        ):
            with self.assertRaises(ReceiverApiError):
                validate_webhook_contract(url, allowed)
        self.assertTrue(validate_webhook_contract(
            "https://telegram.example.com/telegram/webhook/",
            allowed,
        ))

    def test_webhook_setup_validates_configured_bot_identity(self):
        from scripts.telegram_receiver import ReceiverApiError, configure_webhook

        class WrongBotApi(FakeApi):
            def get_me(self):
                return {"ok": True, "result": {"id": 123, "username": "DifferentBot"}}

            def set_webhook(self, url, secret):
                self.configured = True

        with tempfile.TemporaryDirectory() as directory:
            secret_path = Path(directory) / "webhook_secret"
            secret_path.write_text("private-secret\n", encoding="utf-8")
            os.environ["TELEGRAM_BOT_USERNAME"] = "SuperHarryBot"
            os.environ["TELEGRAM_WEBHOOK_URL"] = "https://telegram.example.com/telegram/webhook/"
            os.environ["TELEGRAM_WEBHOOK_SECRET_FILE"] = str(secret_path)
            os.environ["DJANGO_ALLOWED_HOSTS"] = "telegram.example.com"
            api = WrongBotApi()
            with self.assertRaises(ReceiverApiError):
                configure_webhook(api)
            self.assertFalse(getattr(api, "configured", False))


class TelegramDeploymentTests(TestCase):
    def test_docker_smoke_cleanup_is_scoped_to_named_project_directory(self):
        root = Path(__file__).resolve().parent.parent
        smoke = (root / "tests" / "telegram_docker_upgrade_smoke.py").read_text(encoding="utf-8")
        self.assertIn("PROJECT = f\"issue295-", smoke)
        self.assertIn("STATE_DIR = ROOT / \".docker-smoke\" / PROJECT", smoke)
        self.assertIn("shutil.rmtree(STATE_DIR, ignore_errors=True)", smoke)
        self.assertNotIn("shutil.rmtree(STATE_DIR.parent", smoke)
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
        receiver_section = compose.split("telegram-receiver:", 1)[1].split("\nvolumes:", 1)[0]
        self.assertIn("DJANGO_ALLOWED_HOSTS", receiver_section)
        self.assertIn("TELEGRAM_WEBHOOK_URL", receiver_section)
        self.assertIn("TELEGRAM_WEBHOOK_SECRET_FILE", receiver_section)
        self.assertIn("healthcheck:", compose)
        self.assertIn("service_healthy", compose)

    def test_django_webhook_resolves_bot_api_reply_and_file_transport(self):
        from django.test import override_settings
        from superharry.telegram import BotApiTransport, _resolve_transport

        with override_settings(
            TELEGRAM_RECEIVER_MODE="webhook",
            TELEGRAM_BOT_TOKEN="synthetic-token",
            TELEGRAM_API_BASE="https://api.telegram.example",
        ):
            transport = _resolve_transport(None)
            self.assertIsInstance(transport, BotApiTransport)
