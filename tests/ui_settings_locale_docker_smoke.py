"""Docker Compose Settings locale smoke for English and es-419."""
import os
from pathlib import Path

from playwright.sync_api import sync_playwright


base = os.environ["SETTINGS_SMOKE_BASE_URL"]
browser_path = os.environ["UI_BROWSER_PATH"]

with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    page = browser.new_page(viewport={"width": 1280, "height": 900})
    page.goto(base + "/login/")
    page.get_by_label("Username:").fill("settings-docker-admin")
    page.get_by_label("Password:").fill("synthetic-password-32")
    page.get_by_role("button", name="Sign in").click()
    page.get_by_role("link", name="Profile settings").click()

    # English success and validation/error states.
    page.locator("#id_old_password").fill("wrong-password")
    page.locator("#id_new_password1").fill("english-synthetic-password-68")
    page.locator("#id_new_password2").fill("english-synthetic-password-68")
    page.get_by_role("button", name="Change password").click()
    assert page.get_by_role("alert").is_visible()
    page.locator("#id_old_password").fill("synthetic-password-32")
    page.locator("#id_new_password1").fill("english-synthetic-password-68")
    page.locator("#id_new_password2").fill("english-synthetic-password-68")
    page.get_by_role("button", name="Change password").click()
    page.get_by_text("Password updated.", exact=True).wait_for()

    page.get_by_role("tab", name="Workspaces").click()
    page.locator("[data-workspace-quota-form]").evaluate(
        "(form) => { form.querySelector('[name=workspace_conversation_bytes]').value = '-1'; form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true})); }"
    )
    page.locator("[data-workspace-quota-feedback]").wait_for()
    page.get_by_label("Conversation byte limit").fill("1048576")
    page.get_by_label("Conversation file limit").fill("100")
    page.get_by_label("Account byte limit").fill("10485760")
    page.get_by_label("Account file limit").fill("1000")
    page.get_by_role("button", name="Save workspace limits").click()
    page.get_by_text("Workspace limits updated.", exact=True).wait_for()

    page.get_by_role("tab", name="Models").click()
    search = page.get_by_label("Search models")
    search.fill("missing")
    assert page.get_by_text("No models found.", exact=True).is_visible()
    page.get_by_role("button", name="Clear search").click()

    # Spanish success and validation/error states.
    page.get_by_role("tab", name="Profile").click()
    page.locator("#id_interface_language").select_option("es-419")
    page.get_by_role("button", name="Save profile").click()
    page.reload()
    assert page.get_by_role("heading", name="Perfil", exact=True).is_visible()

    page.locator("#id_old_password").fill("wrong-password")
    page.locator("#id_new_password1").fill("spanish-synthetic-password-68")
    page.locator("#id_new_password2").fill("spanish-synthetic-password-68")
    page.get_by_role("button", name="Cambiar contraseña").click()
    assert page.get_by_role("alert").is_visible()
    page.locator("#id_old_password").fill("english-synthetic-password-68")
    page.locator("#id_new_password1").fill("Fresh-Docker-Spanish-932-Zulu!")
    page.locator("#id_new_password2").fill("Fresh-Docker-Spanish-932-Zulu!")
    page.get_by_role("button", name="Cambiar contraseña").click()
    page.get_by_text("Contraseña actualizada.", exact=True).wait_for()

    page.get_by_role("tab", name="Espacios de trabajo").click()
    page.locator("[data-workspace-quota-form]").evaluate(
        "(form) => { form.querySelector('[name=workspace_conversation_bytes]').value = '-1'; form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true})); }"
    )
    page.locator("[data-workspace-quota-feedback]").wait_for()
    page.get_by_label("Conversation byte limit").fill("2097152")
    page.get_by_label("Conversation file limit").fill("200")
    page.get_by_label("Account byte limit").fill("20971520")
    page.get_by_label("Account file limit").fill("2000")
    page.get_by_role("button", name="Guardar límites del espacio de trabajo").click()
    page.get_by_text("Límites del espacio de trabajo actualizados.", exact=True).wait_for()

    page.get_by_role("tab", name="Modelos").click()
    search = page.get_by_label("Buscar modelos")
    search.fill("missing")
    assert page.get_by_text("No se encontraron modelos.", exact=True).is_visible()
    page.get_by_role("button", name="Limpiar búsqueda").click()

    screenshot_dir = os.environ.get("PW_ARTIFACT_DIR")
    if screenshot_dir:
        directory = Path(screenshot_dir)
        directory.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(directory / "issue-269-docker-es419.png"), full_page=True)

    browser.close()

print("Settings Docker/Playwright locale smoke passed")
