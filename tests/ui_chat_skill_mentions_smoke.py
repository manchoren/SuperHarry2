"""Exercise skill mention insertion and autocomplete in the browser."""

# ruff: noqa: E402
import os
import re
import tempfile
import threading
import base64
import json
from pathlib import Path
from uuid import uuid4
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
from superharry.models import Conversation, Message, SkillRun
from playwright.sync_api import sync_playwright


call_command("migrate", verbosity=0)
user = get_user_model().objects.create_user(
    username="skill-mentions-user", password="synthetic-password-32"
)
failed_conversation = Conversation.objects.create(owner=user, title="Recorded Skill failure")
failed_reply = Message.objects.create(
    conversation=failed_conversation,
    role="assistant",
    content="The recorded Skill run is available.",
)
failed_run = SkillRun.objects.create(
    owner=user,
    reply=failed_reply,
    skill_name="report",
    repository_skill=True,
)
skill_spool = tempfile.TemporaryDirectory(prefix="superharry-failed-skill-spool-")
settings.SKILL_SPOOL = skill_spool.name
(Path(skill_spool.name) / f"{failed_run.job_id}.skill-result").write_text(
    '{"status":"failed","reason":"worker_error","message":"The worker could not open the input."}',
    encoding="utf-8",
)
queued_identifier = uuid4()
activity_conversation = Conversation.objects.create(owner=user, title="Tool activity states")
activity_prompt = Message.objects.create(
    conversation=activity_conversation,
    role="user",
    content="Show queued and interrupted tool activity",
)
Message.objects.create(
    conversation=activity_conversation,
    prompt=activity_prompt,
    role="assistant",
    content="The Skill run is queued.",
    activity=[{
        "kind": "tool",
        "label": "Run skill",
        "state": "queued",
        "url": f"/skill-runs/{queued_identifier}/",
    }],
)
Message.objects.create(
    conversation=activity_conversation,
    prompt=activity_prompt,
    role="assistant",
    content="The browser attempt did not finish.",
    complete=False,
    activity=[{
        "kind": "tool",
        "label": "Browse page",
        "state": "interrupted",
    }],
)
delivery_conversation = Conversation.objects.create(owner=user, title="Inline artifact delivery")
delivery_reply = Message.objects.create(
    conversation=delivery_conversation,
    role="assistant",
    content="The Skill run is starting.",
)
delivery_run = SkillRun.objects.create(
    owner=user,
    reply=delivery_reply,
    skill_name="report",
    repository_skill=True,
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
        page.goto(base + f"/chat/{failed_conversation.pk}/")
        notice = page.locator(".skill-failure")
        notice.wait_for(state="visible")
        notice_text = notice.inner_text()
        assert "Skill failed" in notice_text
        assert "report" in notice_text
        assert "The worker could not open the input." in notice.inner_text()
        assert notice.get_by_role("link", name="View recorded result").is_visible()
        page.evaluate("document.documentElement.dataset.theme='light'")
        page.screenshot(path="docs/issue-162-recorded-skill-failure-light.png", full_page=True)
        page.evaluate("document.documentElement.dataset.theme='dark'")
        page.screenshot(path="docs/issue-162-recorded-skill-failure-dark.png", full_page=True)
        page.goto(base + f"/chat/{delivery_conversation.pk}/")
        delivery_status = page.locator(
            f'[data-run-id="{delivery_run.job_id}"] .skill-run-status'
        )
        delivery_status.wait_for(state="visible")
        assert delivery_status.inner_text() in ("Queued", "Running")
        (Path(skill_spool.name) / f"{delivery_run.job_id}.skill-running").write_text(
            "{}",
            encoding="utf-8",
        )
        page.wait_for_timeout(3500)
        assert delivery_status.inner_text() == "Running"
        (Path(skill_spool.name) / f"{delivery_run.job_id}.skill-result").write_text(
            json.dumps({"status": "complete", "output": "done"}),
            encoding="utf-8",
        )
        (Path(skill_spool.name) / f"{delivery_run.job_id}.skill-artifacts").write_text(
            json.dumps({
                "generation": 0,
                "files": [
                    {
                        "name": "generated.txt",
                        "data": base64.b64encode(b"delivered after the stream closed").decode("ascii"),
                    },
                    {
                        "name": "generated-summary.txt",
                        "data": base64.b64encode(b"second delivered file").decode("ascii"),
                    },
                ],
            }),
            encoding="utf-8",
        )
        page.get_by_text("Download generated.txt", exact=True).wait_for()
        page.get_by_text("Download generated-summary.txt", exact=True).wait_for()
        assert page.locator(
            f'[data-run-id="{delivery_run.job_id}"] .skill-run-status'
        ).get_attribute("data-state") == "complete"
        page.goto(base + f"/chat/{delivery_conversation.pk}/")
        page.get_by_text("Download generated.txt", exact=True).wait_for()
        page.get_by_text("Download generated-summary.txt", exact=True).wait_for()
        assert page.locator(
            f'[data-run-id="{delivery_run.job_id}"] .skill-run-status'
        ).get_attribute("data-state") == "complete"
        page.goto(base + f"/chat/{activity_conversation.pk}/")
        queued_activity = page.locator(".assistant-activity").filter(has_text="Run skill")
        interrupted_activity = page.locator(".assistant-activity").filter(has_text="Browse page")
        queued_activity.wait_for(state="visible")
        interrupted_activity.wait_for(state="visible")
        queued_activity.locator("summary").click()
        interrupted_activity.locator("summary").click()
        queued = queued_activity.get_by_text("Queued; view run", exact=True)
        assert queued.is_visible()
        queued_link = queued.evaluate("element => element.closest('a').getAttribute('href')")
        assert queued_link == f"/skill-runs/{queued_identifier}/"
        interrupted = interrupted_activity.get_by_text("Interrupted", exact=True)
        assert interrupted.is_visible()
        assert interrupted_activity.get_by_text("Browse page", exact=True).is_visible()
        page.evaluate("document.documentElement.dataset.theme='light'")
        page.screenshot(path="docs/issue-168-queued-interrupted-light.png", full_page=True)
        page.evaluate("document.documentElement.dataset.theme='dark'")
        page.screenshot(path="docs/issue-168-queued-interrupted-dark.png", full_page=True)
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert queued.is_visible()
        assert interrupted.is_visible()
        page.goto(base + "/")
        chat_submissions = []
        page.on("request", lambda request: chat_submissions.append(request) if request.url.endswith("/chat/send/") else None)

        message = page.locator("#message")
        menu_search = page.locator("#skill-menu-search")
        page.locator("[data-theme-select]").evaluate("element => { element.value = '2'; element.dispatchEvent(new Event('input', {bubbles:true})); element.dispatchEvent(new Event('change', {bubbles:true})); }")
        assert page.locator("html").get_attribute("data-theme") == "dark"
        message.fill("Start end")
        message.evaluate("element => element.setSelectionRange(6, 6)")
        skill_menu = page.locator("#composer details.composer-popover").nth(1)
        available_names = page.locator("#available-skills option").evaluate_all(
            "options => options.map(option => option.value)"
        )
        other_skill = next(name for name in available_names if name != "summarize")
        skill_menu.locator("summary").focus()
        page.keyboard.press("Enter")
        assert skill_menu.evaluate("element => element.open")
        menu_search.evaluate("element => { element.value = 'summarize'; }")
        menu_search.press("Enter")
        assert message.input_value() == "Start /summarize end"
        assert not chat_submissions
        assert page.locator("#message-highlights").is_visible()
        assert not page.locator("#selected-skill-label").count()
        assert not page.locator("#composer [name=selected_skill]").count()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        skill_menu.locator("summary").focus()
        page.keyboard.press("Enter")
        menu_search.evaluate("(element, value) => { element.value = value; element.dispatchEvent(new Event('change', {bubbles: true})); }", "summarize")
        assert message.input_value() == "Start /summarize /summarize end"
        skill_menu.locator("summary").focus()
        page.keyboard.press("Enter")
        menu_search.evaluate("(element, value) => { element.value = value; element.dispatchEvent(new Event('change', {bubbles: true})); }", other_skill)
        assert message.input_value() == f"Start /summarize /summarize /{other_skill} end"
        message.fill(f"Compare /summarize with /{other_skill}")
        assert page.locator("#message-highlights .skill-mention").count() == 2
        message.fill(f"Compare only /{other_skill}")
        assert page.locator("#message-highlights .skill-mention").count() == 1
        suggestions = page.get_by_role("listbox", name="Skill suggestions")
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
        message.fill("")
        assert page.locator("#message-highlights").is_hidden()

        message.fill("Please use /summ")
        suggestions.wait_for(state="visible")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        assert message.input_value() == "Please use /summarize "
        sent = []

        def capture_submission(route):
            sent.append(route.request.post_data)
            route.fulfill(status=400, content_type="application/json", body='{"error":"Synthetic rejection"}')

        page.route("**/chat/send/", capture_submission)
        page.get_by_role("button", name="Send").click()
        page.get_by_text("Synthetic rejection").wait_for()
        assert re.search(r'name="message"\r?\n\r?\nPlease use /summarize ', sent[-1])
        assert message.input_value() == "Please use /summarize "
        assert page.locator("#message-highlights").is_visible()
        page.get_by_role("button", name="Send").click()
        page.get_by_text("Synthetic rejection").wait_for()
        first_id = re.search(r'name="submission_id"\r?\n\r?\n([0-9a-f-]+)', sent[0])
        second_id = re.search(r'name="submission_id"\r?\n\r?\n([0-9a-f-]+)', sent[1])
        assert first_id and second_id
        assert first_id.group(1) != second_id.group(1)

        # Chat request and gateway behavior are covered by the Django contract tests.
        browser.close()
    print("PASS: menu insertion at caret, repeated mentions, autocomplete, unavailable feedback, dark theme, and narrow layout")
finally:
    server.shutdown()
    server.server_close()
    connections.close_all()
    skill_spool.cleanup()
    temporary_directory.cleanup()
