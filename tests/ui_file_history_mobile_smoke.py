"""Verify File history layout and behavior using isolated synthetic files."""
# ruff: noqa: E402

import os
import tempfile
import threading
from datetime import timedelta
from pathlib import Path
from wsgiref.simple_server import make_server

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-file-history-ui-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-file-history-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from django.utils import timezone
from playwright.sync_api import sync_playwright

from superharry.models import ArtifactGroup, ChatInput, Conversation, Message, SkillArtifact, SkillRun
from tests.ui_compact_record_support import assert_compact_record_table

call_command("migrate", verbosity=0)
User = get_user_model()
owner = User.objects.create_user(username="history-owner", password="synthetic-password-32")
other_owner = User.objects.create_user(username="history-one-file", password="synthetic-password-32")
empty_owner = User.objects.create_user(username="history-empty", password="synthetic-password-32")
admin = User.objects.create_user(username="history-admin", password="synthetic-admin-password-32")
admin.groups.add(Group.objects.get_or_create(name="Administrators")[0])

long_file_name = "synthetic-" + ("campus-quarterly-reference-material-" * 3) + "-uploaded.csv"
long_conversation_title = "Synthetic conversation " + ("for long responsive layout values " * 4)
conversation = Conversation.objects.create(owner=owner, title=long_conversation_title)
message = Message.objects.create(conversation=conversation, role="user", content="synthetic input")
ChatInput.objects.create(
    owner=owner, message=message, name=long_file_name,
    media_type="text/csv", payload=b"name,amount\nsynthetic,4\n",
)
ChatInput.objects.create(
    owner=owner, name="synthetic-unknown-date.txt", media_type="text/plain",
    payload=b"synthetic unknown date", created_at=None,
)
ChatInput.objects.bulk_create([
    ChatInput(owner=owner, name=f"synthetic-history-{index:02}.txt", media_type="text/plain", payload=b"synthetic")
    for index in range(50)
])
ChatInput.objects.filter(name__startswith="synthetic-history-").update(
    created_at=timezone.now() - timedelta(days=1)
)
ChatInput.objects.create(
    owner=other_owner, name="synthetic-one-page-owner.txt", media_type="text/plain", payload=b"synthetic"
)
reply = Message.objects.create(conversation=conversation, role="assistant", content="synthetic generated file")
run = SkillRun.objects.create(owner=owner, reply=reply, skill_name="synthetic", repository_skill=True)
group = ArtifactGroup.objects.create(owner=owner, conversation=conversation, name="synthetic-generated-report.pdf")
artifact = SkillArtifact.objects.create(
    run=run, group=group, name="synthetic-generated-report.pdf", payload=b"synthetic pdf"
)
SkillArtifact.objects.create(
    run=run, group=group, name="synthetic-generated-report_ver2.pdf", payload=b"synthetic old version"
)

server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
server.timeout = 0.5


def serve():
    try:
        server.serve_forever()
    finally:
        connections.close_all()


thread = threading.Thread(target=serve, daemon=True)
thread.start()
base = f"http://127.0.0.1:{server.server_port}"


def sign_in(page, username, password):
    page.goto(base + "/login/")
    page.get_by_label("Username:").fill(username)
    page.get_by_label("Password:").fill(password)
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(base + "/")


def set_theme(page, value):
    page.locator("[data-theme-select]").evaluate(
        "(element, selected) => { element.value = selected; element.dispatchEvent(new Event('input', {bubbles: true})); }",
        value,
    )


