"""Exercise actual Docker Compose recreation and persistent Telegram state."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def run(*args, check=True):
    result = subprocess.run(
        list(args),
        cwd=ROOT,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if check and result.returncode != 0:
        raise RuntimeError(result.stdout)
    return result


def docker_output(*args):
    return run("docker", *args).stdout.strip()


def secret_env():
    secrets = ROOT / ".secrets"
    secrets.mkdir(exist_ok=True)
    (secrets / "django_secret_key").write_text("synthetic-docker-upgrade-key", encoding="utf-8")
    (secrets / "recovery_password").write_text("SyntheticRecoveryPassword123!", encoding="utf-8")
    (secrets / "workspace_worker_token").write_text("synthetic-workspace-token", encoding="utf-8")
    (secrets / "telegram_bot_token").write_text("synthetic-docker-bot-token", encoding="utf-8")
    (secrets / "telegram_webhook_secret").write_text("synthetic-webhook-secret", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "SUPERHARRY_PORT": "18095",
        "TELEGRAM_RECEIVER_MODE": "webhook",
        "TELEGRAM_BOT_USERNAME": "SuperHarryBot",
        "DJANGO_ALLOWED_HOSTS": "telegram.example.com",
        "TELEGRAM_WEBHOOK_URL": "https://telegram.example.com/telegram/webhook/",
        "TELEGRAM_API_BASE": "http://host.docker.internal:18096",
        "DJANGO_SECRET_KEY_PATH": str(secrets / "django_secret_key"),
        "RECOVERY_PASSWORD_PATH": str(secrets / "recovery_password"),
        "WORKSPACE_WORKER_TOKEN_PATH": str(secrets / "workspace_worker_token"),
        "TELEGRAM_BOT_TOKEN_PATH": str(secrets / "telegram_bot_token"),
        "TELEGRAM_WEBHOOK_SECRET_PATH": str(secrets / "telegram_webhook_secret"),
    })
    return env


FIXTURE = r"""
from django.contrib.auth import get_user_model
from superharry.models import TelegramChatLink, TelegramFileRetrievalRequest
u=get_user_model().objects.filter(username='telegram-docker-upgrade').first()
if u is not None: u.delete()
u=get_user_model().objects.create_user(username='telegram-docker-upgrade',password='SyntheticPassword123!')
l=TelegramChatLink.objects.create(account=u,telegram_user_id=295295,private_chat_id=295295)
r=TelegramFileRetrievalRequest.objects.create(account=u,inbound_update_id=295295,original_intent='Send original PDF',state='pending')
print('fixture-created')
"""

VERIFY = r"""
import json
from django.contrib.auth import get_user_model
from superharry.models import TelegramChatLink, TelegramFileRetrievalRequest
u=get_user_model().objects.get(username='telegram-docker-upgrade')
print(json.dumps({'link':TelegramChatLink.objects.filter(account=u,telegram_user_id=295295,private_chat_id=295295,revoked_at__isnull=True).exists(),'pending':TelegramFileRetrievalRequest.objects.filter(account=u,inbound_update_id=295295,state='pending').exists()}))
""".replace("import json", "import json")


def compose(env, *args):
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(result.stdout)
    return result.stdout


class FakeTelegramApi(BaseHTTPRequestHandler):
    set_webhook_calls = 0

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(length).decode("utf-8")
        params = parse_qs(body)
        if self.path.endswith("/getMe"):
            payload = {"ok": True, "result": {"id": 295295, "username": "SuperHarryBot"}}
        elif self.path.endswith("/setWebhook"):
            type(self).set_webhook_calls += 1
            payload = {
                "ok": True,
                "result": True,
            }
        else:
            payload = {"ok": False, "description": "unsupported synthetic endpoint"}
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, _format, *_args):
        return


def main():
    env = secret_env()
    cleanup = []
    server = HTTPServer(("0.0.0.0", 18096), FakeTelegramApi)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        compose(env, "up", "-d", "--build", "--force-recreate", "django", "telegram-receiver")
        for _ in range(60):
            ps = docker_output("compose", "ps", "--format", "json")
            if '"State":"running"' in ps or '"State": "running"' in ps:
                break
            time.sleep(1)
        time.sleep(3)
        webhook_calls_after_start = FakeTelegramApi.set_webhook_calls
        compose(env, "exec", "-T", "django", "python", "-m", "django", "migrate", "--noinput")
        compose(env, "exec", "-T", "django", "python", "-m", "django", "shell", "-c", FIXTURE)

        before_django = docker_output("compose", "ps", "-q", "django").strip()
        before_receiver = docker_output("compose", "ps", "-q", "telegram-receiver").strip()

        compose(env, "up", "-d", "--force-recreate", "django", "telegram-receiver")
        time.sleep(3)

        after_django = docker_output("compose", "ps", "-q", "django").strip()
        after_receiver = docker_output("compose", "ps", "-q", "telegram-receiver").strip()
        time.sleep(3)
        webhook_calls_after_recreate = FakeTelegramApi.set_webhook_calls
        verify_output = compose(
            env, "exec", "-T", "django", "python", "-m", "django", "shell", "-c", VERIFY
        )

        verification = None
        for line in verify_output.splitlines():
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                verification = json.loads(line)
        report = {
            "status": "passed" if (
                before_django != after_django
                and before_receiver != after_receiver
                and webhook_calls_after_start >= 1
                and webhook_calls_after_recreate >= webhook_calls_after_start + 1
                and verification
                and verification.get("link")
                and verification.get("pending")
            ) else "failed",
            "container_recreated": before_django != after_django and before_receiver != after_receiver,
            "django_container_recreated": before_django != after_django,
            "django_container_before": before_django,
            "django_container_after": after_django,
            "receiver_container_recreated": before_receiver != after_receiver,
            "receiver_container_before": before_receiver,
            "receiver_container_after": after_receiver,
            "existing_link_after_recreate": bool(verification and verification.get("link")),
            "pending_retrieval_after_recreate": bool(verification and verification.get("pending")),
            "webhook_start_configured": webhook_calls_after_start >= 1,
            "webhook_restart_configured": webhook_calls_after_recreate >= webhook_calls_after_start + 1,
            "webhook_set_calls_after_start": webhook_calls_after_start,
            "webhook_set_calls_after_recreate": webhook_calls_after_recreate,
            "live": False,
        }
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "passed" else 1
    finally:
        server.shutdown()
        server.server_close()
        try:
            compose(env, "down", "--remove-orphans")
        except Exception:
            pass
        secrets = ROOT / ".secrets"
        for name in ("django_secret_key", "recovery_password", "workspace_worker_token", "telegram_bot_token", "telegram_webhook_secret"):
            path = secrets / name
            if path.exists():
                path.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
