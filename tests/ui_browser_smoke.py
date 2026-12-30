# Django must be configured before importing the application models.
# ruff: noqa: E402
import os
import json
import atexit
import base64
from urllib.parse import urlsplit
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from pathlib import Path
from wsgiref.simple_server import make_server
from PIL import Image

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-ui-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-ui-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)
import django

django.setup()
from django.core.management import call_command
from django.conf import settings
from http.server import BaseHTTPRequestHandler, HTTPServer
import time


class Gateway(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(
            json.dumps(
                {
                    "data": [
                        {"id": "test/free-model"},
                        {"id": "test/disabled-model"},
                        {
                            "id": "test/reasoning-model",
                            "capabilities": {
                                "supportsThinking": True,
                                "effort_tiers": ["low", "medium"],
                            },
                        },
                    ]
                }
            ).encode()
        )

    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(
            b'data: {"choices":[{"delta":{"reasoning":"Synthetic reasoning fragment. "}}]}\n\n'
        )
        self.wfile.flush()
        time.sleep(3)
        self.wfile.write(
            b'data: {"choices":[{"delta":{"tool_calls":[{"index":0,"id":"tool","function":{"name":"discover_skills","arguments":"{\\"secret\\":\\"omitted\\"}"}}]}}]}\n\n'
            b'data: {"effective_model":"test/alternate"}\n\n'
            b'data: {"choices":[{"delta":{"content":"Browser streamed "}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"response"}}]}\n\ndata: [DONE]\n\n'
        )
        self.wfile.flush()

    def log_message(self, *args):
        pass


gateway = HTTPServer(("127.0.0.1", 0), Gateway)
gateway_thread = threading.Thread(target=gateway.serve_forever, daemon=True)
gateway_thread.start()
settings.OMNIROUTE_URL = "http://127.0.0.1:%s" % gateway.server_port
settings.OMNIROUTE_API_KEY = "synthetic-key"
settings.CHAT_MODEL = "test/free-model"
from django.contrib.auth import get_user_model
from django.core.wsgi import get_wsgi_application
from django.contrib.staticfiles.handlers import StaticFilesHandler
import superharry.chat
from superharry.gateway import stream_reply

superharry.chat.stream_reply = stream_reply
superharry.chat.available_route_catalog = lambda: {
    "test/free-model": {"id": "test/free-model"},
    "test/disabled-model": {"id": "test/disabled-model"},
    "test/reasoning-model": {
        "id": "test/reasoning-model",
        "capabilities": {"supportsThinking": True, "effort_tiers": ["low", "medium"]},
    },
}

call_command("migrate", verbosity=0)
User = get_user_model()
user = User.objects.create_user(username="ui-test", password="synthetic-password-32")
from superharry.models import Conversation, Message, Schedule, ModelVisibility
from django.utils import timezone
from datetime import timedelta

conversation = Conversation.objects.create(
    owner=user, title="Synthetic conversation", memory_enabled=False
)
ModelVisibility.objects.create(model_id="test/reasoning-model", enabled=True)
ModelVisibility.objects.create(model_id="test/disabled-model", enabled=False)
disabled_conversation = Conversation.objects.create(
    owner=user,
    title="Synthetic disabled model conversation",
    memory_enabled=False,
    preferred_model="test/disabled-model",
)
deletable_conversation = Conversation.objects.create(
    owner=user, title="Synthetic deletable conversation", memory_enabled=False
)
prompt = Message.objects.create(
    conversation=conversation, role="user", content="Synthetic prompt"
)
Message.objects.create(
    conversation=conversation,
    role="assistant",
    content="Partial reply",
    complete=False,
    prompt=prompt,
    activity=[
        {"kind": "notice", "label": "Conversation context compacted automatically."},
        {"kind": "notice", "label": "Auto used test/alternate"},
    ],
)
mermaid_prompt = Message.objects.create(
    conversation=conversation,
    role="user",
    content="Draw a safe Mermaid diagram",
)
Message.objects.create(
    conversation=conversation,
    role="assistant",
    content='Before\n\n```mermaid\nflowchart LR\n  A[Safe labels] --> B[Downloaded safely]\n```\n\nAfter',
    complete=True,
    prompt=mermaid_prompt,
)
Schedule.objects.create(
    owner=user,
    conversation=conversation,
    prompt="Synthetic task",
    next_run=timezone.now() + timedelta(days=1),
    timezone="America/Guayaquil",
    repetition="daily",
)
server = make_server("127.0.0.1", 18765, StaticFilesHandler(get_wsgi_application()))
from django.db import connections
atexit.register(connections.close_all)


def serve_application():
    try:
        server.serve_forever()
    finally:
        connections.close_all()


server_thread = threading.Thread(target=serve_application, daemon=True)
server_thread.start()
from playwright.sync_api import sync_playwright
from tests.ui_compact_record_support import assert_compact_record_table


def choose_theme(page, mode):
    slider = page.locator("[data-theme-select]")
    opened_popover = not slider.is_visible()
    if opened_popover:
        page.locator(".appearance-popover summary").click()
    slider.evaluate("(element, value) => { element.value = value; element.dispatchEvent(new Event('input', {bubbles: true})); }", {"light": "0", "system": "1", "dark": "2"}[mode])
    page.wait_for_function(
        "expected => document.documentElement.dataset.theme === (expected === 'system' ? (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light') : expected)",
        arg=mode,
    )
    if opened_popover:
        page.locator(".appearance-popover[open] summary").click()


def assert_table_action_column(table):
    table_box = table.bounding_box()
    action_box = table.locator("thead th").last.bounding_box()
    content_boxes = [
        table.locator("thead th").nth(index).bounding_box()
        for index in range(table.locator("thead th").count() - 1)
    ]
    assert action_box["width"] < table_box["width"] * 0.5, (
        table.get_attribute("class"), table_box, action_box
    )
    assert max(box["width"] for box in content_boxes) > action_box["width"], (
        table.get_attribute("class"), content_boxes, action_box
    )


def capture_component_screenshot(page, name):
    screenshot_dir = os.environ.get("UI_COMPONENT_SCREENSHOT_DIR")
    if screenshot_dir:
        Path(screenshot_dir).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(Path(screenshot_dir) / (name + ".png")), full_page=True)


