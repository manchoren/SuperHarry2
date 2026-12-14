import json
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
from unittest.mock import patch
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.db import transaction
from django.test import TransactionTestCase, override_settings


class SkillCatalogTests(TransactionTestCase):
    def setUp(self):
        from superharry.models import ChatLimits

        ChatLimits.objects.get_or_create(pk=1)
        Group.objects.get_or_create(name="Administrators")

    def test_deleting_skill_stops_pending_run_and_notifies_its_owner(self):
        from scripts.run_skill_jobs import process_queue

        owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(input())"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            run = self.post_job("/skills/report/run/", {"input": "private"})
            self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)
            self.assertContains(self.client.get(run["Location"]), "Skill deleted")
            with patch("scripts.run_skill_jobs.run_skill") as worker:
                process_queue(Path(directory))
                worker.assert_not_called()

    def test_recovery_publishes_deletion_after_commit_callback_is_lost(self):
        from django.core.management import call_command
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(input())"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            run = self.post_job("/skills/report/run/", {"input": "private"})
            with patch("superharry.skill_lifecycle.dispatch_lifecycle", return_value=False):
                self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)
            call_command("recover_skill_dispatch", verbosity=0)
            with patch("scripts.run_skill_jobs.run_skill") as worker:
                process_queue(Path(directory))
                worker.assert_not_called()
            self.assertContains(self.client.get(run["Location"]), "Skill deleted")

    def test_affected_user_can_find_deleted_skill_notice_in_catalog(self):
        from scripts.run_skill_jobs import process_queue

        owner = get_user_model().objects.create_user(username="owner")
        runner = get_user_model().objects.create_user(username="runner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {"name": "report", "purpose": "Report", "instructions": "Draft",
                                         "files": '{"main.py":"print(input())"}', "dependencies": "[]"})
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            self.client.force_login(runner)
            run = self.post_job("/skills/report/run/", {"input": "private"})
            self.client.force_login(owner)
            self.client.post("/skills/report/delete/")
            self.client.force_login(runner)
            self.assertContains(self.client.get("/skills/"), run["Location"])
            self.client.force_login(other)
            self.assertNotContains(self.client.get("/skills/"), run["Location"])

    def test_edit_during_database_writer_returns_retryable_failure(self):
        from django.db import close_old_connections
        from superharry.models import VmSkill

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {"name": "report", "purpose": "Report", "instructions": "Draft",
                                         "files": '{"main.py":"print(1)"}', "dependencies": "[]"})
        entered, release = threading.Event(), threading.Event()

        def hold_write_lock():
            try:
                with transaction.atomic():
                    VmSkill.objects.filter(name="report").update(purpose="Report")
                    entered.set()
                    release.wait(10)
            finally:
                close_old_connections()

        writer = threading.Thread(target=hold_write_lock)
        writer.start()
        try:
            self.assertTrue(entered.wait(10))
            response = self.client.post("/skills/report/edit/", {
                "name": "report", "purpose": "Changed", "instructions": "Draft",
                "files": '{"main.py":"print(2)"}', "dependencies": "[]",
            })
            self.assertEqual(response.status_code, 503)
        finally:
            release.set()
            writer.join(10)
        self.assertEqual(VmSkill.objects.get(name="report").purpose, "Report")

    def test_delete_supersedes_an_update_before_worker_processes_it(self):
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {"name": "report", "purpose": "Report", "instructions": "Draft",
                                         "files": '{"main.py":"print(input())"}', "dependencies": "[]"})
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            folder = Path(directory)
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(folder)
            run = self.post_job("/skills/report/run/", {"input": "private"})
            self.assertEqual(self.client.post("/skills/report/edit/", {
                "name": "report", "purpose": "Changed", "instructions": "Draft",
                "files": '{"main.py":"print(2)"}', "dependencies": "[]",
            }).status_code, 302)
            self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)
            with patch("scripts.run_skill_jobs.run_skill") as worker:
                process_queue(folder)
                worker.assert_not_called()
            self.assertContains(self.client.get(run["Location"]), "Skill deleted")

    def test_invalid_lifecycle_control_never_runs_the_old_job(self):
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {"name": "report", "purpose": "Report", "instructions": "Draft",
                                         "files": '{"main.py":"print(input())"}', "dependencies": "[]"})
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            folder = Path(directory)
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(folder)
            self.post_job("/skills/report/run/", {"input": "private"})
            self.client.post("/skills/report/edit/", {"name": "report", "purpose": "Changed", "instructions": "Draft",
                                                    "files": '{"main.py":"print(2)"}', "dependencies": "[]"})
            next(folder.glob("*.skill-control")).write_text("invalid", encoding="utf-8")
            with patch("scripts.run_skill_jobs.run_skill") as worker:
                with self.assertRaises(RuntimeError):
                    process_queue(folder)
                worker.assert_not_called()

    def test_worker_recovers_deletion_interrupted_while_claiming_control(self):
        from scripts.run_skill_jobs import process_queue, recover_interrupted

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(input())"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            folder = Path(directory)
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(folder)
            run = self.post_job("/skills/report/run/", {"input": "private"})
            self.client.post("/skills/report/delete/")
            control = next(folder.glob("*.skill-control"))
            control.rename(control.with_suffix(".skill-applying"))
            recover_interrupted(folder)
            with patch("scripts.run_skill_jobs.run_skill") as worker:
                process_queue(folder)
                worker.assert_not_called()
            self.assertFalse(list(folder.glob("*.skill-input")))
            self.assertContains(self.client.get(run["Location"]), "Skill deleted")

    def test_recovery_preserves_a_result_published_before_worker_interruption(self):
        from scripts.run_skill_jobs import recover_interrupted
        from superharry.models import SkillRun

        owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(owner)
        run = SkillRun.objects.create(owner=owner, skill_name="report")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            folder = Path(directory)
            (folder / f"{run.job_id}.skill-running").write_text('{"input":"original"}')
            (folder / f"{run.job_id}.skill-result").write_text('{"status":"complete","output":"delivered"}')
            with patch("scripts.run_skill_jobs.remove_container", return_value=True):
                recover_interrupted(folder)
            self.assertContains(self.client.get(f"/skill-runs/{run.job_id}/"), "delivered")

    def post_job(self, url, data):
        return self.client.post(url, data)

    def test_worker_rejects_unsupported_or_unverifiable_docker_runtimes(self):
        from scripts.run_skill_jobs import validate_runtime

        obsolete = json.dumps([
            {"Name": "runc", "Version": "1.3.6"},
            {"Name": "containerd", "Version": "2.2.5"},
        ])
        supported = json.dumps([
            {"Name": "runc", "Version": "1.4.3"},
            {"Name": "containerd", "Version": "2.3.6"},
        ])
        with patch("scripts.run_skill_jobs.subprocess.check_output", return_value=obsolete):
            with self.assertRaisesRegex(RuntimeError, r"runc 1\.3\.6.*containerd 2\.2\.5"):
                validate_runtime()
        with patch("scripts.run_skill_jobs.subprocess.check_output", return_value="not json"):
            with self.assertRaises(RuntimeError):
                validate_runtime()
        with patch("scripts.run_skill_jobs.subprocess.check_output", return_value=supported):
            validate_runtime()

    def test_catalog_requires_authentication(self):
        self.assertEqual(self.client.get("/skills/").status_code, 302)

    def test_catalog_run_notice_uses_english_run_and_lifecycle_ids(self):
        from superharry.models import SkillRun

        user = get_user_model().objects.create_user(username="english-run-reader")
        SkillRun.objects.create(owner=user, skill_name="synthetic-draft", lifecycle="updated")
        self.client.force_login(user)

        catalog = self.client.get("/skills/")

        self.assertContains(catalog, "Skill changes affecting your runs")
        self.assertContains(catalog, "synthetic-draft: run updated")

    def test_skills_es_419_run_detail_edit_title_and_raw_prepared_control(self):
        from superharry.models import SkillPreparation, SkillRun, UserProfile, VmSkill
        from superharry.skill_lifecycle import definition_fingerprint

        user = get_user_model().objects.create_user(username="spanish-run-reader")
        UserProfile.objects.create(user=user, interface_language="es-419")
        skill = VmSkill.objects.create(
            owner=user, name="synthetic-draft", purpose="Synthetic purpose", instructions="Synthetic instructions",
        )
        preparation = SkillPreparation.objects.create(
            skill=skill,
            job_id=str(uuid4()),
            fingerprint=definition_fingerprint(skill),
            payload={},
        )
        run = SkillRun.objects.create(owner=user, skill_name="synthetic-draft", lifecycle="updated")
        self.client.force_login(user)

        edit = self.client.get("/skills/synthetic-draft/edit/")
        self.assertContains(edit, "Editar borrador de habilidad")
        detail = self.client.get("/skills/synthetic-draft/")
        self.assertContains(detail, "Preparación no disponible")
        self.assertNotContains(detail, "Prepared")

        run_detail = self.client.get(f"/skill-runs/{run.job_id}/")
        self.assertContains(run_detail, "Habilidad actualizada; la ejecución se está deteniendo o reiniciando.")

    def test_skills_catalog_detail_and_draft_are_translated_for_es_419(self):
        from superharry.models import SkillRun, UserProfile, VmSkill

        user = get_user_model().objects.create_user(username="spanish-reader")
        UserProfile.objects.create(user=user, interface_language="es-419")
        VmSkill.objects.create(
            owner=user,
            name="synthetic-draft",
            purpose="Synthetic purpose authored verbatim",
            instructions="Keep this user-authored instruction verbatim.",
            files={"main.py": "print('Keep this code verbatim')"},
            dependencies=["reportlab==4.0.0"],
        )
        SkillRun.objects.create(owner=user, skill_name="synthetic-draft", lifecycle="updated")
        self.client.force_login(user)

        catalog = self.client.get("/skills/")
        self.assertContains(catalog, "Habilidades")
        self.assertContains(catalog, "Consulta las habilidades disponibles")
        self.assertContains(catalog, "Crear borrador de habilidad")
        self.assertContains(catalog, "Habilidad")
        self.assertContains(catalog, "Propósito")
        self.assertContains(catalog, "Origen")
        self.assertContains(catalog, "Solo lectura")
        self.assertContains(catalog, "Synthetic purpose authored verbatim")
        self.assertContains(catalog, "Cambios de habilidades que afectan tus ejecuciones")
        self.assertContains(catalog, "synthetic-draft: ejecución actualizada")

        localized_descriptions = {
            "convert": "Convierte un archivo de oficina seleccionado explícitamente a PDF",
            "create-docx": "Crea un documento DOCX sencillo",
            "create-pdf": "Crea un PDF de texto sencillo",
            "create-xlsx": "Crea un libro XLSX básico",
            "csv-summary": "Resume un archivo CSV de tu propiedad",
            "docx": "Lee párrafos y tablas de un DOCX",
            "image": "Consulta las dimensiones de imágenes PNG o JPEG",
            "pdf": "Lee el texto de un PDF",
            "playwright": "Investiga páginas web públicas",
            "read-docx": "Lee los párrafos y las tablas de un DOCX",
            "read-pdf": "Lee el texto de un PDF",
            "read-xlsx": "Lee un libro XLSX",
            "summarize": "Resume el texto pegado en el chat.",
            "xlsx": "Lee una hoja de cálculo XLSX",
        }
        for name, text in localized_descriptions.items():
            with self.subTest(name=name):
                self.assertContains(catalog, text)

        detail = self.client.get("/skills/synthetic-draft/")
        self.assertContains(detail, "Habilidad")
        self.assertContains(detail, "Instrucciones")
        self.assertContains(detail, "Archivos")
        self.assertContains(detail, "Dependencias")
        self.assertContains(detail, "Keep this user-authored instruction verbatim.")
        self.assertContains(detail, "print(&#x27;Keep this code verbatim&#x27;)")

        form = self.client.get("/skills/new/")
        self.assertContains(form, "Crear un borrador de habilidad para la máquina virtual")
        self.assertContains(form, "La ejecución de habilidades aún no está disponible.")
        self.assertContains(form, "Nombre")
        self.assertContains(form, "Propósito")
        self.assertContains(form, "Instrucciones")
        self.assertContains(form, "Archivos")
        self.assertContains(form, "Dependencias")
        self.assertContains(form, "Guardar borrador")
        self.assertContains(form, "SKILL_INPUT_MANIFEST")

    def test_signed_in_user_can_browse_repository_skills(self):
        self.client.force_login(get_user_model().objects.create_user(username="reader"))
        response = self.client.get("/skills/")
        self.assertContains(response, "summarize")
        self.assertContains(response, "Summarize pasted text in chat.")
        self.assertContains(response, "Repository")
        self.assertContains(response, "<table", html=False)
        self.assertContains(response, "Create a skill draft")
        self.assertContains(response, "Read-only")

    def test_skill_table_shows_owner_actions_and_preparation_status(self):
        from superharry.models import VmSkill

        owner = get_user_model().objects.create_user(username="catalog-owner")
        VmSkill.objects.create(
            owner=owner, name="catalog-draft", purpose="Build concise reports", instructions="Draft",
        )
        self.client.force_login(owner)

        response = self.client.get("/skills/")

        self.assertContains(response, "Build concise reports")
        self.assertContains(response, "Preparation required")
        self.assertContains(response, "/skills/catalog-draft/edit/")
        self.assertContains(response, "/skills/catalog-draft/delete/")

    def test_skill_table_hides_edit_and_delete_for_nonowners(self):
        from superharry.models import VmSkill

        owner = get_user_model().objects.create_user(username="catalog-private-owner")
        VmSkill.objects.create(
            owner=owner, name="private-draft", purpose="Private draft", instructions="Draft",
        )
        self.client.force_login(get_user_model().objects.create_user(username="catalog-reader"))

        response = self.client.get("/skills/")

        self.assertContains(response, "private-draft")
        self.assertNotContains(response, "/skills/private-draft/edit/")
        self.assertNotContains(response, "/skills/private-draft/delete/")

    def test_user_can_inspect_repository_skill_as_read_only(self):
        self.client.force_login(get_user_model().objects.create_user(username="reader"))
        response = self.client.get("/skills/repository/summarize/")
        self.assertContains(response, "supplied text in its original language")
        self.assertContains(response, "read-only")
        self.assertEqual(self.client.post("/skills/repository/summarize/").status_code, 405)

    def test_csv_repository_skill_uses_skill_md_and_reserves_its_name(self):
        self.client.force_login(get_user_model().objects.create_user(username="skill-reader"))
        self.assertContains(self.client.get("/skills/repository/csv-summary/"), "name: csv-summary")
        self.assertContains(self.client.get("/skills/"), "csv-summary")
        response = self.client.post("/skills/new/", {"name": "csv-summary", "purpose": "Duplicate", "instructions": "Duplicate"})
        self.assertContains(response, "This name belongs to a repository skill.")

    def test_repository_skill_is_discovered_after_adding_its_definition(self):
        self.client.force_login(get_user_model().objects.create_user(username="reader"))
        with TemporaryDirectory() as directory, patch("superharry.skill_views.SKILLS_DIRECTORY", Path(directory)):
            self.assertNotContains(self.client.get("/skills/"), "new-skill")
            (Path(directory) / "new-skill.md").write_text(
                '+++\npurpose = "New purpose"\nallowed_tools = []\n+++\nInstructions',
                encoding="utf-8",
            )
            self.assertContains(self.client.get("/skills/"), "new-skill")

    def test_user_can_create_a_vm_skill_visible_to_other_users(self):
        owner = get_user_model().objects.create_user(username="owner")
        reader = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        response = self.client.post("/skills/new/", {
            "name": "draft-report",
            "purpose": "Prepare a report",
            "instructions": "Prepare the report.",
        })
        self.assertEqual(response.status_code, 302)
        self.client.force_login(reader)
        catalog = self.client.get("/skills/")
        self.assertContains(catalog, "draft-report")
        self.assertContains(catalog, "Prepare a report")

    def test_owner_can_edit_skill_but_another_user_cannot(self):
        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "draft-report", "purpose": "First", "instructions": "Draft",
        })
        self.client.force_login(other)
        self.assertEqual(self.client.post("/skills/draft-report/edit/", {
            "name": "draft-report", "purpose": "Changed by other", "instructions": "Draft",
        }).status_code, 404)
        self.client.force_login(owner)
        self.assertEqual(self.client.post("/skills/draft-report/edit/", {
            "name": "draft-report", "purpose": "Updated", "instructions": "Draft",
        }).status_code, 302)
        self.assertContains(self.client.get("/skills/"), "Updated")

    def test_repository_name_cannot_be_claimed_by_vm_skill(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        response = self.client.post("/skills/new/", {
            "name": "summarize", "purpose": "Conflict", "instructions": "Draft",
        })
        self.assertContains(response, "This name belongs to a repository skill.")

    def test_owner_can_delete_skill_but_other_user_cannot(self):
        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "draft-report", "purpose": "First", "instructions": "Draft",
        })
        self.client.force_login(other)
        self.assertEqual(self.client.post("/skills/draft-report/delete/").status_code, 404)
        self.client.force_login(owner)
        self.assertEqual(self.client.post("/skills/draft-report/delete/").status_code, 302)
        self.assertNotContains(self.client.get("/skills/"), "draft-report")

    def test_other_user_can_inspect_skill_instructions(self):
        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "draft-report", "purpose": "First", "instructions": "Write a report",
        })
        self.client.force_login(other)
        self.assertContains(self.client.get("/skills/draft-report/"), "Write a report")

    def test_owner_can_save_scripts_and_dependencies_for_other_users_to_inspect(self):
        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        response = self.client.post("/skills/new/", {
            "name": "pdf-report", "purpose": "Create a PDF", "instructions": "Use the script",
            "files": '{"render.py": "print(123)"}', "dependencies": '["reportlab==4.0.0"]',
        })
        self.assertEqual(response.status_code, 302)
        self.client.force_login(other)
        detail = self.client.get("/skills/pdf-report/")
        self.assertContains(detail, "render.py")
        self.assertContains(detail, "print(123)")
        self.assertContains(detail, "reportlab==4.0.0")

    def test_administrator_can_edit_another_users_skill(self):
        owner = get_user_model().objects.create_user(username="owner")
        admin = get_user_model().objects.create_user(username="admin")
        admin.groups.add(Group.objects.get(name="Administrators"))
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Original", "instructions": "Original",
        })
        self.client.force_login(admin)
        response = self.client.post("/skills/report/edit/", {
            "name": "report", "purpose": "Admin updated", "instructions": "Updated",
            "files": '{"main.py": "print(1)"}', "dependencies": '["reportlab"]',
        })
        self.assertEqual(response.status_code, 302)
        self.assertContains(self.client.get("/skills/report/"), "Admin updated")

    def test_owner_can_update_files_and_dependencies(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Original",
        })
        response = self.client.post("/skills/report/edit/", {
            "name": "report", "purpose": "Report", "instructions": "Updated",
            "files": '{"render.py": "updated script"}', "dependencies": '["reportlab"]',
        })
        self.assertEqual(response.status_code, 302)
        detail = self.client.get("/skills/report/")
        self.assertContains(detail, "updated script")
        self.assertContains(detail, "reportlab")

    def test_administrator_can_delete_another_users_skill(self):
        owner = get_user_model().objects.create_user(username="owner")
        admin = get_user_model().objects.create_user(username="admin")
        admin.groups.add(Group.objects.get(name="Administrators"))
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
        })
        self.client.force_login(admin)
        self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)
        self.assertEqual(self.client.get("/skills/report/").status_code, 404)

    def test_skill_files_reject_parent_directory_paths(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        response = self.client.post("/skills/new/", {
            "name": "unsafe", "purpose": "Test", "instructions": "Test",
            "files": '{"../outside.py": "content"}', "dependencies": "[]",
        })
        self.assertContains(response, "Files must use safe relative names")
        self.assertNotContains(self.client.get("/skills/"), "unsafe")

    def test_skill_files_reject_ambiguous_names_and_oversized_payloads(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        for files in (
            '{"a//script.py": "content"}',
            '{"C:/script.py": "content"}',
            '{"dir/": "content"}',
        ):
            with self.subTest(files=files):
                response = self.client.post("/skills/new/", {
                    "name": "unsafe", "purpose": "Test", "instructions": "Test",
                    "files": files, "dependencies": "[]",
                })
                self.assertContains(response, "Files must use safe relative names")
        response = self.client.post("/skills/new/", {
            "name": "large", "purpose": "Test", "instructions": "Test",
            "files": json.dumps({"large.py": "x" * (256 * 1024)}), "dependencies": "[]",
        })
        self.assertContains(response, "Skill files exceed the 256 KiB limit.")

    def test_empty_json_values_must_have_the_correct_types(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        response = self.client.post("/skills/new/", {
            "name": "invalid", "purpose": "Test", "instructions": "Test",
            "files": "[]", "dependencies": "{}",
        })
        self.assertContains(response, "Enter a JSON object of file names and text.")
        self.assertContains(response, "Enter a JSON array of dependency specifications.")

    def test_owner_can_prepare_and_retry_a_skill_through_the_worker_queue(self):
        from scripts.run_skill_jobs import process_queue

        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.force_login(other)
            self.assertEqual(self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 404)
            self.client.force_login(owner)
            response = self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            self.assertEqual(response.status_code, 302)
            self.assertContains(self.client.get("/skills/report/"), "Preparation pending")
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "failed", "stage": "preparation", "reason": "dependency_preparation_failed"}):
                process_queue(Path(directory))
            self.assertContains(self.client.get("/skills/report/"), "Dependency preparation failed")
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            self.assertContains(self.client.get("/skills/report/"), "Prepared")
            self.client.force_login(other)
            self.assertContains(self.client.get("/skills/"), "Prepared")
            self.client.force_login(owner)
            self.client.post("/skills/report/edit/", {
                "name": "report", "purpose": "Report", "instructions": "Changed",
                "files": '{"main.py": "print(2)"}', "dependencies": "[]",
            })
            self.assertContains(self.client.get("/skills/report/"), "Preparation required")

    def test_any_user_can_run_prepared_skill_but_only_owner_can_read_result(self):
        from scripts.run_skill_jobs import process_queue

        owner = get_user_model().objects.create_user(username="owner")
        other = get_user_model().objects.create_user(username="other")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(input())"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.assertEqual(self.post_job("/skills/report/run/", {"input": "hello"}).status_code, 409)
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            self.client.force_login(other)
            with TemporaryDirectory() as repository, patch("superharry.skill_views.SKILLS_DIRECTORY", Path(repository)):
                (Path(repository) / "report.md").write_text("invalid", encoding="utf-8")
                self.assertEqual(self.post_job("/skills/report/run/", {"input": "hello"}).status_code, 409)
            response = self.post_job("/skills/report/run/", {"input": "hello"})
            self.assertEqual(response.status_code, 302)
            location = response["Location"]
            self.client.force_login(owner)
            self.assertEqual(self.client.get(location).status_code, 404)
            self.client.force_login(other)
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": "hello\n"}):
                process_queue(Path(directory))
            self.assertContains(self.client.get(location), "hello")
            self.client.force_login(owner)
            self.assertEqual(self.client.get(location).status_code, 404)
            self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)
            self.client.force_login(other)
            self.assertContains(self.client.get(location), "hello")

    def test_unverified_container_cleanup_preserves_the_job_for_recovery(self):
        from scripts.run_skill_jobs import process_queue, recover_interrupted

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "failed", "reason": "cleanup_unverified"}):
                with self.assertRaises(RuntimeError):
                    process_queue(Path(directory))
            self.assertEqual(len(list(Path(directory).glob("*.skill-running"))), 1)
            self.assertContains(self.client.get("/skills/report/"), "Worker cleanup requires recovery")
            self.assertEqual(self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 409)
            with patch("scripts.run_skill_jobs.remove_container", return_value=False):
                with self.assertRaises(RuntimeError):
                    recover_interrupted(Path(directory))
            self.assertEqual(len(list(Path(directory).glob("*.skill-running"))), 1)
            with patch("scripts.run_skill_jobs.remove_container", return_value=True):
                recover_interrupted(Path(directory))
            self.assertEqual(len(list(Path(directory).glob("*.skill-running"))), 0)
            self.assertContains(self.client.get("/skills/report/"), "Preparation failed")
            self.assertEqual(self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 302)

    def test_worker_leaves_job_queued_if_runtime_becomes_unsupported(self):
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            def unsupported_runtime():
                raise RuntimeError("runtime unavailable")
            with patch("scripts.run_skill_jobs.run_skill") as run_skill:
                with self.assertRaises(RuntimeError):
                    process_queue(Path(directory), runtime_check=unsupported_runtime)
            run_skill.assert_not_called()
            self.assertEqual(len(list(Path(directory).glob("*.skill-input"))), 1)

    def test_missing_preparation_job_is_reported_as_failed_and_can_be_retried(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            next(Path(directory).glob("*.skill-input")).unlink()
            self.assertContains(self.client.get("/skills/report/"), "Preparation failed")
            self.assertEqual(self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 302)

    def test_rolled_back_preparation_never_reaches_the_worker(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with transaction.atomic():
                self.assertEqual(self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 302)
                transaction.set_rollback(True)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])

    def test_rolled_back_execution_never_reaches_the_worker(self):
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            with transaction.atomic():
                self.assertEqual(self.client.post("/skills/report/run/", {"input": "hello"}).status_code, 302)
                transaction.set_rollback(True)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])

    def test_recovery_publishes_committed_preparation_once_after_callback_is_lost(self):
        from django.core.management import call_command
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                response = self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            self.assertEqual(response.status_code, 302)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            self.assertContains(self.client.get("/skills/report/"), "Delivery pending")
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(len(list(Path(directory).glob("*.skill-input"))), 1)
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}) as worker:
                process_queue(Path(directory))
                call_command("recover_skill_dispatch", verbosity=0)
                process_queue(Path(directory))
            self.assertEqual(worker.call_count, 1)
            self.assertContains(self.client.get("/skills/report/"), "Prepared")

    def test_recovery_never_publishes_after_preparation_owner_is_deleted(self):
        from django.core.management import call_command

        owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            owner.delete()
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])

    def test_recovery_never_publishes_after_requesting_user_is_deleted(self):
        from django.core.management import call_command
        from scripts.run_skill_jobs import process_queue

        owner = get_user_model().objects.create_user(username="owner")
        requester = get_user_model().objects.create_user(username="requester")
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            self.client.force_login(requester)
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                self.client.post("/skills/report/run/", {"input": "private"})
            requester.delete()
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            self.assertTrue(get_user_model().objects.filter(pk=owner.pk).exists())

    def test_recovery_never_publishes_after_preparing_administrator_is_deleted(self):
        from django.core.management import call_command

        owner = get_user_model().objects.create_user(username="owner")
        administrator = get_user_model().objects.create_user(username="administrator")
        administrator.groups.add(Group.objects.get(name="Administrators"))
        self.client.force_login(owner)
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.force_login(administrator)
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            administrator.delete()
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            self.assertTrue(get_user_model().objects.filter(pk=owner.pk).exists())

    def test_recovery_never_publishes_a_run_after_its_skill_is_deleted(self):
        from django.core.management import call_command
        from scripts.run_skill_jobs import process_queue
        from superharry.models import VmSkill

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                response = self.client.post("/skills/report/run/", {"input": "private"})
            VmSkill.objects.get(name="report").delete()
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            self.assertContains(self.client.get(response["Location"]), "Execution failed")

    def test_recovery_does_not_republish_after_crash_after_publication(self):
        from django.core.management import call_command
        from scripts.run_skill_jobs import process_queue
        from superharry.skill_jobs import enqueue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        def publish_then_crash(directory, identifier, payload):
            enqueue(directory, identifier, payload)
            raise OSError("simulated crash after publication")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_jobs.enqueue", side_effect=publish_then_crash):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            self.assertEqual(len(list(Path(directory).glob("*.skill-input"))), 1)
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}) as worker:
                process_queue(Path(directory))
                call_command("recover_skill_dispatch", verbosity=0)
                process_queue(Path(directory))
            self.assertEqual(worker.call_count, 1)
            self.assertContains(self.client.get("/skills/report/"), "Prepared")

    def test_uncertain_publication_is_not_retried_automatically(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from superharry.models import SkillOutbox
        from superharry.skill_jobs import dispatch_one

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_jobs.enqueue", side_effect=OSError("simulated crash before publication")):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            identifier = SkillOutbox.objects.get().job_id
            self.assertContains(self.client.get("/skills/report/"), "Delivery outcome uncertain")
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            with self.assertRaises(CommandError):
                call_command("recover_skill_dispatch", mark_uncertain_failed=str(identifier))
            call_command("recover_skill_dispatch", mark_uncertain_failed=str(identifier), confirm_no_running_container=True)
            self.assertFalse(dispatch_one(identifier))
            self.assertEqual(list(Path(directory).glob("*.skill-input")), [])
            self.assertContains(self.client.get("/skills/report/"), "Preparation failed")
            self.assertEqual(self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"}).status_code, 302)

    def test_resolution_refuses_a_job_already_claimed_by_the_worker(self):
        from django.core.management import call_command
        from django.core.management.base import CommandError
        from superharry.models import SkillOutbox
        from superharry.skill_jobs import enqueue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        def publish_then_crash(directory, identifier, payload):
            enqueue(directory, identifier, payload)
            raise OSError("simulated interruption")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_jobs.enqueue", side_effect=publish_then_crash):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            outbox = SkillOutbox.objects.get()
            incoming = Path(directory) / f"{outbox.job_id}.skill-input"
            running = Path(directory) / f"{outbox.job_id}.skill-running"
            incoming.replace(running)
            with self.assertRaises(CommandError):
                call_command("recover_skill_dispatch", mark_uncertain_failed=str(outbox.job_id), confirm_no_running_container=True)
            self.assertTrue(running.exists())
            self.assertEqual(SkillOutbox.objects.get().state, "publishing")
            call_command("recover_skill_dispatch", verbosity=0)
            self.assertFalse(incoming.exists())
            self.assertTrue(running.exists())
            self.assertFalse(SkillOutbox.objects.exists())

    def test_resolution_cannot_race_a_live_publisher(self):
        from django.db import DatabaseError, close_old_connections
        from superharry.models import SkillOutbox
        from superharry.skill_jobs import dispatch_one, enqueue, resolve_uncertain

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.skill_lifecycle.dispatch_one", return_value=False):
                self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            identifier = SkillOutbox.objects.get().job_id
            entered, release = threading.Event(), threading.Event()
            outcomes = []

            def delayed_publish(path, job_id, payload):
                entered.set()
                if not release.wait(10):
                    raise RuntimeError("Publisher was not released")
                enqueue(path, job_id, payload)

            def publisher():
                try:
                    outcomes.append(dispatch_one(identifier))
                finally:
                    close_old_connections()

            with patch("superharry.skill_jobs.enqueue", side_effect=delayed_publish):
                thread = threading.Thread(target=publisher)
                thread.start()
                try:
                    self.assertTrue(entered.wait(10))
                    with self.assertRaises((DatabaseError, ValueError)):
                        resolve_uncertain(identifier)
                finally:
                    release.set()
                    thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertEqual(outcomes, [True])
            self.assertEqual(len(list(Path(directory).glob("*.skill-input"))), 1)

    def test_active_job_prevents_skill_edit_or_deletion(self):
        from scripts.run_skill_jobs import process_queue

        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.post_job("/skills/report/prepare/", {"entrypoint": "main.py"})
            self.assertEqual(self.client.post("/skills/report/edit/", {
                "name": "report", "purpose": "Changed", "instructions": "Draft",
            }).status_code, 409)
            self.assertEqual(self.client.post("/skills/report/delete/").status_code, 409)
            with patch("scripts.run_skill_jobs.run_skill", return_value={"status": "complete", "output": ""}):
                process_queue(Path(directory))
            self.assertEqual(self.client.post("/skills/report/delete/").status_code, 302)

    def test_catalog_marks_a_collision_introduced_by_a_repository_update(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        with TemporaryDirectory() as directory, patch("superharry.skill_views.SKILLS_DIRECTORY", Path(directory)):
            self.client.post("/skills/new/", {
                "name": "collision", "purpose": "VM", "instructions": "Draft",
            })
            (Path(directory) / "collision.md").write_text(
                '+++\npurpose = "Repository"\nallowed_tools = []\n+++\nInstructions',
                encoding="utf-8",
            )
            self.assertContains(self.client.get("/skills/"), "Name conflict")

    @override_settings(OMNIROUTE_URL="http://gateway", OMNIROUTE_API_KEY="test", CHAT_MODEL="test/model")
    def test_later_repository_collision_cannot_be_loaded_in_chat(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        with TemporaryDirectory() as directory:
            root = Path(directory)
            with patch("superharry.skill_views.SKILLS_DIRECTORY", root), patch("superharry.text_skills.SKILLS_DIRECTORY", root):
                self.client.post("/skills/new/", {
                    "name": "collision", "purpose": "VM", "instructions": "Draft",
                })
                (root / "collision.md").write_text(
                    '+++\npurpose = "Repository"\nallowed_tools = []\n+++\nInstructions',
                    encoding="utf-8",
                )
                response = self.client.post("/chat/send/", {"message": "/collision example"})
                self.assertEqual(response.status_code, 400)
                self.assertIn("conflicts", response.json()["error"])

    def test_invalid_repository_definition_still_conflicts_with_vm_name(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        with TemporaryDirectory() as directory, patch("superharry.skill_views.SKILLS_DIRECTORY", Path(directory)):
            self.client.post("/skills/new/", {
                "name": "collision", "purpose": "VM", "instructions": "Draft",
            })
            (Path(directory) / "collision.md").write_text("invalid", encoding="utf-8")
            self.assertContains(self.client.get("/skills/"), "Name conflict")


class SkillCommitTests(TransactionTestCase):
    def test_unavailable_spool_does_not_leave_a_false_pending_preparation(self):
        self.client.force_login(get_user_model().objects.create_user(username="owner"))
        self.client.post("/skills/new/", {
            "name": "report", "purpose": "Report", "instructions": "Draft",
            "files": '{"main.py": "print(1)"}', "dependencies": "[]",
        })
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=str(Path(directory) / "missing")):
            response = self.client.post("/skills/report/prepare/", {"entrypoint": "main.py"})
            self.assertEqual(response.status_code, 302)
            self.assertContains(self.client.get("/skills/report/"), "Delivery outcome uncertain")
