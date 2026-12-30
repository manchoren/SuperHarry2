import os
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
BROWSER = os.environ["UI_BROWSER_PATH"]


with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=BROWSER, headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="light")
    page = context.new_page()
    page.set_content(
        """
        <html><head><style>
          :root { --bg:#fff; --surface:#fff; --text:#111; --muted:#555; --line:#ccc; --accent:#315e79; --accent-hover:#24475e; --focus:#236d9a; --shadow:0 12px 36px #0002; }
          :root[data-theme="dark"] { --bg:#181e22; --surface:#222b30; --text:#edf1ef; --muted:#b7c2c6; --line:#455158; }
        </style></head><body>
          <main id="messages">
            <div class="mermaid-diagram" data-mermaid-source="flowchart LR&#10;A[First] --> B[Second]">
              <svg viewBox="0 0 160 80" role="img" aria-label="First diagram"><rect width="160" height="80" fill="#315e79"/></svg>
            </div>
            <div class="mermaid-diagram" data-mermaid-source="sequenceDiagram&#10;Alice->>Bob: Hello">
              <svg viewBox="0 0 160 80" role="img" aria-label="Second diagram"><circle cx="80" cy="40" r="30" fill="#315e79"/></svg>
            </div>
          </main>
        </body></html>
        """
    )
    page.add_style_tag(path=str(ROOT / "superharry/static/superharry/chat.css"))
    page.add_script_tag(path=str(ROOT / "superharry/static/superharry/mermaid-viewer.js"))
    page.evaluate("window.MermaidDiagramViewer.setup(document)")

    diagrams = page.locator(".mermaid-diagram")
    assert diagrams.count() == 2
    assert diagrams.nth(0).get_attribute("data-viewer-ready") == "true"
    assert diagrams.nth(1).get_attribute("data-viewer-ready") == "true"

    first_opener = diagrams.nth(0).get_by_role("button", name="Expand diagram")
    first_opener.click()
    dialog = page.get_by_role("dialog", name="Diagram viewer")
    assert dialog.is_visible()
    viewport = dialog.locator(".mermaid-viewer-viewport")
    viewport.focus()
    viewport.press("+")
    viewport.press("ArrowRight")
    viewport.press("0")
    assert "scale(1)" in viewport.locator(".mermaid-viewer-content").evaluate("element => element.style.transform")

    dialog.get_by_role("button", name="Zoom in").click()
    dialog.get_by_role("button", name="Zoom out").click()
    dialog.get_by_role("button", name="Reset view").click()
    dialog.get_by_role("button", name="Show source").click()
    source = dialog.locator("textarea")
    assert source.input_value() == "flowchart LR\nA[First] --> B[Second]"
    page.evaluate(
        """
        () => {
          Object.defineProperty(navigator, "clipboard", {
            configurable: true,
            value: { writeText: () => Promise.reject(new Error("denied")) }
          });
          document.execCommand = () => false;
        }
        """
    )
    dialog.get_by_role("button", name="Copy source").click()
    assert dialog.get_by_text("Copy failed").is_visible()

    page.evaluate("() => { document.execCommand = () => true; }")
    dialog.get_by_role("button", name="Copy source").click()
    assert dialog.get_by_text("Source copied").is_visible()

    dialog.get_by_role("button", name="Close viewer").click()
    assert not dialog.is_visible()
    assert first_opener.evaluate("(element) => document.activeElement === element")

    second_opener = diagrams.nth(1).get_by_role("button", name="Expand diagram")
    second_opener.click()
    assert page.get_by_role("dialog", name="Diagram viewer").is_visible()
    page.keyboard.press("Escape")
    assert not page.locator("dialog").is_visible()
    assert second_opener.evaluate("(element) => document.activeElement === element")

    page.set_viewport_size({"width": 375, "height": 812})
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    first_opener.click()
    dialog = page.get_by_role("dialog", name="Diagram viewer")
    assert dialog.is_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches") is False
    dialog.get_by_role("button", name="Close viewer").click()

    browser.close()
