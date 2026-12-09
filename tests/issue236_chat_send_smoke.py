"""Verify the first chat send renders and reconciles optimistically."""

import os
import tempfile
import threading
import time
import sys
from pathlib import Path
from wsgiref.simple_server import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-issue236-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-issue236-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "issue236.sqlite3"),
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections

from superharry.models import ChatLimits

call_command("migrate", verbosity=0)
ChatLimits.objects.get_or_create(pk=1)
user = get_user_model().objects.create_user(
    username="issue236-user",
    password="synthetic-issue236-password",
)

server = make_server(
    "127.0.0.1",
    0,
    StaticFilesHandler(get_wsgi_application()),
)
port = server.server_port


def serve_application():
    try:
        server.serve_forever()
    finally:
        connections.close_all()


server_thread = threading.Thread(target=serve_application, daemon=True)
server_thread.start()
base = f"http://127.0.0.1:{port}"

from playwright.sync_api import sync_playwright

if __name__ == "__main__":
    try:
        with sync_playwright() as playwright:
            browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
            browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(5000)

            page.goto(base + "/login/")
            page.get_by_label("Username:").fill("issue236-user")
            page.get_by_label("Password:").fill("synthetic-issue236-password")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url(base + "/")

            page.locator("#message").fill("First delayed message")
            def accept_after_delay(route):
                time.sleep(3.0)
                route.fulfill(
                    status=204,
                    headers={
                        "Location": "/chat/1/",
                        "X-Conversation-Id": "1",
                    },
                )

            page.route("**/chat/send/", accept_after_delay)
            page.evaluate("document.querySelector('#composer').requestSubmit()")

            page.wait_for_timeout(100)
            optimistic = page.locator("#messages article.sh-message-user").filter(
                has_text="First delayed message"
            )
            assert optimistic.count() == 1
            accepted = page.locator("#messages article[data-state='accepted']")
            accepted.wait_for(state="visible", timeout=10000)

            page.wait_for_timeout(500)
            assert page.locator("#messages article.sh-message-user").count() == 1
            assert page.locator("#messages article.sh-message-user").filter(
                has_text="First delayed message"
            ).count() == 1

            page.unroute("**/chat/send/")

            def reject_after_delay(route):
                route.fulfill(
                    status=400,
                    content_type="application/json",
                    body='{"error":"The message was rejected. Edit it and resend."}',
                )

            page.route("**/chat/1/send/", reject_after_delay)
            page.evaluate("document.querySelector('#message').readOnly = false; document.querySelector('.sh-send').disabled = false")
            page.locator("#message").fill("Recover this rejected text")
            page.evaluate("document.querySelector('#composer').requestSubmit()")

            rejected = page.locator("#messages article[data-state='rejected']")
            rejected.wait_for(state="visible")
            assert rejected.locator("p").inner_text() == "Recover this rejected text"
            assert "Send failed" in rejected.inner_text()
            assert page.locator("#message").input_value() == "Recover this rejected text"

            browser.close()
        print("Issue #236 optimistic chat send smoke passed")
    finally:
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
        connections.close_all()
        temporary_directory.cleanup()
