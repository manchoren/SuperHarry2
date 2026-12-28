import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.urls import reverse
from unittest.mock import patch
from django.utils import timezone

from superharry.models import (
    ArtifactGroup,
    ChatInput,
    ChatSubmission,
    Conversation,
    Message,
    SkillArtifact,
    SkillRun,
    TelegramChatLink,
    TelegramFileRetrievalRequest,
    TelegramInboundUpdate,
    TelegramReplyDelivery,
)


class SimulatedTelegramTransport:
    def __init__(self, confirmed=True, document_result=None):
        self.confirmed = confirmed
        self.document_result = document_result
        self.messages = []
        self.documents = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append({
            "chat_id": chat_id,
            "text": text,
            "reply_markup": reply_markup,
        })
        if self.confirmed:
            return {"confirmed": True}
        return {"confirmed": False, "status": "uncertain"}

    def send_document(self, chat_id, name, payload):
        self.documents.append({
            "chat_id": chat_id,
            "name": name,
            "payload": bytes(payload),
        })
        if self.document_result is not None:
            return self.document_result
        if self.confirmed:
            return {
                "confirmed": True,
                "status": "confirmed",
                "document": {"name": name, "chat_id": chat_id},
            }
        return {"confirmed": False, "status": "uncertain"}


class TelegramWorkspaceTests(TransactionTestCase):
    def test_workspace_command_sees_committed_submission_and_runs_once(self):
        from superharry.telegram import handle_telegram_update

        owner = get_user_model().objects.create_user(username="telegram-workspace")
        conversation = Conversation.objects.create(owner=owner, preferred_model="test/free")
        TelegramChatLink.objects.create(
            account=owner, telegram_user_id=987654, private_chat_id=123456,
            active_conversation=conversation,
        )
        update = {"update_id": 68, "message": {
            "chat": {"id": 123456, "type": "private"},
            "from": {"id": 987654}, "text": "Sum 1 through 100 in Python",
        }}
        command = 'python3 -c "print(sum(range(1, 101)))"'
        calls = []

        def submission_visible():
            try:
                return ChatSubmission.objects.filter(
                    owner=owner, active=True, cancel_requested_at__isnull=True,
                ).exists()
            finally:
                connection.close()

        def runner(candidate, command, timeout, cancelled, **kwargs):
            # Use a separate connection, like the cancellation watcher.
            with ThreadPoolExecutor(max_workers=1) as pool:
                calls.append((command, pool.submit(submission_visible).result(timeout=5)))
            return {"status": "complete", "stdout": "5050\n", "stderr": "", "exit_status": 0}

        def stream(messages, **kwargs):
            if messages[-1]["role"] == "tool":
                yield json.loads(messages[-1]["content"])["stdout"]
            else:
                yield {"tool_call": {
                    "id": "sum", "name": "execute_workspace_command",
                    "arguments": json.dumps({"command": command}),
                }}

        transport = SimulatedTelegramTransport()
        with tempfile.TemporaryDirectory() as root, self.settings(
            CONVERSATION_WORKSPACE_ROOT=root, SKILL_SPOOL=root, CHAT_MODEL="test/free",
            OMNIROUTE_URL="http://synthetic-inference.invalid", OMNIROUTE_API_KEY="synthetic",
        ), patch("superharry.chat.available_route_catalog", return_value={"test/free": {}}), patch(
            "superharry.chat_turns.available_route_catalog", return_value={"test/free": {}},
        ), patch(
            "superharry.chat.stream_reply", side_effect=stream,
        ), patch("scripts.workspace_sandbox.run_workspace_command", side_effect=runner):
            result = handle_telegram_update(update, transport)
            replay = handle_telegram_update(update, transport)

        self.assertEqual(calls, [(command, True)])
        self.assertEqual(result["state"], "delivered")
        self.assertFalse(replay["created"])
        self.assertEqual(conversation.workspace.revision, 1)
        self.assertEqual(TelegramInboundUpdate.objects.get().chat_submission.reply.content.strip(), "5050")


class TelegramRetrievalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            username="retrieval-owner",
            password="synthetic-password",
        )
        self.other = get_user_model().objects.create_user(
            username="retrieval-other",
            password="synthetic-password",
        )
        self.link = TelegramChatLink.objects.create(
            account=self.owner,
            telegram_user_id=987654,
            private_chat_id=123456,
        )
        self.conversation = Conversation.objects.create(
            owner=self.owner,
            title="Quarterly report",
        )
        self.prompt = Message.objects.create(
            conversation=self.conversation,
            role=Message.Role.USER,
            content="Convert the PDF",
        )
        self.reply = Message.objects.create(
            conversation=self.conversation,
            prompt=self.prompt,
            role=Message.Role.ASSISTANT,
            content="Converted",
        )
        self.pdf = ChatInput.objects.create(
            owner=self.owner,
            conversation=self.conversation,
            message=self.prompt,
            name="quarterly-report.pdf",
            media_type="application/pdf",
            payload=b"%PDF-original",
        )
        self.run = SkillRun.objects.create(
            owner=self.owner,
            skill_name="convert",
            repository_skill=True,
            reply=self.reply,
            execution_payload={
                "runtime": "office-converter",
                "operation": "run",
            },
            selected_input_ids=[self.pdf.pk],
        )
        self.group = ArtifactGroup.objects.create(
            owner=self.owner,
            conversation=self.conversation,
            name="Converted documents",
        )
        self.docx = SkillArtifact.objects.create(
            run=self.run,
            group=self.group,
            name="quarterly-report.docx",
            payload=b"DOCX-artifact",
        )

    def update(self, text, update_id=1, chat_id=123456, user_id=987654):
        return self.client.post(
            reverse("telegram-update"),
            data={
                "update_id": update_id,
                "message": {
                    "chat": {"id": chat_id, "type": "private"},
                    "from": {"id": user_id},
                    "text": text,
                },
            },
            content_type="application/json",
        )

    def test_flattened_sentences_split_without_breaking_file_names(self):
        from superharry.telegram import _reply_chunks
        self.assertEqual(list(_reply_chunks("PDF.The file is report.The.pdf", None)),
                         ["PDF.", "The file is report.The.pdf"])

    def test_oversized_document_is_rejected_before_download(self):
        from superharry.telegram import handle_telegram_update
        transport = SimulatedTelegramTransport()
        with self.settings(CHAT_ATTACHMENT_MAX_BYTES=8), patch.object(
            transport, "download_document", create=True
        ) as download:
            result = handle_telegram_update({
                "update_id": 44,
                "message": {"chat": {"id": 123456, "type": "private"},
                            "from": {"id": 987654}, "document": {"file_id": "test", "file_size": 9}},
            }, transport)
        self.assertEqual(result["state"], "blocked")
        download.assert_not_called()
        self.assertIn("Could not import", transport.messages[0]["text"])

    def test_telegram_regression_generation(self):
        from superharry.telegram import _is_retrieval_intent
        self.assertFalse(_is_retrieval_intent('generate a pdf with the text "PDF" and send to me'))
        self.assertFalse(_is_retrieval_intent('just generate a PDF and give me it'))
        self.assertTrue(_is_retrieval_intent('send the converted PDF'))

    def test_telegram_regression_restart(self):
        from superharry.telegram import handle_telegram_update
        result = handle_telegram_update({
            "update_id": 42,
            "message": {"chat": {"id": 123456, "type": "private"},
                        "from": {"id": 987654}, "text": "/restart"},
        }, transport=SimulatedTelegramTransport())
        self.assertEqual(result["state"], "reset")

    def test_telegram_regression_document_and_model_rounds(self):
        from superharry.telegram import handle_telegram_update

        def inference(submission, *args, **kwargs):
            reply = submission.reply
            reply.content = "PDF.Another file is ready."
            reply.activity = [{"kind": "text"}, {"kind": "text", "offset": 4}]
            reply.complete = True
            reply.in_progress = False
            reply.save()
            class Execution(list):
                def close(self):
                    pass
            return Execution([{"done": True}])

        update = {"update_id": 43, "message": {
            "chat": {"id": 123456, "type": "private"}, "from": {"id": 987654},
            "document": {"file_id": "test", "file_name": "tasks.pdf", "file_size": 9},
        }}
        transport = SimulatedTelegramTransport()
        with patch.object(transport, "download_document", create=True, return_value=b"%PDF-test") as download, patch(
            "superharry.chat_turns.execute_coordinated_message", side_effect=inference
        ), patch("superharry.chat.available_route_catalog", return_value={"test/free": {"id": "test/free"}}), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid", OMNIROUTE_API_KEY="test", CHAT_MODEL="test/free",
        ):
            result = handle_telegram_update(update, transport)
            handle_telegram_update(update, transport)
        self.assertEqual(result["state"], "delivered")
        download.assert_called_once()
        prompt = ChatSubmission.objects.get(owner=self.owner).reply.prompt
        self.assertEqual(bytes(prompt.attachments.get(name="tasks.pdf").payload), b"%PDF-test")
        self.assertEqual([m["text"] for m in transport.messages], ["PDF.", "Another file is ready."])

    def test_timeline_edits_tool_status_and_skips_confirmed_text_on_retry(self):
        from superharry.telegram import handle_telegram_update, telegram_reply_delivery
        from superharry.chat_turns import _update_activity

        events = []

        from scripts.telegram_receiver import DeploymentTelegramTransport, TelegramReceiverApi

        class Api(TelegramReceiverApi):
            def api_call(self, method, payload, timeout=30):
                if method == "editMessageText":
                    events.append(("edit", payload["message_id"], payload["text"]))
                    return {"ok": True}
                events.append(("send", payload["text"]))
                return {"ok": payload["text"] != "Finished." or len(events) > 4,
                        "result": {"message_id": len(events)}}

        def infer(submission, *args, **kwargs):
            reply = submission.reply
            reply.content = "Checking."
            reply.save(update_fields=("content",))
            yield {"text": reply.content}
            for state in ("running", "failed"):
                row = {"kind": "tool", "label": "Browse page", "state": state,
                       "parameters": {"secret": "private"}}
                _update_activity(reply, row)
                yield {"activity": row}
            reply.content += "Finished."
            reply.save(update_fields=("content",))
            yield {"text": "Finished."}
            yield {"done": True}

        update = {"update_id": 312, "message": {"chat": {"id": 123456, "type": "private"},
                  "from": {"id": 987654}, "text": "Check the website"}}
        transport = DeploymentTelegramTransport(Api("synthetic"))
        with patch("superharry.chat_turns.execute_coordinated_message", side_effect=infer), patch(
            "superharry.chat.available_route_catalog", return_value={"test/free": {"id": "test/free"}},
        ), self.settings(OMNIROUTE_URL="http://synthetic.invalid", OMNIROUTE_API_KEY="test", CHAT_MODEL="test/free"):
            handle_telegram_update(update, transport)
        submission = ChatSubmission.objects.get(owner=self.owner)
        telegram_reply_delivery(submission.pk, transport)
        self.assertEqual(events, [
            ("send", "Checking."), ("send", "Browse page - Running"),
            ("edit", 2, "Browse page - Failed"), ("send", "Finished."), ("send", "Finished."),
        ])

    def test_ordinary_text_uses_regular_chat_and_replayed_update_is_one_submission(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        def simulated_inference(submission, *args, **kwargs):
            submission.reply.content = "Synthetic Telegram answer"
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        update = {
            "update_id": 31,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "What is in our conversation?",
            },
        }
        transport = SimulatedTelegramTransport(confirmed=True)
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            first = handle_telegram_update(update, transport=transport)
            replay = handle_telegram_update(update, transport=transport)

        self.assertEqual(first["state"], "delivered")
        self.assertFalse(replay["created"])
        self.assertFalse(TelegramFileRetrievalRequest.objects.filter(inbound_update_id=31).exists())
        submission = ChatSubmission.objects.get(owner=self.owner)
        self.assertEqual(submission.reply.content, "Synthetic Telegram answer")
        self.assertEqual(submission.reply.conversation.messages.filter(role=Message.Role.USER).count(), 1)
        self.assertIn("Synthetic Telegram answer", [message["text"] for message in transport.messages])

    def test_reset_without_active_conversation_uses_saved_telegram_model(self):
        from superharry.telegram import handle_telegram_update

        self.link.active_conversation = None
        self.link.saved_model = "test/telegram-saved"
        self.link.saved_memory_enabled = False
        self.link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))

        transport = SimulatedTelegramTransport(confirmed=True)
        result = handle_telegram_update({
            "update_id": 28,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "/reset",
            },
        }, transport=transport)

        fresh = Conversation.objects.get(pk=result["conversation_id"])
        self.assertEqual(fresh.preferred_model, "test/telegram-saved")
        self.assertFalse(fresh.memory_enabled)
        self.assertTrue(fresh.telegram_managed)

    def test_reset_preserves_history_and_carries_model_and_memory(self):
        from superharry.telegram import handle_telegram_update

        self.conversation.preferred_model = "test/reset-model"
        self.conversation.memory_enabled = False
        self.conversation.reasoning_effort = "high"
        self.conversation.save(update_fields=("preferred_model", "memory_enabled", "reasoning_effort"))
        self.link.active_conversation = self.conversation
        self.link.save(update_fields=("active_conversation",))

        transport = SimulatedTelegramTransport(confirmed=True)
        result = handle_telegram_update({
            "update_id": 29,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "/reset",
            },
        }, transport=transport)

        self.assertEqual(result["state"], "reset")
        fresh = Conversation.objects.get(pk=result["conversation_id"])
        self.assertNotEqual(fresh.pk, self.conversation.pk)
        self.assertEqual(fresh.preferred_model, "test/reset-model")
        self.assertFalse(fresh.memory_enabled)
        self.assertEqual(fresh.reasoning_effort, "high")
        self.assertEqual(fresh.messages.count(), 0)
        self.assertEqual(self.conversation.messages.count(), 2)
        self.link.refresh_from_db()
        self.assertEqual(self.link.active_conversation, fresh)
        self.assertIn("New Telegram conversation created.", [item["text"] for item in transport.messages])

    def test_inflight_first_submission_identifies_new_origin_when_selection_changes(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        alternate = Conversation.objects.create(
            owner=self.owner,
            title="Switched destination",
            telegram_managed=True,
        )

        def simulated_inference(submission, *args, **kwargs):
            self.link.active_conversation = alternate
            self.link.save(update_fields=("active_conversation",))
            submission.reply.content = "Answer from the newly created origin"
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        transport = SimulatedTelegramTransport(confirmed=True)
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            result = handle_telegram_update({
                "update_id": 34,
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "Create the origin conversation",
                },
            }, transport=transport)

        origin = Conversation.objects.get(pk=result["conversation_id"])
        self.link.refresh_from_db()
        self.assertEqual(self.link.active_conversation, alternate)
        self.assertEqual(origin.title, "Create the origin conversation")
        self.assertTrue(any(
            item["text"].startswith("Conversation: Create the origin conversation")
            for item in transport.messages
        ))

    def test_telegram_follow_up_reuses_active_conversation_and_saved_model(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        self.conversation.preferred_model = "test/saved-model"
        self.conversation.save(update_fields=("preferred_model",))
        self.link.active_conversation = self.conversation
        self.link.save(update_fields=("active_conversation",))

        def simulated_inference(submission, route_id, *args, **kwargs):
            submission.reply.content = "Follow-up answer"
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        transport = SimulatedTelegramTransport(confirmed=True)
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/saved-model": {"id": "test/saved-model"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
        ):
            handle_telegram_update({
                "update_id": 32,
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "First ordinary question",
                },
            }, transport=transport)
            handle_telegram_update({
                "update_id": 33,
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "Follow-up ordinary question",
                },
            }, transport=transport)

        self.link.refresh_from_db()
        self.assertEqual(self.link.active_conversation, self.conversation)
        prompts = Message.objects.filter(conversation=self.conversation, role=Message.Role.USER)
        self.assertGreaterEqual(prompts.count(), 2)

    def test_retry_resends_only_failed_text_chunks(self):
        from superharry.telegram import telegram_reply_delivery
        self.docx.delete()

        class ChunkTransport:
            def __init__(self):
                self.sent = []
                self.fail_index = 1

            def send_message(self, chat_id, text, reply_markup=None):
                self.sent.append(text)
                if len(self.sent) == 2 and self.fail_index:
                    self.fail_index = 0
                    return {"confirmed": False, "status": "uncertain"}
                return {"confirmed": True}

        transport = ChunkTransport()
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="99999999-9999-9999-9999-999999999999",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="A" * 4096 + "B" * 4096,
            state="pending",
        )

        first = telegram_reply_delivery(submission.pk, transport=transport)
        first_sent = list(transport.sent)
        second = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(first["state"], "uncertain")
        self.assertEqual(second["state"], "delivered")
        self.assertEqual(len(first_sent), 2)
        self.assertEqual(transport.sent[:2], first_sent)
        self.assertEqual(len(transport.sent), 3)
        self.assertEqual(delivery.text_chunk_outcomes[0]["state"], "confirmed")
        self.assertEqual(delivery.text_chunk_outcomes[1]["state"], "confirmed")

    def test_retry_resends_only_failed_authorized_artifact(self):
        from superharry.telegram import telegram_reply_delivery

        class ArtifactRetryTransport(SimulatedTelegramTransport):
            def __init__(self):
                super().__init__(confirmed=True)
                self.document_attempts = 0

            def send_document(self, chat_id, name, payload):
                self.document_attempts += 1
                if self.document_attempts == 1:
                    return {"confirmed": False, "status": "uncertain"}
                return {"confirmed": True, "status": "confirmed", "document": {"name": name}}

        transport = ArtifactRetryTransport()
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Approved answer",
            state="pending",
        )

        first = telegram_reply_delivery(submission.pk, transport=transport)
        first_text_attempts = len(transport.messages)
        second = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(first["state"], "uncertain")
        self.assertEqual(second["state"], "delivered")
        self.assertEqual(first_text_attempts, 1)
        self.assertEqual(len(transport.messages), 1)
        self.assertEqual(transport.document_attempts, 2)
        self.assertEqual(delivery.file_delivery_outcomes[0]["state"], "confirmed")

    def test_reply_callback_resend_rejects_approval_denial_and_revocation_states(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport(confirmed=True)
        for index, (state, outcome) in enumerate((
            ("awaiting_approval", "approval_required"),
            ("denied", "approval_denied"),
            ("blocked", "link_unavailable"),
            ("exhausted", "exhausted"),
        ), start=1):
            reply = Message.objects.create(
                conversation=self.conversation,
                role=Message.Role.ASSISTANT,
                content="Must not resend",
                complete=True,
            )
            submission = ChatSubmission.objects.create(
                owner=self.owner,
                reply=reply,
                key=f"{index:08d}-0000-0000-0000-{index:012d}",
                fingerprint="synthetic",
                active=False,
            )
            TelegramReplyDelivery.objects.create(
                account=self.owner,
                chat_submission=submission,
                original_answer="Must not resend",
                state=state,
                delivery_outcome=outcome,
            )
            before = len(transport.messages)
            result = handle_telegram_update({
                "update_id": 700 + index,
                "callback_query": {
                    "id": f"reply-resend-{index}",
                    "data": f"telegram_reply:{submission.pk}:resend",
                    "from": {"id": 987654},
                    "message": {"chat": {"id": 123456, "type": "private"}},
                },
            }, transport=transport)
            self.assertEqual(result["state"], state if state != "blocked" else "blocked")
            self.assertFalse(result["dispatched"])
            self.assertEqual(len(transport.messages), before)

    def test_artifact_processing_suspension_marks_delivery_blocked(self):
        from superharry.telegram import telegram_reply_delivery

        class SuspendingArtifactTransport(SimulatedTelegramTransport):
            def __init__(self):
                super().__init__(confirmed=True)
                self.owner = None

            def send_document(self, chat_id, name, payload):
                self.documents.append({"chat_id": chat_id, "name": name, "payload": bytes(payload)})
                self.owner.is_active = False
                self.owner.save(update_fields=("is_active",))
                return {"confirmed": True, "status": "confirmed", "document": {"name": name}}

        transport = SuspendingArtifactTransport()
        transport.owner = self.owner
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="cccccccc-cccc-cccc-cccc-cccccccccccc",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Approved answer",
            state="pending",
        )

        result = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(delivery.state, "blocked")
        self.assertEqual(delivery.delivery_outcome, "account_suspended")
        self.assertEqual(delivery.file_delivery_outcomes[-1]["state"], "blocked")

    def test_artifact_processing_revocation_marks_delivery_blocked(self):
        from superharry.telegram import telegram_reply_delivery

        class RevokingArtifactTransport(SimulatedTelegramTransport):
            def __init__(self):
                super().__init__(confirmed=True)

            def send_document(self, chat_id, name, payload):
                self.documents.append({"chat_id": chat_id, "name": name, "payload": bytes(payload)})
                self.link.revoked_at = timezone.now()
                self.link.save(update_fields=("revoked_at",))
                return {"confirmed": True, "status": "confirmed", "document": {"name": name}}

        transport = RevokingArtifactTransport()
        transport.link = self.link
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Approved answer",
            state="pending",
        )

        result = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(delivery.state, "blocked")
        self.assertEqual(delivery.delivery_outcome, "link_unavailable")
        self.assertEqual(delivery.file_delivery_outcomes[-1]["state"], "blocked")
        self.assertNotEqual(delivery.state, "uncertain")

    def test_awaiting_execution_blocks_core_callback_and_recovery_dispatch(self):
        from superharry.telegram import (
            handle_telegram_update,
            recover_telegram_reply_deliveries,
            telegram_reply_delivery,
        )
        import superharry.chat_turns as chat_turns

        transport = SimulatedTelegramTransport(confirmed=True)
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="dddddddd-dddd-dddd-dddd-dddddddddddd",
            fingerprint="synthetic",
            active=False,
        )
        SkillArtifact.objects.create(
            run=self.run,
            group=self.group,
            name="must-not-send.docx",
            payload=b"DOCX",
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Waiting for skill execution",
            state="awaiting_execution",
            delivery_outcome="execution_pending",
        )

        with patch.object(chat_turns, "execute_coordinated_message") as inference:
            core = telegram_reply_delivery(submission.pk, transport=transport)
            recovered = recover_telegram_reply_deliveries(transport=transport)
            callback = handle_telegram_update({
                "update_id": 701,
                "callback_query": {
                    "id": "awaiting-execution-resend",
                    "data": f"telegram_reply:{submission.pk}:resend",
                    "from": {"id": 987654},
                    "message": {"chat": {"id": 123456, "type": "private"}},
                },
            }, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(core["state"], "awaiting_execution")
        self.assertEqual(recovered["processed"], 0)
        self.assertEqual(callback["state"], "awaiting_execution")
        self.assertFalse(core["dispatched"])
        self.assertFalse(callback["dispatched"])
        self.assertEqual(transport.messages, [])
        self.assertEqual(transport.documents, [])
        inference.assert_not_called()

    def test_direct_reply_recovery_cannot_exceed_retry_bound(self):
        from superharry.telegram import recover_telegram_reply_deliveries, telegram_reply_delivery

        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="66666666-6666-6666-6666-666666666666",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="A" * 5000,
            state="uncertain",
            retry_count=3,
        )
        transport = SimulatedTelegramTransport(confirmed=True)

        result = telegram_reply_delivery(submission.pk, transport=transport)
        recovered = recover_telegram_reply_deliveries(transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "exhausted")
        self.assertEqual(recovered["processed"], 0)
        self.assertEqual(delivery.state, "exhausted")
        self.assertEqual(delivery.retry_count, 3)
        self.assertEqual(transport.messages, [])

    def test_split_reply_delivery_rechecks_account_between_chunks(self):
        from superharry.telegram import telegram_reply_delivery

        class SuspendingTransport:
            def __init__(self):
                self.messages = []

            def send_message(self, chat_id, text, reply_markup=None):
                self.messages.append(text)
                return {"confirmed": True}

        transport = SuspendingTransport()
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="88888888-8888-8888-8888-888888888888",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="A" * 5000,
            state="pending",
        )

        original_send = transport.send_message
        def suspend_after_first(chat_id, text, reply_markup=None):
            result = original_send(chat_id, text, reply_markup)
            if len(transport.messages) == 1:
                self.owner.is_active = False
                self.owner.save(update_fields=("is_active",))
            return result
        transport.send_message = suspend_after_first

        result = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(delivery.state, "blocked")
        self.assertEqual(delivery.delivery_outcome, "account_suspended")
        self.assertEqual(len(transport.messages), 1)

    def test_split_reply_delivery_rechecks_link_between_chunks(self):
        from superharry.telegram import telegram_reply_delivery

        class RevokingTransport:
            def __init__(self):
                self.messages = []

            def send_message(self, chat_id, text, reply_markup=None):
                self.messages.append(text)
                if len(self.messages) == 1:
                    self_owner_link_revoked = True
                    return {"confirmed": True}
                return {"confirmed": True}

        transport = RevokingTransport()
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="77777777-7777-7777-7777-777777777777",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="A" * 5000,
            state="pending",
        )

        original_send = transport.send_message
        def revoke_after_first(chat_id, text, reply_markup=None):
            result = original_send(chat_id, text, reply_markup)
            if len(transport.messages) == 1:
                self.link.revoked_at = timezone.now()
                self.link.save(update_fields=("revoked_at",))
            return result
        transport.send_message = revoke_after_first

        result = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(delivery.state, "blocked")
        self.assertEqual(delivery.delivery_outcome, "link_unavailable")
        self.assertEqual(len(transport.messages), 1)

    def test_reply_delivery_splits_persists_answer_and_retries_without_new_submission(self):
        from superharry.telegram import handle_telegram_update, telegram_reply_delivery
        import superharry.chat_turns as chat_turns

        transport = SimulatedTelegramTransport(confirmed=False)

        def simulated_inference(submission, *args, **kwargs):
            submission.reply.content = "A" * 5000
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        update = {
            "update_id": 34,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Give me a long answer",
            },
        }
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            result = handle_telegram_update(update, transport=transport)
            submission = ChatSubmission.objects.get(owner=self.owner)
            delivery = submission.telegram_reply_delivery
            delivery.state = "uncertain"
            delivery.save(update_fields=("state", "updated_at"))
            failed_transport = SimulatedTelegramTransport(confirmed=False)
            retry = telegram_reply_delivery(submission.pk, transport=failed_transport)

        self.assertEqual(len(transport.messages), 2)
        self.assertEqual("".join(message["text"] for message in transport.messages), "A" * 5000)
        self.assertEqual(retry["state"], "uncertain")
        self.assertEqual(ChatSubmission.objects.filter(owner=self.owner).count(), 1)
        replay = handle_telegram_update(update, transport=transport)
        self.assertFalse(replay["created"])

    def test_persisted_reply_recovery_is_reachable_without_inference(self):
        from superharry.telegram import recover_telegram_reply_deliveries
        import superharry.chat_turns as chat_turns

        transport = SimulatedTelegramTransport(confirmed=False)
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=ChatSubmission.objects.create(
                owner=self.owner,
                reply=self.reply,
                key="11111111-1111-1111-1111-111111111111",
                fingerprint="synthetic",
                active=False,
            ),
            original_answer="Original answer",
            state="uncertain",
        )
        with patch.object(chat_turns, "execute_coordinated_message") as inference:
            result = recover_telegram_reply_deliveries(transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["processed"], 1)
        self.assertEqual(delivery.state, "uncertain")
        self.assertEqual(delivery.retry_count, 1)
        inference.assert_not_called()

    def test_duplicate_reply_update_does_not_resend_confirmed_chunks(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        class ChunkTransport(SimulatedTelegramTransport):
            def __init__(self):
                super().__init__(confirmed=True)
                self.fail_second = True

            def send_message(self, chat_id, text, reply_markup=None):
                self.messages.append({"chat_id": chat_id, "text": text, "reply_markup": reply_markup})
                if len(self.messages) == 2 and self.fail_second:
                    self.fail_second = False
                    return {"confirmed": False, "status": "uncertain"}
                return {"confirmed": True}

        transport = ChunkTransport()
        self.docx.delete()

        def simulated_inference(submission, *args, **kwargs):
            submission.reply.content = "A" * 4096 + "B" * 4096
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        update = {
            "update_id": 38,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Long duplicate answer",
            },
        }
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            first = handle_telegram_update(update, transport=transport)
            sent_after_first = list(transport.messages)
            replay = handle_telegram_update(update, transport=transport)

        submission = ChatSubmission.objects.get(owner=self.owner)
        delivery = submission.telegram_reply_delivery
        self.assertEqual(first["state"], "uncertain")
        self.assertEqual(replay["state"], "uncertain")
        self.assertEqual(transport.messages, sent_after_first)
        self.assertEqual(delivery.text_chunk_outcomes[0]["state"], "confirmed")
        self.assertEqual(delivery.text_chunk_outcomes[1]["state"], "uncertain")

    def test_duplicate_reply_update_reports_persisted_delivery_outcome(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        update = {
            "update_id": 37,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Synthetic duplicate reply",
            },
        }
        transport = SimulatedTelegramTransport()
        def simulated_inference(submission, *args, **kwargs):
            submission.reply.content = "Synthetic duplicate reply"
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=simulated_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            first = handle_telegram_update(update, transport=transport)
            submission = ChatSubmission.objects.get(owner=self.owner)
            delivery = submission.telegram_reply_delivery
            delivery.state = "uncertain"
            delivery.save(update_fields=("state", "updated_at"))
            replay = handle_telegram_update(update, transport=transport)

        self.assertEqual(replay["state"], "uncertain")
        self.assertFalse(replay["dispatched"])

    def test_approval_completion_resumes_persisted_reply_delivery(self):
        from superharry.telegram import resume_telegram_reply_delivery_for_run
        from superharry.models import SkillOutbox

        transport = SimulatedTelegramTransport(confirmed=True)
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="22222222-2222-2222-2222-222222222222",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Approved final answer",
            state="awaiting_approval",
        )
        run = SkillRun.objects.exclude(pk=self.run.pk).first()
        if run is None:
            run = SkillRun.objects.create(
                owner=self.owner,
                skill_name="playwright",
                repository_skill=True,
                reply=self.reply,
            )
        SkillOutbox.objects.update_or_create(
            job_id=run.job_id,
            defaults={"requested_by": self.owner, "execution": run, "payload": {}, "state": "pending"},
        )

        result = resume_telegram_reply_delivery_for_run(run.job_id, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "delivered")
        self.assertEqual(delivery.state, "delivered")

    def test_late_pdf_is_sent_once_without_opening_chat(self):
        from django.core.management import call_command
        from superharry import telegram

        self.docx.delete()
        self.run.skill_name = "pdf"
        self.run.operation = "create"
        self.run.save()
        submission = ChatSubmission.objects.create(
            owner=self.owner, reply=self.reply, active=False,
            key="33333333-3333-3333-3333-333333333333", fingerprint="late",
        )
        transport = SimulatedTelegramTransport()
        with tempfile.TemporaryDirectory() as folder, self.settings(SKILL_SPOOL=folder):
            result = telegram.telegram_reply_delivery(submission.pk, transport=transport)
            self.assertEqual(result["state"], "awaiting_files")
            telegram.recover_telegram_files(transport=transport)
            self.assertFalse(transport.documents)
            root = Path(folder)
            (root / f"{self.run.job_id}.skill-artifacts").write_text(
                '{"generation":0,"files":[{"name":"hello.pdf","data":"JVBERi0="}]}'
            )
            (root / f"{self.run.job_id}.skill-result").write_text('{"status":"complete"}')
            with self.settings(TELEGRAM_RECEIVER_MODE="polling", TELEGRAM_DOCUMENT_TRANSPORT=transport):
                call_command("recover_skill_dispatch")
                call_command("recover_skill_dispatch")
        self.assertEqual(len(transport.messages), 1)
        self.assertEqual([doc["payload"] for doc in transport.documents], [b"%PDF-"])
        self.assertEqual(TelegramReplyDelivery.objects.get(chat_submission=submission).state, "delivered")

    def test_file_delivery_outcomes_are_persisted_with_retry_state(self):
        from superharry.telegram import telegram_reply_delivery

        transport = SimulatedTelegramTransport(confirmed=True)
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="33333333-3333-3333-3333-333333333333",
            fingerprint="synthetic",
            active=False,
        )
        delivery = TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Approved answer",
            state="pending",
        )
        transport.document_result = {"confirmed": False, "status": "uncertain"}

        result = telegram_reply_delivery(submission.pk, transport=transport)

        delivery.refresh_from_db()
        self.assertEqual(result["state"], "uncertain")
        self.assertEqual(delivery.state, "uncertain")
        self.assertEqual(delivery.file_delivery_outcomes[0]["name"], self.docx.name)
        self.assertEqual(delivery.file_delivery_outcomes[0]["state"], "uncertain")

    def test_reply_delivery_rechecks_suspension_and_link_revocation(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns

        def suspended_inference(submission, *args, **kwargs):
            submission.owner.is_active = False
            submission.owner.save(update_fields=("is_active",))
            submission.reply.content = "This must not be delivered"
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        transport = SimulatedTelegramTransport()
        with patch.object(chat_turns, "execute_coordinated_message", side_effect=suspended_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            result = handle_telegram_update({
                "update_id": 35,
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "Suspend during inference",
                },
            }, transport=transport)

        self.assertEqual(result["state"], "blocked")
        self.assertFalse(transport.messages)

    def test_tool_approval_link_uses_existing_web_action_and_waits(self):
        from superharry.telegram import handle_telegram_update
        import superharry.chat_turns as chat_turns
        from superharry.models import SkillOutbox, SkillRun
        from django.urls import reverse

        transport = SimulatedTelegramTransport()

        def approval_inference(submission, *args, **kwargs):
            submission.reply.content = "An external action needs your approval."
            submission.reply.complete = True
            submission.reply.in_progress = False
            submission.reply.save(update_fields=("content", "complete", "in_progress"))
            run = SkillRun.objects.create(
                owner=self.owner,
                skill_name="playwright",
                repository_skill=True,
                reply=submission.reply,
            )
            SkillOutbox.objects.create(
                job_id=run.job_id,
                requested_by=self.owner,
                execution=run,
                payload={"action_request": "Submit synthetic form"},
                state="awaiting_consent",
            )
            class Execution(list):
                def close(self):
                    return None
            return Execution([{"done": True}])

        with patch.object(chat_turns, "execute_coordinated_message", side_effect=approval_inference), patch(
            "superharry.chat.available_route_catalog",
            return_value={"test/free": {"id": "test/free"}},
        ), self.settings(
            OMNIROUTE_URL="http://synthetic-inference.invalid",
            OMNIROUTE_API_KEY="synthetic-key",
            CHAT_MODEL="test/free",
        ):
            result = handle_telegram_update({
                "update_id": 36,
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "Submit the external action",
                },
            }, transport=transport)

        run = SkillRun.objects.exclude(pk=self.run.pk).get(owner=self.owner)
        approval_url = reverse("skill-run-detail", args=(run.job_id,))
        self.assertEqual(result["state"], "awaiting_approval")
        self.assertIn(approval_url, transport.messages[-1]["text"])

    def test_web_only_external_approval_does_not_require_telegram_link(self):
        from superharry.models import SkillOutbox

        run = SkillRun.objects.exclude(pk=self.run.pk).first()
        if run is None:
            run = SkillRun.objects.create(
                owner=self.owner,
                skill_name="playwright",
                repository_skill=True,
                reply=self.reply,
            )
        outbox = SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=self.owner,
            execution=run,
            payload={},
            state="awaiting_consent",
        )
        self.link.revoked_at = timezone.now()
        self.link.save(update_fields=("revoked_at",))
        self.client.force_login(self.owner)

        with tempfile.TemporaryDirectory() as directory:
            with patch("superharry.skill_views.spool", return_value=Path(directory)):
                response = self.client.post(
                    reverse("browser-task-decision", args=(run.job_id,)),
                    {"decision": "approve"},
                )

        self.assertNotEqual(response.status_code, 409)
        outbox.refresh_from_db()
        self.assertNotEqual(outbox.state, "blocked")

    def test_skill_finalization_hooks_telegram_delivery_in_production(self):
        from superharry.skill_lifecycle import execution_outcome
        from superharry.models import TelegramReplyDelivery

        run = SkillRun.objects.exclude(pk=self.run.pk).first()
        if run is None:
            run = SkillRun.objects.create(
                owner=self.owner,
                skill_name="playwright",
                repository_skill=True,
                reply=self.reply,
            )
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=run.reply,
            key="55555555-5555-5555-5555-555555555555",
            fingerprint="synthetic",
            active=False,
        )
        TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Awaiting approved result",
            state="awaiting_execution",
        )
        run.reply.content = "Approved final Telegram answer"
        run.reply.save(update_fields=("content",))
        with patch("superharry.skill_lifecycle.run_result", return_value={"status": "complete", "output": "Approved result"}), patch(
            "superharry.telegram.telegram_reply_delivery",
            return_value={"dispatched": True, "confirmed": True, "state": "delivered"},
        ) as deliver:
            outcome = execution_outcome(run)

        self.assertEqual(outcome["status"], "complete")
        deliver.assert_called_once_with(submission.pk, transport=None)

    def test_revoked_link_blocks_web_approval_execution(self):
        from superharry.models import SkillOutbox, TelegramReplyDelivery

        run = SkillRun.objects.exclude(pk=self.run.pk).first()
        if run is None:
            run = SkillRun.objects.create(
                owner=self.owner,
                skill_name="playwright",
                repository_skill=True,
                reply=self.reply,
            )
        outbox = SkillOutbox.objects.create(
            job_id=run.job_id,
            requested_by=self.owner,
            execution=run,
            payload={},
            state="awaiting_consent",
        )
        submission = ChatSubmission.objects.create(
            owner=self.owner,
            reply=self.reply,
            key="44444444-4444-4444-4444-444444444444",
            fingerprint="synthetic",
            active=False,
        )
        TelegramReplyDelivery.objects.create(
            account=self.owner,
            chat_submission=submission,
            original_answer="Telegram answer",
            state="awaiting_approval",
        )
        self.link.revoked_at = timezone.now()
        self.link.save(update_fields=("revoked_at",))
        self.client.force_login(self.owner)

        with tempfile.TemporaryDirectory() as directory:
            with patch("superharry.skill_views.spool", return_value=Path(directory)):
                response = self.client.post(
                    reverse("browser-task-decision", args=(run.job_id,)),
                    {"decision": "approve"},
                )

        outbox.refresh_from_db()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(outbox.state, "blocked")

    def test_unique_pdf_match_requires_public_proceed_callback_before_confirmation(self):
        import superharry.telegram as telegram_module
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport(confirmed=True)
        initial = handle_telegram_update({
            "update_id": 10,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=10)
        self.assertEqual(initial["state"], "review_hold")
        self.assertEqual(request.account, self.owner)
        self.assertEqual(request.selected_kind, "input")
        self.assertEqual(request.selected_id, self.pdf.pk)
        self.assertEqual(request.state, "review_hold")
        self.assertEqual(len(transport.documents), 0)
        markup = transport.messages[-1]["reply_markup"]
        actions = {button["text"] for row in markup["inline_keyboard"] for button in row}
        self.assertEqual(actions, {"Proceed", "Hold", "Cancel"})
        self.assertIn(request.proposed_name, transport.messages[-1]["text"])
        self.assertIn(request.matching_evidence["source"], transport.messages[-1]["text"])

        proceeded = handle_telegram_update({
            "update_id": 11,
            "callback_query": {
                "id": "public-proceed-11",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertTrue(proceeded["dispatched"])
        self.assertEqual(request.state, "delivered")
        self.assertIsNotNone(request.delivered_at)

        again = handle_telegram_update({
            "update_id": 11,
            "callback_query": {
                "id": "public-proceed-11",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertFalse(again["dispatched"])
        self.assertEqual(len(transport.documents), 1)

    def test_duplicate_update_and_callback_create_no_repeat_delivery(self):
        from superharry.telegram import handle_telegram_update
        from superharry.models import TelegramFileRetrievalRequest

        transport = SimulatedTelegramTransport(confirmed=True)
        payload = {
            "update_id": 21,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }
        first = handle_telegram_update(payload, transport=transport)
        second = handle_telegram_update(payload, transport=transport)

        self.assertTrue(first["created"])
        self.assertFalse(second["created"])
        self.assertEqual(first["state"], "review_hold")
        self.assertEqual(TelegramFileRetrievalRequest.objects.count(), 1)
        self.assertEqual(len(transport.documents), 0)

        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=21)
        callback_payload = {
            "callback_query": {
                "id": "duplicate-proceed",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }
        proceeded = handle_telegram_update(callback_payload, transport=transport)
        callback_duplicate = dict(callback_payload)
        callback_duplicate["callback_query"] = dict(callback_payload["callback_query"])
        callback_duplicate["callback_query"]["data"] = f"retrieval:{request.pk}:proceed"
        duplicated = handle_telegram_update(callback_duplicate, transport=transport)
        self.assertTrue(proceeded["dispatched"])
        self.assertFalse(duplicated["dispatched"])
        self.assertEqual(len(transport.documents), 1)

    def test_ambiguous_matches_require_explicit_selection(self):
        other_pdf = ChatInput.objects.create(
            owner=self.owner,
            conversation=Conversation.objects.create(
                owner=self.owner,
                title="Other report",
            ),
            name="quarterly-report-final.pdf",
            media_type="application/pdf",
            payload=b"%PDF-other",
        )
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 30,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send quarterly report",
            },
        }, transport=transport)

        self.assertEqual(result["state"], "review_hold")
        self.assertTrue(any("Quarterly report" in match["conversation"] for match in result["matches"]))
        self.assertEqual(len(transport.documents), 0)
        self.assertTrue(other_pdf.pk)
        markup = transport.messages[-1]["reply_markup"]
        self.assertTrue(
            any(
                button["text"] == "Cancel"
                and button["callback_data"].startswith("retrieval:")
                for row in markup["inline_keyboard"]
                for button in row
            )
        )
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=30)
        held = handle_telegram_update({
            "update_id": 31,
            "callback_query": {
                "id": "public-hold",
                "data": f"retrieval:{request.pk}:hold",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertEqual(held["state"], "held")
        self.assertEqual(request.state, "held")
        self.assertEqual(request.delivery_outcome, "held")
        self.assertIn("held", transport.messages[-1]["text"].casefold())
        self.assertEqual(len(transport.documents), 0)

    def test_docx_only_match_requires_explicit_callback_selection(self):
        from superharry.telegram import handle_telegram_update
        from superharry.models import TelegramFileRetrievalRequest

        self.pdf.payload = b""
        self.pdf.save(update_fields=["payload"])
        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 40,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send quarterly report DOCX",
            },
        }, transport=transport)

        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=40)
        self.assertEqual(result["state"], "review_hold")
        self.assertEqual(request.selected_kind, "")
        self.assertEqual(len(transport.documents), 0)

        callback = {
            "update_id": 41,
            "callback_query": {
                "id": "callback-1",
                "data": f"retrieval:{request.pk}:select:artifact:{self.docx.pk}",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }
        selected = handle_telegram_update(callback, transport=transport)
        self.assertEqual(selected["state"], "review_hold")
        proceed = {
            "update_id": 42,
            "callback_query": {
                "id": "callback-2",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }
        proceeded = handle_telegram_update(proceed, transport=transport)
        proceeded_again = handle_telegram_update(proceed, transport=transport)
        self.assertTrue(proceeded["dispatched"])
        self.assertFalse(proceeded_again["dispatched"])
        self.assertEqual(len(transport.documents), 1)

    def test_original_pdf_request_offers_account_docx_alternative_when_pdf_is_unavailable(self):
        from superharry.telegram import handle_telegram_update

        self.pdf.payload = b""
        self.pdf.save(update_fields=["payload"])
        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 43,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)

        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=43)
        self.assertEqual(result["state"], "review_hold")
        self.assertEqual(request.matches[0]["kind"], "artifact")
        self.assertEqual(request.matches[0]["id"], self.docx.pk)
        self.assertEqual(request.proposed_file["evidence"]["source"], "conversion_artifact")
        self.assertIn("DOCX", transport.messages[-1]["text"])
        self.assertEqual(len(transport.documents), 0)

    def test_document_confirmation_requires_explicit_document_acknowledgment(self):
        from superharry.telegram import telegram_delivery

        request = TelegramFileRetrievalRequest.objects.create(
            account=self.owner,
            inbound_update_id=44,
            original_intent="Send original PDF",
            state="dispatching",
            selected_kind="input",
            selected_id=self.pdf.pk,
        )

        for document_result in (
            {"ok": True},
            {"success": True},
            {"confirmed": True, "status": "success"},
            {"confirmed": False, "document": {"message_id": 1}},
            {},
        ):
            transport = SimulatedTelegramTransport(document_result=document_result)
            result = telegram_delivery(request.pk, transport=transport)
            request.refresh_from_db()
            self.assertFalse(result["confirmed"])
            self.assertIsNone(request.delivered_at)
            self.assertEqual(request.delivery_outcome, "uncertain")

        transport = SimulatedTelegramTransport(document_result={
            "confirmed": True,
            "status": "confirmed",
            "document": {"message_id": 123, "file_name": "quarterly-report.pdf"},
        })
        confirmed = telegram_delivery(request.pk, transport=transport)
        request.refresh_from_db()
        self.assertTrue(confirmed["confirmed"])
        self.assertEqual(request.state, "delivered")
        self.assertEqual(request.delivery_outcome, "confirmed")
        self.assertIsNotNone(request.delivered_at)

        request.delivered_at = None
        request.state = "dispatching"
        request.delivery_outcome = "dispatching"
        request.save(update_fields=["delivered_at", "state", "delivery_outcome"])
        transport = SimulatedTelegramTransport(document_result={
            "ok": True,
            "result": {"document": {"message_id": 124, "file_name": "quarterly-report.pdf"}},
        })
        confirmed = telegram_delivery(request.pk, transport=transport)
        request.refresh_from_db()
        self.assertTrue(confirmed["confirmed"])
        self.assertEqual(request.delivery_outcome, "confirmed")

    def test_uncertain_delivery_is_recorded_without_confirming_delivery(self):
        from superharry.telegram import handle_telegram_update
        from superharry.models import TelegramFileRetrievalRequest

        transport = SimulatedTelegramTransport(confirmed=False)
        result = handle_telegram_update({
            "update_id": 45,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send original PDF",
            },
        }, transport=transport)

        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=45)
        self.assertEqual(result["state"], "review_hold")
        proceeded = handle_telegram_update({
            "update_id": 451,
            "callback_query": {
                "id": "uncertain-proceed",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        result = proceeded
        request.refresh_from_db()
        self.assertEqual(result["state"], "uncertain")
        self.assertEqual(request.state, "uncertain")
        self.assertEqual(request.delivery_outcome, "uncertain")
        self.assertIsNone(request.delivered_at)
        resend_buttons = [
            button
            for row in transport.messages[-1]["reply_markup"]["inline_keyboard"]
            for button in row
        ]
        self.assertTrue(any(button["text"] == "Resend" for button in resend_buttons))
        self.assertIn("uncertain", transport.messages[-1]["text"].casefold())

        resend_data = f"retrieval:{request.pk}:resend"
        first_resend = handle_telegram_update({
            "update_id": 452,
            "callback_query": {
                "id": "uncertain-resend",
                "data": resend_data,
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        duplicate_resend = handle_telegram_update({
            "update_id": 453,
            "callback_query": {
                "id": "uncertain-resend",
                "data": resend_data,
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertTrue(first_resend["dispatched"])
        self.assertFalse(duplicate_resend["dispatched"])
        self.assertEqual(request.retry_count, 2)

        request.retry_count = 3
        request.save(update_fields=["retry_count"])
        exhausted_resend = handle_telegram_update({
            "update_id": 454,
            "callback_query": {
                "id": "bounded-resend",
                "data": resend_data,
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertFalse(exhausted_resend["dispatched"])
        self.assertEqual(request.retry_count, 3)

    def test_transport_exception_is_reported_as_uncertain_and_recovery_is_bounded(self):
        from superharry.telegram import recover_telegram_retrieval_dispatch

        class UncertainTransport:
            def send_document(self, chat_id, name, payload):
                raise TimeoutError("simulated Telegram transport timeout")

            def send_message(self, chat_id, text, reply_markup=None):
                return {"confirmed": True}

        request = TelegramFileRetrievalRequest.objects.create(
            account=self.owner,
            inbound_update_id=48,
            original_intent="Send original PDF",
            state="dispatching",
            delivery_outcome="dispatching",
            selected_kind="input",
            selected_id=self.pdf.pk,
        )
        transport = UncertainTransport()
        result = recover_telegram_retrieval_dispatch(
            request.pk,
            account=self.owner,
            transport=transport,
        )
        request.refresh_from_db()
        self.assertEqual(result["outcome"], "uncertain")
        self.assertEqual(request.state, "uncertain")
        self.assertEqual(request.delivery_outcome, "uncertain")
        self.assertEqual(request.retry_count, 1)
        self.assertIsNone(request.delivered_at)

    def test_bounded_recovery_rechecks_and_exhausts_uncertain_dispatch(self):
        from superharry.telegram import (
            recover_telegram_retrieval_dispatch,
            recover_telegram_retrieval_requests,
        )

        request = TelegramFileRetrievalRequest.objects.create(
            account=self.owner,
            inbound_update_id=47,
            original_intent="Send original PDF",
            state="dispatching",
            delivery_outcome="dispatching",
            selected_kind="input",
            selected_id=self.pdf.pk,
        )
        transport = SimulatedTelegramTransport(document_result={"ok": True})

        first = recover_telegram_retrieval_dispatch(request.pk, account=self.owner, transport=transport)
        request.refresh_from_db()
        self.assertEqual(first["outcome"], "uncertain")
        self.assertEqual(request.delivery_outcome, "uncertain")
        self.assertEqual(request.retry_count, 1)

        request.retry_count = 3
        request.save(update_fields=["retry_count"])
        exhausted = recover_telegram_retrieval_dispatch(request.pk, account=self.owner, transport=transport)
        request.refresh_from_db()
        self.assertEqual(exhausted["outcome"], "exhausted")
        self.assertEqual(request.state, "uncertain")
        self.assertEqual(request.delivery_outcome, "exhausted")
        request.state = "delivered"
        request.save(update_fields=["state"])

        bounded_request = TelegramFileRetrievalRequest.objects.create(
            account=self.owner,
            inbound_update_id=49,
            original_intent="Send original PDF",
            state="dispatching",
            selected_kind="input",
            selected_id=self.pdf.pk,
        )
        bounded_request.cancelled_at = timezone.now()
        bounded_request.save(update_fields=["cancelled_at"])
        bounded = recover_telegram_retrieval_requests(limit=1, transport=transport)
        bounded_request.refresh_from_db()
        self.assertEqual(bounded["processed"], 1)
        self.assertEqual(bounded_request.state, "cancelled")

    def test_cross_account_link_identity_cannot_retrieve_another_account_file(self):
        from superharry.telegram import handle_telegram_update

        TelegramChatLink.objects.create(
            account=self.other,
            telegram_user_id=777777,
            private_chat_id=123456,
        )
        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 46,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 888888},
                "text": "Send original PDF",
            },
        }, transport=transport)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(len(transport.documents), 0)

    def test_revocation_cancellation_and_unavailability_block_delivery(self):
        from superharry.telegram import handle_telegram_update
        from superharry.models import TelegramFileRetrievalRequest

        transport = SimulatedTelegramTransport()
        self.link.revoked_at = timezone.now()
        self.link.save(update_fields=["revoked_at"])
        result = handle_telegram_update({
            "update_id": 50,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send original PDF",
            },
        }, transport=transport)
        self.assertEqual(result["state"], "blocked")
        self.assertEqual(len(transport.documents), 0)

        self.link.revoked_at = None
        self.link.save(update_fields=["revoked_at"])
        duplicate_conversation = Conversation.objects.create(owner=self.owner, title="Quarterly report duplicate")
        duplicate_pdf = ChatInput.objects.create(
            owner=self.owner,
            conversation=duplicate_conversation,
            name="quarterly-report-duplicate.pdf",
            media_type="application/pdf",
            payload=b"%PDF-duplicate",
        )
        self.run.selected_input_ids = [self.pdf.pk, duplicate_pdf.pk]
        self.run.save(update_fields=["selected_input_ids"])
        result = handle_telegram_update({
            "update_id": 51,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=51)
        request.cancelled_at = timezone.now()
        request.state = "cancelled"
        request.save(update_fields=["cancelled_at", "state"])
        blocked = handle_telegram_update({
            "update_id": 52,
            "callback_query": {
                "id": "cancel-1",
                "data": f"retrieval:{request.pk}:cancel",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertEqual(blocked["state"], "cancelled")
        self.assertEqual(len(transport.documents), 0)

    def test_canonical_model_names_and_no_aliases_are_exposed(self):
        import superharry.models as models

        self.assertTrue(hasattr(models, "TelegramFileRetrievalRequest"))
        self.assertTrue(hasattr(models, "TelegramInboundUpdate"))
        self.assertFalse(hasattr(models, "TelegramRetrievalRequest"))
        self.assertFalse(hasattr(models, "TelegramRetrievalUpdate"))

    def test_search_excludes_arbitrary_owned_pdf_and_convert_artifact(self):
        from superharry.telegram import handle_telegram_update

        arbitrary = ChatInput.objects.create(
            owner=self.owner,
            conversation=Conversation.objects.create(owner=self.owner, title="Unrelated"),
            name="unrelated.pdf",
            media_type="application/pdf",
            payload=b"%PDF-unrelated",
        )
        result = handle_telegram_update({
            "update_id": 60,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send unrelated PDF",
            },
        }, transport=SimulatedTelegramTransport())
        self.assertEqual(result["state"], "no_match")
        self.assertFalse(any(match["id"] == arbitrary.pk for match in result["matches"]))

    def test_ambiguous_selection_requires_explicit_proceed_and_persists_evidence(self):
        from superharry.telegram import handle_telegram_update

        Conversation.objects.create(owner=self.owner, title="Other report")
        second = ChatInput.objects.create(
            owner=self.owner,
            conversation=Conversation.objects.create(owner=self.owner, title="Second quarterly"),
            name="quarterly-report-final.pdf",
            media_type="application/pdf",
            payload=b"%PDF-other",
        )
        self.run.selected_input_ids = [self.pdf.pk, second.pk]
        self.run.save(update_fields=["selected_input_ids"])
        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 61,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send quarterly report",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=61)
        self.assertEqual(result["state"], "review_hold")

        selected_match = request.matches[0]
        selected = handle_telegram_update({
            "update_id": 62,
            "callback_query": {
                "id": "review-62",
                "data": f"retrieval:{request.pk}:select:{selected_match['kind']}:{selected_match['id']}",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertEqual(selected["state"], "review_hold")
        self.assertEqual(request.state, "review_hold")
        self.assertEqual(request.selected_id, selected_match["id"])
        self.assertIsInstance(request.review_hold, dict)
        self.assertEqual(request.review_hold["original_intent"], "Send quarterly report")
        self.assertIn("matching_evidence", request.review_hold)
        self.assertEqual(len(transport.documents), 0)

        duplicate = handle_telegram_update({
            "update_id": 63,
            "callback_query": {
                "id": "review-62",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertFalse(duplicate["dispatched"])

    def test_review_hold_proceed_rechecks_stale_cancellation_and_revocation(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        second = ChatInput.objects.create(
            owner=self.owner,
            conversation=Conversation.objects.create(owner=self.owner, title="Second quarterly"),
            name="quarterly-report-final.pdf",
            media_type="application/pdf",
            payload=b"%PDF-other",
        )
        self.run.selected_input_ids = [self.pdf.pk, second.pk]
        self.run.save(update_fields=["selected_input_ids"])
        initial = handle_telegram_update({
            "update_id": 70,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send quarterly report",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=70)

        selected_match = request.matches[0]
        handle_telegram_update({
            "update_id": 71,
            "callback_query": {
                "id": "review-71",
                "data": f"retrieval:{request.pk}:select:{selected_match['kind']}:{selected_match['id']}",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)

        request.cancelled_at = timezone.now()
        request.state = "cancelled"
        request.save(update_fields=["cancelled_at", "state", "updated_at"])
        cancelled = handle_telegram_update({
            "update_id": 72,
            "callback_query": {
                "id": "review-72",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertEqual(cancelled["state"], "cancelled")
        self.assertFalse(cancelled["dispatched"])
        self.assertEqual(len(transport.documents), 0)

    def test_held_clarification_resumes_review_before_delivery(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        initial = handle_telegram_update({
            "update_id": 80,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=80)
        held = handle_telegram_update({
            "update_id": 81,
            "callback_query": {
                "id": "hold-clarification",
                "data": f"retrieval:{request.pk}:hold",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        self.assertEqual(held["state"], "held")
        self.assertEqual(len(transport.documents), 0)

        clarified = handle_telegram_update({
            "update_id": 82,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Use the quarterly report PDF",
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertEqual(clarified["state"], "review_hold")
        self.assertEqual(request.state, "review_hold")
        self.assertEqual(request.review_hold["resolution"], "clarification")
        actions = {
            button["text"]
            for row in transport.messages[-1]["reply_markup"]["inline_keyboard"]
            for button in row
        }
        self.assertEqual(actions, {"Proceed", "Hold", "Cancel"})
        self.assertEqual(len(transport.documents), 0)

        proceeded = handle_telegram_update({
            "update_id": 83,
            "callback_query": {
                "id": "clarified-proceed",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()
        self.assertTrue(proceeded["dispatched"])
        self.assertEqual(request.state, "delivered")
        self.assertEqual(len(transport.documents), 1)

    def test_public_clarification_changes_intent_and_updates_selected_file(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        initial = handle_telegram_update({
            "update_id": 90,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=90)
        handle_telegram_update({
            "update_id": 91,
            "callback_query": {
                "id": "hold-docx",
                "data": f"retrieval:{request.pk}:hold",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)

        clarified = handle_telegram_update({
            "update_id": 92,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the converted quarterly report DOCX",
            },
        }, transport=transport)
        request.refresh_from_db()

        self.assertEqual(clarified["state"], "review_hold")
        self.assertEqual(request.original_intent, "Send the converted quarterly report DOCX")
        self.assertEqual(request.selected_kind, "artifact")
        self.assertEqual(request.selected_id, self.docx.pk)
        self.assertEqual(request.proposed_file["id"], self.docx.pk)
        self.assertEqual(request.matching_evidence["source"], "conversion_artifact")
        self.assertEqual(request.review_hold["matching_evidence"]["source"], "conversion_artifact")

    def test_public_clarification_blocks_stale_selection_after_proceed(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        initial = handle_telegram_update({
            "update_id": 93,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=93)
        handle_telegram_update({
            "update_id": 94,
            "callback_query": {
                "id": "hold-no-match",
                "data": f"retrieval:{request.pk}:hold",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        stale_id = request.selected_id

        clarified = handle_telegram_update({
            "update_id": 95,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the unrelated budget spreadsheet",
            },
        }, transport=transport)
        request.refresh_from_db()
        proceeded = handle_telegram_update({
            "update_id": 96,
            "callback_query": {
                "id": "stale-proceed",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)

        self.assertEqual(clarified["state"], "review_hold")
        self.assertEqual(request.state, "review_hold")
        self.assertIsNone(request.selected_id)
        self.assertEqual(stale_id, self.pdf.pk)
        self.assertFalse(proceeded["dispatched"])
        self.assertEqual(len(transport.documents), 0)

    def test_public_clarification_resolved_selection_can_proceed(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        initial = handle_telegram_update({
            "update_id": 97,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the original PDF",
            },
        }, transport=transport)
        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=97)
        handle_telegram_update({
            "update_id": 98,
            "callback_query": {
                "id": "hold-resolve",
                "data": f"retrieval:{request.pk}:hold",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)

        clarified = handle_telegram_update({
            "update_id": 99,
            "message": {
                "chat": {"id": 123456, "type": "private"},
                "from": {"id": 987654},
                "text": "Send the converted quarterly report DOCX",
            },
        }, transport=transport)
        request.refresh_from_db()
        proceeded = handle_telegram_update({
            "update_id": 100,
            "callback_query": {
                "id": "resolved-proceed",
                "data": f"retrieval:{request.pk}:proceed",
                "from": {"id": 987654},
                "message": {"chat": {"id": 123456, "type": "private"}},
            },
        }, transport=transport)
        request.refresh_from_db()

        self.assertEqual(clarified["state"], "review_hold")
        self.assertEqual(request.selected_kind, "artifact")
        self.assertEqual(request.selected_id, self.docx.pk)
        self.assertTrue(proceeded["dispatched"])
        self.assertEqual(request.state, "delivered")
        self.assertEqual(transport.documents[0]["name"], "quarterly-report.docx")
