"""Playwright smoke for localized Skills catalog, detail, and draft screens."""
import atexit
import os
from pathlib import Path
import sys
import tempfile
import threading
from wsgiref.simple_server import make_server

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

temporary_directory = tempfile.TemporaryDirectory(prefix="superharry-issue272-ui-", dir=str(Path(__file__).resolve().parents[1]))
os.environ.update(
    DJANGO_SETTINGS_MODULE="superharry.settings",
    DJANGO_SECRET_KEY="synthetic-issue272-ui",
    DJANGO_DATABASE_PATH=str(Path(temporary_directory.name) / "ui.sqlite3"),
)

import django

django.setup()
from django.contrib.auth import get_user_model
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connections

from superharry.models import SkillRun, UserProfile, VmSkill

call_command("migrate", verbosity=0)
user = get_user_model().objects.create_user(username="issue272-ui", password="synthetic-password-32")
UserProfile.objects.create(user=user, interface_language="es-419")
VmSkill.objects.create(
    owner=user,
    name="synthetic-draft",
    purpose="Synthetic purpose authored verbatim",
    instructions="Synthetic instructions authored verbatim",
    files={"main.py": "print('synthetic code')"},
    dependencies=["reportlab==4.0.0"],
)
SkillRun.objects.create(owner=user, skill_name="synthetic-draft", lifecycle="updated")
run_job_id = str(SkillRun.objects.filter(owner=user, skill_name="synthetic-draft").get().job_id)

server = make_server("127.0.0.1", 18768, StaticFilesHandler(get_wsgi_application()))
atexit.register(temporary_directory.cleanup)
atexit.register(connections.close_all)
thread = threading.Thread(target=server.serve_forever, daemon=True)
thread.start()

from playwright.sync_api import sync_playwright

with sync_playwright() as playwright:
    browser_path = os.environ.get("UI_BROWSER_PATH") or playwright.chromium.executable_path
    browser = playwright.chromium.launch(executable_path=browser_path, headless=True)
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    page.goto("http://127.0.0.1:18768/login/")
    page.get_by_label("Username").fill("issue272-ui")
    page.get_by_label("Password").fill("synthetic-password-32")
    page.get_by_role("button", name="Sign in").click()

    page.goto("http://127.0.0.1:18768/skills/")
    assert page.get_by_role("heading", name="Habilidades", exact=True).is_visible()
    assert "Consulta las habilidades disponibles" in page.locator("header").inner_text()
    assert "Convierte un archivo de oficina seleccionado explícitamente" in page.locator("body").inner_text()
    assert "Synthetic purpose authored verbatim" in page.locator("body").inner_text()
    assert "Cambios de habilidades que afectan tus ejecuciones" in page.locator("body").inner_text()
    assert "synthetic-draft: ejecución actualizada" in page.locator("body").inner_text()

    page.goto("http://127.0.0.1:18768/skills/repository/summarize/")
    assert page.get_by_role("heading", name="summarize").is_visible()
    assert "Habilidad del repositorio de solo lectura." in page.locator("body").inner_text()

    page.goto("http://127.0.0.1:18768/skills/synthetic-draft/")
    assert "Instrucciones" in page.locator("body").inner_text()
    assert "Synthetic instructions authored verbatim" in page.locator("body").inner_text()
    assert "print('synthetic code')" in page.locator("body").inner_text()
    page.goto("http://127.0.0.1:18768/skills/synthetic-draft/edit/")
    assert page.get_by_role("heading", name="Editar borrador de habilidad").is_visible()
    assert page.evaluate("document.title") == "Editar borrador de habilidad · SuperHarry2"

    page.goto(f"http://127.0.0.1:18768/skill-runs/{run_job_id}/")
    assert "Cambios de habilidades que afectan tus ejecuciones" not in page.locator("body").inner_text()
    assert "Habilidad actualizada; la ejecución se está deteniendo o reiniciando." in page.locator("body").inner_text()

    page.locator("[data-interface-language] summary").click()
    page.locator('[data-interface-language-choice="en"]').click()
    page.wait_for_timeout(500)
    page.goto("http://127.0.0.1:18768/skills/")
    assert "Skill changes affecting your runs" in page.locator("body").inner_text()
    assert "synthetic-draft: run updated" in page.locator("body").inner_text()
    page.goto("http://127.0.0.1:18768/skills/synthetic-draft/edit/")
    assert page.evaluate("document.title") == "Edit skill draft · SuperHarry2"
    page.goto(f"http://127.0.0.1:18768/skill-runs/{run_job_id}/")
    assert "Skill updated; execution is stopping or restarting." in page.locator("body").inner_text()
    page.goto("http://127.0.0.1:18768/skills/new/")
    assert page.get_by_role("heading", name="Create a VM skill draft").is_visible()
    assert page.get_by_text("Skill execution is not yet available.").is_visible()
    assert page.get_by_label("Name", exact=True).is_visible()
    assert page.get_by_label("Purpose", exact=True).is_visible()
    assert page.get_by_text("SKILL_INPUT_MANIFEST").is_visible()

    server.shutdown()
    connections.close_all()
    browser.close()
