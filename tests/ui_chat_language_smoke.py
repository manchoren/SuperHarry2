# Django must be configured before importing the application models.
# ruff: noqa: E402
import atexit
import os
import tempfile
import threading
import time
from pathlib import Path
from wsgiref.simple_server import make_server
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-chat-language-ui-")
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-chat-language-ui",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()
from django.core.management import call_command
from django.contrib.auth import get_user_model
from django.core.wsgi import get_wsgi_application
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.db import connections
from django.utils import timezone
from superharry.models import ChatSubmission, Conversation, Message

call_command("migrate", verbosity=0)
User = get_user_model()
user = User.objects.create_user(username="chat-language-ui", password="synthetic-password-32")
conversation = Conversation.objects.create(owner=user, title="Synthetic conversation")
prompt = Message.objects.create(conversation=conversation, role="user", content="Synthetic prompt")
reply = Message.objects.create(
    conversation=conversation,
    role="assistant",
    content="Respuesta original",
    complete=False,
    prompt_id=prompt.pk,
    activity=[
        {
            "kind": "reasoning",
            "label": "Reasoning",
            "state": "interrupted",
            "segments": ["Synthetic interrupted reasoning"],
        },
        {
            "kind": "tool",
            "label": "Synthetic tool",
            "state": "failed",
            "operation": "inspect",
            "outcome": "Synthetic outcome",
        },
        {
            "kind": "notice",
            "label": "Synthetic notice",
        },
    ],
)
ChatSubmission.objects.create(
    owner=user,
    reply=reply,
    fingerprint="synthetic-chat-language-ui",
    active=False,
    cancel_requested_at=timezone.now(),
)

server = make_server("127.0.0.1", 18767, StaticFilesHandler(get_wsgi_application()))
atexit.register(connections.close_all)
atexit.register(temporary_directory.cleanup)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto("http://127.0.0.1:18767/login/")
    page.get_by_label("Username").fill("chat-language-ui")
    page.get_by_label("Password").fill("synthetic-password-32")
    page.get_by_role("button", name="Sign in").click()
    page.goto(f"http://127.0.0.1:18767/chat/{conversation.pk}/")

    draft = "Preserve este borrador y mi nombre"
    page.locator("#message").fill(draft)
    page.locator('summary[aria-label="Attach files"]').click()
    with page.expect_file_chooser() as chooser_info:
        page.locator("#attachment").locator(".filepond--label-action").click()
    chooser_info.value.set_files(
        files=[{
            "name": "pending.txt",
            "mimeType": "text/plain",
            "buffer": b"pending attachment",
        }]
    )
    page.wait_for_timeout(500)

    page.locator("[data-interface-language] summary").click()
    with page.expect_navigation(timeout=5000):
        page.locator('[data-interface-language-choice="es-419"]').click()
    assert page.evaluate("document.documentElement.lang") == "es-419"
    assert page.locator("#message").input_value() == draft
    assert page.evaluate("window.chatFilePond && window.chatFilePond.getFiles().length") == 1
    assert page.get_by_role("button", name="Archivos").is_visible()
    assert page.get_by_role("button", name="Mostrar u ocultar conversaciones", exact=True).is_visible()
    assert page.get_by_role("button", name="Ocultar conversaciones", exact=True).is_visible()
    assert page.get_by_role("button", name="Buscar conversaciones (próximamente)", exact=True).is_visible()
    assert page.get_by_role("button", name="Eliminar conversación: Synthetic conversation", exact=True).is_visible()
    assert page.locator('summary[aria-label="Apariencia"]').is_visible()
    assert page.get_by_text("Conversaciones", exact=True).is_visible()
    assert page.locator("#messages").get_attribute("aria-label") == "Mensajes"
    assert page.locator(".sh-attempt-cancelled").inner_text() == "Cancelado"
    activity_text = page.locator(".assistant-activity").inner_text()
    assert "acción de herramienta" in activity_text, activity_text
    assert "1 falló" in page.locator(".assistant-activity").inner_text()
    assert page.get_by_text("Razonamiento", exact=True).is_visible()
    assert page.get_by_text("Interrumpido", exact=True).is_visible()
    assert page.get_by_text("Cancelado", exact=True).is_visible()
    assert page.get_by_role("button", name="Reintentar respuesta").is_visible()
    assert "Contexto aproximado:" in page.locator("#context-capacity").text_content()
    assert page.get_by_role("button", name="Compactar contexto").is_visible()
    page.locator('summary[aria-label="Apariencia"]').click()
    page.wait_for_timeout(300)
    theme = page.locator("#theme-slider")
    assert theme.get_attribute("aria-valuetext") == "Sistema"
    theme.evaluate("(slider) => { slider.value = '0'; slider.dispatchEvent(new Event('input', {bubbles: true})) }")
    assert page.locator("[data-theme-value]").inner_text() == "Claro"
    assert theme.get_attribute("aria-valuetext") == "Claro"
    theme.evaluate("(slider) => { slider.value = '2'; slider.dispatchEvent(new Event('input', {bubbles: true})) }")
    assert page.locator("[data-theme-value]").inner_text() == "Oscuro"
    assert theme.get_attribute("aria-valuetext") == "Oscuro"
    theme.evaluate("(slider) => { slider.value = '1'; slider.dispatchEvent(new Event('input', {bubbles: true})) }")
    assert page.locator("[data-theme-value]").inner_text() == "Sistema"
    page.screenshot(path=str(Path(__file__).resolve().parents[1] / "docs" / "screenshots" / "issue-268-es419.png"), full_page=True)

    page.goto("http://127.0.0.1:18767/")
    assert page.get_by_text("¿En qué podemos trabajar?", exact=True).is_visible()
    page.locator(".model-controls").evaluate("(element) => element.open = false")
    assert page.locator('[role="group"][aria-label="Modelos disponibles"]').count() == 1
    assert page.get_by_label("Usar memorias guardadas en esta conversación").count() == 1
    page.locator(".model-controls").evaluate("(element) => element.open = false")
    page.goto(f"http://127.0.0.1:18767/chat/{conversation.pk}/")

    page.locator("#message").fill("Controlled validation error")
    page.route(
        f"**/chat/{conversation.pk}/send/",
        lambda route: route.fulfill(
            status=400,
            headers={"Content-Type": "application/json"},
            body='{"error":"Synthetic send error","diagnostic_id":"synthetic-error"}',
        ),
    )
    page.locator("#composer .sh-send").click()
    page.wait_for_function("() => document.querySelector('#chat-status')?.textContent.includes('Synthetic send error')", timeout=5000)
    assert "Synthetic send error" in page.locator("#chat-status").inner_text()
    page.wait_for_timeout(500)
    assert page.locator("#composer .sh-send").is_enabled()

    second_tab = context.new_page()
    second_tab.goto("http://127.0.0.1:18767/")
    assert second_tab.evaluate("document.documentElement.lang") == "es-419"

    page.locator("[data-interface-language] summary").click()
    with page.expect_navigation(timeout=5000):
        page.locator('[data-interface-language-choice="en"]').click()
    assert page.evaluate("document.documentElement.lang") == "en"
    assert "Cancelled" in page.locator(".sh-attempt-cancelled").inner_text()

    server.shutdown()
    connections.close_all()
    browser.close()
