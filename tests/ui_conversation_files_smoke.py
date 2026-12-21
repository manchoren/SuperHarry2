# Django must be configured before importing the application models.
# ruff: noqa: E402
import atexit
import os
import re
import tempfile
import threading
from pathlib import Path
from wsgiref.simple_server import make_server
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-conversation-files-ui-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-conversation-files-ui",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.core.wsgi import get_wsgi_application
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.conf import settings

workspace_directory = tempfile.TemporaryDirectory(prefix="superharry-conversation-files-workspace-")
settings.CONVERSATION_WORKSPACE_ROOT = workspace_directory.name

call_command("migrate", verbosity=0)
User = get_user_model()
user = User.objects.create_user(username="files-ui", password="synthetic-password-32")

from superharry.models import (
    ArtifactGroup,
    ChatInput,
    ChatLimits,
    Conversation,
    Message,
    SkillArtifact,
    SkillRun,
)
from superharry.conversation_workspaces import provision_workspace

ChatLimits.objects.update_or_create(
    pk=1,
    defaults={
        "workspace_conversation_bytes": 64 * 1024 * 1024,
        "workspace_conversation_files": 1000,
        "workspace_account_bytes": 512 * 1024 * 1024,
        "workspace_account_files": 8000,
    },
)

conversation = Conversation.objects.create(owner=user, title="Synthetic files")
ChatInput.objects.create(
    owner=user,
    conversation=conversation,
    name="source.pdf",
    media_type="application/pdf",
    payload=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF",
)
workspace = provision_workspace(user, conversation)
workspace.commit_file_change(
    user,
    "working/report.pdf",
    b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF",
    "success",
)
reply = Message.objects.create(conversation=conversation, role="assistant", content="Published result")
run = SkillRun.objects.create(
    owner=user,
    reply=reply,
    skill_name="workspace-command",
    repository_skill=True,
)
group = ArtifactGroup.objects.create(
    owner=user,
    conversation=conversation,
    name="result.pdf",
    automatic_key="synthetic-result",
)
SkillArtifact.objects.create(
    run=run,
    group=group,
    name="result.pdf",
    payload=b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF",
)

server = make_server("127.0.0.1", 18766, StaticFilesHandler(get_wsgi_application()))
atexit.register(workspace_directory.cleanup)
from django.db import connections
atexit.register(connections.close_all)
atexit.register(temporary_directory.cleanup)
def serve():
    try:
        server.serve_forever()
    finally:
        connections.close_all()


thread = threading.Thread(target=serve, daemon=True)
thread.start()

