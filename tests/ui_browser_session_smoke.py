"""Check desktop chat-plus-panel and mobile full-screen browser return flow."""
# ruff: noqa: E402
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from wsgiref.simple_server import make_server

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-browser-session-ui-")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
spool_directory = Path(temporary_directory.name) / "spool"
spool_directory.mkdir()
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-browser-session-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
    SKILL_SPOOL=str(spool_directory),
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections
from playwright.sync_api import sync_playwright

from superharry.csv_protocol import publish
from superharry import browser_handoff
from superharry.models import Conversation, Message, SkillOutbox, SkillRun, VmSkill

call_command("migrate", verbosity=0)
owner = get_user_model().objects.create_user(username="browser-panel-ui", password="synthetic-password-32")
draft = VmSkill.objects.create(owner=owner, name="browser-panel-draft", purpose="Synthetic draft",
                               instructions="Synthetic instructions", files={"main.py": "print('ok')"})
conversation = Conversation.objects.create(owner=owner, title="Browser panel fixture")
prompt = Message.objects.create(conversation=conversation, role=Message.Role.USER, content="Read this page")
reply = Message.objects.create(
    conversation=conversation, prompt=prompt, role=Message.Role.ASSISTANT,
    content="Read-only browser result for UI fixture", complete=True,
)
run = SkillRun.objects.create(
    owner=owner, skill_name="playwright", repository_skill=True, reply=reply,
    execution_payload={"runtime": "playwright-browser", "target_url": "https://fixture.example/article"},
)
consent_run = SkillRun.objects.create(
    owner=owner, skill_name="playwright", repository_skill=True, reply=reply,
    execution_payload={"runtime": "playwright-browser", "browser_session": True,
                      "target_url": "https://fixture.example/login",
                      "browser_handoff": True, "action_request": "Sign in and read account page",
                      "action_route_id": "synthetic/route", "answer_route_id": "synthetic/route"},
)
control_run = SkillRun.objects.create(
    owner=owner, skill_name="playwright", repository_skill=True, reply=reply,
    execution_payload={"runtime": "playwright-browser", "browser_session": True,
                      "target_url": "https://fixture.example/login", "browser_handoff": True},
)
SkillOutbox.objects.create(job_id=consent_run.job_id, requested_by=owner, execution=consent_run,
                           state="awaiting_consent", payload={"target_url": "https://fixture.example/login"})
token = "ui-test-consent-token-01234567890123456789"
publish(spool_directory / f"{run.job_id}.skill-running", json.dumps({
    "runtime": "playwright-browser", "target_url": "https://fixture.example/article",
    "browser_session": True, "browser_handoff": False, "_browser_owner_id": owner.pk,
    "_browser_consent_token": token,
}).encode(), replace=False)
publish(spool_directory / f"{run.job_id}.browser-consent", json.dumps({
    "job_id": str(run.job_id), "owner_id": owner.pk, "token": token,
    "expires_at": time.time() + 180,
}).encode(), replace=False)
handoff_token = "ui-test-handoff-token-01234567890123456789"
publish(spool_directory / f"{control_run.job_id}.skill-running", json.dumps({
    "runtime": "playwright-browser", "target_url": "https://fixture.example/login",
    "browser_session": True, "browser_handoff": True, "_browser_owner_id": owner.pk,
    "_browser_consent_token": handoff_token,
}).encode(), replace=False)
publish(spool_directory / f"{control_run.job_id}.browser-consent", json.dumps({
    "job_id": str(control_run.job_id), "owner_id": owner.pk, "token": handoff_token,
    "expires_at": time.time() + 180,
}).encode(), replace=False)
browser_handoff.register(control_run.job_id, owner.pk, handoff_token, time.time() + 180)
assert browser_handoff.take_control(control_run.job_id, owner.pk)

server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

