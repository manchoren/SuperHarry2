"""Browser smoke for Chat audit against an isolated synthetic Django instance."""

import os

from playwright.sync_api import sync_playwright


BASE_URL = os.environ.get("CHAT_AUDIT_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
USERNAME = os.environ["CHAT_AUDIT_USERNAME"]
PASSWORD = os.environ["CHAT_AUDIT_PASSWORD"]
VIEWPORTS = ({"width": 1440, "height": 900}, {"width": 375, "height": 812})


with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    try:
        page = browser.new_page(viewport=VIEWPORTS[0], reduced_motion="reduce")
        page.goto(f"{BASE_URL}/login/")
        page.get_by_label("Username:").fill(USERNAME)
        page.get_by_label("Password:").fill(PASSWORD)
        page.get_by_role("button", name="Sign in").click()

        page.goto(f"{BASE_URL}/chat/audit/")
        assert page.get_by_role("heading", name="Chat audit").is_visible()
        assert page.locator("tbody a").count() == 25
        assert page.get_by_role("link", name="Next").is_visible()
        first_diagnostic = page.locator("tbody a").first.inner_text()
        page.get_by_role("link", name="Next").click()
        assert page.get_by_text("Page 2 of 2").is_visible()
        assert page.get_by_role("link", name="Previous").is_visible()

        page.get_by_label("Model").fill("no-such-model")
        page.get_by_role("button", name="Apply filters").click()
        assert page.get_by_text("No Chat audit records match these filters.").is_visible()
        assert page.get_by_label("Model").input_value() == "no-such-model"
        page.get_by_role("link", name="Reset filters").click()
        page.get_by_role("link", name=first_diagnostic).click()
        assert page.get_by_text("Sanitized processing metadata only.").is_visible()

        for theme, value in (("light", "0"), ("dark", "2")):
            page.locator("[data-theme-select]").evaluate(
                "(element, value) => { element.value = value; "
                "element.dispatchEvent(new Event('input', {bubbles: true})); }",
                value,
            )
            assert page.locator("html").get_attribute("data-theme") == theme
            for viewport in VIEWPORTS:
                page.set_viewport_size(viewport)
                assert page.get_by_role("heading", name="Chat audit detail").is_visible()
                assert page.evaluate(
                    "document.documentElement.scrollWidth <= window.innerWidth"
                ), (theme, viewport, "horizontal overflow")
                assert page.evaluate(
                    "matchMedia('(prefers-reduced-motion: reduce)').matches"
                )

        page.goto(f"{BASE_URL}/chat/audit/?model=no-such-model")
        page.keyboard.press("Tab")
        assert page.locator(":focus-visible").count() == 1
        assert page.get_by_label("Model").is_visible()
        print(
            "PASS: Chat audit list, pagination, filters, empty state, detail, "
            "desktop/narrow layouts, themes, keyboard focus, and reduced motion"
        )
    finally:
        browser.close()
