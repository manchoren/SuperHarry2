"""Verify unsaved form prompts and saves with isolated synthetic accounts."""
# ruff: noqa: E402
import os
import tempfile
import threading
from pathlib import Path
from wsgiref.simple_server import make_server

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-unsaved-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-unsaved-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "unsaved.sqlite3"),
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from playwright.sync_api import sync_playwright

call_command("migrate", verbosity=0)
admins, _ = Group.objects.get_or_create(name="Administrators")
manager = get_user_model().objects.create_user(
    username="unsaved-manager", password="synthetic-unsaved-manager-password", is_staff=True
)
manager.groups.add(admins)
target = get_user_model().objects.create_user(
    username="unsaved-target", password="synthetic-unsaved-target-password", email="old@example.test"
)

server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()
base = f"http://127.0.0.1:{server.server_port}"

try:
    with sync_playwright() as playwright:
        browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
        browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        page = browser.new_page()
        page.set_default_timeout(5000)
        page.goto(base + "/login/")
        page.get_by_label("Username:").fill("unsaved-manager")
        page.get_by_label("Password:").fill("synthetic-unsaved-manager-password")
        page.get_by_role("button", name="Sign in").click()

        page.goto(base + "/accounts/")
        page.get_by_role("link", name="Edit", exact=True).click()
        assert page.locator("form[data-warn-unsaved]").count() == 1
        page.go_back()
        assert page.url.endswith("/accounts/")

        page.get_by_role("link", name="Edit", exact=True).click()
        page.get_by_label("Email").fill("new@example.test")
        prompts = []

        def dismiss_prompt(dialog):
            prompts.append(dialog.type)
            dialog.dismiss()

        page.on("dialog", dismiss_prompt)
        page.get_by_role("link", name="Back").click()
        assert prompts == ["beforeunload"]
        assert page.url.endswith(f"/accounts/{target.pk}/edit/")
        assert page.get_by_label("Email").input_value() == "new@example.test"

        page.remove_listener("dialog", dismiss_prompt)
        page.once("dialog", lambda dialog: (prompts.append(dialog.type), dialog.accept()))
        page.get_by_role("link", name="Back").click()
        assert page.url.endswith(f"/accounts/{target.pk}/")

        page.goto(base + "/accounts/")
        page.get_by_role("link", name="Edit", exact=True).click()
        page.get_by_label("Email").fill("saved@example.test")
        page.get_by_role("button", name="Save changes").click()
        assert page.get_by_text("saved@example.test", exact=True).is_visible()

        page.goto(base + "/accounts/")
        page.get_by_role("link", name="Edit", exact=True).click()
        page.once("dialog", lambda dialog: (_ for _ in ()).throw(AssertionError("clean form prompted")))
        page.get_by_role("link", name="Back").click()
        assert page.url.endswith(f"/accounts/{target.pk}/")
        browser.close()
    print("Unsaved form browser smoke passed: clean, dirty stay/leave, save, and Back.")
finally:
    server.shutdown()
    thread.join()
    server.server_close()
    connections.close_all()
    temporary_directory.cleanup()
