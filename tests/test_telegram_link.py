from datetime import timedelta
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone
from unittest.mock import patch

from superharry.models import (
    Conversation,
    ConversationWorkspace,
    ModelVisibility,
    TelegramChatLink,
    TelegramLinkChallenge,
)


@override_settings(
    TELEGRAM_RECEIVER_MODE="webhook",
    TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
    TELEGRAM_BOT_USERNAME="SuperHarryBot",
    TELEGRAM_WEBHOOK_URL="https://telegram.example.com/telegram/webhook/",
    ALLOWED_HOSTS=["localhost", "127.0.0.1", "telegram.example.com", "testserver"],
)
class TelegramLinkTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="telegram-user",
            password="synthetic-password-123",
        )
        self.client.force_login(self.user)

    def generate_challenge(self):
        response = self.client.post(reverse("telegram-link-challenge"))
        self.assertEqual(response.status_code, 200)
        return response

    def telegram_update(self, text, chat_id=123456, chat_type="private", user_id=987654):
        return self.client.post(
            reverse("telegram-update"),
            data={
                "message": {
                    "chat": {"id": chat_id, "type": chat_type},
                    "from": {"id": user_id},
                    "text": text,
                }
            },
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )

    def test_authenticated_web_session_generates_short_lived_private_chat_challenge(self):
        response = self.generate_challenge()
        payload = response.json()

        challenge = TelegramLinkChallenge.objects.get(token=payload["token"])
        self.assertEqual(challenge.account, self.user)
        self.assertFalse(challenge.used)
        self.assertFalse(challenge.revoked)
        self.assertLess(challenge.expires_at - challenge.created_at, timedelta(hours=1))
        self.assertTrue(payload["deep_link"].startswith("https://t.me/"))

    def test_private_chat_callback_consumes_challenge_once_and_binds_identity(self):
        payload = self.generate_challenge().json()

        first = self.telegram_update("/start " + payload["token"])
        second = self.telegram_update("/start " + payload["token"])

        self.assertEqual(first.status_code, 200)
        self.assertTrue(first.json()["linked"])
        self.assertEqual(second.status_code, 409)
        challenge = TelegramLinkChallenge.objects.get(token=payload["token"])
        challenge.refresh_from_db()
        self.assertTrue(challenge.used)
        self.assertEqual(challenge.telegram_user_id, 987654)
        self.assertEqual(challenge.private_chat_id, 123456)

        link = challenge.account.telegram_chat_link
        self.assertEqual(link.telegram_user_id, 987654)
        self.assertEqual(link.private_chat_id, 123456)
        self.assertIsNone(link.revoked_at)

    def test_expired_and_group_chat_challenges_are_rejected(self):
        payload = self.generate_challenge().json()
        challenge = TelegramLinkChallenge.objects.get(token=payload["token"])
        challenge.expires_at = timezone.now() - timedelta(seconds=1)
        challenge.save(update_fields=["expires_at"])

        expired = self.telegram_update("/start " + payload["token"])
        self.assertEqual(expired.status_code, 410)

        new_payload = self.generate_challenge().json()
        group = self.telegram_update(
            "/start " + new_payload["token"],
            chat_id=-100123,
            chat_type="group",
        )
        self.assertEqual(group.status_code, 400)
        self.assertFalse(TelegramLinkChallenge.objects.get(token=new_payload["token"]).used)

    def test_revocation_invalidates_link_and_pending_challenges(self):
        payload = self.generate_challenge().json()
        linked = self.telegram_update("/start " + payload["token"])
        self.assertEqual(linked.status_code, 200)
        pending_payload = self.generate_challenge().json()
        pending_challenge = TelegramLinkChallenge.objects.get(token=pending_payload["token"])

        revoked = self.client.post(reverse("telegram-link-revoke"))
        self.assertEqual(revoked.status_code, 200)
        challenge = TelegramLinkChallenge.objects.get(token=payload["token"])
        self.assertTrue(challenge.revoked)
        pending_challenge.refresh_from_db()
        self.assertTrue(pending_challenge.revoked)
        link = TelegramChatLink.objects.get(account=self.user)
        self.assertIsNotNone(link.revoked_at)

        from superharry.telegram import active_telegram_link

        self.assertIsNone(active_telegram_link(self.user))

        reused = self.telegram_update("/start " + payload["token"])
        self.assertIn(reused.status_code, (409, 410, 400))
        pending_reused = self.telegram_update("/start " + pending_payload["token"])
        self.assertIn(pending_reused.status_code, (409, 410, 400))

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_https_webhook_requires_csrf_exemption_exact_secret_and_public_host(self):
        csrf_client = Client(enforce_csrf_checks=True)
        payload = {"update_id": 295999}

        missing = csrf_client.post(
            reverse("telegram-webhook"),
            data=payload,
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            secure=True,
        )
        wrong = csrf_client.post(
            reverse("telegram-webhook"),
            data=payload,
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="wrong",
            secure=True,
        )
        accepted = csrf_client.post(
            reverse("telegram-webhook"),
            data=payload,
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        evil_host = csrf_client.post(
            reverse("telegram-webhook"),
            data=payload,
            content_type="application/json",
            HTTP_HOST="evil.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )

        self.assertEqual(missing.status_code, 403)
        self.assertEqual(wrong.status_code, 403)
        self.assertEqual(accepted.status_code, 200)
        self.assertEqual(evil_host.status_code, 400)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_https_webhook_never_starts_without_private_secret(self):
        response = self.client.post(
            reverse("telegram-webhook"),
            data={"update_id": 295998},
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            secure=True,
        )
        self.assertEqual(response.status_code, 503)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        TELEGRAM_BOT_USERNAME="",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_https_webhook_never_starts_without_bot_identity(self):
        response = self.client.post(
            reverse("telegram-webhook"),
            data={"update_id": 295995},
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            secure=True,
        )
        self.assertEqual(response.status_code, 503)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_malformed_webhook_json_is_rejected_with_400(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("telegram-webhook"),
            data=b"{not-json",
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        self.assertEqual(response.status_code, 400)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        TELEGRAM_BOT_USERNAME="SuperHarryBot",
        TELEGRAM_WEBHOOK_URL="https://telegram.example.com/telegram/webhook/",
        ALLOWED_HOSTS=["telegram.example.com", "other.example.com"],
    )
    def test_valid_non_object_webhook_json_is_rejected_with_400(self):
        csrf_client = Client(enforce_csrf_checks=True)
        for payload in ([], None, "text", 42, True):
            response = csrf_client.post(
                reverse("telegram-webhook"),
                data=json.dumps(payload),
                content_type="application/json",
                HTTP_HOST="telegram.example.com",
                HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
                secure=True,
            )
            self.assertEqual(response.status_code, 400)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="webhook",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        TELEGRAM_BOT_USERNAME="SuperHarryBot",
        TELEGRAM_WEBHOOK_URL="https://telegram.example.com/telegram/webhook/",
        ALLOWED_HOSTS=["telegram.example.com", "other.example.com"],
    )
    def test_webhook_host_must_exactly_match_configured_webhook_url_hostname(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("telegram-webhook"),
            data={"update_id": 295994},
            content_type="application/json",
            HTTP_HOST="other.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        self.assertEqual(response.status_code, 400)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="polling",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_polling_mode_rejects_webhook_update_injection(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("telegram-webhook"),
            data={"update_id": 295997},
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        self.assertEqual(response.status_code, 409)

    @override_settings(
        TELEGRAM_RECEIVER_MODE="disabled",
        TELEGRAM_WEBHOOK_SECRET="exact-private-secret",
        ALLOWED_HOSTS=["telegram.example.com"],
    )
    def test_disabled_mode_rejects_webhook_update_injection(self):
        response = Client(enforce_csrf_checks=True).post(
            reverse("telegram-webhook"),
            data={"update_id": 295996},
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        self.assertEqual(response.status_code, 409)

    def test_settings_controls_use_shared_buttons_and_link_requires_login(self):
        response = self.client.get(reverse("account-settings"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Telegram")
        self.assertContains(response, "Create Telegram link")
        self.assertContains(response, "sh-button")

        anonymous = self.client_class()
        challenge = anonymous.post(reverse("telegram-link-challenge"))
        self.assertEqual(challenge.status_code, 302)
        revoke = anonymous.post(reverse("telegram-link-revoke"))
        self.assertEqual(revoke.status_code, 302)

    def test_create_and_revoke_actions_keep_telegram_tab_active(self):
        created = self.client.post(
            reverse("account-settings"),
            {"action": "telegram-link"},
        )
        self.assertContains(
            created,
            'id="telegram-tab" href="#telegram" role="tab" aria-controls="telegram" aria-selected="true"',
            status_code=200,
        )

        revoked = self.client.post(
            reverse("account-settings"),
            {"action": "telegram-revoke"},
        )
        self.assertContains(
            revoked,
            'id="telegram-tab" href="#telegram" role="tab" aria-controls="telegram" aria-selected="true"',
            status_code=200,
        )

    def test_cross_owner_cannot_claim_an_already_linked_identity(self):
        payload = self.generate_challenge().json()
        self.assertEqual(self.telegram_update("/start " + payload["token"]).status_code, 200)

        other = get_user_model().objects.create_user(
            username="other-telegram-user",
            password="other-synthetic-password",
        )
        other_client = self.client_class()
        other_client.force_login(other)
        other_payload = other_client.post(reverse("telegram-link-challenge")).json()
        conflict = other_client.post(
            reverse("telegram-update"),
            data={
                "message": {
                    "chat": {"id": 123456, "type": "private"},
                    "from": {"id": 987654},
                    "text": "/start " + other_payload["token"],
                }
            },
            content_type="application/json",
            HTTP_HOST="telegram.example.com",
            HTTP_X_TELEGRAM_BOT_API_SECRET_TOKEN="exact-private-secret",
            secure=True,
        )
        self.assertEqual(conflict.status_code, 409)

    def test_cross_owner_cannot_claim_either_linked_component(self):
        payload = self.generate_challenge().json()
        self.assertEqual(self.telegram_update("/start " + payload["token"]).status_code, 200)

        other = get_user_model().objects.create_user(
            username="other-component-user",
            password="other-synthetic-password",
        )
        other_client = self.client_class()
        other_client.force_login(other)

        same_user_new_chat = other_client.post(reverse("telegram-link-challenge")).json()
        same_user_conflict = self.telegram_update(
            "/start " + same_user_new_chat["token"],
            chat_id=222222,
            user_id=987654,
        )
        self.assertEqual(same_user_conflict.status_code, 409)

        same_chat_new_user = other_client.post(reverse("telegram-link-challenge")).json()
        same_chat_conflict = self.telegram_update(
            "/start " + same_chat_new_user["token"],
            chat_id=123456,
            user_id=888888,
        )
        self.assertEqual(same_chat_conflict.status_code, 409)

    def link_account(self):
        link = TelegramChatLink.objects.create(
            account=self.user,
            telegram_user_id=987654,
            private_chat_id=123456,
        )
        return link

    def test_settings_list_switch_model_and_delete_are_owner_scoped(self):
        link = self.link_account()
        first = Conversation.objects.create(
            owner=self.user,
            title="Telegram one",
            preferred_model="test/model-a",
            telegram_managed=True,
        )
        second = Conversation.objects.create(
            owner=self.user,
            title="Telegram two",
            preferred_model="test/model-b",
            telegram_managed=True,
        )
        link.active_conversation = first
        link.save(update_fields=("active_conversation",))

        response = self.client.get(reverse("account-settings"))
        self.assertContains(response, "Telegram one")
        self.assertContains(response, "Telegram two")
        self.assertContains(response, "Active")
        self.assertContains(response, 'name="confirmation"')
        self.assertContains(response, 'value="DELETE"')

        switched = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-switch",
            "conversation_id": second.pk,
        })
        self.assertEqual(switched.status_code, 200)
        link.refresh_from_db()
        self.assertEqual(link.active_conversation, second)

        other = get_user_model().objects.create_user(
            username="telegram-other",
            password="other-synthetic-password",
        )
        other_conversation = Conversation.objects.create(owner=other, title="Other")
        blocked_switch = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-switch",
            "conversation_id": other_conversation.pk,
        })
        self.assertEqual(blocked_switch.status_code, 200)
        link.refresh_from_db()
        self.assertEqual(link.active_conversation, second)

        blocked_delete = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-delete",
            "conversation_id": second.pk,
        })
        self.assertEqual(blocked_delete.status_code, 400)
        self.assertTrue(Conversation.objects.filter(pk=second.pk).exists())

        deleted = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-delete",
            "conversation_id": second.pk,
            "confirmation": "DELETE",
        })
        self.assertEqual(deleted.status_code, 200)
        link.refresh_from_db()
        self.assertIsNone(link.active_conversation)
        self.assertFalse(Conversation.objects.filter(pk=second.pk).exists())

    def test_settings_lists_only_telegram_managed_conversations(self):
        link = self.link_account()
        telegram_conversation = Conversation.objects.create(
            owner=self.user,
            title="Telegram managed",
            telegram_managed=True,
        )
        regular_conversation = Conversation.objects.create(
            owner=self.user,
            title="Web only",
            telegram_managed=False,
        )
        link.active_conversation = telegram_conversation
        link.save(update_fields=("active_conversation",))

        response = self.client.get(reverse("account-settings"))

        self.assertContains(response, "Telegram managed")
        self.assertNotContains(response, "Web only")

        blocked_switch = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-switch",
            "conversation_id": regular_conversation.pk,
        })
        self.assertContains(blocked_switch, "Conversation not found.")
        blocked_delete = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-delete",
            "conversation_id": regular_conversation.pk,
            "confirmation": "DELETE",
        })
        self.assertContains(blocked_delete, "Conversation not found.")
        self.assertTrue(Conversation.objects.filter(pk=regular_conversation.pk).exists())

    def test_create_uses_saved_memory_and_delete_closes_regular_workspace(self):
        link = self.link_account()
        link.saved_memory_enabled = False
        link.saved_model = "test/saved"
        link.save(update_fields=("saved_memory_enabled", "saved_model"))

        with patch("superharry.soul.available_route_catalog", return_value={
            "test/saved": {"id": "test/saved", "name": "Saved"},
        }):
            created = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-create",
            })
        self.assertEqual(created.status_code, 200)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertFalse(conversation.memory_enabled)
        self.assertEqual(conversation.preferred_model, "test/saved")

        workspace = ConversationWorkspace.objects.create(
            conversation=conversation,
            owner=self.user,
            storage_key="test-telegram-delete-workspace",
        )
        fixed_confirmed_bypass = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-delete",
            "conversation_id": conversation.pk,
            "confirmed": "1",
        })
        self.assertEqual(fixed_confirmed_bypass.status_code, 400)
        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())

        missing_confirmation = self.client.post(reverse("account-settings"), {
            "action": "telegram-conversation-delete",
            "conversation_id": conversation.pk,
        })
        self.assertEqual(missing_confirmation.status_code, 400)
        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())

        with patch("superharry.soul.close_workspace_admission") as close_workspace:
            deleted = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-delete",
                "conversation_id": conversation.pk,
                "confirmation": "DELETE",
            })
        self.assertEqual(deleted.status_code, 200)
        close_workspace.assert_called_once()
        owner_arg, conversation_arg = close_workspace.call_args.args
        self.assertEqual(owner_arg.pk, self.user.pk)
        self.assertEqual(conversation_arg.owner_id, self.user.pk)
        self.assertFalse(Conversation.objects.filter(pk=conversation.pk).exists())

    def test_model_selection_rejects_inactive_and_cross_owner_conversations(self):
        link = self.link_account()
        active = Conversation.objects.create(
            owner=self.user,
            title="Active Telegram",
            preferred_model="test/active",
            telegram_managed=True,
        )
        inactive = Conversation.objects.create(
            owner=self.user,
            title="Inactive Telegram",
            preferred_model="test/inactive",
            telegram_managed=True,
        )
        link.active_conversation = active
        link.saved_model = "test/active"
        link.save(update_fields=("active_conversation", "saved_model"))

        catalog = {
            "test/active": {"id": "test/active", "name": "Active"},
            "test/inactive": {"id": "test/inactive", "name": "Inactive"},
            "test/replacement": {"id": "test/replacement", "name": "Replacement"},
        }
        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            inactive_response = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-model",
                "conversation_id": inactive.pk,
                "model": "test/replacement",
            })
        self.assertEqual(inactive_response.status_code, 400)
        inactive.refresh_from_db()
        active.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(inactive.preferred_model, "test/inactive")
        self.assertEqual(active.preferred_model, "test/active")
        self.assertEqual(link.saved_model, "test/active")

        other = get_user_model().objects.create_user(
            username="telegram-model-other",
            password="other-synthetic-password",
        )
        other_conversation = Conversation.objects.create(
            owner=other,
            title="Other owner",
            preferred_model="test/other",
            telegram_managed=True,
        )
        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            cross_owner_response = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-model",
                "conversation_id": other_conversation.pk,
                "model": "test/replacement",
            })
        self.assertEqual(cross_owner_response.status_code, 400)
        other_conversation.refresh_from_db()
        link.refresh_from_db()
        self.assertEqual(other_conversation.preferred_model, "test/other")
        self.assertEqual(link.saved_model, "test/active")

    def test_create_and_model_selection_use_gateway_catalog_validation(self):
        link = self.link_account()
        ModelVisibility.objects.create(model_id="test/disabled", enabled=False)
        catalog = {
            "test/enabled": {"id": "test/enabled", "name": "Enabled"},
            "test/disabled": {"id": "test/disabled", "name": "Disabled"},
        }
        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            created = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-create",
                "model": "test/enabled",
            })
        self.assertEqual(created.status_code, 200)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.preferred_model, "test/enabled")
        link.refresh_from_db()
        self.assertEqual(link.active_conversation, conversation)

        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            disabled = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-model",
                "conversation_id": conversation.pk,
                "model": "test/disabled",
            })
        self.assertEqual(disabled.status_code, 400)
        conversation.refresh_from_db()
        self.assertEqual(conversation.preferred_model, "test/enabled")

        with patch("superharry.soul.available_route_catalog", return_value=catalog):
            enabled = self.client.post(reverse("account-settings"), {
                "action": "telegram-conversation-model",
                "conversation_id": conversation.pk,
                "model": "test/enabled",
            })
        self.assertEqual(enabled.status_code, 200)
