from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from unittest.mock import patch
from django.utils import timezone

from superharry.models import (
    ArtifactGroup,
    ChatInput,
    Conversation,
    Message,
    SkillArtifact,
    SkillRun,
    TelegramChatLink,
)


class SimulatedTelegramTransport:
    def __init__(self, confirmed=True):
        self.confirmed = confirmed
        self.messages = []
        self.documents = []

    def send_message(self, chat_id, text, reply_markup=None):
        self.messages.append({
            "chat_id": chat_id,
            "text": text,
            "reply_markup": reply_markup,
        })
        return {"confirmed": True}

    def send_document(self, chat_id, name, payload):
        self.documents.append({
            "chat_id": chat_id,
            "name": name,
            "payload": bytes(payload),
        })
        return {"confirmed": self.confirmed, "status": "confirmed" if self.confirmed else "uncertain"}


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

    def test_unique_pdf_match_is_persisted_then_delivered_only_after_confirmation(self):
        import superharry.telegram as telegram_module

        transport = SimulatedTelegramTransport(confirmed=True)
        with patch.object(telegram_module, "telegram_transport", transport):
            response = self.update("Send the original PDF", update_id=10)

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertIn("confirmed", body)
        from superharry.models import TelegramFileRetrievalRequest

        request = TelegramFileRetrievalRequest.objects.get(inbound_update_id=10)
        self.assertEqual(request.account, self.owner)
        self.assertEqual(request.selected_kind, "input")
        self.assertEqual(request.selected_id, self.pdf.pk)
        self.assertEqual(request.state, "delivered")
        self.assertIsNotNone(request.delivered_at)

        transport = SimulatedTelegramTransport(confirmed=True)
        response = telegram_module.telegram_delivery(request.pk, transport=transport)
        self.assertFalse(response["dispatched"])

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
        self.assertEqual(TelegramFileRetrievalRequest.objects.count(), 1)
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

        self.assertEqual(result["state"], "awaiting_selection")
        self.assertTrue(any("Quarterly report" in match["conversation"] for match in result["matches"]))
        self.assertEqual(len(transport.documents), 0)
        self.assertTrue(other_pdf.pk)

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
        self.assertEqual(result["state"], "awaiting_selection")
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
        selected_again = handle_telegram_update(callback, transport=transport)
        self.assertTrue(selected["dispatched"])
        self.assertFalse(selected_again["dispatched"])
        self.assertEqual(len(transport.documents), 1)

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
        self.assertEqual(result["state"], "uncertain")
        self.assertEqual(request.state, "uncertain")
        self.assertEqual(request.delivery_outcome, "uncertain")
        self.assertIsNone(request.delivered_at)

    def test_cross_account_link_identity_cannot_retrieve_another_account_file(self):
        from superharry.telegram import handle_telegram_update

        transport = SimulatedTelegramTransport()
        result = handle_telegram_update({
            "update_id": 46,
            "message": {
                "chat": {"id": 999999, "type": "private"},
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
