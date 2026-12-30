"""Verify assistant response rendered/raw and copy controls in a real browser."""
import os
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from wsgiref.simple_server import make_server

from playwright.sync_api import expect, sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

with TemporaryDirectory(prefix="superharry-response-view-") as directory:
    os.environ.update(
        DJANGO_SETTINGS_MODULE="superharry.settings",
        DJANGO_SECRET_KEY="synthetic-response-view",
        DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"),
    )
    import django
    django.setup()
    from django.contrib.auth import get_user_model
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections
    from superharry.models import Conversation, Message

    call_command("migrate", verbosity=0)
    user = get_user_model().objects.create_user(username="response-user", password="synthetic-password-32")
    conversation = Conversation.objects.create(owner=user, title="Response view")
    first_source = "  # Héllo  \n\nLiteral <tag>  \n"
    second_source = "Segundo\n\n  - café\n  - 東京\n"
    for source in (first_source, second_source):
        prompt = Message.objects.create(conversation=conversation, role="user", content="Show source")
        Message.objects.create(conversation=conversation, prompt=prompt, role="assistant", content=source, complete=True)

    server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))

    def serve():
        try:
            server.serve_forever()
        finally:
            connections.close_all()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ["UI_BROWSER_PATH"], headless=True)
            context = browser.new_context()
            context.grant_permissions(["clipboard-read", "clipboard-write"], origin=f"http://127.0.0.1:{server.server_port}")
            page = context.new_page()
            page.goto(f"http://127.0.0.1:{server.server_port}/login/")
            page.get_by_label("Username:").fill("response-user")
            page.get_by_label("Password:").fill("synthetic-password-32")
            page.get_by_role("button", name="Sign in").click()
            page.goto(f"http://127.0.0.1:{server.server_port}/chat/{conversation.pk}/")

            responses = page.locator("#messages article").filter(has=page.locator(".assistant-response"))
            expect(responses).to_have_count(2)
            first = responses.nth(0)
            second = responses.nth(1)
            expect(first.locator('[data-view-action="rendered"]')).to_have_attribute("aria-pressed", "true")
            first.locator('[data-view-action="raw"]').click()
            expect(first.locator(".assistant-response-source")).to_be_visible()
            expect(first.locator(".assistant-response-source")).to_have_text(first_source)
            expect(first.locator(".assistant-response-rendered")).to_be_hidden()
            expect(second.locator(".assistant-response-source")).to_be_hidden()
            expect(second.locator('[data-view-action="rendered"]')).to_have_attribute("aria-pressed", "true")

            first.locator("[data-copy-response]").click()
            expect(first.locator(".assistant-copy-status")).to_have_text("Copied")
            copied = page.evaluate("navigator.clipboard.readText()")
            assert copied.replace("\r\n", "\n") == first_source, repr(copied)

            second.locator('[data-view-action="raw"]').click()
            expect(second.locator(".assistant-response-source")).to_be_visible()
            expect(second.locator(".assistant-response-source")).to_have_text(second_source)
            expect(first.locator(".assistant-response-source")).to_be_visible()
            second.locator('[data-view-action="rendered"]').click()
            expect(second.locator(".assistant-response-source")).to_be_hidden()
            expect(first.locator(".assistant-response-source")).to_be_visible()

            live_output = page.evaluate("""() => {
                const output = appendMessage("Assistant", "Before ");
                ensureAssistantActivity(output);
                output.append(document.createTextNode("After "));
                ensureAssistantActivity(output);
                output.append(document.createTextNode("End"));
                const source = output.closest("article")?.querySelector(".assistant-response-source");
                if (source) source.textContent = "Before After End";
                return output.closest("article").querySelector(".assistant-response").dataset.view;
            }""")
            assert live_output == "rendered"
            live = page.locator("#messages article").last
            live.locator('[data-view-action="raw"]').click()
            expect(live.locator(".assistant-response-source")).to_be_visible()
            expect(live.locator(".assistant-response-source")).to_have_text("Before After End")
            expect(live.locator(".assistant-response-rendered")).to_have_count(3)
            for index in range(live.locator(".assistant-response-rendered").count()):
                expect(live.locator(".assistant-response-rendered").nth(index)).to_be_hidden()
            expect(live.locator(".sh-assistant-activity")).to_have_count(2)
            for index in range(live.locator(".sh-assistant-activity").count()):
                expect(live.locator(".sh-assistant-activity").nth(index)).to_be_hidden()
            live.locator('[data-view-action="rendered"]').click()
            expect(live.locator(".assistant-response-source")).to_be_hidden()
            expect(live.locator(".assistant-response-rendered").first).to_be_visible()

            page.reload()
            reloaded = page.locator("#messages article").filter(has=page.locator(".assistant-response"))
            expect(reloaded).to_have_count(2)
            for index in range(reloaded.count()):
                response = reloaded.nth(index)
                expect(response.locator('[data-view-action="rendered"]')).to_have_attribute("aria-pressed", "true")
                expect(response.locator(".assistant-response-source")).to_be_hidden()
            browser.close()
        print("Assistant response view browser smoke passed")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        connections.close_all()
