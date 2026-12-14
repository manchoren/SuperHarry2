"""Exercise issue 271 memory and schedule locales in a Docker browser."""

import os

from playwright.sync_api import sync_playwright


base = os.environ.get("ISSUE271_UI_BASE", "http://127.0.0.1:18766")

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH")
    if not browser_path:
        browser_path = playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    page = browser.new_page(viewport={"width": 1440, "height": 900})

    page.goto(f"{base}/login/")
    page.get_by_label("Username").fill("issue271-ui")
    page.get_by_label("Password").fill("synthetic-271-password")
    page.get_by_role("button", name="Sign in").click()
    page.wait_for_url(f"{base}/")

    page.goto(f"{base}/memories/")
    assert page.get_by_role("heading", name="Memorias guardadas").is_visible()
    assert page.get_by_text("Memoria sintética preservada: café & exacta", exact=True).is_visible()

    page.goto(f"{base}/memories/1/")
    assert page.get_by_role("heading", name="Memoria guardada").is_visible()
    assert page.get_by_text("Memoria sintética preservada: café & exacta", exact=True).is_visible()

    page.goto(f"{base}/schedules/")
    assert page.get_by_role("heading", name="Tareas programadas").is_visible()
    assert page.get_by_text("No se ejecutó a tiempo", exact=True).is_visible()

    page.goto(f"{base}/schedules/1/")
    assert page.get_by_text("Detalles de la tarea", exact=True).is_visible()
    assert page.get_by_text("Instrucción sintética original: café & exacta.", exact=True).is_visible()
    assert page.get_by_text("No se ejecutó a tiempo", exact=True).is_visible()

    page.locator("[data-interface-language] summary").click()
    page.locator('[data-interface-language-choice="en"]').click()
    page.wait_for_load_state("networkidle")
    assert page.evaluate("document.documentElement.lang") == "en"
    assert page.get_by_text("Task details", exact=True).is_visible()

    page.goto(f"{base}/memories/")
    assert page.get_by_role("heading", name="Saved memories").is_visible()
    assert page.get_by_text("Memoria sintética preservada: café & exacta", exact=True).is_visible()

    browser.close()
    print("Issue 271 Docker/Playwright en/es smoke passed")
