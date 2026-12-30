from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
MERMAID = ROOT / "superharry" / "static" / "superharry" / "vendor" / "mermaid.min.js"
CHAT = ROOT / "superharry" / "static" / "superharry" / "chat.js"


def main():
    completed = "```mermaid\nflowchart TD\n A[Start] --> B[Done]\n```"
    incomplete = "```mermaid\nsequenceDiagram\n A->>B: Stream"
    unsafe = "```mermaid\nflowchart TD\n A[https://unsafe.example] --> B\n click A call unsafe\n```"
    oversized = "```mermaid\nflowchart TD\n" + (" A --> B\n" * 1000) + "```"
    html = f"""
    <html><body data-theme="light">
      <form id="composer"><input id="message"><button class="sh-send">Send</button></form>
      <div id="messages">
        <article><div class="assistant-response" data-assistant-source>{completed}</div></article>
        <article><div class="assistant-response" data-assistant-source>{incomplete}</div></article>
        <article><div class="assistant-response" data-assistant-source>{unsafe}</div></article>
        <article><div class="assistant-response" data-assistant-source>{oversized}</div></article>
      </div>
    </body></html>
    """

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda error: print("PAGE_ERROR", error))
        external_requests = []
        page.on("request", lambda request: external_requests.append(request.url) if request.url.startswith("http") else None)
        page.set_content(html)
        page.add_script_tag(path=str(MERMAID))
        page.add_script_tag(path=str(CHAT))
        page.evaluate("""() => {
          document.querySelectorAll("[data-assistant-source]").forEach((container) => {
            renderMermaidBlocks(container, container.textContent);
          });
        }""")
        page.wait_for_timeout(1500)

        assert page.locator(".mermaid-diagram svg").count() == 1
        assert page.locator(".mermaid-source-incomplete").count() == 1
        assert page.locator(".mermaid-render-error").count() == 2
        assert page.locator(".assistant-response a, .assistant-response script, .assistant-response foreignObject").count() == 0
        assert not external_requests

        page.locator("body").evaluate("(body) => body.dataset.theme = 'dark'")
        page.wait_for_timeout(500)
        assert page.locator(".mermaid-diagram svg").count() == 1
        browser.close()

    print("ASSISTANT_MERMAID_PLAYWRIGHT_OK")


if __name__ == "__main__":
    main()
