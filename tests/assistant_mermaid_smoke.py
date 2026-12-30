from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
MERMAID = ROOT / "superharry" / "static" / "superharry" / "vendor" / "mermaid.min.js"
CHAT = ROOT / "superharry" / "static" / "superharry" / "chat.js"


def main():
    completed = "```mermaid\nflowchart TD\n A[Start] --> B[Done]\n```"
    sequence = "```mermaid\nsequenceDiagram\n Alice->>Bob: Hello\n Bob-->>Alice: Hi\n```"
    class_diagram = "```mermaid\nclassDiagram\n Animal <|-- Duck\n Animal : +int age\n```"
    state_diagram = "```mermaid\nstateDiagram-v2\n [*] --> Ready\n Ready --> Done\n```"
    er_diagram = "```mermaid\nerDiagram\n CUSTOMER ||--o{ ORDER : places\n```"
    gantt = "```mermaid\ngantt\n title Work\n section Sprint\n Task :a1, 2026-01-01, 1d\n```"
    pie = "```mermaid\npie title Traffic\n \"Web\" : 60\n \"Mobile\" : 40\n```"
    gitgraph = "```mermaid\ngitGraph\n commit\n commit\n```"
    incomplete = "```mermaid\nsequenceDiagram\n A->>B: Stream"
    unsafe = "```mermaid\nflowchart TD\n A[https://unsafe.example] --> B\n click A call unsafe\n```"
    oversized = "```mermaid\nflowchart TD\n" + (" A --> B\n" * 1000) + "```"
    representatives = [completed, sequence, class_diagram, state_diagram, er_diagram, gantt, pie, gitgraph]
    html = f"""
    <html><body data-theme="light">
      <form id="composer"><input id="message"><button class="sh-send">Send</button></form>
      <div id="messages">
        {''.join(f'<article><div class="assistant-response" data-assistant-source>{source}</div></article>' for source in representatives)}
        <article><div class="assistant-response" data-assistant-source>{incomplete}</div></article>
        <article><div class="assistant-response" data-assistant-source>{unsafe}</div></article>
        <article><div class="assistant-response" data-assistant-source>{oversized}</div></article>
        <article><div class="assistant-response" data-assistant-source></div></article>
      </div>
    </body></html>
    """

    mermaid_js = MERMAID.read_bytes()
    chat_js = CHAT.read_bytes()

    class SmokeHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/":
                body = html.encode("utf-8")
                content_type = "text/html"
            elif self.path == "/mermaid.min.js":
                body = mermaid_js
                content_type = "application/javascript"
            elif self.path == "/chat.js":
                body = chat_js
                content_type = "application/javascript"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), SmokeHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        page = browser.new_page()
        page.on("pageerror", lambda error: print("PAGE_ERROR", error))
        external_requests = []
        page.on(
            "request",
            lambda request: external_requests.append(request.url)
            if request.url.startswith("http") and "127.0.0.1" not in request.url
            else None,
        )
        page.goto(f"http://127.0.0.1:{server.server_port}/", wait_until="networkidle")
        page.add_script_tag(url=f"http://127.0.0.1:{server.server_port}/mermaid.min.js")
        page.add_script_tag(url=f"http://127.0.0.1:{server.server_port}/chat.js")
        page.evaluate("""async () => {
          document.querySelectorAll("[data-assistant-source]").forEach((container) => {
            void renderMermaidBlocks(container, container.textContent);
          });
          const article = document.querySelectorAll("#messages article")[11];
          const output = article.querySelector("[data-assistant-source]");
          const encoder = new TextEncoder();
          const events = [
            {text: "Before tool.\\n"},
            {text: "```mermaid\\nflowchart TD\\n A[Start]"},
            {activity: {kind: "tool", label: "Search", state: "complete"}},
            {text: " --> B[Done]\\n```"},
            {text: " After tool."},
            {done: true},
          ];
          const stream = new ReadableStream({
            start(controller) {
              for (const event of events) controller.enqueue(encoder.encode(JSON.stringify(event) + "\\n"));
              controller.close();
            }
          });
          await readReply(stream, output);
        }""")
        page.wait_for_timeout(1500)

        assert page.locator(".mermaid-diagram svg").count() >= 9
        assert page.locator(".mermaid-source-incomplete").count() >= 1
        assert page.locator(".mermaid-render-error").count() == 2
        assert page.locator(".assistant-response a, .assistant-response script, .assistant-response foreignObject").count() == 0
        streamed_article = page.locator("#messages article").nth(11)
        assert streamed_article.inner_text().count("Before tool.") == 1
        assert streamed_article.inner_text().count("After tool.") == 1
        assert streamed_article.locator(".mermaid-block[data-mermaid-source]").evaluate_all(
            """elements => elements.filter(element =>
              element.dataset.mermaidSource === "flowchart TD\\n A[Start] --> B[Done]"
            ).length"""
        ) == 1
        assert not external_requests

        page.locator("body").evaluate("(body) => body.dataset.theme = 'dark'")
        page.wait_for_timeout(500)
        assert page.locator(".mermaid-diagram svg").count() >= 9

        page.reload(wait_until="networkidle")
        page.add_script_tag(url=f"http://127.0.0.1:{server.server_port}/mermaid.min.js")
        page.add_script_tag(url=f"http://127.0.0.1:{server.server_port}/chat.js")
        page.evaluate("""() => {
          document.querySelectorAll("[data-assistant-source]").forEach((container) => {
            void renderMermaidBlocks(container, container.textContent);
          });
        }""")
        page.wait_for_timeout(1500)
        assert page.locator(".mermaid-diagram svg").count() >= 8
        browser.close()

    server.shutdown()
    server.server_close()
    print("ASSISTANT_MERMAID_PLAYWRIGHT_OK")


if __name__ == "__main__":
    main()