from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(
        executable_path=browser_path,
        headless=True,
    )
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto("http://127.0.0.1:18766/login/")
    page.get_by_label("Username").fill("files-ui")
    page.get_by_label("Password").fill("synthetic-password-32")
    page.get_by_role("button", name="Sign in").click()
    page.goto(f"http://127.0.0.1:18766/chat/{conversation.pk}/")

    panel = page.locator("#conversation-files-panel")
    assert panel.is_visible()
    assert panel.get_by_role("heading", name="Sources").is_visible()
    assert panel.get_by_role("heading", name="Results").is_visible()
    assert panel.get_by_role("heading", name="Working").is_visible()

    source_preview = panel.get_by_role("button", name="Preview").first
    page.locator(".chat-attachment-panel .filepond--browser").wait_for(state="attached")
    source_preview.focus()
    source_preview.click()
    assert page.locator("#file-preview").is_visible()
    page.get_by_role("button", name="Close preview").click()
    assert source_preview.evaluate("(element) => element === document.activeElement")

    working_download = panel.locator("#files-working-list").get_by_role("link", name="Download")
    with page.expect_download() as download_info:
        working_download.click()
    assert download_info.value.suggested_filename == "report.pdf"

    local_pdf = {
        "name": "composer.pdf",
        "mimeType": "application/pdf",
        "buffer": page.pdf(),
    }
    page.locator('summary[aria-label="Attach files"]').click()
    page.locator(".chat-attachment-panel .filepond--browser").set_input_files(local_pdf)
    page.locator("#preview-pdf").wait_for(state="visible")
    page.get_by_role("button", name="Files", exact=True).click()
    assert page.locator("#file-preview").is_hidden()
    assert panel.is_visible()

    pending_file = panel.get_by_role("listitem").filter(has_text="composer.pdf")
    assert pending_file.get_by_text("Pending", exact=True).is_visible()
    assert pending_file.evaluate("row => getComputedStyle(row).borderTopStyle") == "dashed"
    assert pending_file.get_by_role("link", name="Download").count() == 0
    page.get_by_role("button", name="Files", exact=True).click()
    page.locator('summary[aria-label="Attach files"]').click()
    page.locator(".chat-attachment-panel").get_by_role("button", name="Remove").click()
    page.get_by_role("button", name="Files", exact=True).click()
    pending_file.wait_for(state="detached")

    page.set_viewport_size({"width": 390, "height": 844})
    page.reload()
    assert not panel.is_visible()
    page.get_by_role("button", name="Files", exact=True).click()
    assert panel.is_visible()
    panel.get_by_role("button", name="Preview").first.click()
    preview = page.locator("#file-preview")
    preview.get_by_role("button", name="Files", exact=True).click()
    assert preview.is_hidden()
    assert panel.is_visible()
    panel.get_by_role("button", name="Close", exact=True).click()
    assert page.get_by_role("button", name="Files").evaluate("(element) => element === document.activeElement")

    page.goto("http://127.0.0.1:18766/")
    navigation_count = page.evaluate("performance.getEntriesByType('navigation').length")
    page.get_by_role("button", name="Files").click()
    page.locator("#source-upload").set_input_files(
        files=[
            {
                "name": "new-chat.txt",
                "mimeType": "text/plain",
                "buffer": b"first direct source",
            }
        ]
    )
    page.get_by_role("button", name="Add files", exact=True).click()
    page.wait_for_url(re.compile(r"/chat/\d+/"))
    assert page.evaluate("performance.getEntriesByType('navigation').length") == navigation_count
    row = page.locator(".conversation-nav a").filter(has_text="new-chat.txt")
    assert row.count() == 1
    assert row.get_attribute("aria-current") == "page"
    assert page.locator("#files-sources-list").get_by_text("new-chat.txt", exact=True).is_visible()
    assert page.locator("#messages article[data-state='sending']").count() == 0
    assert page.locator("#messages article.sh-message-assistant").count() == 0

    delete = page.get_by_role("button", name="Delete new-chat.txt", exact=True)
    prompts = []

    def cancel_delete(dialog):
        prompts.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", cancel_delete)
    delete.click()
    assert "new-chat.txt" in prompts[0]
    page.reload()
    if not panel.is_visible():
        page.locator("#files-panel-toggle").click()
    page.once("dialog", lambda dialog: dialog.accept())
    delete.press("Enter")
    page.locator("#files-sources-list .sh-empty").wait_for()
    page.reload()
    assert page.locator("#files-sources-list [data-source-id]").count() == 0
    if not panel.is_visible():
        page.locator("#files-panel-toggle").click()

    before_reject = page.locator(".conversation-nav .conversation-row").count()
    page.route("**/chat/2/sources/upload/", lambda route: route.fulfill(
        status=400,
        content_type="application/json",
        body='{"error":"The upload was rejected."}',
    ))
    page.locator("#source-upload").set_input_files(
        files=[{"name": "rejected.txt", "mimeType": "text/plain", "buffer": b"rejected"}]
    )
    page.get_by_role("button", name="Add files", exact=True).click()
    page.locator("#source-upload-status").get_by_text("The upload was rejected.").wait_for()
    assert page.locator(".conversation-nav .conversation-row").count() == before_reject

    screenshot_dir = os.environ.get("UI_CONVERSATION_FILES_SCREENSHOT_DIR")
    if screenshot_dir:
        Path(screenshot_dir).mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(Path(screenshot_dir) / "conversation-files-mobile.png"),
            full_page=True,
        )

    server.shutdown()
    thread.join()
    server.server_close()
    connections.close_all()
    browser.close()
