"""Exercise actual Docker Compose recreation and persistent Telegram state."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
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
    (secrets / "telegram_bot_token").write_text("replace-with-unconfigured-synthetic-token", encoding="utf-8")
    (secrets / "telegram_webhook_secret").write_text("synthetic-webhook-secret", encoding="utf-8")
    env = os.environ.copy()
    env.update({
        "SUPERHARRY_PORT": "18095",
        "TELEGRAM_RECEIVER_MODE": "disabled",
        "DJANGO_ALLOWED_HOSTS": "localhost,127.0.0.1",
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


def main():
    env = secret_env()
    cleanup = []
    try:
        compose(env, "up", "-d", "--build", "--force-recreate", "django", "telegram-receiver")
        for _ in range(60):
            ps = docker_output("compose", "ps", "--format", "json")
            if '"State":"running"' in ps or '"State": "running"' in ps:
                break
            time.sleep(1)
        compose(env, "exec", "-T", "django", "python", "-m", "django", "migrate", "--noinput")
        compose(env, "exec", "-T", "django", "python", "-m", "django", "shell", "-c", FIXTURE)

        before_django = docker_output("compose", "ps", "-q", "django").strip()
        before_receiver = docker_output("compose", "ps", "-q", "telegram-receiver").strip()

        compose(env, "up", "-d", "--force-recreate", "django", "telegram-receiver")
        time.sleep(3)

        after_django = docker_output("compose", "ps", "-q", "django").strip()
        after_receiver = docker_output("compose", "ps", "-q", "telegram-receiver").strip()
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
            "live": False,
        }
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "passed" else 1
    finally:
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
