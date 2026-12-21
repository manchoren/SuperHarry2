import base64
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings

from superharry.models import Conversation, Message, SkillArtifact, SkillRun


class SkillArtifactTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="artifact-owner")
        self.client.force_login(self.owner)
        self.conversation = Conversation.objects.create(owner=self.owner, title="Results")
        self.reply = Message.objects.create(conversation=self.conversation, role="assistant", content="Queued")
        self.run = SkillRun.objects.create(owner=self.owner, reply=self.reply, skill_name="demo", repository_skill=True)
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.override = override_settings(SKILL_SPOOL=self.folder.name)
        self.override.enable()
        self.addCleanup(self.override.disable)

    def write_result(self, status):
        root = Path(self.folder.name)
        (root / f"{self.run.job_id}.skill-result").write_text(json.dumps({"status": status, "output": "done"}))
        data = base64.b64encode(b"private result").decode()
        (root / f"{self.run.job_id}.skill-artifacts").write_text(json.dumps({"generation": 0, "files": [{"name": "report.pdf", "data": data}]}))

    @unittest.skipUnless(os.environ.get("SANDBOX_DELIVERY_SMOKE") == "1", "Requires Docker Desktop")
    def test_real_pdf_job_imports_and_downloads(self):
        from django.conf import settings
        from scripts.run_skill_jobs import process_queue, validate_runtime
        from superharry.skill_jobs import enqueue, run_result

        root = Path(self.folder.name)
        self.run.skill_name = "pdf"
        self.run.operation = "create"
        self.run.save()
        enqueue(root, self.run.job_id, {
            "operation": "run", "files": {"main.py": Path("superharry/skills/pdf/main.py").read_text()},
            "entrypoint": "main.py", "input": json.dumps({
                "operation": "create", "filename": "hola_mundo.pdf", "text": "hola mundo",
            }),
            "output_protocol": "structured", "output_max_bytes": settings.SKILL_OUTPUT_MAX_BYTES,
            "output_max_count": 5, "skill_operation": "create", "validated_operation": "create",
        })
        process_queue(root, runtime_check=validate_runtime, image=os.environ.get("SKILL_TEST_IMAGE"))
        outcome = run_result(root, self.run)
        self.assertEqual(outcome["status"], "complete", outcome)
        delivery, = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()["artifacts"]
        self.assertEqual(delivery["name"], "hola_mundo.pdf")
        self.assertTrue(self.client.get(delivery["url"]).content.startswith(b"%PDF-"))

    def test_pdf_creation_requires_a_delivered_artifact(self):
        from superharry.skill_jobs import run_result

        self.run.skill_name = "pdf"
        self.run.operation = "create"
        self.run.save()
        root = Path(self.folder.name)
        (root / f"{self.run.job_id}.skill-result").write_text('{"status":"complete","output":"Created."}')
        self.assertEqual(run_result(root, self.run)["reason"], "missing_artifact")

    def test_larger_than_legacy_artifact_limit_is_delivered(self):
        from superharry.skill_jobs import run_result

        root = Path(self.folder.name)
        self.write_result("complete")
        payload = b"x" * (3 * 1024 * 1024)
        (root / f"{self.run.job_id}.skill-artifacts").write_text(json.dumps({
            "generation": 0, "files": [{"name": "report.pdf", "data": base64.b64encode(payload).decode()}],
        }))
        self.assertEqual(run_result(root, self.run)["status"], "complete")
        self.assertEqual(bytes(self.run.artifacts.get().payload), payload)

    def test_uncertain_started_run_is_actionable_in_originating_reply(self):
        self.run.lifecycle_uncertain = True
        self.run.save(update_fields=("lifecycle_uncertain",))

        response = self.client.get(f"/chat/{self.conversation.pk}/")

        self.assertContains(response, "Skill outcome uncertain")
        self.assertContains(response, f"/skill-runs/{self.run.job_id}/retry/")
        self.assertContains(response, "Retry")

    def test_owner_retry_endpoint_is_explicit_and_deduplicates_replay(self):
        from superharry.models import ChatInput, SkillOutbox

        prompt = Message.objects.create(
            conversation=self.conversation,
            role="user",
            content="Convert document.pdf",
        )
        self.reply.prompt = prompt
        self.reply.save(update_fields=("prompt",))
        selected = ChatInput.objects.create(
            owner=self.owner,
            message=prompt,
            name="document.pdf",
            media_type="application/pdf",
            payload=b"%PDF-synthetic",
        )
        self.run.skill_name = "convert"
        self.run.repository_skill = True
        self.run.execution_payload = {
            "runtime": "office-converter",
            "operation": "run",
            "input": '{"operation":"pdf-to-docx","parameters":{"dpi":150}}',
        }
        self.run.selected_input_ids = [selected.pk]
        self.run.lifecycle_uncertain = True
        self.run.save(update_fields=("skill_name", "repository_skill", "execution_payload", "selected_input_ids", "lifecycle_uncertain"))

        with override_settings(SKILL_SPOOL=self.folder.name):
            first = self.client.post(f"/skill-runs/{self.run.job_id}/retry/")
            second = self.client.post(f"/skill-runs/{self.run.job_id}/retry/")

        self.assertEqual(first.status_code, 302)
        self.assertEqual(second.status_code, 302)
        self.run.refresh_from_db()
        replacement = self.run.retry_run
        self.assertEqual(first.url, f"/skill-runs/{replacement.job_id}/")
        self.assertEqual(second.url, f"/skill-runs/{replacement.job_id}/")
        self.assertEqual(SkillRun.objects.filter(retry_of=self.run).count(), 1)
        self.assertEqual(SkillOutbox.objects.filter(execution=replacement).count(), 1)

    def test_status_exposes_queued_running_completed_and_failed_states(self):
        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertTrue(payload["pending"])
        self.assertEqual(payload["status"], "queued")

        (Path(self.folder.name) / f"{self.run.job_id}.skill-running").write_text("{}")
        (Path(self.folder.name) / ".skill-worker-heartbeat").write_text("alive", encoding="ascii")
        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertTrue(payload["pending"])
        self.assertEqual(payload["status"], "running")
        self.assertFalse(payload["uncertain"])

        self.write_result("complete")
        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertFalse(payload["pending"])
        self.assertEqual(payload["status"], "complete")

        self.run.artifacts_imported = False
        self.run.save(update_fields=("artifacts_imported",))
        self.run.artifacts.all().delete()
        self.write_result("failed")
        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertFalse(payload["pending"])
        self.assertEqual(payload["status"], "failed")

    def test_accepted_job_is_offline_when_worker_has_no_fresh_heartbeat(self):
        root = Path(self.folder.name)
        (root / f"{self.run.job_id}.skill-input").write_text(
            json.dumps({"operation": "pdf_to_docx"}),
            encoding="utf-8",
        )

        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertTrue(payload["pending"])
        self.assertEqual(payload["status"], "offline")

        detail = self.client.get(f"/skill-runs/{self.run.job_id}/")
        self.assertContains(detail, "Worker offline")
        self.assertContains(detail, "remains queued")

    def test_imports_results_once_and_enforces_owner(self):
        self.write_result("complete")
        status = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertFalse(status["pending"])
        self.assertEqual(len(status["artifacts"]), 1)
        url = status["artifacts"][0]["url"]
        self.assertEqual(self.client.get(url).content, b"private result")
        self.assertEqual(self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()["artifacts"], status["artifacts"])
        self.assertEqual(SkillArtifact.objects.count(), 1)
        chat = self.client.get(f"/chat/{self.conversation.pk}/")
        self.assertContains(chat, 'data-result-name="report.pdf"', count=1)
        self.assertFalse((Path(self.folder.name) / f"{self.run.job_id}.skill-artifacts").exists())
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="artifact-other"))
        self.assertEqual(other.get(url).status_code, 404)
        self.assertEqual(other.get(f"/skill-runs/{self.run.job_id}/artifacts/").status_code, 404)
        self.conversation.delete()
        self.assertFalse(SkillArtifact.objects.exists())

    def test_failed_and_timed_out_output_is_marked_partial(self):
        for status in ("failed", "timeout"):
            with self.subTest(status=status):
                self.run.artifacts_imported = False
                self.run.save(update_fields=("artifacts_imported",))
                self.run.artifacts.all().delete()
                self.write_result(status)
                payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
                self.assertEqual(payload["status"], status)
                self.assertTrue(payload["artifacts"][0]["partial"])

    def test_failed_result_status_exposes_owner_scoped_notice_fields(self):
        root = Path(self.folder.name)
        (root / f"{self.run.job_id}.skill-result").write_text(json.dumps({
            "status": "failed",
            "reason": "worker_error",
            "message": "The worker could not open the input.",
        }))

        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()

        self.assertEqual(payload["status"], "failed")
        self.assertEqual(payload["reason"], "worker_error")
        self.assertEqual(payload["message"], "The worker could not open the input.")
        self.assertEqual(payload["skill_name"], "demo")
        self.assertEqual(payload["result_url"], f"/skill-runs/{self.run.job_id}/")

    def test_invalid_spool_is_not_imported(self):
        self.write_result("complete")
        path = Path(self.folder.name) / f"{self.run.job_id}.skill-artifacts"
        path.write_text(json.dumps({"generation": 0, "files": [{"name": "../bad", "data": "YQ=="}]}))
        payload = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()
        self.assertTrue(payload["pending"])
        self.assertFalse(SkillArtifact.objects.exists())

    def test_deleted_conversation_cleans_finished_orphan_spool(self):
        from superharry.skill_jobs import discard_orphan_artifacts
        self.write_result("complete")
        path = Path(self.folder.name) / f"{self.run.job_id}.skill-artifacts"
        self.conversation.delete()
        discard_orphan_artifacts(Path(self.folder.name))
        self.assertFalse(path.exists())

    def test_overwrite_version_group_move_and_delete(self):
        self.write_result("complete")
        first = self.client.get(f"/skill-runs/{self.run.job_id}/artifacts/").json()['artifacts'][0]
        original = SkillArtifact.objects.get()
        original_url = first['url']

        def deliver(name, data):
            reply = Message.objects.create(conversation=self.conversation, role='assistant', content='Next')
            run = SkillRun.objects.create(owner=self.owner, reply=reply, skill_name='demo', repository_skill=True)
            root = Path(self.folder.name)
            (root / f'{run.job_id}.skill-result').write_text(json.dumps({'status': 'complete', 'output': 'done'}))
            (root / f'{run.job_id}.skill-artifacts').write_text(json.dumps({'generation': 0, 'files': [{'name': name, 'data': base64.b64encode(data).decode()}]}))
            return self.client.get(f'/skill-runs/{run.job_id}/artifacts/').json()

        replacement = deliver('report.pdf', b'updated')
        self.assertEqual(replacement['artifacts'][0]['url'], original_url)
        self.assertEqual(self.client.get(original_url).content, b'updated')
        same = deliver('report.pdf', b'updated')
        self.assertEqual(same['artifacts'], [])
        version = deliver('report_ver10.pdf', b'version ten')
        second = SkillArtifact.objects.get(name='report_ver10.pdf')
        original.refresh_from_db()
        self.assertEqual(original.group_id, second.group_id)
        self.assertEqual(self.client.get(version['artifacts'][0]['url']).content, b'version ten')
        files_url = f'/chat/{self.conversation.pk}/files/'
        self.assertContains(self.client.get(files_url), 'report_ver10.pdf')
        self.client.post(f'/chat/{self.conversation.pk}/files/{second.pk}/move/', {'group': 'new'})
        second.refresh_from_db()
        self.assertNotEqual(original.group_id, second.group_id)
        self.client.post(f'/chat/{self.conversation.pk}/files/{second.pk}/move/', {'group': original.group_id})
        second.refresh_from_db()
        self.assertEqual(original.group_id, second.group_id)
        deletion = f'/chat/{self.conversation.pk}/groups/{original.group_id}/delete/'
        confirmation = self.client.get(deletion, follow=True)
        self.assertContains(confirmation, '2 files')
        token = confirmation.context['token']
        other = Client()
        other.force_login(get_user_model().objects.create_user(username='group-other'))
        self.assertEqual(other.get(deletion).status_code, 404)
        self.assertEqual(other.post(f'/chat/{self.conversation.pk}/files/{second.pk}/move/', {'group': 'new'}).status_code, 404)
        self.client.post('/files/delete/', {'token': token})
        self.assertEqual(self.client.get(original_url).status_code, 404)
        self.assertTrue(self.client.get(f'/skill-runs/{self.run.job_id}/artifacts/').json()['artifacts'][0]['removed'])
        self.assertFalse(SkillArtifact.objects.exists())

    def test_same_name_overwrite_targets_selected_artifact(self):
        first = SkillArtifact.objects.create(run=self.run, name='same.pdf', payload=b'first')
        reply = Message.objects.create(conversation=self.conversation, role='assistant', content='Other')
        old = SkillRun.objects.create(owner=self.owner, reply=reply, skill_name='old', repository_skill=True)
        selected = SkillArtifact.objects.create(run=old, name='same.pdf', payload=b'second')
        latest = SkillRun.objects.create(owner=self.owner, reply=reply, skill_name='edit', repository_skill=True, selected_artifact_ids=[selected.pk])
        root = Path(self.folder.name)
        (root / f'{latest.job_id}.skill-result').write_text(json.dumps({'status': 'complete', 'output': 'done'}))
        (root / f'{latest.job_id}.skill-artifacts').write_text(json.dumps({'generation': 0, 'files': [{'name': 'same.pdf', 'data': base64.b64encode(b'updated').decode()}]}))
        self.client.get(f'/skill-runs/{latest.job_id}/artifacts/')
        first.refresh_from_db()
        selected.refresh_from_db()
        self.assertEqual(bytes(first.payload), b'first')
        self.assertEqual(bytes(selected.payload), b'updated')
