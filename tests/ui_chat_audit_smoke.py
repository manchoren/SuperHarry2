"""Browser smoke for Chat audit against a disposable synthetic Django instance."""

import os
from datetime import datetime
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright


BASE_URL = os.environ.get("CHAT_AUDIT_BASE_URL", "http://127.0.0.1:8001").rstrip("/")
USERNAME = os.environ["CHAT_AUDIT_USERNAME"]
PASSWORD = os.environ["CHAT_AUDIT_PASSWORD"]
VIEWPORTS = ({"width": 1440, "height": 900}, {"width": 375, "height": 812})


def sign_in(browser, username):
    page = browser.new_page(viewport=VIEWPORTS[0], reduced_motion="reduce")
    page.goto(f"{BASE_URL}/login/")
    page.get_by_label("Username:").fill(username)
    page.get_by_label("Password:").fill(PASSWORD)
    page.get_by_role("button", name="Sign in").click()
    expect(page).to_have_url(f"{BASE_URL}/")
    return page


def audit_rows(page):
    return page.get_by_role("region", name="Chat audit records").locator("tbody tr").filter(
        has=page.get_by_role("link")
    )


def open_filters(page):
    summary = page.locator("summary").filter(has_text="Active filters:")
    expect(summary).to_be_visible()
    expect(summary).to_have_accessible_name("Filters")
    expect(page.get_by_label("Model", exact=True)).to_be_hidden()
    summary.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(summary).to_be_focused()
    page.keyboard.press("Enter")
    expect(page.get_by_label("Model", exact=True)).to_be_visible()


def check_defaults(page, owner_value, owner_label):
    expect(page.get_by_role("heading", name="Chat audit", exact=True)).to_be_visible()
    summary = page.get_by_text("Active filters:", exact=False)
    expect(summary).to_be_visible()
    expect(summary).to_contain_text(f"Owner: {owner_label}")
    open_filters(page)
    expect(page.get_by_label("Owner")).to_have_value(owner_value)
    start = page.get_by_label("From").input_value()
    assert start
    expect(page.get_by_label("To")).to_have_value(start)
    expect(summary).to_contain_text(f"Dates: {start} to {start}")
    return start


def apply_filters(page):
    page.get_by_role("button", name="Apply filters").click()


def check_layout(page, heading):
    for theme, value in (("light", "0"), ("dark", "2")):
        page.locator("[data-theme-select]").evaluate(
            "(element, value) => { element.value = value; "
            "element.dispatchEvent(new Event('input', {bubbles: true})); }",
            value,
        )
        expect(page.locator("html")).to_have_attribute("data-theme", theme)
        for viewport in VIEWPORTS:
            page.set_viewport_size(viewport)
            # Chromium can report the old table layout until the resized viewport is painted.
            page.evaluate("() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))")
            expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible()
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
                theme, viewport, heading, "horizontal overflow",
            )
            assert page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")


def check_superuser(page):
    page.get_by_role("link", name="Chat audit", exact=True).click()
    today = check_defaults(page, "self", "My own records")
    rows = audit_rows(page)
    expect(rows).to_have_count(1)
    own_row = rows.filter(has_text="smoke/superuser")
    expect(own_row).to_have_count(1)
    detail_path = own_row.get_by_role("link").get_attribute("href")

    page.get_by_label("Owner").select_option("")
    apply_filters(page)
    expect(rows.filter(has_text="smoke/delegate")).to_be_visible()
    expect(rows.filter(has_text="smoke/regular")).to_have_count(23)
    open_filters(page)
    delegate_username = f"{USERNAME}-delegate"
    page.get_by_label("Owner").select_option(label=delegate_username)
    apply_filters(page)
    expect(page.get_by_text("Active filters:", exact=False)).to_contain_text(
        f"Owner: {delegate_username}"
    )
    expect(rows).to_have_count(1)
    expect(rows.filter(has_text="smoke/delegate")).to_be_visible()
    open_filters(page)
    page.get_by_role("link", name="Reset filters").click()
    assert check_defaults(page, "self", "My own records") == today
    expect(rows).to_have_count(1)
    expect(own_row).to_be_visible()
    return detail_path, today


