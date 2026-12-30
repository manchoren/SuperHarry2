"""Exercise code-block highlighting and copying in saved chat answers."""

# ruff: noqa: E402
import os
import tempfile
import threading
from pathlib import Path

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-issue-328-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-issue-328-test",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()

from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from superharry.models import Conversation, Message
from playwright.sync_api import sync_playwright


call_command("migrate", verbosity=0)
user = get_user_model().objects.create_user(
    username="issue-328-user", password="synthetic-password-32"
)
conversation = Conversation.objects.create(owner=user, title="Code block smoke")
Message.objects.create(
    conversation=conversation,
    role="assistant",
    content=(
        "Known example:\n```   python\nprint('hello <world>')\n  values = [1, 2]\n```\n"
        "Unknown example:\n```madeuplanguage\n<literal> &  exactly  two\n```\n"
        "Incomplete example:\n```javascript\nconst partial = true;\n"
    ),
)

server = make_server = __import__("wsgiref.simple_server", fromlist=["make_server"]).make_server
server = make_server("127.0.0.1", 0, StaticFilesHandler(get_wsgi_application()))
threading.Thread(target=server.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{server.server_port}"

try:
    with sync_playwright() as playwright:
        browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
        browser = playwright.chromium.launch(
            executable_path=browser_path, headless=True
        )
        context = browser.new_context(
            viewport={"width": 1440, "height": 900},
            permissions=["clipboard-read", "clipboard-write"],
        )
        page = context.new_page()
        page.goto(base + "/login/")
        page.get_by_label("Username:").fill("issue-328-user")
        page.get_by_label("Password:").fill("synthetic-password-32")
        page.get_by_role("button", name="Sign in").click()
        page.wait_for_url(base + "/")
        page.goto(base + f"/chat/{conversation.pk}/")

        blocks = page.locator(".code-block")
        blocks.nth(0).wait_for(state="visible")
        assert blocks.count() == 2
        assert blocks.nth(0).get_by_text("Python", exact=True).is_visible()
        assert blocks.nth(1).get_by_text("madeuplanguage", exact=True).is_visible()
        assert blocks.nth(0).locator("code").inner_text() == "print('hello <world>')\n  values = [1, 2]"
        assert blocks.nth(1).locator("code").inner_text() == "<literal> &  exactly  two"
        response_text = page.locator(".assistant-response").inner_text()
        assert "```javascript" in response_text
        assert "const partial = true;" in response_text

        copy = blocks.nth(0).get_by_role("button", name="Copy code")
        copy.focus()
        page.keyboard.press("Enter")
        page.wait_for_timeout(100)
        assert copy.get_attribute("data-copied") == "true"
        clipboard_text = page.evaluate("navigator.clipboard.readText()")
        assert clipboard_text.replace("\r\n", "\n") == "print('hello <world>')\n  values = [1, 2]", repr(clipboard_text)

        page.evaluate("""() => {
          Object.defineProperty(navigator.clipboard, "writeText", {
            configurable: true,
            value: () => Promise.reject(new Error("clipboard denied")),
          });
          document.execCommand = () => false;
          const copyButton = document.querySelector(".code-block-copy");
          copyButton.click();
          return true;
        }""")
        page.wait_for_timeout(100)
        failed_copy = blocks.nth(0).get_by_role("button", name="Copy failed")
        assert failed_copy.get_attribute("data-copied") == "false"
        assert failed_copy.get_attribute("data-copy-failed") == "true"
        assert blocks.nth(0).locator(".code-block-status").inner_text() == "Code could not be copied."
        page.wait_for_timeout(1900)

        page.evaluate("document.documentElement.dataset.theme='light'")
        page.screenshot(path="docs/issue-328-code-blocks-light.png", full_page=True)
        page.evaluate("document.documentElement.dataset.theme='dark'")
        assert blocks.nth(0).is_visible()
        page.screenshot(path="docs/issue-328-code-blocks-dark.png", full_page=True)

        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
        assert blocks.nth(0).locator("pre").evaluate(
            "element => getComputedStyle(element).overflowX"
        ) == "auto"

        fence_results = page.evaluate("""() => {
          const whitespace = document.createElement("div");
          whitespace.className = "assistant-response";
          whitespace.dataset.assistantSource = "```   python\\nexact code\\n```  ";
          document.body.append(whitespace);
          renderAssistantCodeBlocks(whitespace);

          const shortClosing = document.createElement("div");
          shortClosing.className = "assistant-response";
          shortClosing.dataset.assistantSource = "````python\\nexact code\\n```\\ntail";
          document.body.append(shortClosing);
          renderAssistantCodeBlocks(shortClosing);

          const exactClosing = document.createElement("div");
          exactClosing.className = "assistant-response";
          exactClosing.dataset.assistantSource = "````python\\nexact code\\n````  ";
          document.body.append(exactClosing);
          renderAssistantCodeBlocks(exactClosing);
          return {
            whitespaceBlocks: whitespace.querySelectorAll(".code-block").length,
            whitespaceLanguage: whitespace.querySelector(".code-block-language")?.textContent,
            whitespaceCode: whitespace.querySelector("code")?.textContent,
            shortClosingBlocks: shortClosing.querySelectorAll(".code-block").length,
            shortClosingText: shortClosing.textContent,
            exactClosingBlocks: exactClosing.querySelectorAll(".code-block").length,
            exactClosingCode: exactClosing.querySelector("code")?.textContent,
          };
        }""")
        assert fence_results["whitespaceBlocks"] == 1
        assert fence_results["whitespaceLanguage"] == "Python"
        assert fence_results["whitespaceCode"] == "exact code"
        assert fence_results["shortClosingBlocks"] == 0
        assert "```\ntail" in fence_results["shortClosingText"]
        assert fence_results["exactClosingBlocks"] == 1
        assert fence_results["exactClosingCode"] == "exact code"

        live_results = page.evaluate("""() => {
          const article = document.createElement("article");
          const output = document.createElement("div");
          output.className = "assistant-response";
          output.dataset.assistantSource = "Before";
          output.textContent = "Before";
          article.append(output);
          ensureAssistantActivity(output);
          output.dataset.assistantSource += "After";
          renderAssistantCodeBlocks(output);
          document.body.append(article);
          return {
            beforeCount: article.innerText.split("Before").length - 1,
            afterCount: article.innerText.split("After").length - 1,
            text: article.innerText,
          };
        }""")
        assert live_results["beforeCount"] == 1
        assert live_results["afterCount"] == 1
        assert live_results["text"] == "Before\nAfter"

        print("Issue 328 code-block smoke passed")
finally:
    server.shutdown()
    django.db.connections.close_all()
    temporary_directory.cleanup()