def check_mermaid_viewer(page):
    assert page.evaluate("typeof window.MermaidDiagramViewer === 'function'")
    page.evaluate(
        """
        () => {
          const holder = document.createElement("div");
          holder.id = "mermaid-viewer-smoke";
          holder.innerHTML = `
            <div class="mermaid-diagram" data-mermaid-source="flowchart LR&#10;A[First] --> B[Second]">
              <svg viewBox="0 0 160 80" role="img" aria-label="Synthetic first diagram"><rect width="160" height="80" fill="#315e79"/></svg>
            </div>
            <div class="mermaid-diagram" data-mermaid-source="sequenceDiagram&#10;Alice->>Bob: Hello">
              <svg viewBox="0 0 160 80" role="img" aria-label="Synthetic second diagram"><circle cx="80" cy="40" r="30" fill="#315e79"/></svg>
            </div>`;
          document.querySelector("#messages").append(holder);
          window.MermaidDiagramViewer.setup(holder);
        }
        """
    )
    diagrams = page.locator("#mermaid-viewer-smoke .mermaid-diagram")
    assert diagrams.count() == 2
    first = diagrams.nth(0)
    opener = first.get_by_role("button", name="Expand diagram")
    opener.click()
    dialog = page.get_by_role("dialog", name="Diagram viewer")
    assert dialog.is_visible()
    dialog.get_by_role("button", name="Zoom in").click()
    dialog.get_by_role("button", name="Zoom out").click()
    dialog.get_by_role("button", name="Reset view").click()
    dialog.get_by_role("button", name="Show source").click()
    source = dialog.locator("textarea")
    assert source.input_value() == "flowchart LR\nA[First] --> B[Second]"
    dialog.get_by_role("button", name="Copy source").click()
    assert dialog.get_by_text("Source copied").is_visible()
    dialog.get_by_role("button", name="Close viewer").click()
    assert not dialog.is_visible()
    assert opener.evaluate("(element) => document.activeElement === element")
    second = diagrams.nth(1)
    assert second.get_attribute("data-viewer-ready") == "true"
    assert "B[Second]" not in second.inner_text()


def check_parallel_chat(page, root, conversation_id):
    from superharry.models import ChatSubmission

    with ThreadPoolExecutor(max_workers=1) as pool:
        reply_id = pool.submit(lambda: Message.objects.filter(
            conversation_id=conversation_id, role="assistant"
        ).first().pk).result()
        active = pool.submit(
            ChatSubmission.objects.create, owner=user, conversation_id=conversation_id,
            reply_id=reply_id, fingerprint="test",
        ).result()
        try:
            page.goto(root + "/")
            page.locator("#message").fill("Compare both files")
            page.locator("#attachment input[type=file]").set_input_files([
                {"name": name, "mimeType": "text/plain", "buffer": b"synthetic text"}
                for name in ("first.txt", "second.txt")
            ])
            page.wait_for_function("window.chatFilePond.getFiles().length === 2")
            with page.expect_response(lambda r: r.url.endswith("/chat/send/"), timeout=20000) as sent:
                page.locator("#composer .sh-send").click()
            assert sent.value.status == 200
            assert pool.submit(lambda: ChatSubmission.objects.filter(pk=active.pk, active=True).exists()).result()
            assert page.locator("#chat-status [data-blocking-chat]").count() == 0
            page.wait_for_function("!document.querySelector('#composer').hasAttribute('data-active-stream')", timeout=30000)
            assert page.locator("#messages").get_by_text("Compare both files", exact=True).count() == 1
        finally:
            pool.submit(active.delete).result()
            pool.submit(connections.close_all).result()


def check_live_permissions(page, url):
    page.goto(url)
    page.evaluate("window.permissionPage = true")
    page.locator("#message").fill("Keep this draft")
    page.locator(".chat-permissions > summary").click()
    mode = page.locator("#permission-mode")
    page.locator('#composer input[name="csrfmiddlewaretoken"]').evaluate("el => el.value = 'expired'")
    mode.select_option("full")
    page.wait_for_function("document.querySelector('#permission-label').textContent === 'Full access'")
    assert page.locator("#permission-error").is_hidden()

    def lose_response(route):
        assert route.fetch().ok
        route.abort()

    page.route("**/permissions/", lose_response, times=1)
    mode.select_option("interactive")
    page.wait_for_function("document.querySelector('#permission-label').textContent === 'Interactive'")
    assert page.locator("#permission-error").is_hidden()
    mode.select_option("full")
    page.wait_for_function("document.querySelector('#permission-label').textContent === 'Full access'")
    page.keyboard.press("Escape")
    token = page.locator('#composer input[name="csrfmiddlewaretoken"]').input_value()
    assert page.request.post(url + "permissions/", form={
        "permission_mode": "interactive", "csrfmiddlewaretoken": token,
    }).ok
    page.locator("#composer .sh-send").click()
    page.wait_for_function("document.querySelector('#permission-mode').value === 'interactive'")
    assert page.locator("#message").input_value() == "Keep this draft"
    assert page.locator("#composer .sh-send").get_attribute("type") == "submit"
    assert page.evaluate("window.permissionPage")
    assert page.locator("#messages").get_by_text("Keep this draft").count() == 0
    # Hold a synthetic model stream open while Django handles real permission writes.
    page.evaluate("""() => {
        const original = window.fetch;
        window.fetch = (url, options) => {
            if (!String(url).endsWith('/send/')) return original(url, options);
            const stream = new ReadableStream({start(controller) {
                window.finishReply = () => {
                    controller.enqueue(new TextEncoder().encode(JSON.stringify({done: true}) + String.fromCharCode(10)));
                    controller.close();
                };
            }});
            return Promise.resolve(new Response(stream, {headers: {'Content-Type': 'application/x-ndjson'}}));
        };
    }""")
    page.locator("#composer .sh-send").click()
    page.wait_for_function("typeof window.finishReply === 'function'")
    page.locator(".chat-permissions > summary").click()
    mode.select_option("full")
    page.wait_for_function("document.querySelector('#permission-label').textContent === 'Full access'")
    assert page.locator("#composer").get_attribute("data-active-stream") == "true"
    mode.select_option("interactive")
    page.wait_for_function("document.querySelector('#permission-label').textContent === 'Interactive'")
    with page.context.expect_page() as opened:
        page.locator(".new-chat-link").click()
    opened.value.close()
    assert page.locator("#composer").get_attribute("data-active-stream") == "true"
    page.evaluate("window.finishReply()")
    page.wait_for_function("!document.querySelector('#composer').hasAttribute('data-active-stream')")
    assert page.evaluate("window.permissionPage")


