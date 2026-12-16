"""Controlled live/blocked Telegram Bot API receiver validation."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from contextlib import contextmanager
from pathlib import Path


class TelegramApiError(RuntimeError):
    pass


class TelegramBotApi:
    def __init__(self, token):
        if not token or token.strip().lower().startswith("replace"):
            raise TelegramApiError("A private Telegram bot token is required")
        self.token = token.strip()

    def _redact(self, text):
        if not isinstance(text, str):
            return str(text)
        return text.replace(self.token, "[REDACTED]")

    def api_call(self, method, payload=None, timeout=30):
        url = f"https://api.telegram.org/bot{self.token}/{method}"
        data = None
        if payload is not None:
            data = urllib.parse.urlencode(payload).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise TelegramApiError(f"{method} failed: {self._redact(exc)}") from exc
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise TelegramApiError(f"{method} returned: {result}")
        return result

    def get_me(self):
        return self.api_call("getMe")

    def get_webhook_info(self):
        return self.api_call("getWebhookInfo")

    def get_updates(self, offset=None, timeout=20):
        payload = {"timeout": timeout, "allowed_updates": '["message","callback_query"]'}
        if offset is not None:
            payload["offset"] = offset
        return self.api_call("getUpdates", payload, timeout=timeout + 10)

    def get_file(self, file_id):
        return self.api_call("getFile", {"file_id": file_id})

    def download_file(self, file_path):
        url = f"https://api.telegram.org/file/bot{self.token}/{file_path}"
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                return response.read()
        except Exception as exc:
            raise TelegramApiError(f"downloadFile failed: {self._redact(exc)}") from exc

    def send_document(self, chat_id, name, payload):
        boundary = "superharry-live-validation"
        headers = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{chat_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        body = bytearray(headers)
        body.extend(payload)
        body.extend(f"\r\n--{boundary}--\r\n".encode("ascii"))
        url = f"https://api.telegram.org/bot{self.token}/sendDocument"
        request = urllib.request.Request(url, data=bytes(body), method="POST")
        request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            return {"confirmed": False, "status": "uncertain", "error": self._redact(exc)}
        if result.get("ok") is not True:
            return {"confirmed": False, "status": "uncertain", "telegram": result}
        document = (result.get("result") or {}).get("document") or {}
        return {"confirmed": True, "status": "confirmed", "document": document, "ok": True, "result": result["result"]}


def preflight_receiver(api, expected_username=None):
    me = (api.get_me().get("result") or {})
    returned_username = me.get("username")
    if expected_username is None:
        expected_username = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip()
    if expected_username:
        if not returned_username:
            raise TelegramApiError(
                "Telegram getMe returned a bot with a missing username"
            )
        if returned_username != expected_username:
            raise TelegramApiError(
                "Telegram getMe returned the wrong bot; expected the configured username"
            )
    webhook = api.get_webhook_info()["result"]
    webhook_url = webhook.get("url") or ""
    if webhook_url:
        raise TelegramApiError(
            f"Active Telegram webhook prevents long polling: {webhook_url}"
        )
    return {
        "bot": {"id": me.get("id"), "username": me.get("username")},
        "webhook_url": webhook_url,
        "long_polling_allowed": True,
    }


@contextmanager
def active_receiver_lock(lock_path):
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        descriptor = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as exc:
        raise TelegramApiError(f"One active Telegram receiver is required; lock exists: {path}") from exc
    try:
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.close(descriptor)
        yield
    finally:
        try:
            path.unlink()
        except FileNotFoundError:
            pass


class LiveTelegramTransport:
    def __init__(self, api):
        self.api = api
        self.sent_documents = []

    def send_document(self, chat_id, name, payload):
        result = self.api.send_document(chat_id, name, payload)
        document = result.get("document") or {}
        file_id = document.get("file_id")
        received = None
        sha256 = None
        if file_id:
            try:
                file_result = self.api.get_file(file_id)["result"]
                received = self.api.download_file(file_result["file_path"])
                sha256 = hashlib.sha256(received).hexdigest()
            except TelegramApiError:
                received = None
        matches_original = received is not None and received == bytes(payload)
        self.sent_documents.append({
            "chat_id": chat_id,
            "name": name,
            "sent_sha256": hashlib.sha256(bytes(payload)).hexdigest(),
            "received_sha256": sha256,
            "matches_original": matches_original,
        })
        if result.get("confirmed") and matches_original:
            return result
        if result.get("confirmed"):
            return {"confirmed": False, "status": "uncertain", "document": document}
        return result

    def send_message(self, chat_id, text, reply_markup=None):
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        return self.api.api_call("sendMessage", payload)


def read_private_token(path=None):
    token_path = path
    if not token_path:
        token_path = os.environ.get("TELEGRAM_BOT_TOKEN_FILE")
    if token_path:
        try:
            token = Path(token_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise TelegramApiError(
                "Telegram bot token file is missing or unreadable"
            ) from exc
        return token
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


def evaluate_live_result(preflight, sent_documents, update_count):
    deliveries = list(sent_documents or [])
    matching = [delivery for delivery in deliveries if delivery.get("matches_original") is True]
    if update_count <= 0:
        return {
            "status": "blocked",
            "reason": "No Telegram updates were observed",
            "preflight": preflight,
            "update_count": update_count,
            "delivery_count": len(deliveries),
            "matching_original_pdf_delivery_count": len(matching),
            "sent_documents": deliveries,
        }
    if not deliveries:
        return {
            "status": "failed",
            "reason": "No Telegram document deliveries were observed",
            "preflight": preflight,
            "update_count": update_count,
            "delivery_count": 0,
            "matching_original_pdf_delivery_count": 0,
            "sent_documents": [],
        }
    if not matching:
        return {
            "status": "failed",
            "reason": "No document delivery matched the original PDF",
            "preflight": preflight,
            "update_count": update_count,
            "delivery_count": len(deliveries),
            "matching_original_pdf_delivery_count": 0,
            "sent_documents": deliveries,
        }
    return {
        "status": "live_polling_complete",
        "preflight": preflight,
        "update_count": update_count,
        "delivery_count": len(deliveries),
        "matching_original_pdf_delivery_count": len(matching),
        "sent_documents": deliveries,
    }


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--token-file")
    parser.add_argument("--lock-file", default=os.environ.get("TELEGRAM_RECEIVER_LOCK_FILE", ".telegram-live-validation.lock"))
    parser.add_argument("--iterations", type=int, default=30)
    parser.add_argument("--timeout", type=int, default=20)
    parser.add_argument("--report")
    args = parser.parse_args(argv)

    try:
        token = read_private_token(args.token_file)
        api = TelegramBotApi(token)
        preflight = preflight_receiver(api)
    except TelegramApiError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}))
        return 2

    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "superharry.settings")
    os.environ.setdefault("DJANGO_SECRET_KEY", "synthetic-live-validation-key")
    import django
    django.setup()
    import superharry.telegram as telegram

    transport = LiveTelegramTransport(api)
    telegram._telegram_transport = transport
    offset = None
    update_count = 0
    try:
        with active_receiver_lock(args.lock_file):
            for _ in range(args.iterations):
                result = api.get_updates(offset=offset, timeout=args.timeout)
                updates = result["result"]
                if not updates:
                    continue
                for update in updates:
                    update_count += 1
                    offset = int(update["update_id"]) + 1
                    telegram.handle_telegram_update(update, transport=transport)
    except TelegramApiError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}))
        return 2

    report = evaluate_live_result(preflight, transport.sent_documents, update_count)
    if args.report:
        Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report))
    return 0 if report["status"] == "live_polling_complete" else (2 if report["status"] == "blocked" else 1)


if __name__ == "__main__":
    raise SystemExit(main())
