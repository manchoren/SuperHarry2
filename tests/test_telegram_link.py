from datetime import timedelta
import json

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from superharry.models import TelegramChatLink, TelegramLinkChallenge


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
