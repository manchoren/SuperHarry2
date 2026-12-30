"""Exercise context controls through the real composer and a controlled gateway."""

import json
import os
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from wsgiref.simple_server import make_server

from playwright.sync_api import sync_playwright


def main():
    with tempfile.TemporaryDirectory(prefix="superharry-context-controls-") as directory:
        os.environ.update(
            DJANGO_SETTINGS_MODULE="superharry.settings",
            DJANGO_SECRET_KEY="synthetic-context-controls-key",
            DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"),
        )
        import django
        django.setup()

        from django.contrib.auth import get_user_model
        from django.contrib.staticfiles.handlers import StaticFilesHandler
        from django.core.management import call_command
        from django.core.wsgi import get_wsgi_application
        from django.db import connections
        from superharry.models import ChatRoute

        call_command("migrate", verbosity=0)
        user = get_user_model().objects.create_user(
            username="context-controls-user",
            password="synthetic-password-32",
        )

        class Gateway(BaseHTTPRequestHandler):
            def do_GET(self):
                payload = {"data": [
                    *({"id": "superharry-dory/dory2-4b-English-only" + suffix, "context_length": 16384}
                      for suffix in ("", "-loops-1", "-loops-3", "-loops-4")),
                    {"id": "test/free-model", "context_length": 4096, "capabilities": {
                        "supportsThinking": False, "thinking": False,
                    }},
                    {"id": "test/alternate", "context_length": 8192, "capabilities": {
                        "supportsThinking": True, "thinking": True,
                    }},
                ]}
                body = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    json.loads(self.rfile.read(length))
                body = (
                    b'data: {"choices":[{"delta":{"content":"Controlled reply"}}]}\n\n'
                    b"data: [DONE]\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        gateway = ThreadingHTTPServer(("127.0.0.1", 0), Gateway)
        gateway_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
        gateway_thread.start()

        os.environ["OMNIROUTE_URL"] = f"http://127.0.0.1:{gateway.server_port}"
        os.environ["OMNIROUTE_API_KEY"] = "synthetic-gateway-key"
        os.environ["CHAT_MODEL"] = "test/free-model"
        os.environ["AUTO_CHAT_MODEL"] = "test/alternate"

        from django.conf import settings
        settings.OMNIROUTE_URL = os.environ["OMNIROUTE_URL"]
        settings.OMNIROUTE_API_KEY = os.environ["OMNIROUTE_API_KEY"]
        settings.CHAT_MODEL = "test/free-model"
        settings.CATALOG_CHAT_MODELS = ["test/free-model", "test/alternate"]
        settings.AUTO_CHAT_MODEL = "test/alternate"
        ChatRoute.select("test/alternate")

        app = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
        app_thread = threading.Thread(target=app.serve_forever, daemon=True)
        app_thread.start()
        base = f"http://127.0.0.1:{app.server_port}"

        try:
            with sync_playwright() as playwright:
                executable = os.environ["UI_BROWSER_PATH"]
                browser = playwright.chromium.launch(executable_path=executable, headless=True)
                page = browser.new_page(viewport={"width": 1440, "height": 900})
                page.goto(base + "/login/")
                page.get_by_label("Username:").fill("context-controls-user")
                page.get_by_label("Password:").fill("synthetic-password-32")
                page.get_by_role("button", name="Sign in").click()
                page.wait_for_url(base + "/")

                capacity = page.locator("#context-amount")
                compact = page.locator("#compact-context")
                assert capacity.is_hidden()
                assert "8192" in capacity.inner_text()
                assert compact.is_visible()
                assert compact.is_disabled()

                for width in (390, 1440):
                    page.set_viewport_size({"width": width, "height": 900})
                    assert page.locator(".inspection-disabled").is_visible()
                    assert page.locator("#composer").evaluate("el => el.scrollWidth <= el.clientWidth")
                    info = page.locator(".inspection-info summary")
                    info.press("Enter")
                    assert page.locator("#remote-pixel-help").is_visible()
                    info.press("Enter")
                    compact.focus()
                    assert capacity.is_visible()
                    assert capacity.bounding_box()["x"] >= 0

                posted_urls = []
                page.on("request", lambda request: posted_urls.append(request.url) if request.method == "POST" else None)
                compact.click(force=True)
                assert page.locator("#chat-status").text_content() == ""
                assert posted_urls == []
                assert compact.locator(".context-pie").evaluate(
                    "pie => getComputedStyle(pie).getPropertyValue('--context-used').trim()"
                ) == "0%"

                page.locator("details.model-controls summary").click()
                dory = page.locator('input[name="model"][value^="superharry-dory/"]')
                assert dory.count() == 1
                dory.check()
                page.locator("details.model-controls summary").click()
                slider = page.locator("#reasoning-effort")
                assert slider.is_visible() and slider.input_value() == "2"
                assert page.locator("#effort-title").inner_text() == "Loops"
                slider.press("End")
                assert page.locator("#reasoning-label").inner_text() == "4"
                slider.press("Home")
                assert page.locator("#reasoning-label").inner_text() == "1"
                page.locator('input[name="model"][value="free"]').check()
                assert slider.locator("..").get_attribute("hidden") is not None
                assert "4096" in capacity.inner_text()
                assert compact.is_disabled()

                page.get_by_role("textbox", name="Message").fill("Create enough context")
                page.locator("#composer").evaluate("(form) => form.requestSubmit()")
                page.wait_for_timeout(3000)
                page.wait_for_function("() => window.location.pathname.startsWith('/chat/')", timeout=10000)
                compact.wait_for(state="visible")
                assert "4096" in capacity.inner_text()
                assert compact.is_disabled()

                page.locator("details.model-controls summary").click()
                page.once("dialog", lambda dialog: dialog.accept())
                page.locator('input[name="model"][value="test/alternate"]').check()
                page.wait_for_function(
                    "() => document.querySelector('#context-amount').textContent.includes('8192')",
                    timeout=10000,
                )
                assert "8192" in capacity.inner_text()

                for index in range(4):
                    page.get_by_role("textbox", name="Message").fill(f"Context turn {index + 1}")
                    page.locator("#composer").evaluate("(form) => form.requestSubmit()")
                    page.get_by_text("Controlled reply", exact=True).last.wait_for()

                page.wait_for_timeout(300)
                assert compact.is_enabled()

                page.evaluate("document.documentElement.dataset.theme='light'")
                page.screenshot(path="docs/issue-214-context-controls-light.png", full_page=True)
                page.evaluate("document.documentElement.dataset.theme='dark'")
                page.screenshot(path="docs/issue-214-context-controls-dark.png", full_page=True)

                before = page.locator("#messages").inner_text()
                compact.focus()
                page.keyboard.press("Enter")
                page.wait_for_timeout(1000)
                after = page.locator("#messages").inner_text()
                assert "Create enough context" in before
                assert "Create enough context" in after
                assert "Controlled reply" in after
                assert "Conversation context compacted manually." in page.locator("#conversation-events").inner_text()

                browser.close()
        finally:
            connections.close_all()
            app.shutdown()
            app_thread.join()
            app.server_close()
            gateway.shutdown()
            gateway_thread.join()
            gateway.server_close()

        print("Context controls browser smoke passed")


if __name__ == "__main__":
    main()
