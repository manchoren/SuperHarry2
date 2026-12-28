import tempfile
import threading
import hashlib
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import DatabaseError
from django.test import TestCase, override_settings

from superharry.models import (
    ChatInput,
    ChatLimits,
    Conversation,
    ConversationWorkspace,
    Message,
    SkillArtifact,
    SkillRun,
    WorkspaceArtifactDelivery,
)
from superharry.conversation_workspaces import (
    WorkspaceBusy,
    WorkspaceDeletionClosed,
    WorkspaceQuotaExceeded,
    begin_workspace_operation,
    close_workspace_admission,
    execute_workspace_command,
    publish_workspace_outputs,
    provision_workspace,
    recover_workspace,
    retry_pending_workspace_artifacts,
)


class ConversationWorkspaceTests(TestCase):
    def setUp(self):
        ChatLimits.objects.update_or_create(
            pk=1,
            defaults={
                "workspace_conversation_bytes": 64 * 1024 * 1024,
                "workspace_conversation_files": 1000,
                "workspace_account_bytes": 512 * 1024 * 1024,
                "workspace_account_files": 8000,
            },
        )
        self.owner = get_user_model().objects.create_user(
            username="workspace-owner",
            password="synthetic-password",
        )
        self.conversation = Conversation.objects.create(owner=self.owner, title="Workspace")

    def test_working_file_panel_download_uses_committed_bytes_and_denies_escape_and_symlinks(self):
        from django.test import Client

        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.commit_file_change(
                self.owner,
                "working/report.pdf",
                b"%PDF-committed",
                "success",
            )
            workspace.commit_file_change(
                self.owner,
                "working/pending.txt",
                b"committed",
                "success",
            )

            client = Client()
            client.force_login(self.owner)
            page = client.get(f"/chat/{self.conversation.pk}/")
            self.assertContains(page, "Working")
            self.assertContains(page, "working/report.pdf")

            download = client.get(
                f"/chat/{self.conversation.pk}/working/report.pdf/download/"
            )
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.content, b"%PDF-committed")

            self.assertEqual(
                client.get(
                    f"/chat/{self.conversation.pk}/working/../input/private.txt/download/"
                ).status_code,
                404,
            )
            symlink = Path(workspace.storage_path) / "committed" / "working" / "linked.pdf"
            try:
                symlink.symlink_to(
                    Path(workspace.storage_path) / "committed" / "input" / "private.pdf"
                )
            except OSError:
                symlink = None
            if symlink is not None:
                self.assertEqual(
                    client.get(
                        f"/chat/{self.conversation.pk}/working/linked.pdf/download/"
                    ).status_code,
                    404,
                )

            other = Client()
            other.force_login(
                get_user_model().objects.create_user(username="working-file-other")
            )
            self.assertEqual(
                other.get(
                    f"/chat/{self.conversation.pk}/working/report.pdf/download/"
                ).status_code,
                404,
            )

    def test_lazy_owner_scoped_storage_and_persistence_across_restart(self):
        self.assertFalse(ConversationWorkspace.objects.filter(conversation=self.conversation).exists())
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            base = Path(workspace.storage_path)
            (base / "committed" / "working").mkdir(parents=True, exist_ok=True)
            (base / "committed" / "working" / "script.py").write_text("print('ok')", encoding="utf-8")
            workspace.commit_file_change(self.owner, "working/script.py", b"print('ok')", "success")

            recovered = recover_workspace(self.owner, self.conversation)
            self.assertEqual(recovered.revision, 1)
            self.assertEqual(recovered.read_file("working/script.py"), b"print('ok')")

    def test_workspace_command_commits_success_and_preserves_revision_on_failure(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.commit_file_change(self.owner, "working/base.txt", b"base", "success")

            def successful_runner(candidate, command, timeout, cancelled):
                (candidate / "working" / "result.txt").write_text(
                    f"{command}:ok", encoding="utf-8"
                )
                return {
                    "status": "complete",
                    "stdout": "created\n",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 create.py",
                timeout=10,
                runner=successful_runner,
            )
            self.assertEqual(result["status"], "complete")
            self.assertEqual(workspace.read_file("working/result.txt"), b"python3 create.py:ok")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 2)

            cancelled = threading.Event()
            cancelled.set()

            def cancelled_runner(candidate, command, timeout, cancelled_event):
                (candidate / "working" / "bad.txt").write_text("bad", encoding="utf-8")
                return {
                    "status": "cancelled",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": True,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 bad.py",
                timeout=10,
                cancelled=cancelled,
                runner=cancelled_runner,
            )
            self.assertEqual(result["status"], "cancelled")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 2)
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("working/bad.txt")

    def test_read_only_input_and_owner_import(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.copy_imported_input(self.owner, "owned.txt", b"owned")
            self.assertEqual(workspace.read_file("input/owned.txt"), b"owned")
            with self.assertRaises(PermissionError):
                workspace.write_file(self.owner, "input/owned.txt", b"changed")

    def test_download_ids_survive_repeat_names_and_other_skill_outputs(self):
        import base64
        import json
        from superharry.skill_jobs import import_artifacts

        reply = Message.objects.create(conversation=self.conversation, role="assistant")
        with tempfile.TemporaryDirectory() as root:
            for name, data in [("download", b"first"), ("download", b"second"), ("image", b"third")]:
                run = SkillRun.objects.create(owner=self.owner, reply=reply, skill_name=name, repository_skill=True)
                envelope = {"files": [{"name": "dog.png", "data": base64.b64encode(data).decode()}]}
                (Path(root) / f"{run.job_id}.skill-artifacts").write_text(json.dumps(envelope))
                import_artifacts(Path(root), run, {"status": "complete"})
                self.assertEqual(run.artifacts.get().name, "dog.png")
        self.assertEqual([bytes(a.payload) for a in SkillArtifact.objects.order_by("pk")],
                         [b"first", b"second", b"third"])

    def test_download_is_readable_only_for_selected_command_and_conversation(self):
        reply = Message.objects.create(conversation=self.conversation, role="assistant")
        run = SkillRun.objects.create(owner=self.owner, reply=reply, skill_name="download", repository_skill=True)
        artifact = SkillArtifact.objects.create(run=run, name="answer.txt", payload=b"42")
        seen = []

        def runner(candidate, command, timeout, cancelled):
            source = candidate / "input" / "download"
            seen.append(source.read_bytes() if source.exists() else None)
            return {"status": "complete", "exit_status": 0, "stdout": "", "stderr": ""}

        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            other = Conversation.objects.create(owner=self.owner, title="Other")
            for conversation, selected, expected in [
                (other, artifact.pk, "failed"), (self.conversation, artifact.pk, "complete"),
                (self.conversation, None, "complete"),
            ]:
                provision_workspace(self.owner, conversation)
                result = execute_workspace_command(self.owner, conversation, "cat input/download",
                                                   runner=runner, download_id=selected)
                self.assertEqual(result["status"], expected, result)
            artifact.partial = True
            artifact.save()
            self.assertEqual(execute_workspace_command(
                self.owner, self.conversation, "cat input/download", runner=runner, download_id=artifact.pk,
            )["status"], "failed")
        self.assertEqual(seen, [b"42", None])

    def test_complete_runner_cannot_modify_read_only_input(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.copy_imported_input(self.owner, "owned.txt", b"owned")

            def tampering_runner(candidate, command, timeout, cancelled):
                (candidate / "input" / "owned.txt").write_bytes(b"tampered")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 tamper.py",
                timeout=10,
                runner=tampering_runner,
            )
            self.assertEqual(result["reason"], "invalid_candidate")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 1)
            self.assertEqual(workspace.read_file("input/owned.txt"), b"owned")

    def test_existing_and_new_attachments_stage_in_input_without_source_changes(self):
        existing_prompt = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.USER,
            content="Existing attachment",
        )
        existing = ChatInput.objects.create(
            owner=self.owner,
            message=existing_prompt,
            name="existing.txt",
            media_type="text/plain",
            payload=b"existing",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            self.assertEqual(workspace.read_file("input/existing.txt"), b"existing")

            new_prompt = Message.objects.create(
                conversation=self.conversation,
                role=Message.Role.USER,
                content="New attachment",
            )
            ChatInput.objects.create(
                owner=self.owner,
                message=new_prompt,
                name="new.txt",
                media_type="text/plain",
                payload=b"new",
            )
            recover_workspace(self.owner, self.conversation)
            self.assertEqual(workspace.read_file("input/new.txt"), b"new")
            self.assertEqual(bytes(existing.payload), b"existing")
            workspace.refresh_from_db()
            self.assertEqual(workspace.byte_count, len(b"existing") + len(b"new"))
            self.assertEqual(workspace.file_count, 2)

    def test_busy_result_for_overlapping_operations_and_failed_change_rolls_back(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            first = begin_workspace_operation(self.owner, self.conversation)
            with self.assertRaises(WorkspaceBusy):
                begin_workspace_operation(self.owner, self.conversation)
            first.finish()

            candidate = workspace.prepare_candidate()
            (candidate / "working" / "kept.txt").write_text("previous", encoding="utf-8")
            workspace.commit_candidate(self.owner, candidate, "complete")
            bad = workspace.prepare_candidate()
            (bad / "working" / "kept.txt").write_text("bad", encoding="utf-8")
            with self.assertRaises(ValueError):
                workspace.commit_candidate(self.owner, bad, "failed")
            self.assertEqual(workspace.read_file("working/kept.txt"), b"previous")

    def test_dispatch_contract_carries_safe_identity_operation_and_committed_revision(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            seen = {}

            def runner(candidate, command, timeout, cancelled, **kwargs):
                seen.update(kwargs)
                (candidate / "working" / "dispatched.txt").write_bytes(b"dispatched")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 dispatched.py",
                timeout=10,
                runner=runner,
            )
            self.assertEqual(result["status"], "complete")
            self.assertRegex(seen["workspace_identity"], r"^[A-Za-z0-9_-]+$")
            self.assertRegex(seen["operation_id"], r"^[A-Za-z0-9_-]+$")
            self.assertEqual(seen["committed_revision"], 0)

    def test_stale_and_cancellation_after_dispatch_preserve_revision(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            stale_seen = {}

            def stale_runner(candidate, command, timeout, cancelled, **kwargs):
                stale_seen.update(kwargs)
                (candidate / "working" / "stale.txt").write_bytes(b"stale")
                type(workspace).objects.filter(pk=workspace.pk).update(revision=1)
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 stale.py",
                timeout=10,
                runner=stale_runner,
            )
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["reason"], "stale_worker_result")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 1)
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("working/stale.txt")

            workspace.revision = 0
            workspace.save(update_fields=("revision",))
            cancelled = threading.Event()

            def cancelled_runner(candidate, command, timeout, cancelled_event):
                (candidate / "working" / "late.txt").write_bytes(b"late")
                cancelled_event.set()
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 late.py",
                timeout=10,
                cancelled=cancelled,
                runner=cancelled_runner,
            )
            self.assertEqual(result["status"], "cancelled")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 0)
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("working/late.txt")

    def test_worker_and_image_unavailable_are_distinct_normalized_results(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            provision_workspace(self.owner, self.conversation)

            def unavailable_runner(candidate, command, timeout, cancelled):
                return {
                    "status": "failed",
                    "reason": "worker_unavailable",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 unavailable.py",
                timeout=10,
                runner=unavailable_runner,
            )
            self.assertEqual(result["reason"], "worker_unavailable")

            def missing_image_runner(candidate, command, timeout, cancelled):
                return {
                    "status": "failed",
                    "reason": "image_unavailable",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 missing.py",
                timeout=10,
                runner=missing_image_runner,
            )
            self.assertEqual(result["reason"], "image_unavailable")

    def test_stopped_private_worker_transport_is_normalized_as_unavailable(self):
        from scripts.workspace_transport import run_workspace_transport

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            for area in ("input", "working", "output"):
                (candidate / area).mkdir()
            with override_settings(
                WORKSPACE_WORKER_URL="http://127.0.0.1:1",
                WORKSPACE_WORKER_TOKEN="synthetic-worker-token",
            ):
                result = run_workspace_transport(
                    candidate,
                    "python3 -c \"print('down')\"",
                    10,
                    threading.Event(),
                    workspace_identity="workspace-down",
                    operation_id="operation-down",
                    committed_revision=0,
                )
        self.assertEqual(result["reason"], "worker_unavailable")

    def test_malformed_private_worker_response_is_distinct_from_unavailable(self):
        import json
        from scripts.workspace_transport import run_workspace_transport

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            for area in ("input", "working", "output"):
                (candidate / area).mkdir()
            with override_settings(
                WORKSPACE_WORKER_URL="http://127.0.0.1:8081",
                WORKSPACE_WORKER_TOKEN="synthetic-worker-token",
            ), patch(
                "scripts.workspace_transport.urllib.request.urlopen",
                side_effect=json.JSONDecodeError("bad response", "x", 0),
            ):
                result = run_workspace_transport(
                    candidate,
                    "python3 -c \"print('malformed')\"",
                    10,
                    threading.Event(),
                    workspace_identity="workspace-malformed",
                    operation_id="operation-malformed",
                    committed_revision=0,
                )
        self.assertEqual(result["reason"], "invalid_worker_result")

    def test_malformed_private_worker_dict_is_rejected_as_invalid_result(self):
        from scripts.workspace_transport import run_workspace_transport

        class MalformedResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_value, traceback):
                return False

            def read(self, size):
                return b'{}'

        with tempfile.TemporaryDirectory() as directory:
            candidate = Path(directory)
            for area in ("input", "working", "output"):
                (candidate / area).mkdir()
            with override_settings(
                WORKSPACE_WORKER_URL="http://127.0.0.1:8081",
                WORKSPACE_WORKER_TOKEN="synthetic-worker-token",
            ), patch(
                "scripts.workspace_transport.urllib.request.urlopen",
                return_value=MalformedResponse(),
            ):
                result = run_workspace_transport(
                    candidate,
                    "python3 -c \"print('malformed')\"",
                    10,
                    threading.Event(),
                    workspace_identity="workspace-malformed-dict",
                    operation_id="operation-malformed-dict",
                    committed_revision=0,
                )
        self.assertEqual(result["reason"], "invalid_worker_result")

    def test_conversation_and_account_quota_reduced_quota_allows_reduction(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            limits = ChatLimits.objects.get(pk=1)
            limits.workspace_conversation_bytes = 10
            limits.workspace_conversation_files = 2
            limits.workspace_account_bytes = 10
            limits.workspace_account_files = 2
            limits.save(update_fields=("workspace_conversation_bytes", "workspace_conversation_files",
                                       "workspace_account_bytes", "workspace_account_files"))

            candidate = workspace.prepare_candidate()
            (candidate / "working" / "small.txt").write_text("x", encoding="utf-8")
            workspace.commit_candidate(self.owner, candidate, "complete")
            with self.assertRaises(WorkspaceQuotaExceeded):
                workspace.write_file(self.owner, "working/large.txt", b"x" * 11)

            limits.workspace_conversation_bytes = 1
            limits.workspace_account_bytes = 1
            limits.save(update_fields=("workspace_conversation_bytes", "workspace_account_bytes"))
            candidate = workspace.prepare_candidate()
            (candidate / "working" / "small.txt").unlink()
            workspace.commit_candidate(self.owner, candidate, "complete")

    def test_account_quota_counts_concurrent_workspaces(self):
        second = Conversation.objects.create(owner=self.owner, title="Second")
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            first = provision_workspace(self.owner, self.conversation)
            candidate = first.prepare_candidate()
            (candidate / "working" / "first.txt").write_text("123", encoding="utf-8")
            first.commit_candidate(self.owner, candidate, "complete")
            limits = ChatLimits.objects.get(pk=1)
            limits.workspace_account_bytes = 3
            limits.save(update_fields=("workspace_account_bytes",))
            second_workspace = provision_workspace(self.owner, second)
            with self.assertRaises(WorkspaceQuotaExceeded):
                second_workspace.write_file(self.owner, "working/second.txt", b"1234")

    def test_runner_quota_rejection_preserves_revision_and_previous_file(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.commit_file_change(self.owner, "working/kept.txt", b"kept", "complete")
            limits = ChatLimits.objects.get(pk=1)
            limits.workspace_conversation_bytes = 4
            limits.save(update_fields=("workspace_conversation_bytes",))

            def oversized_runner(candidate, command, timeout, cancelled):
                (candidate / "working" / "large.txt").write_bytes(b"x" * 5)
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 large.py",
                timeout=10,
                runner=oversized_runner,
            )
            self.assertEqual(result["reason"], "workspace_quota")
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 1)
            self.assertEqual(workspace.read_file("working/kept.txt"), b"kept")
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("working/large.txt")

    def test_confirmed_deletion_closes_admission_and_recovery_cleans_staging(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.prepare_candidate()
            close_workspace_admission(self.owner, self.conversation)
            recovered = recover_workspace(self.owner, self.conversation)
            self.assertFalse(recovered.admission_open)
            self.assertFalse(recovered.committed_root.exists())
            with self.assertRaises(WorkspaceDeletionClosed):
                begin_workspace_operation(self.owner, self.conversation)

    def test_deterministic_worker_output_is_bounded_for_model_results(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            provision_workspace(self.owner, self.conversation)

            def noisy_runner(candidate, command, timeout, cancelled):
                return {
                    "status": "complete",
                    "stdout": "x" * 20000,
                    "stderr": "y" * 20000,
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            result = execute_workspace_command(
                self.owner,
                self.conversation,
                "python3 noisy.py",
                timeout=10,
                runner=noisy_runner,
            )
            self.assertEqual(result["status"], "complete")
            self.assertTrue(result["truncated"])
            self.assertLessEqual(len(result["stdout"].encode("utf-8")), 8192)
            self.assertLessEqual(len(result["stderr"].encode("utf-8")), 8192)

    def test_deletion_during_active_command_prevents_late_commit(self):
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            operation = begin_workspace_operation(self.owner, self.conversation)
            close_workspace_admission(self.owner, self.conversation)
            candidate = workspace.prepare_candidate()
            (candidate / "working" / "late.txt").write_text("late", encoding="utf-8")
            with self.assertRaises(WorkspaceDeletionClosed):
                workspace.commit_candidate(self.owner, candidate, "complete")
            operation.finish()
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("working/late.txt")

    def test_same_name_collisions_and_authorized_import_persist_independently(self):
        same_name_prompt = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.USER,
            content="Existing duplicate",
        )
        ChatInput.objects.create(
            owner=self.owner,
            message=same_name_prompt,
            name="report.txt",
            media_type="text/plain",
            payload=b"first",
        )
        other_conversation = Conversation.objects.create(owner=self.owner, title="Other conversation")
        imported_prompt = Message.objects.create(
            conversation=other_conversation,
            role=Message.Role.USER,
            content="Explicit import",
        )
        imported = ChatInput.objects.create(
            owner=self.owner,
            message=imported_prompt,
            name="report.txt",
            media_type="text/plain",
            payload=b"independent",
        )
        standalone = ChatInput.objects.create(
            owner=self.owner,
            name="standalone.txt",
            media_type="text/plain",
            payload=b"standalone",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            self.assertEqual(workspace.read_file("input/report.txt"), b"first")

            staged_name = workspace.import_authorized_input(self.owner, imported)
            self.assertEqual(staged_name, "report (2).txt")
            self.assertEqual(workspace.read_file("input/report (2).txt"), b"independent")

            standalone_name = workspace.import_authorized_input(self.owner, standalone)
            self.assertEqual(standalone_name, "standalone.txt")
            self.assertEqual(workspace.read_file("input/standalone.txt"), b"standalone")

            imported.payload = b"changed-source"
            imported.save(update_fields=("payload",))
            standalone.delete()
            recover_workspace(self.owner, self.conversation)
            self.assertEqual(workspace.read_file("input/report (2).txt"), b"independent")
            self.assertEqual(workspace.read_file("input/standalone.txt"), b"standalone")

    def test_authorized_import_rejects_foreign_owner_and_foreign_owner_conversation(self):
        other = get_user_model().objects.create_user(
            username="workspace-other-owner",
            password="synthetic-password",
        )
        foreign_conversation = Conversation.objects.create(owner=other, title="Foreign")
        foreign_prompt = Message.objects.create(
            conversation=foreign_conversation,
            role=Message.Role.USER,
            content="Foreign",
        )
        foreign = ChatInput.objects.create(
            owner=other,
            message=foreign_prompt,
            name="foreign.txt",
            media_type="text/plain",
            payload=b"foreign",
        )
        mismatched = ChatInput.objects.create(
            owner=self.owner,
            message=foreign_prompt,
            name="mismatched.txt",
            media_type="text/plain",
            payload=b"mismatched",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            with self.assertRaises(WorkspaceDeletionClosed):
                workspace.import_authorized_input(self.owner, foreign)
            with self.assertRaises(WorkspaceDeletionClosed):
                workspace.import_authorized_input(self.owner, mismatched)

    def test_attachment_removal_and_cross_owner_admission(self):
        prompt = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.USER,
            content="Use attached file",
        )
        attachment = ChatInput.objects.create(
            owner=self.owner,
            message=prompt,
            name="source.txt",
            media_type="text/plain",
            payload=b"source",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            self.assertEqual(workspace.read_file("input/source.txt"), b"source")
            attachment.delete()
            recover_workspace(self.owner, self.conversation)
            with self.assertRaises(FileNotFoundError):
                workspace.read_file("input/source.txt")

            other = get_user_model().objects.create_user(
                username="workspace-intruder",
                password="synthetic-password",
            )
            with self.assertRaises(WorkspaceDeletionClosed):
                begin_workspace_operation(other, self.conversation)

    def test_successful_commands_publish_changed_outputs_as_distinct_versions(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Workspace reply",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            provision_workspace(self.owner, self.conversation)

            def runner_for(payload, output_name="report.txt"):
                def runner(candidate, command, timeout, cancelled):
                    output = candidate / "output"
                    output.mkdir(parents=True, exist_ok=True)
                    (output / output_name).write_bytes(payload)
                    return {
                        "status": "complete",
                        "stdout": "created",
                        "stderr": "",
                        "exit_status": 0,
                        "truncated": False,
                        "timed_out": False,
                        "cancelled": False,
                    }
                return runner

            execute_workspace_command(
                self.owner,
                self.conversation,
                "create-a",
                timeout=10,
                runner=runner_for(b"A"),
                reply=reply,
            )
            execute_workspace_command(
                self.owner,
                self.conversation,
                "create-a-again",
                timeout=10,
                runner=runner_for(b"A"),
                reply=reply,
            )
            execute_workspace_command(
                self.owner,
                self.conversation,
                "create-b",
                timeout=10,
                runner=runner_for(b"B"),
                reply=reply,
            )
            execute_workspace_command(
                self.owner,
                self.conversation,
                "create-a-final",
                timeout=10,
                runner=runner_for(b"A"),
                reply=reply,
            )

            versions = list(
                SkillArtifact.objects.filter(run__reply=reply, name="report.txt")
                .order_by("pk")
            )
            self.assertEqual([bytes(item.payload) for item in versions], [b"A", b"B", b"A"])
            self.assertEqual(
                len(set(bytes(item.payload) for item in versions)),
                2,
            )
            workspace = ConversationWorkspace.objects.get(conversation=self.conversation)
            self.assertEqual(
                workspace.published_output_versions,
                {"report.txt": "7fc56270e7a70fa81a5935b72eacbe29"},
            )

    def test_rename_and_removal_preserve_prior_downloads_and_republish_readded_bytes(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Outputs",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)

            def runner(candidate, command, timeout, cancelled):
                output = candidate / "output"
                output.mkdir(parents=True, exist_ok=True)
                for path in output.iterdir():
                    if path.is_file() or path.is_symlink():
                        path.unlink(missing_ok=True)
                if command == "rename":
                    (output / "new.txt").write_bytes(b"renamed")
                elif command == "remove":
                    pass
                else:
                    (output / "old.txt").write_bytes(b"original")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            execute_workspace_command(self.owner, self.conversation, "create", reply=reply, runner=runner)
            execute_workspace_command(self.owner, self.conversation, "rename", reply=reply, runner=runner)
            execute_workspace_command(self.owner, self.conversation, "remove", reply=reply, runner=runner)
            execute_workspace_command(self.owner, self.conversation, "create", reply=reply, runner=runner)

            artifacts = list(SkillArtifact.objects.filter(run__reply=reply).order_by("pk"))
            self.assertEqual([artifact.name for artifact in artifacts], ["old.txt", "new.txt", "old.txt"])
            self.assertEqual([bytes(artifact.payload) for artifact in artifacts], [b"original", b"renamed", b"original"])
            for artifact in artifacts:
                self.assertTrue(bytes(artifact.payload))

    def test_outside_output_symlinks_and_limits_are_not_published(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Restricted outputs",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            outside = Path(root).parent / "outside-artifact.txt"
            outside.write_bytes(b"outside")
            self.addCleanup(outside.unlink, missing_ok=True)

            def runner(candidate, command, timeout, cancelled):
                output = candidate / "output"
                output.mkdir(parents=True, exist_ok=True)
                (output / "link.txt").symlink_to(outside)
                (output / "one.txt").write_bytes(b"x")
                (output / "two.txt").write_bytes(b"y")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            with override_settings(SKILL_OUTPUT_MAX_COUNT=1):
                execute_workspace_command(self.owner, self.conversation, "limited", reply=reply, runner=runner)
            self.assertFalse(SkillArtifact.objects.filter(run__reply=reply).exists())

    def test_pending_delivery_retries_without_replaying_command_and_deduplicates(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Pending output",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)

            def runner(candidate, command, timeout, cancelled):
                output = candidate / "output"
                output.mkdir(parents=True, exist_ok=True)
                (output / "pending.txt").write_bytes(b"snapshot")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            with patch(
                "superharry.conversation_workspaces.retry_pending_workspace_artifacts",
                side_effect=DatabaseError("synthetic delivery failure"),
            ):
                execute_workspace_command(
                    self.owner,
                    self.conversation,
                    "produce-once",
                    reply=reply,
                    runner=runner,
                )

            pending = WorkspaceArtifactDelivery.objects.filter(workspace=workspace, state="pending")
            self.assertEqual(pending.count(), 1)
            self.assertEqual(bytes(pending.get().payload), b"snapshot")

            retry_pending_workspace_artifacts(self.owner, self.conversation)
            retry_pending_workspace_artifacts(self.owner, self.conversation)
            self.assertEqual(SkillArtifact.objects.filter(run__reply=reply, name="pending.txt").count(), 1)
            self.assertEqual(WorkspaceArtifactDelivery.objects.filter(workspace=workspace, state="pending").count(), 0)

    def test_stale_pending_delivery_is_not_republished_after_output_changes(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Changed pending output",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)
            workspace.commit_file_change(self.owner, "output/report.txt", b"old", "complete")
            WorkspaceArtifactDelivery.objects.create(
                workspace=workspace,
                reply=reply,
                relative_path="report.txt",
                md5=hashlib.md5(b"old").hexdigest(),
                revision=workspace.revision,
                payload=b"old",
                state="pending",
            )
            workspace.commit_file_change(self.owner, "output/report.txt", b"new", "complete")

            retry_pending_workspace_artifacts(self.owner, self.conversation)

            self.assertFalse(SkillArtifact.objects.filter(run__reply=reply, name="report.txt").exists())
            delivery = WorkspaceArtifactDelivery.objects.get(workspace=workspace, relative_path="report.txt")
            self.assertEqual(delivery.state, "superseded")

    def test_conversation_deletion_suppresses_pending_output_delivery(self):
        reply = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.ASSISTANT,
            content="Deleted output",
        )
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.owner, self.conversation)

            def runner(candidate, command, timeout, cancelled):
                output = candidate / "output"
                output.mkdir(parents=True, exist_ok=True)
                (output / "deleted.txt").write_bytes(b"deleted")
                return {
                    "status": "complete",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": 0,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                }

            with patch(
                "superharry.conversation_workspaces.retry_pending_workspace_artifacts",
                side_effect=DatabaseError("synthetic publication failure"),
            ):
                execute_workspace_command(
                    self.owner,
                    self.conversation,
                    "produce",
                    reply=reply,
                    runner=runner,
                )
            self.assertTrue(WorkspaceArtifactDelivery.objects.filter(workspace=workspace).exists())
            self.conversation.delete()
            self.assertFalse(WorkspaceArtifactDelivery.objects.filter(workspace_id=workspace.pk).exists())
