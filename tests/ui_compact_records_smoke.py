"""Check compact records at desktop, tablet, and narrow widths in both themes."""
# ruff: noqa: E402

import os
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright
try:
    from tests.ui_compact_record_support import assert_compact_record_table
except ModuleNotFoundError:
    from ui_compact_record_support import assert_compact_record_table

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "docs/ui-components/index.html"
APP_CATALOG_PATH = ROOT / "superharry/templates/ui_component_catalog.html"
STYLES_PATH = ROOT / "superharry/static/superharry/components.css"
AXE_PATH = Path(os.environ["UI_AXE_PATH"])
artifact_path = os.environ.get("PW_ARTIFACT_DIR")
temporary_directory = None if artifact_path else tempfile.TemporaryDirectory(
    prefix="superharry-compact-records-"
)
ARTIFACTS = Path(artifact_path or temporary_directory.name)
ARTIFACTS.mkdir(parents=True, exist_ok=True)

catalog = CATALOG_PATH.read_text(encoding="utf-8")
application_catalog = APP_CATALOG_PATH.read_text(encoding="utf-8")
start = catalog.index(
    '<section class="catalog-specimen" aria-labelledby="compact-records-heading">'
)
end = catalog.index(
    '<section class="catalog-specimen" id="new-chat-example"', start
)
specimen = catalog[start:end]
app_start = application_catalog.index(
    '<section class="catalog-specimen" aria-labelledby="compact-records-heading">'
)
app_end = application_catalog.index(
    '<section class="catalog-specimen" id="new-chat-example"', app_start
)
assert specimen == application_catalog[app_start:app_end], "catalog specimens are not aligned"
fixture = ARTIFACTS / "compact-records.html"
fixture.write_text(
    """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<link rel="stylesheet" href="{styles}"></head>
<body class="sh catalog"><a class="sh-skip" href="#content">Skip to examples</a>
<header class="catalog-header"><span>Compact records</span>
<fieldset class="catalog-theme"><legend>Appearance</legend>
<label><input class="sh-sr-only" type="radio" name="theme" value="light" checked>Light</label>
<label><input class="sh-sr-only" type="radio" name="theme" value="dark">Dark</label>
<label><input class="sh-sr-only" type="radio" name="theme" value="system">System</label>
</fieldset></header>
<main class="catalog-main" id="content"><div class="catalog-specimens">{specimen}</div></main>
</body></html>""".format(styles=STYLES_PATH.as_uri(), specimen=specimen),
    encoding="utf-8",
)

viewports = {
    "desktop": {"width": 1440, "height": 900},
    "tablet": {"width": 768, "height": 1024},
    "narrow": {"width": 375, "height": 812},
}

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    try:
        page = browser.new_page(viewport=viewports["desktop"])
        page.emulate_media(reduced_motion="reduce")
        page.goto(fixture.as_uri())
        page.add_script_tag(path=str(AXE_PATH))

        sample = page.locator(".catalog-specimen").filter(
            has=page.get_by_role("heading", name="Shared compact records")
        )
        assert sample.is_visible()
        table = sample.get_by_role("table")
        assert table.get_by_role("columnheader").all_text_contents() == [
            "Task", "Owner", "Status", "Actions"
        ]
        assert table.get_by_role("rowheader").get_attribute("data-label") == "Task"

        for theme in ("light", "dark"):
            page.get_by_text(theme.capitalize(), exact=True).click()
            expected_surface = (
                "rgb(255, 254, 250)" if theme == "light" else "rgb(34, 43, 48)"
            )
            assert sample.evaluate(
                "el => getComputedStyle(el).backgroundColor"
            ) == expected_surface
            for name, viewport in viewports.items():
                page.set_viewport_size(viewport)
                assert_compact_record_table(page, table, narrow=name != "desktop")
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                ), (theme, name, "page horizontal overflow")
                assert sample.evaluate(
                    "el => el.scrollWidth <= el.clientWidth"
                ), (theme, name, "specimen horizontal overflow")
                assert table.get_by_role("rowheader").is_visible()
                assert table.get_by_text("Jordan Lee", exact=True).is_visible()
                assert table.get_by_text("Completed", exact=True).is_visible()
                assert table.get_by_role("link", name="View details").is_visible()
                assert table.get_by_role("link", name="Download CSV").is_visible()
                assert table.locator("tbody th, tbody td").count() == 4
                assert page.evaluate(
                    "matchMedia('(prefers-reduced-motion: reduce)').matches"
                )
                motion_durations = table.get_by_role(
                    "link", name="View details"
                ).evaluate(
                    "el => [getComputedStyle(el).transitionDuration, "
                    "getComputedStyle(el).animationDuration].map(Number.parseFloat)"
                )
                assert all(duration <= 0.00001 for duration in motion_durations), (
                    theme, name, "reduced-motion durations", motion_durations
                )

                expected_display = "table" if name == "desktop" else "grid"
                assert table.evaluate(
                    "el => getComputedStyle(el).display"
                ) == expected_display
                if name == "desktop":
                    aligned_columns = table.evaluate(
                        "el => { const headers = [...el.querySelectorAll('thead th')]; "
                        "const cells = [...el.querySelectorAll('tbody th, tbody td')]; "
                        "return cells.map((cell, index) => "
                        "Math.abs(cell.getBoundingClientRect().left - headers[index].getBoundingClientRect().left)); }"
                    )
                    assert max(aligned_columns) <= 1, aligned_columns
                labels = table.locator("tbody th, tbody td").evaluate_all(
                    "cells => cells.map(cell => getComputedStyle(cell, '::before').content)"
                )
                if name != "desktop":
                    assert labels == ['"Task"', '"Owner"', '"Status"', '"Actions"'], labels

                page.screenshot(
                    path=str(ARTIFACTS / f"compact-records-{theme}-{name}.png"),
                    full_page=True,
                )

                if name in {"desktop", "narrow"}:
                    violations = page.evaluate(
                        "async () => (await axe.run(document.querySelector('.catalog-specimen'), "
                        "{runOnly: {type: 'tag', values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}}))"
                        ".violations.map(item => item.id)"
                    )
                    assert not violations, (theme, name, "axe violations", violations)

        page.goto(fixture.as_uri())
        page.keyboard.press("Tab")
        assert page.locator(".sh-skip").evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        )
        assert page.locator(".sh-skip").evaluate(
            "el => parseFloat(getComputedStyle(el).outlineWidth) >= 2"
        )
        page.keyboard.press("Tab")
        assert page.locator('.catalog-theme input[value="light"]').evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        )
        assert page.locator('.catalog-theme label:has(input[value="light"])').evaluate(
            "el => parseFloat(getComputedStyle(el).outlineWidth) >= 2"
        )
        focus_trace = []
        for _ in range(10):
            page.keyboard.press("Tab")
            focus_trace.append(
                page.evaluate(
                    "() => ({text: document.activeElement.innerText, tag: document.activeElement.tagName, "
                    "visible: document.activeElement.matches(':focus-visible')})"
                )
            )
            if page.get_by_role("link", name="View details").evaluate(
                "el => el === document.activeElement"
            ):
                break
        assert page.get_by_role("link", name="View details").evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        ), focus_trace
        page.keyboard.press("Tab")
        assert page.get_by_role("link", name="Download CSV").evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        ), focus_trace
        print(
            "PASS: compact records at desktop/tablet/narrow widths, light/dark themes, "
            "labels, actions, reduced motion, keyboard focus, overflow, and axe"
        )
    finally:
        browser.close()
        if temporary_directory:
            temporary_directory.cleanup()
