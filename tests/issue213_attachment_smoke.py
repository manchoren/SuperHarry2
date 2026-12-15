"""Exercise real attachment submission and clearing in the chat composer."""
import os
import sys
import tempfile
import threading
from pathlib import Path
from wsgiref.simple_server import make_server
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with tempfile.TemporaryDirectory(prefix="superharry-issue-213-") as directory:
    os.environ.update(
        DJANGO_SETTINGS_MODULE="superharry.settings",
        DJANGO_SECRET_KEY="synthetic-issue-213",
        DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"),
    )
    import django
    django.setup()

    from django.contrib.auth import get_user_model
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections
    from django.conf import settings
    from playwright.sync_api import sync_playwright

    call_command("migrate", verbosity=0)
    settings.OMNIROUTE_URL = "http://fixture"
    settings.OMNIROUTE_API_KEY = "fixture"
    settings.CHAT_MODEL = "fixture/model"
    patch("superharry.chat.available_route_catalog", return_value={"fixture/model": {"id": "fixture/model"}}).start()
    patch("superharry.chat.stream_reply", return_value=(text for text in ["saved"])).start()

    user = get_user_model().objects.create_user(
        username="issue-213-user",
        password="synthetic-password-32",
    )
    server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))

    def serve():
        try:
            server.serve_forever()
        finally:
            connections.close_all()

    threading.Thread(target=serve, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"

    try:
        with sync_playwright() as playwright:
            installed_browser = os.environ.get("UI_BROWSER_PATH")
            if not installed_browser:
                candidates = sorted(
                    (Path.home() / "AppData/Local/ms-playwright").glob(
                        "chromium-*/chrome-win64/chrome.exe"
                    )
                )
                assert candidates, "Set UI_BROWSER_PATH to an installed Chromium executable"
                installed_browser = str(candidates[-1])
            browser = playwright.chromium.launch(
                executable_path=installed_browser,
                headless=True,
            )
            page = browser.new_page(viewport={"width": 1280, "height": 800})
            page.goto(base + "/login/")
            page.get_by_label("Username:").fill("issue-213-user")
            page.get_by_label("Password:").fill("synthetic-password-32")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url(base + "/")

            page.locator(".chat-attachment-panel .filepond--browser").set_input_files({
                "name": "report.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF synthetic",
            })
            page.wait_for_function(
                "window.chatFilePond && window.chatFilePond.getFiles().length === 1"
            )
            page.locator("#file-preview").wait_for(state="visible")
            page.get_by_role("button", name="Files", exact=True).click()
            pending = page.locator("#files-pending-list").get_by_text("report.pdf", exact=True)
            pending.wait_for()
            page.locator("#message").fill("Read this PDF")
            page.get_by_role("button", name="Send").click()
            page.wait_for_function(
                "window.chatFilePond && window.chatFilePond.getFiles().length === 0"
            )
            page.locator("#files-sources-list [data-source-id] strong").filter(
                has_text="report.pdf"
            ).wait_for()
            assert page.locator("#files-sources-list").get_by_text(
                "report.pdf", exact=True
            ).count() == 1
            pending.wait_for(state="detached")

            page.locator("#message").fill("Text only")
            page.get_by_role("button", name="Send").click()
            page.wait_for_timeout(500)
            assert page.locator("#files-sources-list [data-source-id]").count() == 1
            text_only_submission_id = page.locator(
                '#composer input[name="submission_id"]'
            ).get_attribute("value")

            page.locator(".chat-attachment-panel .filepond--browser").set_input_files({
                "name": "report.pdf",
                "mimeType": "application/pdf",
                "buffer": b"%PDF synthetic",
            })
            page.wait_for_function(
                "window.chatFilePond && window.chatFilePond.getFiles().length === 1"
            )
            page.locator("#message").fill("Send the same PDF again")
            reselection_submission_id = page.locator(
                '#composer input[name="submission_id"]'
            ).get_attribute("value")
            assert reselection_submission_id != text_only_submission_id
            page.get_by_role("button", name="Send").click()
            page.wait_for_function(
                "window.chatFilePond && window.chatFilePond.getFiles().length === 0"
            )
            page.goto(base + "/chat/1/")
            page.locator("#files-sources-list").wait_for()
            browser.close()

            print("Issue 213 attachment composer smoke passed")
    finally:
        connections.close_all()
        server.shutdown()
        server.server_close()
