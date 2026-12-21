import json
from pathlib import Path
from tempfile import TemporaryDirectory
import time

from django.contrib.auth import get_user_model
from django.test import TestCase, TransactionTestCase

from superharry.models import (
    ChatInput,
    Conversation,
    Message,
    SkillPreparation,
    SkillRun,
    VmSkill,
)
from superharry.models import SkillOutbox
from superharry.skill_lifecycle import (
    LifecycleError,
    cancel_account_work,
    definition_fingerprint,
    preparation_status,
    request_execution,
    request_preparation,
    retry_execution,
    run_status,
    update_definition,
)
from superharry.skill_jobs import dispatch_one


class OperationDispatchTests(TransactionTestCase):
    def test_dispatch_rejects_unowned_or_unselected_input(self):
        owner = get_user_model().objects.create_user(username="dispatch-input-owner")
        skill = VmSkill.objects.create(owner=owner, name="dispatch-input", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read", "file_selection": {"count": 0}}])
        SkillPreparation.objects.create(skill=skill, fingerprint=definition_fingerprint(skill), payload={"entrypoint": "main.py"})
        run = SkillRun.objects.create(owner=owner, skill=skill, skill_name=skill.name, operation="read")
        payload = {"input": '{"operation":"read"}', "skill_operation": "read", "validated_operation": "read", "entrypoint": "main.py", "files": skill.files, "input_files": [{"id": 123, "name": "secret.pdf", "data": "eA=="}]}
        SkillOutbox.objects.create(job_id=run.job_id, requested_by=owner, execution=run, payload=payload)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.assertFalse(dispatch_one(run.job_id))
            self.assertFalse(Path(directory, f"{run.job_id}.skill-input").exists())

    def test_dispatch_rejects_stale_definition(self):
        owner = get_user_model().objects.create_user(username="dispatch-stale-owner")
        skill = VmSkill.objects.create(owner=owner, name="dispatch-stale", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read"}])
        SkillPreparation.objects.create(skill=skill, fingerprint="stale", payload={"entrypoint": "main.py"})
        run = SkillRun.objects.create(owner=owner, skill=skill, skill_name=skill.name, operation="read")
        payload = {"input": '{"operation":"read"}', "skill_operation": "read", "validated_operation": "read", "entrypoint": "main.py", "files": skill.files}
        SkillOutbox.objects.create(job_id=run.job_id, requested_by=owner, execution=run, payload=payload)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.assertFalse(dispatch_one(run.job_id))
            self.assertFalse(Path(directory, f"{run.job_id}.skill-input").exists())

    def test_dispatch_rejects_changed_operation_handler(self):
        owner = get_user_model().objects.create_user(username="dispatch-owner")
        skill = VmSkill.objects.create(owner=owner, name="dispatch-test", purpose="Example", instructions="Run", files={"main.py": "print(1)", "read.py": "print(2)"}, dependencies=[], operations=[{"name": "read", "handler": "read.py"}])
        run = SkillRun.objects.create(owner=owner, skill=skill, skill_name=skill.name, operation="read")
        payload = {"input": '{"operation":"read"}', "skill_operation": "read", "validated_operation": "read", "entrypoint": "main.py", "files": skill.files}
        SkillOutbox.objects.create(job_id=run.job_id, requested_by=owner, execution=run, payload=payload)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.assertFalse(dispatch_one(run.job_id))
            self.assertFalse(Path(directory, f"{run.job_id}.skill-input").exists())
            self.assertIn('"invalid_dispatch"', Path(directory, f"{run.job_id}.skill-result").read_text())


class SkillLifecycleStatusTests(TestCase):
    def test_preparation_rejects_conflicting_guidance_references(self):
        owner = get_user_model().objects.create_user(username="conflicting-guidance-owner")
        skill = VmSkill.objects.create(owner=owner, name="conflicting-guidance", purpose="Example", instructions="Run", files={"main.py": "print(1)", "safe.md": "Guidance"}, dependencies=[], operations=[{"name": "read", "guidance": "safe.md"}], references={"read": "../unsafe.md"})
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError):
                request_preparation(skill, owner, "main.py")
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_preparation_rejects_invalid_operation_payload_schema(self):
        owner = get_user_model().objects.create_user(username="payload-schema-owner")
        skill = VmSkill.objects.create(owner=owner, name="payload-schema", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read", "payload": {"allowed": ["operation"], "required": ["operation", "text"]}}])
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError):
                request_preparation(skill, owner, "main.py")
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_preparation_rejects_operation_permission_expansion(self):
        owner = get_user_model().objects.create_user(username="permission-owner")
        skill = VmSkill.objects.create(owner=owner, name="permission-test", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read", "allowed_tools": ["network"]}])
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError):
                request_preparation(skill, owner, "main.py")
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_operation_rejects_wrong_file_count_before_creating_run(self):
        owner = get_user_model().objects.create_user(username="selection-owner")
        skill = VmSkill.objects.create(owner=owner, name="selection-test", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read", "file_selection": {"count": 1, "formats": ["pdf"]}}])
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(skill=skill, fingerprint=definition_fingerprint(skill), payload={"operation": "prepare", "files": skill.files, "entrypoint": "main.py", "dependencies": [], "wheels": {}})
            Path(directory, f"{preparation.job_id}.skill-result").write_text('{"status":"complete"}', encoding="utf-8")
            with self.assertRaises(LifecycleError):
                request_execution(skill, owner, '{"operation":"read"}')
        self.assertFalse(SkillRun.objects.filter(skill=skill).exists())

    def test_operation_rejects_wrong_file_format_before_creating_run(self):
        from types import SimpleNamespace
        owner = get_user_model().objects.create_user(username="format-owner")
        skill = VmSkill.objects.create(owner=owner, name="format-test", purpose="Example", instructions="Run", files={"main.py": "print(1)"}, dependencies=[], operations=[{"name": "read", "file_selection": {"count": 1, "formats": ["pdf"]}}])
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(skill=skill, fingerprint=definition_fingerprint(skill), payload={"operation": "prepare", "files": skill.files, "entrypoint": "main.py", "dependencies": [], "wheels": {}})
            Path(directory, f"{preparation.job_id}.skill-result").write_text('{"status":"complete"}', encoding="utf-8")
            with self.assertRaises(LifecycleError):
                request_execution(skill, owner, '{"operation":"read"}', selected_files=[SimpleNamespace(name="example.txt")])
        self.assertFalse(SkillRun.objects.filter(skill=skill).exists())

    def test_preparation_rejects_unknown_operation_handler(self):
        owner = get_user_model().objects.create_user(username="invalid-handler-owner")
        skill = VmSkill.objects.create(
            owner=owner, name="invalid-handler", purpose="Example", instructions="Run",
            files={"main.py": "print(input())"}, dependencies=[],
            operations=[{"name": "read", "handler": "missing.py"}],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError):
                request_preparation(skill, owner, "main.py")
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_preparation_rejects_cross_operation_handler_alias(self):
        owner = get_user_model().objects.create_user(username="cross-handler-owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="cross-handler",
            purpose="Example",
            instructions="Run",
            files={"main.py": "print(input())", "create.py": "print('create')"},
            dependencies=[],
            operations=[
                {"name": "read", "handler": "read"},
                {"name": "create", "handler": "read"},
            ],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError) as failure:
                request_preparation(skill, owner, "main.py")
        self.assertEqual(failure.exception.status, 400)
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_preparation_rejects_malformed_dependency_specification(self):
        owner = get_user_model().objects.create_user(username="dependency-owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="dependency-example",
            purpose="Example",
            instructions="Run",
            files={"main.py": "print(input())"},
            dependencies=["reportlab; python_version < '3.10'"],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError) as failure:
                request_preparation(skill, owner, "main.py")
        self.assertEqual(failure.exception.status, 400)
        self.assertFalse(SkillPreparation.objects.filter(skill=skill).exists())

    def test_retry_execution_preserves_selection_revalidates_access_and_deduplicates(self):
        owner = get_user_model().objects.create_user(username="retry-owner")
        other = get_user_model().objects.create_user(username="retry-other")
        conversation = Conversation.objects.create(owner=owner, title="Retry")
        prompt = Message.objects.create(
            conversation=conversation,
            role="user",
            content="Convert this PDF",
        )
        reply = Message.objects.create(
            conversation=conversation,
            prompt=prompt,
            role="assistant",
            content="Running",
            complete=False,
        )
        selected = ChatInput.objects.create(
            owner=owner,
            message=prompt,
            name="document.pdf",
            media_type="application/pdf",
            payload=b"%PDF-synthetic",
        )
        original = SkillRun.objects.create(
            owner=owner,
            reply=reply,
            skill_name="convert",
            repository_skill=True,
            execution_payload={
                "runtime": "office-converter",
                "operation": "run",
                "input": '{"operation":"pdf-to-docx","parameters":{"dpi":150}}',
            },
            selected_input_ids=[selected.pk],
            lifecycle_uncertain=True,
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            replacement = retry_execution(original, owner)
            repeated = retry_execution(original, owner)

            self.assertEqual(replacement.pk, repeated.pk)
            self.assertEqual(replacement.reply_id, reply.pk)
            self.assertEqual(replacement.execution_payload["input"], original.execution_payload["input"])
            payload = SkillOutbox.objects.get(job_id=replacement.job_id).payload
            self.assertEqual(payload["input_files"][0]["id"], selected.pk)
            self.assertEqual(payload["input_files"][0]["name"], "document.pdf")

            original.owner = other
            original.save(update_fields=("owner",))
            with self.assertRaises(LifecycleError) as denied:
                retry_execution(original, owner)
            self.assertEqual(denied.exception.status, 404)

    def test_retry_execution_preserves_legacy_docx_alias_history(self):
        owner = get_user_model().objects.create_user(username="docx-retry-owner")
        conversation = Conversation.objects.create(owner=owner, title="Legacy DOCX retry")
        prompt = Message.objects.create(
            conversation=conversation,
            role="user",
            content="Read the earlier DOCX",
        )
        reply = Message.objects.create(
            conversation=conversation,
            prompt=prompt,
            role="assistant",
            content="Running",
            complete=False,
        )
        selected = ChatInput.objects.create(
            owner=owner,
            message=prompt,
            name="earlier.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            payload=b"PK synthetic",
        )
        original = SkillRun.objects.create(
            owner=owner,
            reply=reply,
            skill_name="read-docx",
            repository_skill=True,
            operation="read",
            execution_payload={
                "operation": "run",
                "entrypoint": "main.py",
                "input": '{"operation":"read"}',
                "dependencies": [],
                "wheels": {},
                "output_protocol": "structured",
            },
            selected_input_ids=[selected.pk],
            lifecycle_uncertain=True,
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            replacement = retry_execution(original, owner)

        self.assertEqual(replacement.skill_name, "read-docx")
        self.assertEqual(replacement.operation, "read")
        payload = SkillOutbox.objects.get(job_id=replacement.job_id).payload
        self.assertEqual(payload["input"], '{"operation":"read"}')
        self.assertEqual(payload["input_files"][0]["id"], selected.pk)
        self.assertEqual(payload["input_files"][0]["name"], "earlier.docx")

    def test_retry_execution_preserves_saved_calls_for_all_document_aliases(self):
        owner = get_user_model().objects.create_user(username="document-alias-history-owner")
        conversation = Conversation.objects.create(owner=owner, title="Document alias history")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier document calls")
        reply = Message.objects.create(
            conversation=conversation,
            prompt=prompt,
            role="assistant",
            content="Running",
            complete=False,
        )
        cases = (
            ("read-pdf", "pdf", "read", "earlier.pdf", "application/pdf"),
            ("create-pdf", "pdf", "create", None, "application/pdf"),
            ("read-docx", "docx", "read", "earlier.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("create-docx", "docx", "create", None, "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
            ("read-xlsx", "xlsx", "read", "earlier.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
            ("create-xlsx", "xlsx", "create", None, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        )
        for alias, canonical, operation, filename, media_type in cases:
            with self.subTest(alias=alias):
                selected_ids = []
                if filename is not None:
                    selected = ChatInput.objects.create(
                        owner=owner,
                        message=prompt,
                        name=filename,
                        media_type=media_type,
                        payload=b"PK synthetic",
                    )
                    selected_ids = [selected.pk]
                original = SkillRun.objects.create(
                    owner=owner,
                    reply=reply,
                    skill_name=alias,
                    repository_skill=True,
                    operation=operation,
                    execution_payload={
                        "operation": "run",
                        "entrypoint": "main.py",
                        "input": json.dumps({"operation": operation}),
                        "dependencies": [],
                        "wheels": {},
                        "output_protocol": "structured",
                    },
                    selected_input_ids=selected_ids,
                    lifecycle_uncertain=True,
                )
                with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
                    replacement = retry_execution(original, owner)
                self.assertEqual(replacement.skill_name, alias)
                self.assertEqual(replacement.operation, operation)
                payload = SkillOutbox.objects.get(job_id=replacement.job_id).payload
                self.assertEqual(json.loads(payload["input"])["operation"], operation)
                if filename is not None:
                    self.assertEqual(payload["input_files"][0]["name"], filename)
                else:
                    self.assertEqual(payload.get("input_files", []), [])

    def test_worker_availability_uses_a_fresh_heartbeat_independently_of_spool_configuration(self):
        from superharry.skill_jobs import worker_available

        with TemporaryDirectory() as directory:
            spool = Path(directory)
            self.assertFalse(worker_available(spool))

            heartbeat = spool / ".skill-worker-heartbeat"
            heartbeat.write_text("alive", encoding="ascii")
            self.assertTrue(worker_available(spool))

            stale = time.time() - 60
            heartbeat.touch()
            import os
            os.utime(heartbeat, (stale, stale))
            self.assertFalse(worker_available(spool))

    def test_pending_run_is_offline_when_worker_heartbeat_is_stale(self):
        owner = get_user_model().objects.create_user(username="owner")
        run = SkillRun.objects.create(
            owner=owner,
            skill_name="convert",
            repository_skill=True,
        )
        SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=owner,
            execution=run,
            payload={"operation": "pdf_to_docx"},
        )

        with TemporaryDirectory() as directory:
            spool = Path(directory)
            self.assertEqual(run_status(run, spool), "offline")

 
class SkillLifecycleRecoveryTests(TransactionTestCase):
    def test_stopped_worker_preserves_input_and_restored_worker_recovers_original_run(self):
        owner = get_user_model().objects.create_user(username="owner")
        run = SkillRun.objects.create(
            owner=owner,
            skill_name="convert",
            repository_skill=True,
        )
        outbox = SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=owner,
            execution=run,
            payload={"operation": "pdf_to_docx", "input": "synthetic.pdf"},
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            spool = Path(directory)
            self.assertTrue(dispatch_one(run.job_id))
            self.assertFalse(SkillOutbox.objects.filter(pk=outbox.pk).exists())
            self.assertTrue((spool / f"{run.job_id}.skill-input").is_file())
            self.assertEqual(run_status(run, spool), "offline")

            (spool / ".skill-worker-heartbeat").write_text("alive", encoding="ascii")
            (spool / f"{run.job_id}.skill-result").write_text(
                '{"status":"complete","output":"converted","generation":0}',
                encoding="utf-8",
            )
            self.assertEqual(run_status(run, spool), "complete")

    def test_definition_change_invalidates_a_completed_preparation(self):
        owner = get_user_model().objects.create_user(username="owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Draft",
            files={"main.py": "print('first')"},
            dependencies=[],
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(
                skill=skill,
                fingerprint=definition_fingerprint(skill),
                payload={},
            )
            Path(directory, f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete"}',
                encoding="utf-8",
            )

            self.assertEqual(preparation_status(skill), "Prepared")

            skill.instructions = "Changed"
            self.assertEqual(preparation_status(skill), "Preparation required")

    def test_single_purpose_local_skill_still_accepts_plain_text(self):
        owner = get_user_model().objects.create_user(username="plain-owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="plain",
            purpose="Plain text",
            instructions="Accept plain text",
            files={"main.py": "print(input())"},
            dependencies=[],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(
                skill=skill,
                fingerprint=definition_fingerprint(skill),
                payload={
                    "operation": "prepare",
                    "files": skill.files,
                    "entrypoint": "main.py",
                    "input": "",
                    "dependencies": [],
                    "wheels": {},
                },
            )
            Path(directory, f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete"}',
                encoding="utf-8",
            )

            run = request_execution(skill, owner, "plain text")

        self.assertEqual(run.operation, "")
        self.assertEqual(run.execution_payload["input"], "plain text")

    def test_repository_dispatch_preserves_pdf_operation_and_owner_selection(self):
        owner = get_user_model().objects.create_user(username="pdf-dispatch-owner")
        pdf_source = (
            Path(__file__).resolve().parent.parent
            / "superharry"
            / "skills"
            / "pdf"
            / "main.py"
        ).read_text(encoding="utf-8")
        run = SkillRun.objects.create(
            owner=owner,
            skill_name="pdf",
            repository_skill=True,
            operation="read",
            selected_input_ids=[17],
        )
        payload = {
            "operation": "run",
            "files": {"main.py": pdf_source},
            "entrypoint": "main.py",
            "input": '{"operation":"read"}',
            "dependencies": [],
            "wheels": {},
            "output_protocol": "structured",
            "skill_operation": "read",
            "validated_operation": "read",
            "input_files": [{
                "id": 17,
                "name": "owned.pdf",
                "data": "JVBERi0=",
            }],
            "requires_file_inputs": True,
        }
        outbox = SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=owner,
            execution=run,
            payload=payload,
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.assertTrue(dispatch_one(run.job_id))
            queued = Path(directory, f"{run.job_id}.skill-input")
            self.assertTrue(queued.is_file())
            self.assertEqual(outbox.__class__.objects.filter(job_id=run.job_id).count(), 0)

    def test_repository_dispatch_validates_docx_operations_aliases_and_owner_selection(self):
        from superharry.skill_jobs import validate_repository_operation_dispatch

        owner = get_user_model().objects.create_user(username="docx-dispatch-owner")
        docx_source = (
            Path(__file__).resolve().parent.parent
            / "superharry"
            / "skills"
            / "docx"
            / "main.py"
        ).read_text(encoding="utf-8")

        read_run = SkillRun.objects.create(
            owner=owner,
            skill_name="docx",
            repository_skill=True,
            operation="read",
            selected_input_ids=[17],
        )
        read_payload = {
            "operation": "run",
            "files": {"main.py": docx_source},
            "entrypoint": "main.py",
            "input": '{"operation":"read"}',
            "dependencies": [],
            "wheels": {},
            "output_protocol": "structured",
            "skill_operation": "read",
            "validated_operation": "read",
            "input_files": [{
                "id": 17,
                "name": "owned.docx",
                "data": "UEsgc3ludGhldGlj",
            }],
            "requires_file_inputs": True,
        }
        validate_repository_operation_dispatch(read_run, read_payload)

        with self.assertRaisesRegex(ValueError, "not owned"):
            foreign_payload = dict(read_payload)
            foreign_payload["input_files"] = [{
                "id": 18,
                "name": "foreign.docx",
                "data": "UEsgZm9yZWlnbg==",
            }]
            validate_repository_operation_dispatch(read_run, foreign_payload)

        create_run = SkillRun.objects.create(
            owner=owner,
            skill_name="docx",
            repository_skill=True,
            operation="create",
        )
        create_payload = {
            "operation": "run",
            "files": {"main.py": docx_source},
            "entrypoint": "main.py",
            "input": '{"operation":"create","filename":"report.docx","title":"Title","text":"Body"}',
            "dependencies": [],
            "wheels": {},
            "output_protocol": "structured",
            "skill_operation": "create",
            "validated_operation": "create",
        }
        validate_repository_operation_dispatch(create_run, create_payload)

        invalid_payloads = (
            '{"operation":"create","filename":"../escape.docx","title":"Title","text":"Body"}',
            '{"operation":"create","filename":"report.docx","title":7,"text":"Body"}',
            '{"operation":"create","filename":"report.docx","title":"T","text":7}',
            '{"operation":"create","filename":"report.docx","title":"' + ("T" * 201) + '","text":"Body"}',
            '{"operation":"create","filename":"report.docx","title":"T","text":"' + ("x" * 20001) + '"}',
            '{"operation":"create","filename":"report.docx","title":"T","text":"Body","extra":true}',
        )
        for input_text in invalid_payloads:
            with self.subTest(input_text=input_text[:80]):
                invalid = dict(create_payload)
                invalid["input"] = input_text
                with self.assertRaises(ValueError):
                    validate_repository_operation_dispatch(create_run, invalid)

        alias_run = SkillRun.objects.create(
            owner=owner,
            skill_name="read-docx",
            repository_skill=True,
            operation="read",
            selected_input_ids=[17],
        )
        alias_payload = dict(read_payload)
        alias_payload["input"] = '{"operation":"read"}'
        validate_repository_operation_dispatch(alias_run, alias_payload)
        conflict_payload = dict(alias_payload)
        conflict_payload["input"] = '{"operation":"create","text":"wrong"}'
        with self.assertRaisesRegex(ValueError, "fixes operation read"):
            validate_repository_operation_dispatch(alias_run, conflict_payload)

    def test_local_operation_declaration_rejects_unknown_operation(self):
        owner = get_user_model().objects.create_user(username="operation-owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="two-operation",
            purpose="Two operations",
            instructions="Run declared operations",
            files={"main.py": "print(input())"},
            dependencies=[],
            operations=[
                {"name": "read", "handler": "read"},
                {"name": "create", "handler": "create"},
            ],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(
                skill=skill,
                fingerprint=definition_fingerprint(skill),
                payload={
                    "operation": "prepare",
                    "files": skill.files,
                    "entrypoint": "main.py",
                    "input": "",
                    "dependencies": [],
                    "wheels": {},
                },
            )
            Path(directory, f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete"}',
                encoding="utf-8",
            )

            with self.assertRaises(LifecycleError) as failure:
                request_execution(skill, owner, '{"operation":"merge"}')

        self.assertEqual(failure.exception.status, 400)
        self.assertIn("Unsupported operation", str(failure.exception))
        self.assertFalse(SkillRun.objects.exists())

    def test_dispatch_rejects_a_skill_after_its_preparation_is_stale(self):
        from superharry.skill_jobs import validate_local_operation_dispatch

        owner = get_user_model().objects.create_user(username="dispatch-stale-owner")
        source = ChatInput.objects.create(
            owner=owner, name="source.pdf", media_type="application/pdf", payload=b"%PDF-",
        )
        skill = VmSkill.objects.create(
            owner=owner,
            name="stale-dispatch",
            purpose="Stale dispatch",
            instructions="Original",
            files={"main.py": "print(input())"},
            dependencies=[],
            operations=[
                {
                    "name": "read",
                    "handler": "read",
                    "file_selection": {"count": 1, "formats": ["pdf"]},
                },
            ],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(
                skill=skill,
                fingerprint=definition_fingerprint(skill),
                payload={"operation": "prepare", "entrypoint": "main.py"},
            )
            (Path(directory) / f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete"}',
                encoding="utf-8",
            )
            run = SkillRun.objects.create(
                owner=owner,
                skill=skill,
                skill_name=skill.name,
                operation="read",
                execution_payload={"input": '{"operation":"read"}'},
                selected_input_ids=[source.pk],
            )
            payload = {
                "operation": "run",
                "entrypoint": "main.py",
                "files": {"main.py": "print(input())"},
                "input": '{"operation":"read"}',
                "validated_operation": "read",
                "skill_operation": "read",
                "input_files": [{"id": source.pk, "name": "source.pdf", "data": "JVBERi0="}],
            }
            validate_local_operation_dispatch(run, payload)

            with self.assertRaisesRegex(ValueError, "selected files changed"):
                validate_local_operation_dispatch(run, {
                    **payload,
                    "input_files": [{**payload["input_files"][0], "data": "YWJj"}],
                })

            skill.instructions = "Changed"
            skill.save(update_fields=("instructions",))
            with self.assertRaises(ValueError) as stale:
                validate_local_operation_dispatch(run, payload)

        self.assertIn("stale", str(stale.exception).lower())

    def test_preparation_rejects_unsafe_or_malformed_operation_declarations(self):
        owner = get_user_model().objects.create_user(username="declaration-owner")
        unsafe = VmSkill.objects.create(
            owner=owner,
            name="unsafe-guidance",
            purpose="Unsafe guidance",
            instructions="Shared",
            files={
                "main.py": "print(input())",
                "references/UPSTREAM-SKILL.md": "Unrelated upstream guide",
            },
            dependencies=[],
            operations=[
                {
                    "name": "read",
                    "handler": "read",
                    "guidance": "references/UPSTREAM-SKILL.md",
                    "file_selection": {"count": 1, "formats": ["pdf"]},
                },
            ],
            references={"read": "references/UPSTREAM-SKILL.md"},
        )
        malformed = VmSkill.objects.create(
            owner=owner,
            name="malformed-selection",
            purpose="Malformed selection",
            instructions="Shared",
            files={"main.py": "print(input())"},
            dependencies=[],
            operations=[
                {
                    "name": "read",
                    "handler": "read",
                    "file_selection": {"count": "one", "formats": ["pdf"]},
                },
            ],
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError) as unsafe_failure:
                request_preparation(unsafe, owner, "main.py")
            self.assertEqual(unsafe_failure.exception.status, 400)

            with self.assertRaises(LifecycleError) as malformed_failure:
                request_preparation(malformed, owner, "main.py")
            self.assertEqual(malformed_failure.exception.status, 400)

        self.assertFalse(SkillPreparation.objects.filter(
            skill__in=(unsafe, malformed),
        ).exists())

    def test_local_operation_file_selection_is_checked_before_dispatch(self):
        owner = get_user_model().objects.create_user(username="file-operation-owner")
        conversation = Conversation.objects.create(owner=owner, title="Files")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Choose")
        wrong_format = ChatInput.objects.create(
            owner=owner,
            message=prompt,
            conversation=conversation,
            name="wrong.txt",
            media_type="text/plain",
            payload=b"wrong",
        )
        skill = VmSkill.objects.create(
            owner=owner,
            name="pdf-two-operation",
            purpose="PDF operations",
            instructions="Shared",
            files={"main.py": "print(input())"},
            dependencies=[],
            operations=[
                {
                    "name": "read",
                    "handler": "read",
                    "file_selection": {"formats": ["pdf"], "count": 1},
                },
                {
                    "name": "create",
                    "handler": "create",
                    "file_selection": {"count": 0},
                },
            ],
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            preparation = SkillPreparation.objects.create(
                skill=skill,
                fingerprint=definition_fingerprint(skill),
                payload={
                    "operation": "prepare",
                    "files": skill.files,
                    "entrypoint": "main.py",
                    "input": "",
                    "dependencies": [],
                    "wheels": {},
                },
            )
            Path(directory, f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete"}',
                encoding="utf-8",
            )

            with self.assertRaises(LifecycleError) as wrong:
                request_execution(
                    skill,
                    owner,
                    '{"operation":"read"}',
                    selected_files=(wrong_format,),
                )
            self.assertEqual(wrong.exception.status, 400)
            self.assertIn("PDF", str(wrong.exception))

            with self.assertRaises(LifecycleError) as missing:
                request_execution(skill, owner, '{"operation":"read"}')
            self.assertEqual(missing.exception.status, 400)

            with self.assertRaises(LifecycleError) as extra:
                request_execution(
                    skill,
                    owner,
                    '{"operation":"create"}',
                    selected_files=(wrong_format,),
                )
            self.assertEqual(extra.exception.status, 400)

        self.assertFalse(SkillRun.objects.exists())

    def test_stale_preparation_cannot_start_an_execution(self):
        owner = get_user_model().objects.create_user(username="owner")
        runner = get_user_model().objects.create_user(username="runner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Original",
            files={"main.py": "print('original')"},
            dependencies=[],
        )
        SkillPreparation.objects.create(
            skill=skill,
            fingerprint="stale",
            payload={"entrypoint": "main.py"},
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError) as failure:
                request_execution(skill, runner, "input")

        self.assertEqual(failure.exception.status, 409)
        self.assertFalse(SkillRun.objects.exists())

    def test_preparation_rejects_an_unknown_entrypoint(self):
        owner = get_user_model().objects.create_user(username="owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Draft",
            files={"main.py": "print('ok')"},
            dependencies=[],
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with self.assertRaises(LifecycleError) as failure:
                request_preparation(skill, owner, "missing.py")

        self.assertEqual(failure.exception.status, 400)
        self.assertFalse(SkillPreparation.objects.exists())

    def test_preparation_retry_starts_a_fresh_generation(self):
        owner = get_user_model().objects.create_user(username="owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Draft",
            files={"main.py": "print('ok')"},
        )
        old = SkillPreparation.objects.create(
            skill=skill,
            fingerprint=definition_fingerprint(skill),
            payload={},
            lifecycle="cancelled",
            lifecycle_generation=3,
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            replacement = request_preparation(skill, owner, "main.py")
            replacement.refresh_from_db()
            Path(directory, f"{replacement.job_id}.skill-result").write_text(
                '{"status":"complete","generation":0}',
                encoding="utf-8",
            )

            self.assertNotEqual(old.job_id, replacement.job_id)
            self.assertEqual(replacement.lifecycle, "")
            self.assertEqual(replacement.lifecycle_generation, 0)
            self.assertEqual(preparation_status(skill), "Prepared")

    def test_account_cancellation_supersedes_only_unfinished_work(self):
        owner = get_user_model().objects.create_user(username="owner")
        run = SkillRun.objects.create(
            owner=owner,
            skill_name="report",
            repository_skill=True,
        )
        SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=owner,
            execution=run,
            payload={},
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            identifiers = cancel_account_work(owner)

        run.refresh_from_db()
        self.assertEqual(run.lifecycle, "cancelled")
        self.assertEqual(run.lifecycle_generation, 1)
        self.assertFalse(SkillOutbox.objects.filter(job_id=run.job_id).exists())
        self.assertEqual(identifiers, [(run.job_id, False)])

    def test_stale_worker_result_does_not_complete_a_newer_generation(self):
        owner = get_user_model().objects.create_user(username="owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Draft",
            files={"main.py": "print('ok')"},
        )
        preparation = SkillPreparation.objects.create(
            skill=skill,
            fingerprint=definition_fingerprint(skill),
            payload={},
            lifecycle="cancelled",
            lifecycle_generation=1,
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            Path(directory, f"{preparation.job_id}.skill-result").write_text(
                '{"status":"complete","generation":0}',
                encoding="utf-8",
            )
            self.assertNotEqual(preparation_status(skill), "Prepared")

    def test_definition_update_supersedes_an_active_run_generation(self):
        owner = get_user_model().objects.create_user(username="owner")
        skill = VmSkill.objects.create(
            owner=owner,
            name="report",
            purpose="Report",
            instructions="Original",
            files={"main.py": "print(input())"},
            dependencies=[],
        )
        run = SkillRun.objects.create(
            owner=owner,
            skill=skill,
            skill_name=skill.name,
            execution_payload={
                "files": skill.files,
                "dependencies": [],
                "entrypoint": "main.py",
                "input": "hello",
            },
        )

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            update_definition(
                skill,
                {
                    "name": skill.name,
                    "purpose": skill.purpose,
                    "instructions": "Changed",
                    "files": {"main.py": "print('changed')"},
                    "dependencies": [],
                },
            )

        skill.refresh_from_db()
        run.refresh_from_db()
        self.assertEqual(skill.instructions, "Changed")
        self.assertEqual(run.lifecycle, "updated")
        self.assertEqual(run.lifecycle_generation, 1)
        self.assertEqual(run.execution_payload["files"], skill.files)
