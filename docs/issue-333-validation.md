# Issue #333 Mermaid download validation

## Browser evidence

Command:

```powershell
$browser=(python -c "from playwright.sync_api import sync_playwright; p=sync_playwright().start(); print(p.chromium.executable_path); p.stop()" | Select-Object -First 1)
$env:UI_BROWSER_PATH=$browser
$env:UI_CHAT_ONLY="1"
$env:PYTHONPATH="C:\SuperHarry2-worktrees\issue-333"
python tests/ui_browser_smoke.py
```

Result: passed with `PASS: Mermaid SVG and PNG downloads, themes, reopen, inert exports, and external-request checks`.

The controlled Chromium smoke downloaded and reopened SVG and PNG files in light and dark themes. It verified rendered text, valid PNG payloads, inert SVG payloads, and no external page requests.
It reopens the downloaded files directly when Chromium permits file URLs and falls back to validated in-memory content.
SVG exports remove executable elements, event handlers, external links, external resource attributes and external presentation URLs. Diagram source and export limits protect the browser from oversized or excessively complex renders.
CSS escape sequences in imports, resource URLs and presentation attributes are decoded before rejection. HTML Mermaid labels are converted to inert SVG text so labels remain present in SVG and PNG exports.
Reopened SVG pages are checked for the diagram labels and active-content markers. Reopened PNG pages are checked for image labels, natural dimensions, nonblank pixels and multiple rendered colors, with external requests collected across the browser context.

## Red-green evidence

- Red: before implementation, `tests/ui_browser_smoke.py` failed on `assert page.locator(".mermaid-diagram").count() == 1`.
- Green: the same Mermaid smoke passed after adding the local Mermaid runtime and safe download controls.
