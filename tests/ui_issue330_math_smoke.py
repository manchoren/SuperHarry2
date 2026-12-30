# Django must be configured before importing the application.
# ruff: noqa: E402
import json
import os
import threading
import time
from pathlib import Path
from wsgiref.simple_server import make_server

os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="issue330-smoke",
    DJANGO_DATABASE_PATH=str(Path(".issue330-smoke.sqlite3").resolve()),
)

import django

django.setup()

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from playwright.sync_api import sync_playwright

from superharry.models import Conversation, Message
from superharry.chat import stream_reply
import superharry.chat


class Gateway:
    pass


from http.server import BaseHTTPRequestHandler, HTTPServer


class GatewayHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(b'data: {"choices":[{"delta":{"content":"Inline $E=mc"}}]}\n\n')
        self.wfile.flush()
        time.sleep(1)
        self.wfile.write(
            b'data: {"choices":[{"delta":{"content":"^2$ display $$\\frac{a}{b}$$ invalid $\\notacommand$ code `$E=mc^2$"}}]}\n\n'
            b'data: [DONE]\n\n'
        )
        self.wfile.flush()

    def log_message(self, *args):
        pass


gateway = HTTPServer(("127.0.0.1", 0), GatewayHandler)
gateway_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
gateway_thread.start()
settings.OMNIROUTE_URL = f"http://127.0.0.1:{gateway.server_port}"
settings.OMNIROUTE_API_KEY = "synthetic-key"
settings.CHAT_MODEL = "test/model"
superharry.chat.stream_reply = stream_reply
superharry.chat.available_route_catalog = lambda: {"test/model": {"id": "test/model"}}

call_command("migrate", verbosity=0)
User = get_user_model()
user = User.objects.create_user(username="issue330", password="synthetic-password-32")
conversation = Conversation.objects.create(owner=user, title="Issue 330", memory_enabled=False)
prompt = Message.objects.create(conversation=conversation, role="user", content="Show formulas")
Message.objects.create(
    conversation=conversation,
    role="assistant",
    prompt=prompt,
    complete=True,
    content="Saved $x^2+1=0$ and $$\\sum_{i=1}^{n} i$$. Invalid $\\notacommand$. Code `$x^2$`.",
)

server = make_server("127.0.0.1", 18766, StaticFilesHandler(get_wsgi_application()))
server_thread = threading.Thread(target=server.serve_forever, daemon=True)
server_thread.start()

try:
    with sync_playwright() as playwright:
        browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
        browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        external_requests = []

        def observe_request(request):
            if not request.url.startswith("http://127.0.0.1:18766/"):
                external_requests.append(request.url)

        context.on("request", observe_request)
        context.route(
            "**/*",
            lambda route: route.continue_()
            if route.request.url.startswith("http://127.0.0.1:18766/")
            else route.abort("blockedbyclient"),
        )
        page = context.new_page()
        page.goto("http://127.0.0.1:18766/login/")
        page.locator("#id_username").fill("issue330")
        page.locator("#id_password").fill("synthetic-password-32")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url("http://127.0.0.1:18766/")

        page.goto(f"http://127.0.0.1:18766/chat/{conversation.pk}/")
        assert page.locator("#messages .katex").count() >= 2
        assert page.locator("#messages .formula-error").count() == 1
        assert page.locator("#messages code").get_by_text("$x^2$", exact=True).is_visible()

        for theme in ("light", "dark"):
            page.set_viewport_size({"width": 390, "height": 844})
            slider = page.locator("[data-theme-select]")
            slider.evaluate(
                "(element, value) => { element.value = value; element.dispatchEvent(new Event('input', {bubbles: true})); }",
                {"light": "0", "dark": "2"}[theme],
            )
            page.wait_for_function(
                "expected => document.documentElement.dataset.theme === expected",
                arg=theme,
            )
            assert page.locator("#messages .katex").count() >= 2
            assert page.locator("#messages .formula-error").count() == 1
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")

        page.set_viewport_size({"width": 1440, "height": 900})
        page.evaluate(r"""
            const live = document.createElement('p');
            live.id = 'issue330-live';
            live.className = 'assistant-response';
            document.querySelector('#messages').append(live);
            window.renderAssistantResponse(live, 'Split $E=mc');
        """)
        live = page.locator("#issue330-live")
        assert live.inner_text() == "Split $E=mc"
        assert live.locator(".katex").count() == 0
        page.evaluate(r"""
            window.renderAssistantResponse(document.querySelector('#issue330-live'),
                'Split $E=mc^2$ display $$x^2$$ invalid $\\notacommand$ inline \\(\\notacommand\\) display \\[\\notacommand\\] dollar-display $$\\notacommand$$ escaped-dollars \\$5 and \\$x$ escaped-inline \\\\(x^2\\\\) escaped-display \\\\[x^2\\\\] escaped-dollar-display \\$$x^2$$');
        """)
        assert live.locator(".katex").count() >= 2
        escaped_text = live.inner_text()
        assert "escaped-dollars \\$5 and \\$x$" in escaped_text
        assert "\\$5" in escaped_text
        assert "\\$x$" in escaped_text
        assert r"\\(x^2\\)" in escaped_text
        assert r"\\[x^2\\]" in escaped_text
        assert "\\$$x^2$$" in escaped_text
        invalid_sources = live.locator(".formula-error").all_text_contents()
        assert "$\\notacommand$" in invalid_sources
        assert "\\(\\notacommand\\)" in invalid_sources
        assert "\\[\\notacommand\\]" in invalid_sources
        assert "$$\\notacommand$$" in invalid_sources
        assert len(invalid_sources) == 4
        assert external_requests == [], external_requests
        print("PASS: local KaTeX, reload, split streaming, invalid formulas, code literals, themes, narrow, no external requests")
        browser.close()
finally:
    server.shutdown()
    server_thread.join(timeout=5)
    server.server_close()
    gateway.shutdown()
    gateway_thread.join(timeout=5)
    gateway.server_close()
    from django.db import connections
    connections.close_all()
    db_path = Path(".issue330-smoke.sqlite3")
    if db_path.exists():
        db_path.unlink()