with sync_playwright() as p:
    browser = p.chromium.launch(
        executable_path=os.environ["UI_BROWSER_PATH"], headless=True
    )
    context = browser.new_context(
        viewport={"width": 1440, "height": 900}, color_scheme="light"
    )
    page = context.new_page()
    page.goto("http://127.0.0.1:18765/login/")
    assert page.locator("h1").inner_text() == "Sign in"
    axe_script = os.environ["UI_AXE_PATH"]
    page.add_script_tag(path=axe_script)
    for mode in ["light", "dark"]:
        choose_theme(page, mode)
        violations = page.evaluate(
            "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(v => v.id)"
        )
        assert not violations, ("login", mode, violations)
    assert page.locator("html").get_attribute("data-theme") == "dark"
    page.reload()
    assert page.locator("[data-theme-select]").input_value() == "2"
    page.locator("#id_username").fill("ui-test")
    page.locator("#id_password").fill("synthetic-password-32")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url("**/")
    assert page.get_by_role("heading", name="New chat").is_visible()
    check_mermaid_viewer(page)
    with context.new_page() as parallel_page:
        check_parallel_chat(parallel_page, "http://127.0.0.1:18765", conversation.pk)
    with context.new_page() as permission_page:
        check_live_permissions(permission_page, f"http://127.0.0.1:18765/chat/{conversation.pk}/")
    with context.new_page() as live, ThreadPoolExecutor(max_workers=1) as receiver:
        live.goto(f"http://127.0.0.1:18765/chat/{conversation.pk}/")
        live.locator("#message").fill("Unsent draft")
        try:
            incoming = receiver.submit(
                Message.objects.create, conversation=conversation, role="user", content="Telegram prompt",
            ).result()
            reply = receiver.submit(
                Message.objects.create,
                conversation=conversation, role="assistant", prompt=incoming, complete=False, in_progress=True,
            ).result()
            live.get_by_text("Telegram prompt", exact=True).wait_for(timeout=12000)
            receiver.submit(
                Message.objects.filter(pk=reply.pk).update,
                content="Telegram reply", complete=True, in_progress=False, completed_at=timezone.now(),
            ).result()
            live.get_by_text("Telegram reply", exact=True).wait_for(timeout=12000)
            assert live.locator("#message").input_value() == "Unsent draft"
            assert live.get_by_text("Telegram prompt", exact=True).count() == 1
            receiver.submit(incoming.delete).result()
        finally:
            receiver.submit(connections.close_all).result()
    assert page.get_by_role("navigation", name="Main navigation").get_by_role("link", name="Chat").get_attribute("aria-current") == "page"
    if os.environ.get("UI_LAYOUT_SCREENSHOT"):
        page.screenshot(path=os.environ["UI_LAYOUT_SCREENSHOT"], full_page=True)
    assert page.locator("html").get_attribute("data-theme") == "dark"
    original_url = page.url
    page.locator("#composer details.model-controls summary").click()
    new_chat_search_box = page.locator("#model-picker-search").bounding_box()
    new_chat_memory_box = page.locator(".memory-toggle-wrap").bounding_box()
    assert new_chat_search_box["x"] + new_chat_search_box["width"] < new_chat_memory_box["x"]
    assert abs(
        new_chat_memory_box["y"] + new_chat_memory_box["height"] / 2
        - (new_chat_search_box["y"] + new_chat_search_box["height"] / 2)
    ) < 2
    page.keyboard.press("Escape")
    page.get_by_role("button", name="Search conversations (coming later)").click()
    assert page.url == original_url
    if os.environ.get("UI_CHAT_ONLY") != "1":
        page.get_by_role("button", name="Hide conversations").click()
        page.locator("#site-sidebar").wait_for(state="hidden")
        page.get_by_role("button", name="Toggle conversations").click()
        assert page.locator("#site-sidebar").is_visible()
    for path in ["/inputs/", "/schedules/", "/memories/", "/skills/", "/csv/"]:
        page.goto("http://127.0.0.1:18765" + path)
        assert page.locator("main").is_visible(), path
        assert page.get_by_role("navigation", name="Main navigation").is_visible(), path
        assert page.locator("#site-sidebar").count() == 0, path
        assert page.get_by_role("button", name="Toggle conversations").count() == 0, path
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    assert page.locator("#messages .sh-status-warning").filter(has_text="Incomplete reply").first.is_visible()
    assert page.locator(".mermaid-diagram").count() == 1
    assert page.get_by_role("button", name="Download SVG").is_visible()
    assert page.get_by_role("button", name="Download PNG").is_visible()
    page.wait_for_function("document.querySelector('.mermaid-diagram')?.dataset.safeSvg?.includes('<svg')")
    escaped_css_svg = page.evaluate("""() => sanitizeMermaidSvg(
        '<svg xmlns="http://www.w3.org/2000/svg"><defs><style>@\\\\69mport \\"https://example.invalid/escape.css\\"; rect { fill: u\\\\72l(\\\\68\\\\74\\\\74\\\\70\\\\73://example.invalid/pixel.svg#x); }</style></defs><rect width="20" height="20" style="background:u\\\\72l(\\\\68\\\\74\\\\74\\\\70\\\\73://example.invalid/back.svg)"/><text fill="u\\\\72l(\\\\68\\\\74\\\\74\\\\70\\\\73://example.invalid/text.svg#x)">Safe labels</text></svg>'
    )""")
    assert "@import" not in escaped_css_svg.lower()
    assert "example.invalid" not in escaped_css_svg.lower()
    assert "<text" in escaped_css_svg.lower()
    external_requests = []
    context.on("request", lambda request: external_requests.append(request.url)
               if urlsplit(request.url).hostname not in (None, "127.0.0.1", "localhost")
               else None)
    for mermaid_theme in ("light", "dark"):
        choose_theme(page, mermaid_theme)
        page.wait_for_function("document.querySelector('.mermaid-diagram')?.dataset.safeSvg?.includes('<svg')")
        assert page.locator(".mermaid-render svg").count() == 1
        svg_text = page.locator(".mermaid-diagram").evaluate("element => element.dataset.safeSvg")
        assert "<text" in svg_text or "<tspan" in svg_text
        assert "<script" not in svg_text.lower()
        assert "<foreignobject" not in svg_text.lower()
        external_url_svg = svg_text.lower().replace("http://www.w3.org/2000/svg", "").replace("http://www.w3.org/1999/xlink", "")
        assert "https://" not in external_url_svg
        assert "http://" not in external_url_svg
        with page.expect_download(timeout=20000) as svg_download:
            page.get_by_role("button", name="Download SVG").click()
        svg_path = Path(".issue333-mermaid-%s.svg" % mermaid_theme)
        svg_download.value.save_as(str(svg_path))
        svg_page = context.new_page()
        try:
            svg_page.goto(svg_path.resolve().as_uri(), wait_until="load")
        except Exception:
            svg_page.set_content(svg_path.read_text(encoding="utf-8"))
        assert svg_page.locator("svg").count() == 1
        reopened_svg_text = " ".join(svg_page.locator("text").all_text_contents())
        if "Safe labels" not in reopened_svg_text:
            svg_page.close()
            svg_page = context.new_page()
            svg_page.set_content(svg_path.read_text(encoding="utf-8"))
            reopened_svg_text = " ".join(svg_page.locator("text").all_text_contents())
        assert "Safe labels" in reopened_svg_text
        assert "Downloaded safely" in reopened_svg_text
        reopened_svg = svg_page.content().lower()
        assert "<script" not in reopened_svg
        assert "<foreignobject" not in reopened_svg
        svg_page.close()
        with page.expect_download(timeout=20000) as png_download:
            page.get_by_role("button", name="Download PNG").click()
        png_path = Path(".issue333-mermaid-%s.png" % mermaid_theme)
        png_download.value.save_as(str(png_path))
        with Image.open(png_path) as downloaded_png:
            assert downloaded_png.format == "PNG"
            assert downloaded_png.width > 0 and downloaded_png.height > 0
            assert downloaded_png.width <= 4096 and downloaded_png.height <= 4096
            assert downloaded_png.width * downloaded_png.height <= 16 * 1024 * 1024
            rgba = downloaded_png.convert("RGBA")
            assert rgba.getbbox() is not None
            assert len(rgba.getcolors(maxcolors=downloaded_png.width * downloaded_png.height) or []) > 1
        png_page = context.new_page()
        try:
            png_page.goto(png_path.resolve().as_uri(), wait_until="domcontentloaded", timeout=10000)
        except Exception:
            pass
        png_label = png_page.get_by_role("img", name="Mermaid diagram")
        if not png_label.count():
            png_page.close()
            png_page = context.new_page()
            png_page.set_content('<img alt="Mermaid diagram" src="data:image/png;base64,%s">' % base64.b64encode(png_path.read_bytes()).decode("ascii"))
            png_label = png_page.get_by_role("img", name="Mermaid diagram")
        assert png_label.is_visible()
        pixel_width = png_label.evaluate("(image) => image.naturalWidth")
        pixel_height = png_label.evaluate("(image) => image.naturalHeight")
        assert pixel_width > 0 and pixel_height > 0
        pixel_summary = png_label.evaluate("""image => {
            const canvas = document.createElement("canvas");
            canvas.width = image.naturalWidth;
            canvas.height = image.naturalHeight;
            const context = canvas.getContext("2d");
            context.drawImage(image, 0, 0);
            const pixels = context.getImageData(0, 0, canvas.width, canvas.height).data;
            let opaque = 0;
            const colors = new Set();
            for (let index = 0; index < pixels.length; index += 4) {
                if (pixels[index + 3] > 0) opaque += 1;
                if (pixels[index + 3] > 0) colors.add(`${pixels[index]},${pixels[index + 1]},${pixels[index + 2]},${pixels[index + 3]}`);
            }
            return {opaque, colors: colors.size};
        }""")
        assert pixel_summary["opaque"] > 0
        assert pixel_summary["colors"] > 1
        png_page.close()
        svg_path.unlink()
        png_path.unlink()
    assert external_requests == [], external_requests
    if os.environ.get("UI_CHAT_ONLY") == "1":
        print("PASS: Mermaid SVG and PNG downloads, themes, reopen, inert exports, and external-request checks")
        browser.close()
        gateway.shutdown()
        gateway_thread.join(timeout=5)
        gateway.server_close()
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
        raise SystemExit(0)
    assert page.get_by_role("button", name="Retry reply").first.is_visible()
    assert page.locator('[aria-label="Saved memory is off"]').count() == 1
    assert page.locator('[aria-label="Saved memory is off"]').get_attribute("title") == "Saved memory is off"
    assert page.get_by_label("Use saved memories in this conversation").count() == 0
    assert page.get_by_role("button", name="Save memory setting").count() == 0
    user_header = page.locator("#messages .message-header").first
    avatar = user_header.locator(".user-avatar")
    assert avatar.is_visible()
    label_box = user_header.locator("strong").bounding_box()
    avatar_box = avatar.bounding_box()
    assert abs((label_box["y"] + label_box["height"] / 2) - (avatar_box["y"] + avatar_box["height"] / 2)) < 2
    composer_options = page.locator("#composer .composer-options")
    model_disclosure = page.locator("#composer details.model-controls")
    assert not model_disclosure.evaluate("element => element.open")
    assert not page.locator(".model-choice-list").is_visible()
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert model_disclosure.evaluate("element => element.open")
    assert page.locator(".model-choice-list").is_visible()
    panel_box = page.locator(".model-controls-panel").bounding_box()
    assert panel_box["width"] >= 700
    assert abs(panel_box["y"] + panel_box["height"] / 2 - 450) < 2
    search = page.locator("#model-picker-search")
    search.click()
    assert search.evaluate("element => element === document.activeElement")
    memory_state = page.locator(".conversation-memory-state")
    search_box = search.bounding_box()
    memory_box = memory_state.bounding_box()
    panel_box = page.locator(".model-controls-panel").bounding_box()
    assert search_box["x"] + search_box["width"] < memory_box["x"]
    assert abs(memory_box["y"] + memory_box["height"] / 2 - (search_box["y"] + search_box["height"] / 2)) < 2, (search_box, memory_box)
    assert memory_box["x"] + memory_box["width"] <= panel_box["x"] + panel_box["width"]
    search.fill("missing model")
    assert page.locator(".model-choice:visible").count() == 0
    assert page.locator("[data-model-picker-empty]").count() == 0
    assert page.locator('.model-choice-list input[name="model"]:checked').input_value() == "auto"
    search.fill("")
    assert search.input_value() == ""
    assert page.locator("#reasoning-effort").is_hidden()
    assert memory_state.is_visible()
    assert page.locator('[aria-label="Saved memory is off"]').is_visible()
    page.keyboard.press("Escape")
    assert not model_disclosure.evaluate("element => element.open")
    assert model_disclosure.locator("summary").evaluate("element => element === document.activeElement")
    model_choice = page.locator(".model-choice-list")
    original_model = page.locator('.model-choice-list input[name="model"]:checked').input_value()
    model_disclosure.locator("summary").click()
    page.once("dialog", lambda dialog: dialog.dismiss())
    page.locator('.model-choice-list input[name="model"][value="test/reasoning-model"]').click()
    assert not model_disclosure.evaluate("element => element.open")
    assert page.locator('.model-choice-list input[name="model"]:checked').input_value() == original_model
    model_endpoint = page.locator(".model-choice-list").get_attribute("data-endpoint")
    page.route("**" + model_endpoint, lambda route: route.fulfill(status=500, content_type="application/json", body='{"error":"Synthetic save failure"}'))
    model_disclosure.locator("summary").click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator('.model-choice-list input[name="model"][value="test/reasoning-model"]').click()
    assert not model_disclosure.evaluate("element => element.open")
    assert "Synthetic save failure" in page.locator("#chat-status").inner_text()
    page.unroute("**" + model_endpoint)
    favorite_button = page.locator('.model-favorite[data-model="test/reasoning-model"]')
    model_disclosure.locator("summary").click()
    assert favorite_button.get_attribute("aria-pressed") == "false"
    assert favorite_button.locator('use[href$="#icon-star"]').count() == 1
    favorite_button.click()
    page.wait_for_function("element => element.getAttribute('aria-pressed') === 'true'", arg=favorite_button.element_handle())
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    page.locator(".model-choice-list").wait_for(state="attached")
    assert page.locator('.model-choice-list .model-choice').first.get_attribute("data-model") == "test/reasoning-model"
    assert page.locator('.model-choice-list input[name="model"]:checked').input_value() == "auto"
    page.goto("http://127.0.0.1:18765/chat/%s/" % disabled_conversation.pk)
    disabled_option = page.locator(
        '.model-choice[data-model="test/disabled-model"]'
    )
    assert disabled_option.get_attribute("data-catalog-disabled") == "true"
    assert disabled_option.locator('input[name="model"]').is_enabled()
    assert disabled_option.locator(".model-favorite").count() == 0
    page.locator("#composer details.model-controls summary").click()
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator('.model-choice-list input[name="model"][value="auto"]').click()
    page.wait_for_function(
        "model => !document.querySelector(`.model-choice[data-model=\"${model}\"]`)",
        arg="test/disabled-model",
    )
    assert page.locator(
        '.model-choice-list input[name="model"][value="auto"]'
    ).is_checked()
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    delete_button = page.get_by_role("button", name="Delete conversation: Synthetic deletable conversation")
    assert page.locator(f'form[action="/chat/{deletable_conversation.pk}/delete/"] input[name="return_to_conversation"]').input_value() == str(conversation.pk)
    assert delete_button.is_visible()
    assert delete_button.locator('use[href$="#icon-trash"]').count() == 1
    assert delete_button.evaluate("element => getComputedStyle(element).opacity") == "0"
    delete_button.focus()
    assert delete_button.evaluate("element => getComputedStyle(element).opacity") == "1"
    assert delete_button.evaluate("element => element.matches(':focus-visible')")
    page.once("dialog", lambda dialog: dialog.dismiss())
    delete_button.click()
    assert page.url.endswith("/chat/%s/" % conversation.pk)
    assert page.get_by_role("button", name="Delete conversation: Synthetic deletable conversation").is_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    page.get_by_role("button", name="Delete conversation: Synthetic deletable conversation").click()
    page.wait_for_url("**/chat/%s/" % conversation.pk)
    assert page.url.endswith("/chat/%s/" % conversation.pk)
    assert page.get_by_role("button", name="Delete conversation: Synthetic deletable conversation").count() == 0
    assert page.get_by_role("heading", name="Synthetic conversation").is_visible()
    page.set_viewport_size({"width": 375, "height": 812})
    page.get_by_role("button", name="Toggle conversations").click()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.get_by_role("button", name="Delete conversation: Synthetic conversation").is_visible()
    page.locator(f'.conversation-row a[href="/chat/{conversation.pk}/"]').focus()
    page.keyboard.press("Tab")
    assert page.evaluate("document.activeElement.matches(':focus-visible')")
    page.get_by_role("button", name="Toggle conversations").click()
    model_disclosure.locator("summary").click()
    panel_box = page.locator(".model-controls-panel").bounding_box()
    assert panel_box["x"] >= 0
    assert panel_box["x"] + panel_box["width"] <= 375
    assert abs(panel_box["y"] + panel_box["height"] / 2 - 406) < 2
    page.keyboard.press("Escape")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto("http://127.0.0.1:18765/")
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    assert page.locator(".composer-active-model").count() == 0
    assert page.locator("#selected-model-label").is_visible()
    context_button = page.get_by_role("button", name="Compact context")
    tooltip = page.locator(".context-tooltip")
    assert tooltip.is_hidden()
    context_button.hover()
    assert tooltip.is_visible()
    assert "/" in page.locator("#context-amount").inner_text()
    page.mouse.move(0, 0)
    context_button.focus()
    assert tooltip.is_visible()
    page.set_viewport_size({"width": 375, "height": 812})
    assert context_button.is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 1440, "height": 900})
    rail = page.locator(".icon-rail")
    rail_icon = rail.locator(".rail-button svg.sh-icon").first
    assert 0 < float(rail_icon.evaluate("element => getComputedStyle(element).strokeWidth.replace('px', '')")) < 2
    rail_link = rail.get_by_role("link").first
    rail_link.focus()
    assert page.evaluate("getComputedStyle(document.activeElement).outlineStyle !== 'none'")
    files_link = page.get_by_role("link", name="Conversation files")
    files_link.wait_for(state="visible")
    assert files_link.is_visible()
    assert composer_options.locator("details.composer-popover summary").nth(0).is_visible()
    assert composer_options.locator("details.composer-popover summary").nth(1).is_visible()
    attachment_disclosure = composer_options.locator("details.composer-popover").nth(0)
    skills_disclosure = composer_options.locator("details.composer-popover").nth(1)
    attachment_disclosure.locator("summary").click()
    assert attachment_disclosure.evaluate("element => element.open")
    skills_disclosure.locator("summary").click()
    assert skills_disclosure.evaluate("element => element.open")
    assert not attachment_disclosure.evaluate("element => element.open")
    page.locator("#skill-menu-search").click()
    assert skills_disclosure.evaluate("element => element.open")
    page.locator("h1").click()
    assert not skills_disclosure.evaluate("element => element.open")
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert model_disclosure.evaluate("element => element.open")
    page.keyboard.press("Escape")
    assert not model_disclosure.evaluate("element => element.open")
    assert model_disclosure.locator("summary").evaluate("element => element === document.activeElement")
    model_disclosure.locator("summary").click()
    page.locator("h1").click()
    assert not model_disclosure.evaluate("element => element.open")
    files_link.focus()
    page.keyboard.press("Enter")
    page.wait_for_url("**/chat/%s/files/" % conversation.pk)
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 1440, "height": 900})
    notice_disclosure = page.locator("details.assistant-activity-notices")
    assert notice_disclosure.count() == 1
    assert not notice_disclosure.evaluate("element => element.open")
    notice_summary = notice_disclosure.locator("summary")
    notice_summary.click()
    notice_disclosure = notice_disclosure.last
    assert notice_disclosure.evaluate("element => element.open")
    assert notice_disclosure.locator("li").nth(0).inner_text() == "Conversation context compacted automatically."
    assert notice_disclosure.locator("li").nth(1).inner_text() == "Auto used test/alternate"
    notice_summary.focus()
    page.keyboard.press("Enter")
    assert not notice_disclosure.evaluate("element => element.open")
    page.keyboard.press("Enter")
    assert notice_disclosure.evaluate("element => element.open")
    retry_box = page.get_by_role("button", name="Retry reply").bounding_box()
    assert retry_box["height"] >= 44
    page.get_by_role("button", name="Retry reply").click()
    page.locator("#chat-status").get_by_text("Waiting", exact=False).wait_for(
        timeout=10000
    )
    reasoning = page.locator(".assistant-activity > details.sh-reasoning-disclosure").last
    reasoning.wait_for(state="attached", timeout=10000)
    assert reasoning.evaluate("element => element.open")
    assert "Reasoning" in reasoning.locator("summary").inner_text()
    reasoning.wait_for(state="attached", timeout=10000)
    page.wait_for_function(
        "Array.from(document.querySelectorAll('.assistant-activity > details.sh-reasoning-disclosure')).some(el => el.innerText.includes('ms') && !el.innerText.includes('Running'))",
        timeout=10000,
    )
    reasoning_duration = reasoning.inner_text()
    assert "Reasoning" in reasoning_duration
    assert "Running" not in reasoning_duration
    tool_activity = page.locator(".assistant-activity details.assistant-activity-group").last
    tool_activity.wait_for(state="attached", timeout=10000)
    assert "tool action" in tool_activity.locator("summary").inner_text()
    tool_activity.locator("summary").focus()
    page.keyboard.press("Enter")
    if not tool_activity.evaluate("element => element.open"):
        tool_activity.locator("summary").click()
    assert tool_activity.evaluate("element => element.open")
    assert tool_activity.locator("li").count() >= 1
    activity_kinds = page.locator(".assistant-activity").last.evaluate(
        "element => Array.from(element.children).map(child => child.className)"
    )
    reasoning_index = next(
        index for index, class_name in enumerate(activity_kinds)
        if "sh-reasoning-disclosure" in class_name
    )
    tool_index = next(
        index for index, class_name in enumerate(activity_kinds)
        if "assistant-activity-group" in class_name
    )
    assert reasoning_index < tool_index
    agent_activity = page.locator("details.assistant-activity-notices").last
    agent_activity.wait_for(state="attached", timeout=10000)
    assert not agent_activity.evaluate("element => element.open")
    agent_activity.locator("summary").focus()
    page.keyboard.press("Enter")
    assert agent_activity.evaluate("element => element.open")
    assert "test/alternate" in agent_activity.inner_text()
    page.keyboard.press("Enter")
    assert not agent_activity.evaluate("element => element.open")
    reasoning_screenshot_dir = os.environ.get("UI_REASONING_SCREENSHOT_DIR")
    if reasoning_screenshot_dir:
        Path(reasoning_screenshot_dir).mkdir(parents=True, exist_ok=True)
        for screenshot_mode in ("light", "dark"):
            choose_theme(page, screenshot_mode)
            page.screenshot(
                path=str(Path(reasoning_screenshot_dir) / f"reasoning-{screenshot_mode}.png"),
                full_page=True,
            )
    page.locator("#chat-status").get_by_text("Receiving", exact=False).wait_for(
        timeout=10000
    )
    page.locator("#messages").get_by_text("Browser streamed", exact=False).wait_for(
        timeout=30000
    )
    page.get_by_text("Browser streamed response").wait_for(timeout=10000)
    assert not reasoning.evaluate("element => element.open")
    reasoning.locator("summary").click()
    assert reasoning.evaluate("element => element.open")
    reasoning.locator("summary").focus()
    page.keyboard.press("Enter")
    assert not reasoning.evaluate("element => element.open")
    assert not notice_disclosure.evaluate("element => element.open")
    page.reload()
    page.wait_for_url("**/chat/%s/" % conversation.pk)
    assert page.get_by_text("Browser streamed response").is_visible()
    restored_reasoning = page.locator(".assistant-activity > details.sh-reasoning-disclosure").last
    assert restored_reasoning.count() == 1
    restored_duration = restored_reasoning.inner_text()
    assert "Reasoning" in restored_duration
    assert "Running" not in restored_duration
    assert page.locator(".assistant-activity details.assistant-activity-group").last.count() == 1
    page.goto("http://127.0.0.1:18765/")
    model_disclosure = page.locator("#composer details.model-controls")
    assert not model_disclosure.evaluate("element => element.open")
    assert not page.locator("#reasoning-effort").is_visible()
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert model_disclosure.evaluate("element => element.open")
    model_choice = page.locator(".model-choice-list")
    assert model_choice.is_visible()
    assert page.locator("#reasoning-effort").is_hidden()
    page.locator('.model-choice-list input[name="model"][value="test/reasoning-model"]').click()
    assert not model_disclosure.evaluate("element => element.open")
    model_disclosure.locator("summary").click()
    assert page.locator("#reasoning-effort").is_visible()
    page.locator('.model-choice-list input[name="model"][value="auto"]').click()
    assert not model_disclosure.evaluate("element => element.open")
    model_disclosure.locator("summary").click()
    assert page.locator("#reasoning-effort").is_hidden()
    memory_choice = page.get_by_label("Use saved memories in this conversation")
    assert memory_choice.is_checked()
    tooltip = page.locator("#memory-toggle-tooltip")
    memory_choice.focus()
    assert tooltip.is_visible()
    assert tooltip.get_attribute("role") == "tooltip"
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert not model_disclosure.evaluate("element => element.open")
    skills_disclosure.locator("summary").click()
    skill_menu_search = page.locator("#skill-menu-search")
    skill_menu_search.fill("summarize")
    skill_menu_search.dispatch_event("change")
    assert not skills_disclosure.evaluate("element => element.open")
    message_box = page.locator("#message")
    assert message_box.input_value().endswith("/summarize "), message_box.input_value()
    message_box.fill("")
    message_box.fill("Please use /summ")
    suggestions = page.get_by_role("listbox", name="Skill suggestions")
    suggestions.wait_for(state="visible")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    assert message_box.input_value() == "Please use /summarize "
    message_box.fill("Use /summ")
    suggestions.wait_for(state="visible")
    page.locator('#skill-suggestions [role="option"]').filter(has_text="/summarize").click()
    assert message_box.input_value() == "Use /summarize "
    message_box.fill("Mention /not-available")
    assert page.locator("#message-highlights .skill-mention.is-unavailable").is_visible()
    message_box.fill("Corrected request")
    assert page.locator("#message-highlights .skill-mention.is-unavailable").count() == 0
    message_box.fill("Please use /summ")
    suggestions.wait_for(state="visible")
    page.keyboard.press("Escape")
    assert suggestions.is_hidden()
    message_box.fill("")
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    memory_choice = page.get_by_label("Use saved memories in this conversation")
    assert memory_choice.is_checked()
    memory_choice.focus()
    page.keyboard.press("Space")
    assert not memory_choice.is_checked()
    page.locator("#message").fill("Opt out of saved memories")
    page.locator("#composer").get_by_role("button", name="Send").click()
    page.wait_for_url("**/chat/*/")
    model_disclosure = page.locator("#composer details.model-controls")
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert page.locator('[aria-label="Saved memory is off"]').is_visible()
    assert page.get_by_label("Use saved memories in this conversation").count() == 0
    page.goto("http://127.0.0.1:18765/")
    page.locator("#message").fill("Hello controlled gateway")
    page.locator("#composer").get_by_role("button", name="Send").click()
    page.locator("#chat-status").get_by_text("Waiting", exact=False).wait_for(
        timeout=10000
    )
    page.locator("#messages").get_by_text("Browser streamed", exact=False).wait_for(
        timeout=30000
    )
    page.get_by_text("Browser streamed response").wait_for(timeout=10000)
    page.wait_for_url("**/chat/*/")
    model_disclosure = page.locator("#composer details.model-controls")
    model_disclosure.locator("summary").focus()
    page.keyboard.press("Enter")
    assert (
        page.locator("#messages").get_by_text("Hello controlled gateway").is_visible()
    )
    assert page.locator('[aria-label="Saved memory is on"]').is_visible()
    assert page.get_by_text("Browser streamed response").is_visible()
    assert page.get_by_text("Auto model is unknown", exact=True).count() == 0
    if os.environ.get("UI_CHAT_ONLY") == "1":
        chat_violations = {}
        for mode in ("light", "dark"):
            choose_theme(page, mode)
            page.add_script_tag(path=axe_script)
            chat_violations[mode] = page.evaluate(
                "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(v => v.id)"
            )
        assert not any(chat_violations.values()), chat_violations
        print("PASS: Chat retry and streamed send, conversation memory opt-in, responsive sidebar, keyboard focus, axe light/dark")
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
        gateway.shutdown()
        gateway_thread.join(timeout=5)
        gateway.server_close()
        browser.close()
        connections.close_all()
        raise SystemExit(0)
    page.goto("http://127.0.0.1:18765/schedules/")
    assert page.get_by_text("Synthetic task").is_visible()
    assert page.get_by_role("table", name="Your scheduled tasks").is_visible()
    assert page.get_by_role("columnheader", name="Latest result").is_visible()
    page.get_by_role("link", name="View details").click()
    assert page.get_by_role("heading", name="Scheduled task #1").is_visible()
    assert page.get_by_text("Synthetic task", exact=True).is_visible()
    assert page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Back"
    ).is_visible()
    page.get_by_role("button", name="Cancel schedule").click()
    assert page.get_by_text("Canceled").is_visible()
    page.get_by_role("navigation", name="Breadcrumb").get_by_role(
        "link", name="Back"
    ).click()
    assert page.get_by_text("Canceled").is_visible()
    page.goto("http://127.0.0.1:18765/memories/new/")
    page.locator("textarea").fill("Synthetic memory for browser validation")
    page.get_by_role("button", name="Save memory").click()
    assert page.get_by_text("Synthetic memory for browser validation").is_visible()
    page.goto("http://127.0.0.1:18765/inputs/")
    page.locator("input[type=file]").set_input_files(
        {
            "name": "synthetic.csv",
            "mimeType": "text/csv",
            "buffer": b"name,amount\nexample,3\n",
        }
    )
    page.get_by_role("button", name="Upload").click()
    input_link = page.get_by_role("link", name=r"Input #").filter(has_text="synthetic.csv")
    input_link.click()
    for width in (1440, 390):
        page.set_viewport_size({"width": width, "height": 900})
        facts = page.locator(".input-facts").bounding_box()
        actions = page.locator(".input-detail-actions").bounding_box()
        assert actions["y"] - facts["y"] - facts["height"] >= 12
    page.get_by_role("link", name="Back").click()
    long_filename = "synthetic-" + ("reference-material-" * 3) + "mobile-layout-check.csv"
    page.locator("input[type=file]").set_input_files(
        {
            "name": long_filename,
            "mimeType": "text/csv",
            "buffer": b"name,amount\nexample,4\n",
        }
    )
    page.get_by_role("button", name="Upload").click()
    assert page.get_by_text(long_filename[:60], exact=False).is_visible()
    page.set_viewport_size({"width": 1440, "height": 900})
    upload_form = page.locator(".input-upload-form")
    inputs_region = page.get_by_role("region", name="Chat inputs")
    upload_bottom = upload_form.bounding_box()["y"] + upload_form.bounding_box()["height"]
    table_top = inputs_region.bounding_box()["y"]
    assert table_top - upload_bottom >= 16, (upload_bottom, table_top)
    assert_table_action_column(page.get_by_role("table", name="Uploaded chat inputs"))
    page.goto("http://127.0.0.1:18765/files/")
    assert_table_action_column(page.get_by_role("table", name="Uploaded and generated files"))
    page.goto("http://127.0.0.1:18765/schedules/")
    assert_table_action_column(page.get_by_role("table", name="Your scheduled tasks"))
    page.goto("http://127.0.0.1:18765/inputs/")
    page.set_viewport_size({"width": 390, "height": 844})
    inputs_region = page.get_by_role("region", name="Chat inputs")
    assert inputs_region.evaluate("element => element.scrollWidth >= element.clientWidth")
    upload_bottom = page.locator(".input-upload-form").bounding_box()["y"] + page.locator(".input-upload-form").bounding_box()["height"]
    table_top = inputs_region.bounding_box()["y"]
    assert table_top - upload_bottom >= 16, (upload_bottom, table_top)
    assert_table_action_column(page.get_by_role("table", name="Uploaded chat inputs"))
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 1440, "height": 900})
    choose_theme(page, "system")
    assert page.locator("html").get_attribute("data-theme") == "light"
    page.emulate_media(color_scheme="dark")
    page.wait_for_function("document.documentElement.dataset.theme === 'dark'")
    choose_theme(page, "light")
    for listing_name, listing_path in (
        ("inputs", "/inputs/"),
        ("files", "/files/"),
        ("memories", "/memories/"),
        ("skills", "/skills/"),
        ("schedules", "/schedules/"),
    ):
        for viewport_name, viewport in (
            ("desktop", {"width": 1440, "height": 900}),
            ("tablet", {"width": 768, "height": 1024}),
            ("narrow", {"width": 390, "height": 844}),
        ):
            page.set_viewport_size(viewport)
            for theme_name in ("light", "dark"):
                page.goto("http://127.0.0.1:18765" + listing_path)
                choose_theme(page, theme_name)
                effective_colors = page.evaluate(
                    "() => ({theme: document.documentElement.dataset.theme, page: getComputedStyle(document.body).backgroundColor, colorScheme: getComputedStyle(document.body).colorScheme, component: getComputedStyle(document.querySelector('.sh')).getPropertyValue('--sh-bg').trim()})"
                )
                assert effective_colors["theme"] == theme_name, (listing_name, effective_colors)
                assert effective_colors["colorScheme"] == theme_name, (listing_name, effective_colors)
                expected_background = "rgb(248, 247, 244)" if theme_name == "light" else "rgb(24, 30, 34)"
                assert effective_colors["page"] == expected_background, (listing_name, effective_colors)
                page_has_no_overflow = page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                )
                if not page_has_no_overflow:
                    overflowing_elements = page.evaluate(
                        """() => Array.from(document.querySelectorAll('body *'))
                            .map(element => ({
                              element: element.tagName.toLowerCase() + (element.id ? '#' + element.id : '') + (typeof element.className === 'string' && element.className ? '.' + element.className.trim().split(/\\s+/).join('.') : ''),
                              left: Math.round(element.getBoundingClientRect().left),
                              right: Math.round(element.getBoundingClientRect().right),
                              scrollWidth: element.scrollWidth,
                              clientWidth: element.clientWidth,
                            }))
                            .filter(element => element.right > window.innerWidth || element.left < 0)
                            .slice(0, 12)"""
                    )
                else:
                    overflowing_elements = []
                assert page_has_no_overflow, (
                    listing_name, viewport_name, theme_name, overflowing_elements
                )
                tables = page.locator("table.sh-table-actions")
                if listing_name == "inputs":
                    table = page.get_by_role(
                        "table", name="Uploaded chat inputs"
                    )
                    assert_compact_record_table(
                        page, table, narrow=viewport["width"] <= 768
                    )
                elif listing_name == "schedules":
                    table = page.get_by_role("table", name="Your scheduled tasks")
                    assert_compact_record_table(
                        page, table, narrow=viewport["width"] <= 768
                    )
                elif listing_name == "skills":
                    table = page.get_by_role("region", name="Skills").get_by_role("table")
                    if table.locator("tbody > tr > th").count():
                        assert_compact_record_table(
                            page, table, narrow=viewport["width"] <= 768
                        )
                if viewport_name == "desktop":
                    for index in range(tables.count()):
                        if tables.nth(index).is_visible():
                            assert_table_action_column(tables.nth(index))
                if listing_name in {"inputs", "files"}:
                    capture_component_screenshot(
                        page,
                        f"{listing_name}-{viewport_name}-{theme_name}",
                    )
    with patch("superharry.skill_views.repository_definitions", return_value={}):
        page.goto("http://127.0.0.1:18765/skills/")
        empty_skills = page.get_by_role("region", name="Skills").get_by_role("table")
        assert empty_skills.get_by_text("No skills available.").is_visible()
        assert empty_skills.locator("tbody > tr.sh-compact-empty-row").count() == 1
    for viewport_name, viewport in (
        ("desktop", {"width": 1440, "height": 900}),
        ("narrow", {"width": 390, "height": 844}),
    ):
        for theme_name in ("light", "dark"):
            page.set_viewport_size(viewport)
            page.goto("http://127.0.0.1:18765/")
            choose_theme(page, theme_name)
            capture_component_screenshot(page, f"composer-{viewport_name}-{theme_name}")
    page.set_viewport_size({"width": 1440, "height": 900})
    page.goto("http://127.0.0.1:18765/inputs/")
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("http://127.0.0.1:18765/")
    assert not page.locator("#site-sidebar").is_visible()
    page.get_by_role("button", name="Toggle conversations").click()
    assert page.locator("#site-sidebar").is_visible()
    assert (
        page.get_by_role("button", name="Toggle conversations").get_attribute("aria-expanded") == "true"
    )
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.get_by_role("button", name="Toggle conversations").click()
    assert not page.locator("#site-sidebar").is_visible()
    toggle = page.get_by_role("button", name="Toggle conversations")
    page.get_by_role("button", name="Toggle conversations").focus()
    page.keyboard.press("Enter")
    assert page.locator("#site-sidebar").is_visible()
    page.keyboard.press("Escape")
    assert not page.locator("#site-sidebar").is_visible()
    assert toggle.get_attribute("aria-expanded") == "false"
    assert page.evaluate("document.activeElement === document.querySelector('.menu-toggle')")
    message_box = page.locator("#message")
    message_box.focus()
    page.keyboard.press("Escape")
    assert not page.locator("#site-sidebar").is_visible()
    assert page.evaluate("document.activeElement === document.querySelector('#message')")
    page.keyboard.press("Tab")
    assert page.evaluate(
        "getComputedStyle(document.activeElement).outlineStyle !== 'none'"
    )
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    page.set_viewport_size({"width": 1440, "height": 900})
    axe_script = os.environ["UI_AXE_PATH"]
    for path in [
        "/",
        "/inputs/",
        "/schedules/",
        "/memories/",
        "/memories/new/",
        "/skills/",
        "/skills/new/",
        "/csv/",
    ]:
        page.goto("http://127.0.0.1:18765" + path)
        for mode in ["light", "dark"]:
            choose_theme(page, mode)
            page.add_script_tag(path=axe_script)
            results = page.evaluate(
                "async () => (await axe.run(document, {runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(v => ({id:v.id, impact:v.impact, nodes:v.nodes.map(n => ({target:n.target, failureSummary:n.failureSummary}))}))"
            )
            assert not results, ("AXE", path, mode, results)
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto("http://127.0.0.1:18765/schedules/")
    assert page.get_by_role("table", name="Your scheduled tasks").is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.set_viewport_size({"width": 375, "height": 812})
    page.goto("http://127.0.0.1:18765/files/")
    assert page.get_by_role("table").locator("tbody tr").count() == 2
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    page.goto("http://127.0.0.1:18765/chat/%s/" % conversation.pk)
    page.get_by_role("button", name="Toggle conversations").click()
    active_delete = page.get_by_role("button", name="Delete conversation: Synthetic conversation")
    page.once("dialog", lambda dialog: dialog.accept())
    active_delete.click()
    page.wait_for_url("http://127.0.0.1:18765/")
    assert page.get_by_role("heading", name="New chat").is_visible()
    print(
        "PASS: login, navigation, desktop, mobile menu, light/dark/system persistence and system changes"
    )
    browser.close()
server.shutdown()
server_thread.join(timeout=5)
server.server_close()
gateway.shutdown()
gateway_thread.join(timeout=5)
gateway.server_close()

connections.close_all()


temporary_directory.cleanup()