def check_delegate(page, privileged_path, today):
    page.get_by_role("link", name="Chat audit", exact=True).click()
    assert check_defaults(page, "authorized", "My own and regular records") == today
    rows = audit_rows(page)
    expect(rows).to_have_count(25)
    expect(rows.first).to_contain_text("smoke/delegate")
    expect(rows.filter(has_text="smoke/superuser")).to_have_count(0)
    expect(rows.filter(has_text="smoke/older")).to_have_count(0)
    timestamps = [
        datetime.fromisoformat(value)
        for value in rows.locator("time").evaluate_all("(nodes) => nodes.map(node => node.dateTime)")
    ]
    assert timestamps == sorted(timestamps, reverse=True)
    assert all(timestamp.date().isoformat() == today for timestamp in timestamps)
    own_link = rows.first.get_by_role("link")
    own_path = own_link.get_attribute("href")
    own_id = own_link.inner_text()

    for label in ("From", "To"):
        page.get_by_label(label).fill("")
    page.get_by_label("Owner").select_option("")
    page.get_by_label("Model", exact=True).fill("smoke/regular")
    apply_filters(page)
    next_link = page.get_by_role("link", name="Next", exact=True)
    filters = parse_qs(urlparse(next_link.get_attribute("href")).query, keep_blank_values=True)
    assert {key: filters[key] for key in ("owner", "from", "to", "model")} == {
        "owner": [""], "from": [""], "to": [""], "model": ["smoke/regular"],
    }
    next_link.click()
    expect(page.get_by_text("Page 2 of 2")).to_be_visible()
    expect(rows).to_have_count(2)
    expect(page.get_by_role("link", name="Previous", exact=True)).to_be_visible()
    open_filters(page)
    for label in ("Owner", "From", "To"):
        expect(page.get_by_label(label)).to_have_value("")
    expect(page.get_by_label("Model", exact=True)).to_have_value("smoke/regular")

    page.get_by_label("Model", exact=True).fill("smoke/older")
    apply_filters(page)
    expect(rows).to_have_count(1)
    older_link = rows.first.get_by_role("link")
    older_id = older_link.inner_text()
    older_path = older_link.get_attribute("href")
    open_filters(page)
    page.get_by_label("Diagnostic ID").fill(older_id)
    page.get_by_label("Model", exact=True).fill("smoke/delegate")
    apply_filters(page)
    expect(page.get_by_text("No Chat audit records match these filters.")).to_be_visible()
    expect(page.get_by_text("Active filters:", exact=False)).to_contain_text(older_id)
    check_layout(page, "Chat audit")
    open_filters(page)
    expect(page.get_by_label("Diagnostic ID")).to_have_value(older_id)
    expect(page.get_by_label("Model", exact=True)).to_have_value("smoke/delegate")
    page.get_by_label("Model", exact=True).fill("")
    apply_filters(page)
    expect(rows).to_have_count(1)
    expect(rows.first.get_by_role("link", name=older_id, exact=True)).to_be_visible()

    open_filters(page)
    page.get_by_label("Diagnostic ID").fill(own_id)
    apply_filters(page)
    expect(rows).to_have_count(1)
    expect(rows.first.get_by_role("link", name=own_id, exact=True)).to_be_visible()

    open_filters(page)
    page.get_by_label("Diagnostic ID").fill(privileged_path.rstrip("/").rsplit("/", 1)[-1])
    apply_filters(page)
    expect(page.get_by_text("No Chat audit records match these filters.")).to_be_visible()
    open_filters(page)
    page.get_by_role("link", name="Reset filters").click()
    assert check_defaults(page, "authorized", "My own and regular records") == today
    expect(rows).to_have_count(25)
    expect(rows.first).to_contain_text("smoke/delegate")
    check_layout(page, "Chat audit")
    assert page.goto(f"{BASE_URL}{privileged_path}").status == 404
    assert page.goto(f"{BASE_URL}{older_path}").ok
    expect(page.get_by_text("Sanitized processing metadata only.")).to_be_visible()

    assert page.goto(f"{BASE_URL}{own_path}").ok
    expect(page.get_by_text("Sanitized processing metadata only.")).to_be_visible()
    check_layout(page, "Chat audit detail")
    return own_path


with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    try:
        superuser = sign_in(browser, USERNAME)
        privileged_path, today = check_superuser(superuser)

        delegate = sign_in(browser, f"{USERNAME}-delegate")
        own_path = check_delegate(delegate, privileged_path, today)
        assert superuser.goto(f"{BASE_URL}{own_path}").ok

        regular = sign_in(browser, f"{USERNAME}-regular")
        expect(regular.get_by_role("link", name="Chat audit", exact=True)).to_have_count(0)
        assert regular.goto(f"{BASE_URL}/chat/audit/").status == 403
        assert regular.goto(f"{BASE_URL}{own_path}").status == 403

        print(
            "PASS: Chat audit role defaults and access, filter summary and keyboard disclosure, "
            "pagination, empty state, exact lookup, reset, and responsive list and detail views"
        )
    finally:
        browser.close()
