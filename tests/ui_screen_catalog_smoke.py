"""Browser checks for the synthetic screen catalog at responsive sizes."""
import os
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright

from tests.ui_compact_record_support import assert_compact_record_table

ROOT = Path(__file__).resolve().parents[1]
CATALOG = ROOT / "docs/ui-components/index.html"
TEMPLATE = ROOT / "superharry/templates/ui_component_catalog.html"
AXE = Path(os.environ["UI_AXE_PATH"])
catalog_html = CATALOG.read_text(encoding="utf-8")
template_html = TEMPLATE.read_text(encoding="utf-8")
expected_template = "{% load static %}\n" + catalog_html.replace(
    'href="components.css"', 'href="{% static \'superharry/components.css\' %}"'
)
assert template_html == expected_template, "docs and application catalog drifted"

viewports = {
    "desktop": {"width": 1440, "height": 1000},
    "tablet": {"width": 768, "height": 1024},
    "narrow": {"width": 375, "height": 812},
}
families = (
    "chat", "inputs-files", "schedules", "memories", "skills", "csv",
    "settings", "settings-accounts", "access", "accounts", "components",
)

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    try:
        page = browser.new_page(viewport=viewports["desktop"])
        page.emulate_media(reduced_motion="reduce", color_scheme="light")
        page.goto(CATALOG.as_uri())
        page.add_script_tag(path=str(AXE))
        for family in families:
            assert page.locator(f"#{family}").is_visible(), family
        assert page.get_by_text("Memory is on by default", exact=False).is_visible()
        assert page.locator(".sh-composer input[type=checkbox]").is_checked()
        assert page.get_by_text("/Summarize", exact=True).is_visible()
        page.locator(".sh-composer .sh-disclosure").nth(2).locator("summary").click()
        assert page.locator("#example-model-search").is_visible()
        assert page.locator(".sh-model-picker-list").first.is_visible()
        assert page.get_by_text("No models found", exact=True).count() == 1
        assert page.locator("#example-reasoning").is_visible()
        assert page.locator("#settings-profile").get_by_role(
            "heading", name="Password"
        ).count() == 1
        profile_box = page.locator("#settings-profile").get_by_role("heading", name="Profile").bounding_box()
        password_box = page.locator("#settings-profile").get_by_role("heading", name="Password").bounding_box()
        assert profile_box and password_box and password_box["x"] > profile_box["x"]
        assert page.locator("#settings-models").count() == 1
        assert page.get_by_text("Models · administrator only", exact=True).count() == 1
        page.locator("#file-detail").click()
        assert page.get_by_text("File access audit", exact=True).is_visible()
        assert page.get_by_text("Jordan Lee downloaded inventory-summary.pdf", exact=False).is_visible()
        page.locator("#deletion-review summary").click()
        assert page.get_by_text("This file will be removed from this account.", exact=True).is_visible()
        page.get_by_text("Existing conversation · memory", exact=True).click()
        assert page.get_by_text("Memory: On · This setting cannot be changed", exact=False).is_visible()
        assert page.get_by_text("Memory: Off", exact=True).count() == 0
        assert page.get_by_text("Start with memory unchecked", exact=False).count() == 0
        screenshot_dir = Path(tempfile.gettempdir()) / "superharry-ui-screen-catalog"
        screenshot_dir.mkdir(parents=True, exist_ok=True)

        for theme in ("light", "dark"):
            page.get_by_text(theme.capitalize(), exact=True).click()
            for viewport_name, viewport in viewports.items():
                page.set_viewport_size(viewport)
                profile_box = page.locator("#settings-profile").get_by_role("heading", name="Profile").bounding_box()
                password_box = page.locator("#settings-profile").get_by_role("heading", name="Password").bounding_box()
                if viewport_name == "desktop":
                    assert profile_box and password_box and password_box["x"] > profile_box["x"]
                else:
                    assert profile_box and password_box and password_box["y"] > profile_box["y"]
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (theme, viewport_name, "overflow")
                assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
                for table in page.locator("table.sh-compact-records").all():
                    assert_compact_record_table(page, table, narrow=viewport_name != "desktop")
                violations = page.evaluate(
                    "async () => (await axe.run(document, {runOnly: {type: 'tag', values: "
                    "['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa']}})).violations.map(v => v.id)"
                )
                assert not violations, (theme, viewport_name, "axe", violations)
                page.screenshot(path=str(screenshot_dir / f"ui-catalog-{theme}-{viewport_name}.png"), full_page=True)

        page.set_viewport_size(viewports["desktop"])
        page.goto(CATALOG.as_uri())
        page.keyboard.press("Tab")
        assert page.locator(".sh-skip").evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        )
        page.keyboard.press("Tab")
        assert page.locator(".catalog-brand").evaluate(
            "el => el === document.activeElement && el.matches(':focus-visible')"
        )
        print("PASS: screen specimens, catalog parity, responsive compact records, themes, reduced motion, focus, overflow, and axe")
    finally:
        browser.close()
