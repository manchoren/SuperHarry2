import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import override_settings
from django.test import TestCase

from superharry.chat_audit import record
from superharry.models import (
    ChatProcessingAudit,
    ChatSubmission,
    Conversation,
    Message,
)


class ChatProcessingAuditRecordingTests(TestCase):
    def test_record_persists_a_unique_terminal_audit_record(self):
        owner = get_user_model().objects.create_user(username="audit-owner")

        result = record(
            owner=owner,
            stage="validation",
            outcome="validation_rejected",
            selected_skill="convert",
            operation="pdf-to-docx",
            error_code="protected_pdf",
            selected_inputs=[{"id": 7, "kind": "upload", "extension": "PDF"}],
        )

        persisted = ChatProcessingAudit.objects.get(pk=result.pk)
        self.assertEqual(persisted.diagnostic_id, result.diagnostic_id)
        self.assertEqual(persisted.owner, owner)
        self.assertEqual(persisted.stage, "validation")
        self.assertEqual(persisted.outcome, "validation_rejected")
        self.assertEqual(persisted.selected_skill, "convert")
        self.assertEqual(persisted.operation, "pdf-to-docx")
        self.assertEqual(persisted.error_code, "protected_pdf")
        self.assertEqual(
            persisted.explanation,
            "The PDF is protected. Create an unprotected copy in a trusted local application and try again.",
        )
        self.assertEqual(
            persisted.selected_inputs,
            [{"id": 7, "kind": "upload", "extension": "pdf"}],
        )

    def test_record_rejects_unapproved_terminal_metadata(self):
        with self.assertRaisesRegex(ValueError, "stage"):
            record(stage="raw_exception_payload", outcome="success")

        with self.assertRaisesRegex(ValueError, "outcome"):
            record(stage="finalization", outcome="maybe_successful")

    def test_record_redacts_unallowlisted_input_and_exception_data(self):
        result = record(
            stage="validation",
            outcome="validation_rejected",
            selected_skill="convert",
            operation="pdf-to-docx",
            error_code="unsupported_operation",
            exception_class="SecretException(token=Bearer PRIVATE-KEY)",
            selected_inputs=[
                {
                    "id": "PRIVATE ID /home/user/private",
                    "kind": "prompt=PRIVATE PROMPT",
                    "name": "private-file.docx",
                    "payload": "PRIVATE FILE CONTENT",
                    "extension": "private-file.docx",
                }
            ],
        )

        serialized = json.dumps(
            {
                key: value
                for key, value in result.__dict__.items()
                if not key.startswith("_")
            },
            default=str,
        )
        self.assertEqual(result.exception_class, "")
        self.assertEqual(
            result.selected_inputs,
            [{"id": None, "kind": "unknown", "extension": "docx"}],
        )
        self.assertNotIn("PRIVATE-KEY", serialized)
        self.assertNotIn("PRIVATE PROMPT", serialized)
        self.assertNotIn("PRIVATE FILE CONTENT", serialized)
        self.assertNotIn("PRIVATE ID", serialized)
        self.assertNotIn("private-file.docx", serialized)

    @override_settings(CHAT_ATTACHMENT_MAX_COUNT=5)
    def test_record_bounds_selected_input_metadata(self):
        inputs = [
            {"id": index, "kind": "upload", "extension": "pdf"}
            for index in range(20)
        ]

        result = record(
            stage="finalization",
            outcome="success",
            selected_inputs=inputs,
        )

        self.assertEqual(result.selected_input_count, 5)
        self.assertEqual(len(result.selected_inputs), 5)

    def test_record_maps_every_terminal_outcome_through_stable_metadata(self):
        cases = (
            ("success", "", ""),
            (
                "validation_rejected",
                "malformed_request",
                "The chat request is invalid.",
            ),
            (
                "validation_rejected",
                "protected_pdf",
                "The PDF is protected. Create an unprotected copy in a trusted local application and try again.",
            ),
            (
                "gateway_failure",
                "gateway_failure",
                "The selected model could not complete the request.",
            ),
            (
                "skill_failure",
                "skill_failure",
                "The selected skill could not complete the request.",
            ),
            (
                "interrupted",
                "interrupted",
                "The chat attempt was interrupted. Retry when ready.",
            ),
            ("cancelled", "cancelled", "The chat attempt was cancelled."),
            ("timeout", "timeout", "The chat attempt timed out."),
        )

        for outcome, error_code, explanation in cases:
            with self.subTest(outcome=outcome):
                result = record(
                    stage="finalization",
                    outcome=outcome,
                    error_code=error_code,
                )
                self.assertEqual(result.outcome, outcome)
                self.assertEqual(result.error_code, error_code)
                self.assertEqual(result.explanation, explanation)

    def test_local_rejection_records_without_application_objects(self):
        first = record(
            stage="validation",
            outcome="validation_rejected",
            error_code="malformed_request",
        )
        second = record(
            stage="validation",
            outcome="validation_rejected",
            error_code="malformed_request",
        )

        self.assertNotEqual(first.diagnostic_id, second.diagnostic_id)
        self.assertIsNone(first.owner_id)
        self.assertIsNone(first.conversation_id)
        self.assertIsNone(first.submission_id)
        self.assertIsNone(first.prompt_message_id)
        self.assertIsNone(first.assistant_attempt_id)

    def test_recorded_identity_survives_account_and_chat_deletion(self):
        owner = get_user_model().objects.create_user(
            username="chat-audit-removed-owner", is_staff=True
        )
        administrators, _ = Group.objects.get_or_create(name="Administrators")
        owner.groups.add(administrators)
        conversation = Conversation.objects.create(owner=owner, title="Private title")
        prompt = conversation.messages.create(
            role=Message.Role.USER,
            content="PRIVATE PROMPT",
        )
        reply = conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content="PRIVATE REPLY",
        )
        submission = ChatSubmission.objects.create(
            owner=owner,
            reply=reply,
            fingerprint="f" * 64,
        )
        audit = record(
            owner=owner,
            conversation=conversation,
            submission=submission,
            prompt_message=prompt,
            assistant_attempt=reply,
            stage="finalization",
            outcome="success",
        )
        owner_id = owner.pk

        owner.delete()

        audit.refresh_from_db()
        self.assertIsNone(audit.owner_id)
        self.assertIsNone(audit.conversation_id)
        self.assertIsNone(audit.submission_id)
        self.assertIsNone(audit.prompt_message_id)
        self.assertIsNone(audit.assistant_attempt_id)
        self.assertEqual(audit.owner_id_snapshot, owner_id)
        self.assertEqual(audit.owner_username, "chat-audit-removed-owner")
        self.assertTrue(audit.owner_is_privileged)

    def test_conversation_deletion_preserves_unexpired_sanitized_metadata(self):
        owner = get_user_model().objects.create_user(username="chat-audit-conversation-owner")
        conversation = Conversation.objects.create(owner=owner, title="Private title")
        prompt = conversation.messages.create(role=Message.Role.USER, content="PRIVATE PROMPT")
        reply = conversation.messages.create(
            role=Message.Role.ASSISTANT, prompt=prompt, content="PRIVATE REPLY"
        )
        audit = record(
            owner=owner,
            conversation=conversation,
            prompt_message=prompt,
            assistant_attempt=reply,
            stage="finalization",
            outcome="success",
        )

        conversation.delete()

        audit.refresh_from_db()
        self.assertIsNone(audit.conversation_id)
        self.assertIsNone(audit.prompt_message_id)
        self.assertIsNone(audit.assistant_attempt_id)
        self.assertEqual(audit.owner_username, "chat-audit-conversation-owner")
        self.assertNotIn("PRIVATE PROMPT", str(audit.selected_inputs))
        self.assertNotIn("PRIVATE REPLY", str(audit.selected_inputs))
