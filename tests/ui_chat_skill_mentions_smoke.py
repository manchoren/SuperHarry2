"""Exercise skill mention insertion and autocomplete in the browser."""

# ruff: noqa: E402
import os
import tempfile
import threading
from pathlib import Path
from wsgiref.simple_server import make_server

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-skill-mentions-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-skill-mentions-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from playwright.sync_api import sync_playwright


call_command("migrate", verbosity=0)
user = get_user_model().objects.create_user(
    username="skill-mentions-user", password="synthetic-password-32"
)
settings.OMNIROUTE_URL = "http://synthetic-gateway.invalid"
settings.OMNIROUTE_API_KEY = "synthetic-gateway-key"
settings.CHAT_MODEL = "test/skill-mentions"
settings.CATALOG_CHAT_MODELS = ["test/alternate", "test/free-model", "test/skill-mentions"]
server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"

try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path=os.environ["UI_BROWSER_PATH"], headless=True
        )
        page = browser.new_page(viewport={"width": 1440, "height": 900})
        page.goto(base + "/login/")
        page.get_by_label("Username:").fill("skill-mentions-user")
        page.get_by_label("Password:").fill("synthetic-password-32")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url(base + "/")

        message = page.locator("#message")
        menu_search = page.locator("#skill-menu-search")
        page.locator("[data-theme-select]").evaluate("element => { element.value = '2'; element.dispatchEvent(new Event('input', {bubbles:true})); element.dispatchEvent(new Event('change', {bubbles:true})); }")
        assert page.locator("html").get_attribute("data-theme") == "dark"
        message.fill("Start end")
        message.evaluate("element => element.setSelectionRange(6, 6)")
        page.locator("#composer details.composer-popover").filter(has=page.locator("#skill-menu-search")).locator("summary").click()
        menu_search.fill("summarize")
        menu_search.dispatch_event("change")
        assert message.input_value() == "Start /summarize /summarize end"
        assert not page.locator("#selected-skill-label").count()
        assert not page.locator("#composer [name=selected_skill]").count()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        menu_search.fill("summarize")
        menu_search.dispatch_event("change")
        assert message.input_value() == "Start /summarize /summarize end"
        suggestions = page.get_by_role("listbox", name="Skill suggestions")
        page.locator("#conversation-model").select_option("test/alternate")
        reasoning = page.get_by_label("Reasoning")
        assert reasoning.is_visible()
        reasoning.fill("2")
        assert page.locator("#reasoning-label").inner_text() == "Medium"
        message.fill("Please mention /summ")
        suggestions.wait_for(state="visible")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        assert message.input_value() == "Please mention /summarize "

        message.fill("Please mention /summarize and /sum")
        suggestions.wait_for(state="visible")
        page.locator('#skill-suggestions [role="option"]').filter(
            has_text="/summarize"
        ).click()
        assert message.input_value() == "Please mention /summarize and /summarize "

        message.fill("Use /summ")
        suggestions.wait_for(state="visible")
        page.keyboard.press("Escape")
        assert suggestions.is_hidden()
        message.fill("Remove /not-ready")
        assert page.locator("#message-highlights .skill-mention.is-unavailable").is_visible()
        message.fill("Corrected request")
        assert page.locator("#message-highlights .skill-mention.is-unavailable").count() == 0
        message.fill("Please use /summarize and /not-ready, then /summarize again.")
        assert page.locator("#message-highlights .skill-mention").count() == 3
        assert page.locator("#message-highlights .skill-mention.is-unavailable").count() == 1
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert page.locator("#message-highlights .skill-mention.is-unavailable").is_visible()

        # Chat request and gateway behavior are covered by the Django contract tests.
        browser.close()
    print("PASS: menu insertion at caret, repeated mentions, autocomplete, unavailable feedback, dark theme, and narrow layout")
finally:
    server.shutdown()
    server.server_close()
    connections.close_all()
    temporary_directory.cleanup()
