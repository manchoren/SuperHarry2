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
    'href="../../superharry/static/superharry/components.css"',
    'href="{% static \'superharry/components.css\' %}"',
).replace(
    'href="../../superharry/static/superharry/file-history.css"',
    'href="{% static \'superharry/file-history.css\' %}"',
).replace(
    'href="../../superharry/static/superharry/vendor/fontawesome-icons.svg#puzzle-piece"',
    'href="{% static \'superharry/vendor/fontawesome-icons.svg\' %}#puzzle-piece"',
).replace(
    'href="../../superharry/static/superharry/vendor/fontawesome-icons.svg#brain"',
    'href="{% static \'superharry/vendor/fontawesome-icons.svg\' %}#brain"',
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
        regular_history = page.locator("#file-history-regular")
        assert regular_history.get_by_role("heading", name="File history · regular user").is_visible()
        assert regular_history.get_by_role("group", name="Filter and audit").count() == 0
        assert regular_history.get_by_role("heading", name="Period-based deletion").is_visible()
        assert regular_history.get_by_role("table").is_visible()
        assert regular_history.get_by_role("link", name="Details").first.is_visible()
        assert regular_history.get_by_role("link", name="Download").first.is_visible()
        assert regular_history.get_by_role("link", name="Delete").first.is_visible()
        admin_history = page.locator("#file-history-admin")
        assert admin_history.get_by_role("heading", name="File history · administrator").is_visible()
        assert admin_history.get_by_role("group", name="Filter and audit").is_visible()
        assert admin_history.get_by_label("Filter files by user").is_visible()
        assert admin_history.get_by_role("link", name="Administrative access audit").is_visible()
        assert admin_history.get_by_role("heading", name="Period-based deletion").is_visible()
        assert admin_history.get_by_role("button", name="Review deletion").is_disabled()
        assert regular_history.get_by_text("Date unavailable", exact=True).is_visible()
        assert regular_history.get_by_text(
            "Some older files have no recorded date and are included only when deleting all time.",
            exact=False,
        ).is_visible()
        assert regular_history.get_by_text("Page 1 of 3", exact=True).is_visible()
        assert regular_history.get_by_role("navigation", name="File history pages").get_by_role(
            "button", name="Next"
        ).is_visible()
        empty_state = page.locator("#file-history-empty-state")
        assert empty_state.get_by_role("cell", name="No files found.").is_visible()
        assert empty_state.get_by_role("navigation", name="File history pages").count() == 0
        detail_summary = page.locator("#file-history-detail summary")
        detail_summary.focus()
        page.keyboard.press("Enter")
        assert page.get_by_role("heading", name="Generated PDF · 2 pages").is_visible()
        audit_summary = page.locator("#file-history-audit summary")
        audit_summary.focus()
        page.keyboard.press("Enter")
        assert page.get_by_role("heading", name="File access audit").is_visible()
        assert page.get_by_text(
            "Casey Admin downloaded inventory-summary-final-v7-for-quarterly-handoff.pdf",
            exact=False,
        ).is_visible()
        page.locator("#file-history-delete-review summary").click()
        assert page.get_by_role("heading", name="Review 3 files for deletion").is_visible()
        assert page.get_by_text(
            "inventory-summary-final-v7-for-quarterly-handoff_ver2.pdf (generated group)",
            exact=True,
        ).is_visible()
        page.locator("#file-history-delete-confirmation summary").click()
        assert page.get_by_role("heading", name="Delete 3 files?").is_visible()
        assert page.get_by_role("button", name="Confirm deletion").is_visible()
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
                admin_filter_box = admin_history.locator(".file-history-toolbar-group").bounding_box()
                admin_delete_box = admin_history.locator(".file-history-delete-group").bounding_box()
                assert admin_filter_box and admin_delete_box
                if viewport_name == "desktop":
                    assert admin_delete_box["x"] > admin_filter_box["x"]
                else:
                    assert admin_delete_box["y"] > admin_filter_box["y"]
                destructive_border = admin_history.locator(".file-history-delete-group").evaluate(
                    "element => getComputedStyle(element).borderTopColor"
                )
                filter_border = admin_history.locator(".file-history-toolbar-group").evaluate(
                    "element => getComputedStyle(element).borderTopColor"
                )
                assert destructive_border != filter_border
                assert regular_history.get_by_text(
                    "inventory-summary-final-v7-for-quarterly-handoff.pdf", exact=True
                ).is_visible()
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
        print(
            "PASS: screen specimens, explicit File history states, catalog parity, "
            "responsive compact records, themes, keyboard focus, reduced motion, "
            "overflow, and axe"
        )
    finally:
        browser.close()
