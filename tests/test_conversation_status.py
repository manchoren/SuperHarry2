from datetime import datetime, timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.utils import timezone

from superharry.models import Conversation, Message, TelegramChatLink


class ConversationStatusTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="status-owner")
        self.client.force_login(self.owner)
        self.conversation = Conversation.objects.create(owner=self.owner, title="Status")

    def status(self):
        return self.client.get('/chat/status/').json()['conversations'][0]

    def test_thinking_unread_and_seen_states(self):
        self.client.post(f'/chat/{self.conversation.pk}/seen/', {'opened': '1'})
        reply = Message.objects.create(conversation=self.conversation, role='assistant', in_progress=True, complete=False)
        self.assertEqual(self.status()['state'], 'thinking')
        reply.in_progress = False
        reply.complete = True
        reply.completed_at = timezone.now() + timedelta(seconds=1)
        reply.save()
        self.assertEqual(self.status()['state'], 'unread')
        self.client.post(f'/chat/{self.conversation.pk}/seen/', {'opened': '1'})
        self.conversation.refresh_from_db()
        self.assertIsNotNone(self.conversation.last_opened_at)
        # Put completion before the current open to avoid dependence on clock resolution.
        reply.completed_at = self.conversation.seen_through - timedelta(seconds=1)
        reply.save(update_fields=('completed_at',))
        self.assertEqual(self.status()['state'], 'seen')
        self.assertIsNotNone(self.status()['last_opened'])

    def test_mark_seen_and_status_are_owner_scoped(self):
        Message.objects.create(conversation=self.conversation, role='assistant', complete=True, completed_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.status()['state'], 'unread')
        self.client.get(f'/chat/{self.conversation.pk}/')
        self.assertEqual(self.status()['state'], 'unread')
        self.assertEqual(self.client.post(f'/chat/{self.conversation.pk}/seen/').status_code, 204)
        self.assertEqual(self.status()['state'], 'seen')
        other = Client()
        other.force_login(get_user_model().objects.create_user(username='status-other'))
        self.assertEqual(other.get('/chat/status/').json()['conversations'], [])
        self.assertEqual(other.post(f'/chat/{self.conversation.pk}/seen/').status_code, 404)

    def test_activity_groups_and_active_group_ignore_last_opened(self):
        now = timezone.make_aware(datetime(2026, 12, 17, 12))
        yesterday = now - timedelta(days=1)
        older = Conversation.objects.create(owner=self.owner, title="Older")
        recent = Conversation.objects.create(owner=self.owner, title="Yesterday")
        legacy = Conversation.objects.create(owner=self.owner, title="Legacy")
        Message.objects.create(conversation=self.conversation, role="user", created_at=now - timedelta(days=730))
        Message.objects.create(conversation=self.conversation, role="user", created_at=now)
        Message.objects.create(conversation=recent, role="user", created_at=yesterday)
        Message.objects.create(conversation=older, role="user", created_at=yesterday - timedelta(days=1))
        Message.objects.create(
            conversation=legacy, role="assistant", created_at=None,
            completed_at=now - timedelta(hours=1),
        )
        with patch("django.utils.timezone.now", return_value=now):
            self.client.post(f"/chat/{older.pk}/seen/", {"opened": "1"})
            items = self.client.get("/chat/status/").json()["conversations"]
            self.assertEqual(
                [(item["id"], item["group"]) for item in items],
                [(self.conversation.pk, "today"), (legacy.pk, "today"), (recent.pk, "yesterday"), (older.pk, "older")],
            )
            new_chat = self.client.get("/").context["conversation_groups"]
            active_chat = self.client.get(f"/chat/{older.pk}/").context["conversation_groups"]
        self.assertEqual([key for key, group in new_chat.items() if group["open"]], ["today"])
        self.assertEqual([key for key, group in active_chat.items() if group["open"]], ["today", "older"])

    def test_telegram_indicator_follows_live_link(self):
        other_chat = Conversation.objects.create(owner=self.owner, title="Other", telegram_managed=True)
        link = TelegramChatLink.objects.create(
            account=self.owner, telegram_user_id=42, private_chat_id=42,
            active_conversation=self.conversation,
        )

        def linked_ids():
            items = self.client.get("/chat/status/").json()["conversations"]
            return [item["id"] for item in items if item["telegram_linked"]]

        self.assertEqual(linked_ids(), [self.conversation.pk])
        link.active_conversation = other_chat
        link.save(update_fields=("active_conversation",))
        self.assertEqual(linked_ids(), [other_chat.pk])
        link.revoked_at = timezone.now()
        link.save(update_fields=("revoked_at",))
        self.assertEqual(linked_ids(), [])
