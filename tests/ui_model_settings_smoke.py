"""Exercise administrator model Settings in a real browser."""
import os
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch
from wsgiref.simple_server import make_server

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory(prefix="superharry-model-settings-") as directory:
    os.environ.update(
        DJANGO_SETTINGS_MODULE="superharry.settings",
        DJANGO_SECRET_KEY="synthetic-test",
        DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"),
    )
    import django

    django.setup()
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections

    call_command("migrate", verbosity=0)
    users = get_user_model()
    users.objects.create_user(username="regular", password="synthetic-password-32")
    admin = users.objects.create_user(username="settings-admin", password="synthetic-password-32")
    admin.groups.add(Group.objects.get(name="Administrators"))

    server = make_server(
        "127.0.0.1",
        0,
        StaticFilesHandler(get_wsgi_application()),
    )

    def serve():
        try:
            server.serve_forever()
        finally:
            connections.close_all()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    catalog = {
        "alpha/model": {"name": "Alpha"},
        "beta/model": {"name": "Beta"},
    }
    try:
        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=os.environ["UI_BROWSER_PATH"],
                    headless=True,
                )
                page = browser.new_page()
                page.goto(base + "/login/")
                page.get_by_label("Username:").fill("settings-admin")
                page.get_by_label("Password:").fill("synthetic-password-32")
                page.get_by_role("button", name="Sign in").click()
                page.get_by_role("link", name="Profile settings").click()
                page.get_by_role("tab", name="Models").click()

                search = page.get_by_label("Search models")
                search.fill("alpha")
                assert page.locator("[data-model='alpha/model']").is_visible()
                assert page.locator("[data-model='beta/model']").is_hidden()
                search.fill("missing")
                assert page.get_by_text("No models found.").is_visible()
                page.get_by_role("button", name="Clear search").click()
                assert search.input_value() == ""
                page.get_by_role("checkbox", name="Select alpha/model").check()
                search.fill("beta")
                assert page.get_by_text("0 selected").is_visible()
                assert page.locator("[data-model='alpha/model']").is_hidden()
                search.fill("")
                page.get_by_role("checkbox", name="Select alpha/model").check()
                assert page.get_by_text("1 selected").is_visible()
                page.get_by_role("checkbox", name="Select visible models").check()
                assert page.get_by_text("2 selected").is_visible()
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="Disable selected").click()
                page.get_by_text("Disabled 2 models. Removed 0 favorites.").wait_for()
                assert page.get_by_text("0 selected").is_visible()

                availability_filter = page.locator("#model-settings-filter")
                availability_filter.select_option("disabled")
                assert page.locator("[data-model='alpha/model']").is_visible()
                assert page.locator("[data-model='beta/model']").is_visible()
                page.get_by_role("checkbox", name="Select visible models").check()
                assert page.get_by_text("2 selected").is_visible()
                page.get_by_role("button", name="Enable selected").click()
                page.get_by_text("Enabled 2 models.").wait_for()
                assert page.get_by_text("0 selected").is_visible()
                availability_filter.select_option("all")

                alpha_availability = page.get_by_label("Availability for alpha/model")
                alpha_availability.select_option("0", force=True)
                page.get_by_text("Model disabled. Removed 0 favorites.").wait_for()
                page.get_by_role("checkbox", name="Select alpha/model").check()
                page.get_by_role("checkbox", name="Select beta/model").check()
                assert page.get_by_text("2 selected").is_visible()
                page.get_by_role("button", name="Enable selected").click()
                page.get_by_text("Enabled 1 model.").wait_for()
                assert page.get_by_text("0 selected").is_visible()
                availability_filter.select_option("all")

                availability = page.get_by_label("Availability for alpha/model")
                availability.select_option("0", force=True)
                page.get_by_text("Model disabled. Removed 0 favorites.").wait_for()
                favorite = page.get_by_role("button", name="Add alpha/model to favorites")
                assert favorite.is_disabled()
                availability.select_option("1", force=True)
                page.get_by_text("Model available. alpha/model can be selected in chat.").wait_for()
                favorite.click()
                page.get_by_text("alpha/model added to favorites.").wait_for()
                assert page.locator(
                    "[data-model='alpha/model'] [data-model-favorite]"
                ).get_attribute("aria-pressed") == "true"
                page.screenshot(
                    path=str(
                        Path(__file__).resolve().parents[1]
                        / "docs"
                        / "issue-254-models-light.png"
                    ),
                    full_page=True,
                )
                page.set_viewport_size({"width": 390, "height": 844})
                page.screenshot(
                    path=str(
                        Path(__file__).resolve().parents[1]
                        / "docs"
                        / "issue-254-models-narrow.png"
                    ),
                    full_page=True,
                )
                page.locator("[data-theme-select]").evaluate(
                    "(el) => { el.value = '2'; el.dispatchEvent(new Event('input', {bubbles: true})); }"
                )
                page.screenshot(
                    path=str(
                        Path(__file__).resolve().parents[1]
                        / "docs"
                        / "issue-254-models-dark.png"
                    ),
                    full_page=True,
                )
                page.set_viewport_size({"width": 1280, "height": 720})

                page.get_by_role("tab", name="Workspaces").click()
                page.get_by_label("Conversation byte limit").fill("1048576")
                page.get_by_label("Conversation file limit").fill("100")
                page.get_by_label("Account byte limit").fill("10485760")
                page.get_by_label("Account file limit").fill("1000")
                page.get_by_role("button", name="Save workspace limits").click()
                page.get_by_text("Workspace limits updated.").wait_for()
                page.screenshot(
                    path=str(
                        Path(__file__).resolve().parents[1]
                        / "docs"
                        / "issue-217-workspace-quotas-light.png"
                    ),
                    full_page=True,
                )
                page.locator("[data-theme-select]").evaluate(
                    "(el) => { el.value = '2'; el.dispatchEvent(new Event('input', {bubbles: true})); }"
                )
                page.screenshot(
                    path=str(
                        Path(__file__).resolve().parents[1]
                        / "docs"
                        / "issue-217-workspace-quotas-dark.png"
                    ),
                    full_page=True,
                )

                regular = browser.new_page()
                regular.goto(base + "/login/")
                regular.get_by_label("Username:").fill("regular")
                regular.get_by_label("Password:").fill("synthetic-password-32")
                regular.get_by_role("button", name="Sign in").click()
                regular.get_by_role("link", name="Profile settings").click()
                assert regular.get_by_role("tab", name="Models").count() == 0
                assert regular.get_by_role("tab", name="Workspaces").count() == 0
                browser.close()
        print("Model Settings browser smoke passed")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        connections.close_all()
