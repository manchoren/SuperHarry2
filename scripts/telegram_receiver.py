"""Managed Telegram receiver for SuperHarry2 deployments."""

from __future__ import annotations

import json
import os
import signal
import time
import urllib.parse
import urllib.request
import ipaddress
import uuid
from contextlib import contextmanager
from pathlib import Path


class ReceiverApiError(RuntimeError):
    pass


def process_is_alive(pid):
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        process = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
        if not process:
            return False
        try:
            exit_code = ctypes.c_ulong()
            if not ctypes.windll.kernel32.GetExitCodeProcess(process, ctypes.byref(exit_code)):
                return False
            return exit_code.value == 259
        finally:
            ctypes.windll.kernel32.CloseHandle(process)
    if Path("/proc").exists():
        return Path("/proc", str(pid)).exists()
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def unlink_with_retry(path):
    for _ in range(50):
        try:
            path.unlink()
            return
        except FileNotFoundError:
            return
        except PermissionError:
            time.sleep(0.02)


class TelegramReceiverApi:
    def __init__(self, token):
        if not token or token.strip().lower().startswith("replace"):
            raise ReceiverApiError("A private Telegram bot token is required")
        self.token = token.strip()
        self.api_base = os.environ.get(
            "TELEGRAM_API_BASE",
            "https://api.telegram.org",
        ).rstrip("/")

    def api_call(self, method, payload=None, timeout=30):
        url = f"{self.api_base}/bot{self.token}/{method}"
        data = urllib.parse.urlencode(payload).encode("utf-8") if payload else None
        request = urllib.request.Request(url, data=data, method="POST")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            raise ReceiverApiError(f"{method} failed") from exc
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise ReceiverApiError(f"{method} returned an unsuccessful response")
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

    def set_webhook(self, url, secret):
        payload = {"url": url, "allowed_updates": '["message","callback_query"]'}
        if secret:
            payload["secret_token"] = secret
        return self.api_call("setWebhook", payload)

    def send_message(self, chat_id, text, reply_markup=None):
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        return self.api_call("sendMessage", payload)

    def edit_message(self, chat_id, message_id, text):
        return self.api_call("editMessageText", {
            "chat_id": chat_id, "message_id": message_id, "text": text,
        }, timeout=10)

    def send_document(self, chat_id, name, payload_bytes):
        boundary = "superharry-deployment"
        headers = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{chat_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        body = bytearray(headers)
        body.extend(bytes(payload_bytes))
        body.extend(f"\r\n--{boundary}--\r\n".encode("ascii"))
        url = f"{self.api_base}/bot{self.token}/sendDocument"
        request = urllib.request.Request(url, data=bytes(body), method="POST")
        request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception:
            return {"confirmed": False, "status": "uncertain"}
        if result.get("ok") is not True:
            return {"confirmed": False, "status": "uncertain", "telegram": result}
        document = (result.get("result") or {}).get("document") or {}
        return {
            "confirmed": True,
            "status": "confirmed",
            "document": document,
            "ok": True,
            "result": result["result"],
        }


def preflight_receiver(api, expected_username=None):
    me = (api.get_me().get("result") or {})
    returned_username = me.get("username")
    expected = expected_username or os.environ.get("TELEGRAM_BOT_USERNAME", "").strip()
    if not returned_username:
        raise ReceiverApiError("Telegram getMe returned a bot with a missing username")
    if not expected:
        raise ReceiverApiError("TELEGRAM_BOT_USERNAME is required")
    if returned_username != expected:
        raise ReceiverApiError("Telegram getMe returned the wrong bot")
    webhook = (api.get_webhook_info().get("result") or {})
    webhook_url = webhook.get("url") or ""
    if webhook_url:
        raise ReceiverApiError(f"Active Telegram webhook prevents long polling: {webhook_url}")
    return {
        "bot": {"id": me.get("id"), "username": returned_username},
        "webhook_url": webhook_url,
        "long_polling_allowed": True,
    }


@contextmanager
def active_receiver_lock(lock_path):
    path = Path(lock_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        descriptor = os.open(str(temp), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.close(descriptor)
        acquired = False
        try:
            try:
                os.link(str(temp), str(path))
                acquired = True
            except FileExistsError as exc:
                try:
                    pid = int(path.read_text(encoding="ascii").strip())
                    stale = not process_is_alive(pid)
                except (FileNotFoundError, ValueError, UnicodeDecodeError, OSError):
                    stale = True
                if not stale:
                    raise ReceiverApiError(f"One active Telegram receiver is required; lock exists: {path}") from exc
                unlink_with_retry(path)
                try:
                    os.link(str(temp), str(path))
                    acquired = True
                except FileExistsError as exc:
                    raise ReceiverApiError(f"One active Telegram receiver is required; lock exists: {path}") from exc
            if not acquired:
                raise ReceiverApiError(f"Could not acquire Telegram receiver lock: {path}")
            yield
        finally:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
            if acquired:
                unlink_with_retry(path)
        return

    descriptor = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    try:
        import fcntl
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ReceiverApiError(f"One active Telegram receiver is required; lock exists: {path}") from exc
        acquired = True
        os.ftruncate(descriptor, 0)
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.write(descriptor, str(os.getpid()).encode("ascii"))
        os.fsync(descriptor)
        yield
    finally:
        if acquired:
            import fcntl
            fcntl.flock(descriptor, fcntl.LOCK_UN)
        os.close(descriptor)


def load_polling_offset(path):
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
        return int(value)
    except (FileNotFoundError, json.JSONDecodeError, TypeError, ValueError, OSError):
        return None


def save_polling_offset(path, offset):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(offset), encoding="utf-8")
    temporary.replace(path)


def read_private_token(path=None):
    token_path = path or os.environ.get("TELEGRAM_BOT_TOKEN_FILE")
    if token_path:
        try:
            return Path(token_path).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise ReceiverApiError("Telegram bot token file is missing or unreadable") from exc
    return os.environ.get("TELEGRAM_BOT_TOKEN", "")


class DeploymentTelegramTransport:
    def __init__(self, api):
        self.api = api

    def download_document(self, file_id, limit):
        from superharry.telegram import BotApiTransport
        transport = BotApiTransport(self.api.token)
        transport.api_base = self.api.api_base
        return transport.download_document(file_id, limit)

    def send_message(self, chat_id, text, reply_markup=None):
        return self.api.send_message(chat_id, text, reply_markup)

    def edit_message(self, chat_id, message_id, text):
        return self.api.edit_message(chat_id, message_id, text)

    def send_document(self, chat_id, name, payload):
        return self.api.send_document(chat_id, name, payload)


def configure_webhook(api):
    url = os.environ.get("TELEGRAM_WEBHOOK_URL", "").strip()
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "").strip()
    secret_file = os.environ.get("TELEGRAM_WEBHOOK_SECRET_FILE")
    if secret_file:
        try:
            secret = Path(secret_file).read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as exc:
            raise ReceiverApiError("Telegram webhook secret file is missing or unreadable") from exc
    if not url:
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL is required in webhook mode")
    if not secret:
        raise ReceiverApiError("TELEGRAM_WEBHOOK_SECRET is required in webhook mode")
    validate_bot_identity(api)
    allowed_hosts = {
        host.strip().strip("[]").lower()
        for host in os.environ.get("DJANGO_ALLOWED_HOSTS", "").split(",")
        if host.strip()
    }
    validate_webhook_contract(url, allowed_hosts)
    api.set_webhook(url, secret)


def validate_bot_identity(api):
    me = (api.get_me().get("result") or {})
    returned_username = me.get("username")
    expected = os.environ.get("TELEGRAM_BOT_USERNAME", "").strip()
    if not returned_username:
        raise ReceiverApiError("Telegram getMe returned a bot with a missing username")
    if not expected:
        raise ReceiverApiError("TELEGRAM_BOT_USERNAME is required in webhook mode")
    if returned_username != expected:
        raise ReceiverApiError("Telegram getMe returned the wrong bot")
    return returned_username


def validate_webhook_contract(url, allowed_hosts):
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https":
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL must use HTTPS")
    if not parsed.hostname:
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL must contain a public hostname")
    hostname = parsed.hostname.lower().rstrip(".")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None:
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL must not use an IP address")
    if hostname in {"localhost", "localhost.localdomain"} or hostname.endswith(".localhost"):
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL must use a public hostname")
    configured = {str(host).strip().strip("[]").lower() for host in (allowed_hosts or set())}
    if hostname not in configured:
        raise ReceiverApiError(
            "TELEGRAM_WEBHOOK_URL hostname is not included in DJANGO_ALLOWED_HOSTS"
        )
    if not parsed.path.startswith("/"):
        raise ReceiverApiError("TELEGRAM_WEBHOOK_URL must contain a public webhook path")
    return True


def run_polling(api, lock_path, offset_path):
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "superharry.settings")
    import django
    django.setup()
    import superharry.telegram as telegram

    transport = DeploymentTelegramTransport(api)
    telegram._telegram_transport = transport
    offset = load_polling_offset(offset_path)
    stop = False

    def stop_receiver(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGTERM, stop_receiver)
    signal.signal(signal.SIGINT, stop_receiver)

    with active_receiver_lock(lock_path):
        preflight_receiver(api)
        while not stop:
            try:
                updates = api.get_updates(offset=offset, timeout=20)["result"]
                for update in updates:
                    offset = int(update["update_id"]) + 1
                    telegram.dispatch_telegram_update(update, transport=transport)
                    save_polling_offset(offset_path, offset)
            except ReceiverApiError:
                time.sleep(5)


def main():
    mode = os.environ.get("TELEGRAM_RECEIVER_MODE", "polling").strip().lower()
    if mode in {"", "disabled"}:
        return 0

    try:
        api = TelegramReceiverApi(read_private_token())
        if mode == "webhook":
            configure_webhook(api)
            while True:
                time.sleep(60)
        if mode != "polling":
            raise ReceiverApiError("TELEGRAM_RECEIVER_MODE must be polling, webhook, or disabled")
        run_polling(
            api,
            os.environ.get("TELEGRAM_RECEIVER_LOCK_FILE", "/data/telegram_receiver.lock"),
            os.environ.get("TELEGRAM_RECEIVER_OFFSET_FILE", "/data/telegram_receiver.offset"),
        )
        return 0
    except ReceiverApiError as exc:
        print(json.dumps({"status": "blocked", "reason": str(exc)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
