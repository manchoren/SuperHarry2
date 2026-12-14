"""Exercise the remaining Settings routes in English and es-419."""
import os
import sys
import tempfile
import threading
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from wsgiref.simple_server import make_server

from PIL import Image
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
with tempfile.TemporaryDirectory(prefix="superharry-settings-locale-") as directory:
    os.environ.update(
        DJANGO_SETTINGS_MODULE="superharry.settings",
        DJANGO_SECRET_KEY="synthetic-test",
        DJANGO_DATABASE_PATH=str(Path(directory) / "db.sqlite3"),
    )
    import django

    django.setup()
    from django.contrib.auth import get_user_model
    from django.contrib.auth.models import Group
    from django.contrib.staticfiles.handlers import StaticFilesHandler
    from django.core.management import call_command
    from django.core.wsgi import get_wsgi_application
    from django.db import connections

    call_command("migrate", verbosity=0)
    users = get_user_model()
    admin = users.objects.create_user(
        username="settings-locale-admin",
        password="synthetic-password-32",
    )
    admin.groups.add(Group.objects.get(name="Administrators"))

    server = make_server(
        "127.0.0.1",
        0,
        StaticFilesHandler(get_wsgi_application()),
    )

    def serve():
        try:
            server.serve_forever()
        finally:
            connections.close_all()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    catalog = {
        "alpha/model": {"name": "Alpha"},
        "beta/model": {"name": "Beta"},
    }
    try:
        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    executable_path=os.environ["UI_BROWSER_PATH"],
                    headless=True,
                )
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                page.goto(base + "/login/")
                page.get_by_label("Username:").fill("settings-locale-admin")
                page.get_by_label("Password:").fill("synthetic-password-32")
                page.get_by_role("button", name="Sign in").click()
                page.get_by_role("link", name="Profile settings").click()

                assert page.get_by_role("heading", name="Profile", exact=True).is_visible()
                assert page.get_by_role("heading", name="Password", exact=True).is_visible()
                assert page.get_by_text("Profile image", exact=True).is_visible()
                assert page.get_by_text("Maximum file size:", exact=False).is_visible()
                assert page.get_by_role("button", name="Update image").is_visible()
                assert page.get_by_role("button", name="Change password").is_visible()
                assert page.get_by_role("button", name="Remove image").count() == 0

                output = BytesIO()
                Image.new("RGB", (500, 300), "blue").save(output, "PNG")
                page.locator("#avatar").set_input_files({
                    "name": "profile.png",
                    "mimeType": "image/png",
                    "buffer": output.getvalue(),
                })
                assert page.locator("#selected-avatar-preview").is_visible()
                assert page.get_by_role("button", name="Cancel selection").is_visible()
                page.get_by_role("button", name="Cancel selection").click()
                assert page.locator("#selected-avatar-preview").is_hidden()
                page.locator("#avatar").set_input_files({
                    "name": "profile.png",
                    "mimeType": "image/png",
                    "buffer": output.getvalue(),
                })
                page.get_by_role("button", name="Update image").click()
                page.get_by_text("Profile image updated.", exact=True).wait_for()
                assert page.get_by_role("button", name="Remove image").is_visible()
                page.get_by_role("button", name="Remove image").click()
                page.get_by_text("Profile image removed.", exact=True).wait_for()
                assert page.get_by_role("button", name="Remove image").count() == 0
                page.locator("#id_old_password").fill("wrong-password")
                page.locator("#id_new_password1").fill("new-synthetic-password-68")
                page.locator("#id_new_password2").fill("new-synthetic-password-68")
                page.get_by_role("button", name="Change password").click()
                assert page.get_by_role("alert").is_visible()
                page.locator("#id_old_password").fill("synthetic-password-32")
                page.locator("#id_new_password1").fill("new-synthetic-password-68")
                page.locator("#id_new_password2").fill("new-synthetic-password-68")
                page.get_by_role("button", name="Change password").click()
                page.get_by_text("Password updated.", exact=True).wait_for()

                page.get_by_role("tab", name="Workspaces").click()
                page.get_by_label("Conversation byte limit").fill("-1")
                page.locator("[data-workspace-quota-form]").evaluate(
                    "(form) => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                )
                page.locator("[data-workspace-quota-feedback]").wait_for()
                assert page.locator("[data-workspace-quota-feedback]").is_visible()
                page.get_by_label("Conversation byte limit").fill("1048576")
                page.get_by_label("Conversation file limit").fill("100")
                page.get_by_label("Account byte limit").fill("10485760")
                page.get_by_label("Account file limit").fill("1000")
                page.get_by_role("button", name="Save workspace limits").click()
                page.get_by_text("Workspace limits updated.", exact=True).wait_for()
                page.get_by_role("tab", name="Profile").click()

                page.get_by_role("tab", name="Models").click()
                english_search = page.get_by_label("Search models")
                english_search.fill("missing")
                assert page.get_by_text("No models found.", exact=True).is_visible()
                page.get_by_role("button", name="Clear search").click()
                english_filter = page.locator("#model-settings-filter")
                english_filter.select_option("available")
                assert page.locator("[data-model='alpha/model']").is_visible()
                english_filter.select_option("disabled")
                assert page.locator("[data-model='alpha/model']").is_hidden()
                english_filter.select_option("all")
                page.get_by_role("checkbox", name="Select alpha/model").check()
                page.get_by_role("checkbox", name="Select beta/model").check()
                english_dialog = []
                page.once(
                    "dialog",
                    lambda dialog: (
                        english_dialog.append(dialog.message),
                        dialog.accept(),
                    )[-1],
                )
                page.get_by_role("button", name="Disable selected", exact=True).click()
                assert english_dialog == [
                    "Disable 2 selected models? Their saved favorites will be removed."
                ]
                page.get_by_text("Disabled 2 models. Removed 0 favorites.", exact=True).wait_for()
                english_filter.select_option("disabled")
                page.get_by_role("checkbox", name="Select visible models").check()
                page.get_by_role("button", name="Enable selected", exact=True).click()
                page.get_by_text("Enabled 2 models.", exact=True).wait_for()
                english_filter.select_option("all")
                page.get_by_role("tab", name="Profile").click()

                page.screenshot(
                    path=str(Path(__file__).resolve().parents[1] / "docs" / "issue-269-settings-en.png"),
                    full_page=True,
                )

                page.locator("#id_interface_language").select_option("es-419")
                page.get_by_role("button", name="Save profile").click()
                page.reload()

                assert page.get_by_role("heading", name="Perfil", exact=True).is_visible()
                assert page.get_by_role("heading", name="Contraseña", exact=True).is_visible()
                assert page.get_by_text("Imagen de perfil", exact=True).is_visible()
                assert page.get_by_text("Tamaño máximo del archivo:", exact=False).is_visible()
                assert page.get_by_role("button", name="Actualizar imagen").is_visible()
                assert page.get_by_label("Mostrar contraseñas").is_visible()
                assert page.get_by_role("button", name="Cambiar contraseña").is_visible()
                assert page.get_by_role("button", name="Quitar imagen").count() == 0
                page.locator("#avatar").set_input_files({
                    "name": "profile-es419.png",
                    "mimeType": "image/png",
                    "buffer": output.getvalue(),
                })
                page.get_by_role("button", name="Actualizar imagen").click()
                page.get_by_text("Imagen de perfil actualizada.", exact=True).wait_for()
                assert page.get_by_role("button", name="Quitar imagen").is_visible()
                page.get_by_role("button", name="Quitar imagen").click()
                page.get_by_text("Imagen de perfil eliminada.", exact=True).wait_for()
                assert page.get_by_role("button", name="Quitar imagen").count() == 0
                page.locator("#id_old_password").fill("wrong-password")
                page.locator("#id_new_password1").fill("new-synthetic-password-68")
                page.locator("#id_new_password2").fill("new-synthetic-password-68")
                page.get_by_role("button", name="Cambiar contraseña").click()
                assert page.get_by_role("alert").is_visible()
                page.locator("#id_old_password").fill("new-synthetic-password-68")
                page.locator("#id_new_password1").fill("Fresh-Spanish-932-Zulu!")
                page.locator("#id_new_password2").fill("Fresh-Spanish-932-Zulu!")
                page.get_by_role("button", name="Cambiar contraseña").click()
                page.get_by_text("Contraseña actualizada.", exact=True).wait_for()

                page.get_by_role("tab", name="Agente").click()
                assert page.get_by_label("SOUL.md actual del repositorio (solo lectura)").is_visible()

                page.get_by_role("tab", name="Espacios de trabajo").click()
                assert page.get_by_role("heading", name="Espacios de trabajo").is_visible()
                assert page.get_by_role("button", name="Guardar límites del espacio de trabajo").is_visible()
                page.get_by_label("Conversation byte limit").fill("-1")
                page.locator("[data-workspace-quota-form]").evaluate(
                    "(form) => form.dispatchEvent(new Event('submit', {bubbles: true, cancelable: true}))"
                )
                page.locator("[data-workspace-quota-feedback]").wait_for()
                assert page.locator("[data-workspace-quota-feedback]").is_visible()
                page.get_by_label("Conversation byte limit").fill("1048576")
                page.get_by_label("Conversation file limit").fill("100")
                page.get_by_label("Account byte limit").fill("10485760")
                page.get_by_label("Account file limit").fill("1000")
                page.get_by_role("button", name="Guardar límites del espacio de trabajo").click()
                page.get_by_text("Límites del espacio de trabajo actualizados.", exact=True).wait_for()

                page.get_by_role("tab", name="Modelos").click()
                assert page.get_by_label("Buscar modelos").is_visible()
                search = page.get_by_label("Buscar modelos")
                search.fill("missing")
                assert page.get_by_text("No se encontraron modelos.", exact=True).is_visible()
                assert page.get_by_role("button", name="Limpiar búsqueda").is_visible()
                page.get_by_role("button", name="Limpiar búsqueda").click()
                assert search.input_value() == ""
                availability_filter = page.locator("#model-settings-filter")
                availability_filter.select_option("available")
                assert page.locator("[data-model='alpha/model']").is_visible()
                assert page.locator("[data-model='beta/model']").is_visible()
                availability_filter.select_option("disabled")
                assert page.locator("[data-model='alpha/model']").is_hidden()
                assert page.locator("[data-model='beta/model']").is_hidden()
                availability_filter.select_option("all")
                page.get_by_role("checkbox", name="Seleccionar alpha/model").check()
                assert page.get_by_text("1 seleccionado").is_visible()
                page.get_by_role("checkbox", name="Seleccionar alpha/model").uncheck()

                page.get_by_role("checkbox", name="Seleccionar alpha/model").check()
                page.get_by_role("checkbox", name="Seleccionar beta/model").check()
                assert page.get_by_text("2 seleccionados").is_visible()
                dialog_messages = []
                page.once(
                    "dialog",
                    lambda dialog: (
                        dialog_messages.append(dialog.message),
                        dialog.accept(),
                    )[-1],
                )
                page.get_by_role("button", name="Deshabilitar seleccionados", exact=True).click()
                assert dialog_messages == [
                    "¿Deshabilitar 2 modelos seleccionados? Se quitarán sus favoritos guardados."
                ]
                page.locator("[data-model-bulk-feedback]").wait_for()
                page.get_by_text("Se deshabilitaron 2 modelos. Se quitaron 0 favoritos.", exact=True).wait_for()
                assert page.get_by_text("0 seleccionados").is_visible()

                availability_filter.select_option("disabled")
                assert page.locator("[data-model='alpha/model']").is_visible()
                assert page.locator("[data-model='beta/model']").is_visible()
                page.get_by_role("checkbox", name="Seleccionar modelos visibles").check()
                assert page.get_by_text("2 seleccionados").is_visible()
                page.get_by_role("button", name="Habilitar seleccionados", exact=True).click()
                page.get_by_text("Se habilitaron 2 modelos.", exact=True).wait_for()
                assert page.get_by_text("0 seleccionados").is_visible()
                availability_filter.select_option("all")
                catalog.pop("beta/model")
                page.get_by_role("checkbox", name="Seleccionar beta/model").check()
                page.once("dialog", lambda dialog: dialog.accept())
                page.get_by_role("button", name="Deshabilitar seleccionados", exact=True).click()
                page.get_by_text(
                    "Un modelo seleccionado ya no está en el catálogo de la puerta de enlace. Actualiza la lista y vuelve a intentarlo.",
                    exact=True,
                ).wait_for()
                assert page.get_by_text("1 seleccionado").is_visible()
                catalog["beta/model"] = {"name": "Beta"}

                page.screenshot(
                    path=str(Path(__file__).resolve().parents[1] / "docs" / "issue-269-settings-es419.png"),
                    full_page=True,
                )
                page.set_viewport_size({"width": 375, "height": 812})
                page.screenshot(
                    path=str(Path(__file__).resolve().parents[1] / "docs" / "issue-269-settings-es419-narrow.png"),
                    full_page=True,
                )

                browser.close()
        print("Settings locale browser smoke passed")
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        connections.close_all()