try:
    with sync_playwright() as playwright:
        installed_browser = os.environ.get("UI_BROWSER_PATH")
        if not installed_browser:
            candidates = sorted((Path.home() / "AppData/Local/ms-playwright").glob("chromium-*/chrome-win64/chrome.exe"))
            if not candidates:
                raise RuntimeError("Set UI_BROWSER_PATH to an installed Chromium executable")
            installed_browser = str(candidates[-1])
        browser = playwright.chromium.launch(executable_path=installed_browser, headless=True)
        try:
            page = browser.new_page(viewport={"width": 1440, "height": 900})
            page.set_default_timeout(5000)
            page.on("console", lambda message: print(f"BROWSER {message.type}: {message.text}"))
            page.on("pageerror", lambda error: print(f"BROWSER ERROR: {error}"))
            page.goto(f"http://127.0.0.1:{server.server_port}/login/")
            page.locator("#id_username").fill("browser-panel-ui")
            page.locator("#id_password").fill("synthetic-password-32")
            page.get_by_role("button", name="Sign in").click()
            page.wait_for_url(f"http://127.0.0.1:{server.server_port}/")

            root = f"http://127.0.0.1:{server.server_port}"
            for width, theme in ((360, "dark"), (1440, "light")):
                page.set_viewport_size({"width": width, "height": 720})
                page.emulate_media(reduced_motion="reduce")
                page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                page.locator("details:has(#auto-accept-browsing) > summary").click()
                toggle = page.get_by_role("checkbox", name="Auto-accept public browsing")
                assert toggle.is_visible() and not toggle.is_checked()
                toggle.focus()
                page.keyboard.press("Space")
                assert toggle.is_checked() and toggle.evaluate("el => el.matches(':focus-visible')")
                assert page.locator(".chat-skills-panel").evaluate("el => el.scrollWidth <= el.clientWidth")
                page.keyboard.press("Space")
                page.locator("#close-chat-skills").click()
            page.set_viewport_size({"width": 1440, "height": 900})
            page.goto(f"{root}/skills/")
            assert page.get_by_role("heading", name="Skills").is_visible()
            page.get_by_role("link", name="playwright", exact=True).first.click()
            assert page.get_by_role("heading", name="playwright").is_visible()
            nav = page.get_by_role("navigation", name="Breadcrumb")
            assert nav.get_by_role("link", name="Back").get_attribute("href") == "/skills/"
            assert nav.get_by_role("link", name="Skills").get_attribute("href") == "/skills/"
            back = nav.get_by_role("link", name="Back")
            back.focus()
            assert back.evaluate("el => el.matches(':focus-visible')")
            nav.get_by_role("link", name="Skills").click()
            page.get_by_role("link", name="browser-panel-draft", exact=True).click()
            assert page.get_by_role("heading", name="browser-panel-draft").is_visible()
            page.goto(f"{root}/skills/")
            row = page.get_by_role("row").filter(has=page.get_by_role("link", name="browser-panel-draft", exact=True))
            row.get_by_role("link", name="Edit").click()
            nav = page.get_by_role("navigation", name="Breadcrumb")
            assert nav.get_by_role("link", name="Back").get_attribute("href") == "/skills/browser-panel-draft/"
            assert nav.get_by_role("link", name="Skills").get_attribute("href") == "/skills/"
            assert page.get_by_role("heading", name="Edit skill draft").is_visible()
            page.get_by_label("Purpose").fill("Edited synthetic purpose")
            page.get_by_role("button", name="Save draft").click()
            assert page.get_by_role("heading", name="Skills").is_visible()
            page.get_by_role("link", name="Create a skill draft").click()
            nav = page.get_by_role("navigation", name="Breadcrumb")
            assert nav.get_by_role("link", name="Back").get_attribute("href") == "/skills/"
            assert nav.get_by_role("link", name="Skills").get_attribute("href") == "/skills/"
            assert page.get_by_role("heading", name="Create a VM skill draft").is_visible()
            page.add_script_tag(path=os.environ["UI_AXE_PATH"])
            form_violations = page.evaluate("async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(item => item.id)")
            assert not form_violations, ("skill create", form_violations)
            page.get_by_label("Name", exact=True).fill("browser-panel-new-draft")
            page.get_by_label("Purpose").fill("New synthetic purpose")
            page.locator("#id_instructions").fill("New synthetic instructions")
            page.locator("#id_files").fill('{"main.py": "print(1)"}')
            page.locator("#id_dependencies").fill("[]")
            page.locator("#id_name").fill("summarize")
            page.get_by_role("button", name="Save draft").click()
            error = page.get_by_role("alert")
            assert "This name belongs to a repository skill." in error.inner_text()
            assert error.evaluate("el => getComputedStyle(el).backgroundColor") != "rgba(0, 0, 0, 0)"
            page.locator("#id_name").fill("browser-panel-new-draft")
            page.get_by_role("button", name="Save draft").click()
            assert page.get_by_role("link", name="browser-panel-new-draft", exact=True).is_visible()
            page.get_by_role("row").filter(
                has=page.get_by_role("link", name="browser-panel-new-draft", exact=True)
            ).get_by_role("button", name="Delete").click()
            assert page.get_by_text("browser-panel-new-draft", exact=True).count() == 0

            task_url = f"http://127.0.0.1:{server.server_port}/skill-runs/{run.job_id}/"
            publish(spool_directory / f"{run.job_id}.browser-view", page.screenshot(type="jpeg"), replace=False)
            with page.expect_response(
                lambda response: response.url.endswith(f"/skill-runs/{run.job_id}/browser-view/")
            ) as image_response_info:
                page.goto(task_url)
            nav = page.get_by_role("navigation", name="Breadcrumb")
            assert nav.get_by_role("link", name="Back").get_attribute("href") == "/skills/repository/playwright/"
            assert nav.get_by_role("link", name="playwright").get_attribute("href") == "/skills/repository/playwright/"
            for width, height in ((1440, 900), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                for theme in ("light", "dark"):
                    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                    assert page.locator(".skill-page").evaluate("el => el.scrollWidth <= window.innerWidth")
                    assert nav.is_visible()
            page.emulate_media(reduced_motion="reduce")
            assert page.locator("html").evaluate("getComputedStyle(document.documentElement).scrollBehavior") in ("auto", "smooth")
            page.emulate_media(reduced_motion="no-preference")
            page.set_viewport_size({"width": 1440, "height": 900})
            panel = page.locator("[data-browser-session]")
            image = panel.get_by_role("img", name="Owner-only screenshot of the active public page")
            image_response = image_response_info.value
            assert image_response.status == 200
            assert "image/jpeg" in image_response.headers["content-type"]
            chat_frame = page.frame_locator("iframe[title='Conversation for this browser task']")
            chat_text = chat_frame.locator("body").inner_text()
            assert "Browser panel fixture" in chat_text, chat_text
            iframe_src = page.locator("iframe").get_attribute("src")
            assert iframe_src.endswith(f"/skill-runs/{run.job_id}/conversation/")
            image_src = image.get_attribute("src")
            assert page.locator("[data-browser-hide-icon][aria-hidden='true']").is_visible()
            assert not page.locator("[data-browser-show-icon]").is_visible()
            page.get_by_role("button", name="Hide browser").click()
            assert not image.is_visible()
            show_icon = page.locator("[data-browser-show-icon][aria-hidden='true']")
            icon_state = show_icon.evaluate("el => ({className: el.className, display: getComputedStyle(el).display})")
            assert show_icon.is_visible(), icon_state
            page.get_by_role("button", name="Open browser").click()
            assert image.is_visible()
            assert page.locator("[data-browser-hide-icon][aria-hidden='true']").is_visible()
            assert image.get_attribute("src") == image_src
            assert (spool_directory / f"{run.job_id}.skill-running").exists()

            page.goto(f"{task_url}?origin=skills")
            nav = page.get_by_role("navigation", name="Breadcrumb")
            assert nav.get_by_role("link", name="Back").get_attribute("href") == "/skills/"
            assert nav.locator(".sh-context-crumbs li").count() == 2
            assert nav.get_by_text("Skills").get_attribute("aria-current") == "page"
            assert nav.get_by_text("Run result").get_attribute("aria-current") == "page"

            page.set_viewport_size({"width": 390, "height": 844})
            panel_box = panel.bounding_box()
            assert panel_box is not None and panel_box["x"] == 0 and panel_box["y"] == 0
            assert abs(panel_box["width"] - 390) <= 1 and abs(panel_box["height"] - 844) <= 1, panel_box
            assert page.get_by_role("button", name="Return to conversation").is_visible()
            page.get_by_role("button", name="Return to conversation").click()
            page.wait_for_url(f"**/chat/{conversation.pk}/")
            assert (spool_directory / f"{run.job_id}.skill-running").exists()
            page.goto(task_url)
            assert page.locator("[data-browser-session]").is_visible()
            assert page.get_by_role("button", name="Return to conversation").is_visible()
            consent_url = f"http://127.0.0.1:{server.server_port}/skill-runs/{consent_run.job_id}/"
            for width, height in ((1440, 900), (390, 844)):
                page.set_viewport_size({"width": width, "height": height})
                for theme in ("light", "dark"):
                    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
                    page.goto(consent_url)
                    assert page.get_by_role("heading", name="Approve public page reading?").is_visible()
                    assert page.locator("input[name='owner_handoff']").is_visible()
                    assert page.locator("input[name='continue_with_model']").is_visible()
                    assert page.get_by_role("button", name="Deny").is_visible()
                    assert page.get_by_text("Payments, purchases, transfers, and card data are always blocked.").is_visible()
                    assert page.locator(".skill-page").evaluate("el => el.scrollWidth <= window.innerWidth")
                    page.goto(f"http://127.0.0.1:{server.server_port}/skill-runs/{control_run.job_id}/")
                    assert page.locator(".browser-owner-control").is_visible()
                    assert page.get_by_label("Text to type into the page").is_visible()
                    assert page.get_by_role("button", name="Return control and finish").is_visible()
                    assert page.locator("[data-action-review]").count() == 1
                    assert page.locator(".skill-page").evaluate("el => el.scrollWidth <= window.innerWidth")
        finally:
            browser.close()
    print("PASS: skills CRUD/context paths, result origins, desktop/mobile, both themes, reduced motion, browser panel and owner control")
finally:
    server.shutdown()
    thread.join()
    server.server_close()
    connections.close_all()
    temporary_directory.cleanup()
