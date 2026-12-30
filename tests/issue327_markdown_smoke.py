import os
import threading
from wsgiref.simple_server import make_server
from wsgiref.simple_server import WSGIRequestHandler
import json

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "superharry.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "issue-327-markdown-smoke")
os.environ.setdefault("DJANGO_DATABASE_PATH", ".issue327-markdown-smoke.sqlite3")

import django
from django.db import connections

django.setup()

from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.contrib.sessions.backends.db import SessionStore
from playwright.sync_api import sync_playwright

from superharry.models import Conversation, Message


class QuietHandler(WSGIRequestHandler):
    def log_message(self, format, *args):
        pass


for suffix in ("", "-wal", "-shm"):
    try:
        os.unlink(".issue327-markdown-smoke.sqlite3" + suffix)
    except FileNotFoundError:
        pass
call_command("migrate", verbosity=0)
user = get_user_model().objects.create_user(username="markdown-user", password="synthetic-password-32")
conversation = Conversation.objects.create(owner=user, title="Markdown smoke")
prompt = conversation.messages.create(role=Message.Role.USER, content="Render this")
source = """# Release

**Bold** and ~~old~~

- [safe](https://example.com)
- [relative](../docs/guide)
- [external-relative](//example.net/page)
- [blocked](javascript:alert(1))
- [entity-blocked](java&#x73;cript:alert(2))
- [backslash-blocked](javascript&#58;alert(3)\\extra)
- [ ] Task

| Name | Value |
| --- | --- |
| A | 1 |

| Only |
| --- |
| Value |

<script>alert("raw")</script>

```python
print("ok")
```"""
conversation.messages.create(role=Message.Role.ASSISTANT, prompt=prompt, content=source, complete=True)

django_app = StaticFilesHandler(django.core.handlers.wsgi.WSGIHandler())


def smoke_app(environ, start_response):
    if environ.get("PATH_INFO") == "/issue327-sse":
        start_response("200 OK", [("Content-Type", "text/event-stream"), ("Cache-Control", "no-cache")])
        events = [
            {"text": "# Live "},
            {"text": "**chunk**\n\n| Only |\n| --- |\n| V"},
            {"text": "alue |\n"},
            {"done": True},
        ]
        chunks = [json.dumps(events[0]) + "\n", json.dumps(events[1]) + "\n", json.dumps(events[2]) + "\n", json.dumps(events[3]) + "\n"]
        return [chunk.encode("utf-8") for chunk in chunks]
    return django_app(environ, start_response)


server = make_server("127.0.0.1", 0, smoke_app, handler_class=QuietHandler)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

store = SessionStore()
store["_auth_user_id"] = str(user.pk)
store["_auth_user_backend"] = "django.contrib.auth.backends.ModelBackend"
store["_auth_user_hash"] = user.get_session_auth_hash()
store.save()

try:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=os.environ["UI_BROWSER_PATH"], headless=True)
        context = browser.new_context(viewport={"width": 390, "height": 844})
        context.add_cookies([{"name": "sessionid", "value": store.session_key, "url": f"http://127.0.0.1:{server.server_port}/"}])
        page = context.new_page()
        page.goto(f"http://127.0.0.1:{server.server_port}/chat/{conversation.pk}/")
        page.wait_for_load_state("networkidle")
        markdown = page.locator(".assistant-markdown")
        if markdown.count() == 0:
            raise AssertionError(f"Markdown smoke page missing transcript at {page.url}: {page.locator('body').inner_text()[:500]}")
        markdown.locator("h1").wait_for()
        assert markdown.locator("strong").count() == 1
        assert markdown.locator("del").count() == 1
        assert markdown.locator("script").count() == 0
        assert markdown.locator("table").count() == 2
        assert markdown.locator("pre code").count() == 1
        assert markdown.locator('a[href^="javascript:"]').count() == 0
        assert markdown.locator('a[href*="java"][href*="script"]').count() == 0
        assert markdown.locator('a[href="https://example.com"]').count() == 1
        assert markdown.locator('a[href="../docs/guide"]').count() == 1
        assert markdown.locator('a[href="//example.net/page"]').count() == 0
        page.evaluate("(source) => { const output = document.querySelector('.assistant-markdown'); output.dataset.assistantSource = ''; renderAssistantMarkdown(output, source.slice(0, 17)); renderAssistantMarkdown(output, source.slice(0, 85)); renderAssistantMarkdown(output, source); }", source)
        assert markdown.locator("h1").count() == 1
        assert markdown.locator("table").count() == 2
        assert markdown.evaluate("(element) => element.dataset.assistantSource") == source
        live_status = page.evaluate("""async () => {
          const response = await fetch('/issue327-sse');
          const output = document.createElement('div');
          output.className = 'assistant-markdown';
          document.querySelector('.sh-message-assistant')?.append(output);
          const status = await readReply(response.body, output);
          return {
            status,
            source: output.dataset.assistantSource,
            headings: output.querySelectorAll('h1').length,
            strong: output.querySelectorAll('strong').length,
            tables: output.querySelectorAll('table').length,
          };
        }""")
        assert live_status == {
            "status": "complete",
            "source": "# Live **chunk**\n\n| Only |\n| --- |\n| Value |\n",
            "headings": 1,
            "strong": 1,
            "tables": 1,
        }
        page.emulate_media(color_scheme="dark")
        assert markdown.evaluate("(element) => getComputedStyle(document.documentElement).colorScheme") == "dark"
        page.set_viewport_size({"width": 320, "height": 700})
        overflow = page.evaluate("""() => {
          const table = document.querySelector('.markdown-table-scroll');
          return table ? table.scrollWidth >= table.clientWidth : false;
        }""")
        assert overflow is True
        browser.close()
finally:
    server.shutdown()
    for connection in connections.all(initialized_only=True):
        connection.close()
    for suffix in ("", "-wal", "-shm"):
        try:
            os.unlink(".issue327-markdown-smoke.sqlite3" + suffix)
        except FileNotFoundError:
            pass