try:
    with sync_playwright() as playwright:
        browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
        browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(7000)
            page.emulate_media(reduced_motion="reduce", color_scheme="light")
            sign_in(page, "history-owner", "synthetic-password-32")
            page.goto(base + "/files/")
            assert page.get_by_role("heading", name="File history").is_visible()
            assert page.get_by_role("navigation", name="Folder sections").get_by_role("link").count() == 2
            assert page.get_by_role("heading", name="Period-based deletion").is_visible()
            assert page.get_by_role("button", name="Review deletion").is_visible()
            assert page.get_by_role("link", name="Administrative access audit").count() == 0
            assert page.locator(".file-history-delete-group .file-history-note").is_visible()
            assert page.locator(".file-history-list .file-history-note").is_visible()
            assert page.get_by_text(long_file_name, exact=True).is_visible()
            assert page.get_by_text(long_conversation_title, exact=True).first.is_visible()
            assert page.get_by_text("Page 1 of 2", exact=True).is_visible()
            page.get_by_role("navigation", name="File history pages").get_by_role("button", name="Next").click()
            assert page.get_by_text("Date unavailable").is_visible()
            page.get_by_role("navigation", name="File history pages").get_by_role("button", name="Previous").click()
            page.get_by_role("row").filter(has_text="synthetic-generated-report.pdf").get_by_role("link", name="Delete").click()
            assert page.get_by_role("heading", name="Delete 2 files?").is_visible()
            assert page.get_by_text("synthetic-generated-report_ver2.pdf (generated)", exact=True).is_visible()
            page.get_by_role("link", name="Cancel").click()
            page.goto(base + "/files/")

            screenshots = Path(tempfile.gettempdir()) / "superharry-file-history-ui"
            screenshots.mkdir(parents=True, exist_ok=True)
            for theme_value, theme_name in (("0", "light"), ("2", "dark")):
                for width, viewport_name in ((1440, "desktop"), (768, "narrow"), (375, "narrow-small")):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.goto(base + "/files/")
                    set_theme(page, theme_value)
                    assert page.locator("html").get_attribute("data-theme") == theme_name
                    assert_compact_record_table(
                        page, page.get_by_role("table"), narrow=width <= 768
                    )
                    assert page.get_by_text(long_file_name, exact=True).is_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                    if os.environ.get("UI_AXE_PATH"):
                        page.add_script_tag(path=os.environ["UI_AXE_PATH"])
                        violations = page.evaluate(
                            "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(item => item.id)"
                        )
                        assert not violations, (theme_name, width, violations)
                    if width in (1440, 375):
                        page.screenshot(
                            path=str(screenshots / f"file-history-owner-{theme_name}-{width}.png"),
                            full_page=True,
                        )

            # The table says which page is shown, and the selected owner survives pagination.
            sign_in(page, "history-admin", "synthetic-admin-password-32")
            page.goto(base + "/files/")
            page.locator("#owner").select_option(str(owner.pk))
            page.get_by_role("button", name="Show files").click()
            assert page.url.endswith(f"/files/?owner={owner.pk}")
            assert page.get_by_role("group", name="Filter and audit").is_visible()
            assert page.get_by_label("Filter files by user").get_by_label("User").input_value() == str(owner.pk)
            assert page.get_by_role("button", name="Review deletion").is_disabled() is False
            assert page.get_by_text("Page 1 of 2", exact=True).is_visible()
            for theme_value, theme_name in (("0", "light"), ("2", "dark")):
                for width in (1440, 375):
                    page.set_viewport_size({"width": width, "height": 900})
                    page.goto(base + f"/files/?owner={owner.pk}")
                    set_theme(page, theme_value)
                    assert page.locator("html").get_attribute("data-theme") == theme_name
                    assert_compact_record_table(
                        page, page.get_by_role("table"), narrow=width <= 768
                    )
                    assert page.get_by_text("Page 1 of 2", exact=True).is_visible()
                    if os.environ.get("UI_AXE_PATH"):
                        page.add_script_tag(path=os.environ["UI_AXE_PATH"])
                        violations = page.evaluate(
                            "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(item => item.id)"
                        )
                        assert not violations, ("admin", theme_name, width, violations)
                    if width == 375:
                        page.screenshot(
                            path=str(screenshots / f"file-history-admin-{theme_name}-375.png"),
                            full_page=True,
                        )
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(base + f"/files/?owner={owner.pk}")
            assert page.get_by_role("navigation", name="File history pages").get_by_role("button", name="Next").is_visible()
            page.get_by_role("navigation", name="File history pages").get_by_role("button", name="Next").click()
            assert page.get_by_text("Page 2 of 2", exact=True).is_visible()
            assert page.locator("#owner").input_value() == str(owner.pk)
            assert page.locator(".sh-pagination input[name=owner]").input_value() == str(owner.pk)
            page.goto(base + f"/files/?owner={other_owner.pk}")
            assert page.get_by_text("Page 1 of 1", exact=True).is_visible()
            assert page.get_by_role("navigation", name="File history pages").get_by_role("button").count() == 0

            # Without a selected owner, period deletion is clearly unavailable to administrators.
            page.goto(base + "/files/")
            assert page.get_by_role("button", name="Review deletion").is_disabled()
            assert page.get_by_text("Select a user before deleting by period.", exact=True).is_visible()
            assert page.get_by_role("link", name="Administrative access audit").is_visible()
            page.get_by_role("link", name="Administrative access audit").focus()
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement.matches(':focus-visible')")

            # Empty results have a semantic row and no page controls.
            page.goto(base + f"/files/?owner={empty_owner.pk}")
            assert page.get_by_role("cell", name="No files found.").is_visible()
            assert page.locator("tr.sh-compact-empty-row").count() == 1
            assert page.get_by_role("navigation", name="File history pages").count() == 0
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
            page.screenshot(path=str(screenshots / "file-history-empty-admin.png"), full_page=True)

            if os.environ.get("UI_AXE_PATH"):
                page.add_script_tag(path=os.environ["UI_AXE_PATH"])
                violations = page.evaluate(
                    "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(item => item.id)"
                )
                assert not violations, ("admin-empty", violations)
        finally:
            browser.close()
    print("PASS: File history authorization surface, deletion review, selected-owner pagination, empty state, desktop/narrow layouts, themes, focus, overflow, and axe")
    print(f"Screenshots: {screenshots}")
finally:
    server.shutdown()
    thread.join()
    server.server_close()
    connections.close_all()
    temporary_directory.cleanup()
