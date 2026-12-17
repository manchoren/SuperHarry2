"""Exercise actual Docker Compose recreation and persistent Telegram state."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
import threading
import shutil
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
PROJECT = f"issue295-{uuid.uuid4().hex[:8]}"
STATE_DIR = ROOT / ".docker-smoke" / PROJECT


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
    if args and args[0] == "compose":
        return run("docker", "compose", "-p", PROJECT, *args[1:]).stdout.strip()
    return run("docker", *args).stdout.strip()


def secret_env():
    secrets = STATE_DIR / "secrets"
    secrets.mkdir(parents=True, exist_ok=True)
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
        ["docker", "compose", "-p", PROJECT, *args],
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
        elif self.path.endswith("/getWebhookInfo"):
            payload = {"ok": True, "result": {"url": ""}}
        elif self.path.endswith("/getUpdates"):
            payload = {"ok": True, "result": []}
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

        poll_env = env.copy()
        poll_env["TELEGRAM_RECEIVER_MODE"] = "polling"
        poll_env["TELEGRAM_WEBHOOK_URL"] = ""
        compose(poll_env, "up", "-d", "--force-recreate", "django", "telegram-receiver")
        time.sleep(3)
        polling_receiver_id = docker_output("compose", "ps", "-q", "telegram-receiver").strip()
        polling_state = ""
        polling_health = ""
        for _ in range(30):
            polling_state = docker_output(
                "inspect",
                "--format={{.State.Status}}",
                polling_receiver_id,
            ).strip()
            polling_health = docker_output(
                "inspect",
                "--format={{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}",
                polling_receiver_id,
            ).strip()
            if polling_state == "running" and polling_health == "healthy":
                break
            time.sleep(1)
        lock_owner_output = compose(
            poll_env,
            "exec",
            "-T",
            "telegram-receiver",
            "python",
            "-c",
            "import pathlib; p=pathlib.Path('/data/telegram_receiver.lock'); pid=int(p.read_text().strip()); c=pathlib.Path('/proc',str(pid),'cmdline').read_bytes(); print(str(pid)+'|'+str(b'telegram_receiver' in c))",
        ).strip()
        polling_receiver_running = polling_state == "running"
        polling_receiver_healthy = polling_health == "healthy"
        polling_lock_owner = lock_owner_output.endswith("|True")
        competing = subprocess.run(
            ["docker", "compose", "-p", PROJECT, "run", "--rm", "telegram-receiver"],
            cwd=ROOT,
            env=poll_env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=20,
            check=False,
        )
        polling_competition_blocked = competing.returncode != 0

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
                and polling_competition_blocked
                and polling_receiver_running
                and polling_receiver_healthy
                and polling_lock_owner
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
            "polling_startup_configured": polling_receiver_running and polling_receiver_healthy and polling_lock_owner,
            "polling_receiver_state": polling_state,
            "polling_receiver_health": polling_health,
            "polling_receiver_lock_owner": polling_lock_owner,
            "polling_competing_receiver_blocked": polling_competition_blocked,
            "polling_competing_receiver_output": (
                "One active Telegram receiver lock blocked competing startup"
                if "lock exists" in competing.stdout
                else "competing polling startup exited"
            ),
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
        shutil.rmtree(STATE_DIR, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
