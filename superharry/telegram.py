import json
import secrets

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import TelegramChatLink, TelegramLinkChallenge


def active_telegram_link(account):
    try:
        link = account.telegram_chat_link
    except TelegramChatLink.DoesNotExist:
        return None
    return link if link.revoked_at is None else None


def create_telegram_challenge(account):
    now = timezone.now()
    lifetime = getattr(settings, "TELEGRAM_LINK_CHALLENGE_TTL_SECONDS", 600)
    token = secrets.token_urlsafe(32)
    challenge = TelegramLinkChallenge.objects.create(
        account=account,
        token=token,
        created_at=now,
        expires_at=now + timezone.timedelta(seconds=lifetime),
    )
    return challenge


def revoke_telegram_link(account):
    now = timezone.now()
    with transaction.atomic():
        TelegramChatLink.objects.filter(
            account=account,
            revoked_at__isnull=True,
        ).update(revoked_at=now)
        TelegramLinkChallenge.objects.filter(
            account=account,
            revoked_at__isnull=True,
        ).update(revoked_at=now)


@login_required
@require_POST
def link_challenge(request):
    challenge = create_telegram_challenge(request.user)
    request.session["active_settings_section"] = "telegram"
    bot_username = getattr(settings, "TELEGRAM_BOT_USERNAME", "")
    deep_link = (
        f"https://t.me/{bot_username}?start={challenge.token}"
        if bot_username
        else f"https://t.me/SuperHarryBot?start={challenge.token}"
    )
    payload = {
        "token": challenge.token,
        "deep_link": deep_link,
        "expires_at": challenge.expires_at.isoformat(),
    }
    if "text/html" in request.headers.get("Accept", ""):
        request.session["telegram_challenge_token"] = challenge.token
        return redirect("account-settings")
    return JsonResponse(payload)


@login_required
@require_POST
def revoke_link(request):
    revoke_telegram_link(request.user)
    request.session["active_settings_section"] = "telegram"
    if "text/html" in request.headers.get("Accept", ""):
        return redirect("account-settings")
    return JsonResponse({"revoked": True})


@require_POST
def telegram_update(request):
    webhook_secret = getattr(settings, "TELEGRAM_WEBHOOK_SECRET", "")
    if webhook_secret:
        supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not supplied or supplied != webhook_secret:
            return JsonResponse({"error": "invalid webhook secret"}, status=403)

    try:
        update = json.loads(request.body or b"{}")
    except json.JSONDecodeError:
        return JsonResponse({"error": "invalid update"}, status=400)

    message = update.get("message") or update.get("edited_message") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_type = chat.get("type")
    text = (message.get("text") or "").strip()

    if chat_type and chat_type != "private":
        return JsonResponse({"error": "private chat required"}, status=400)
    if not text.startswith("/start"):
        return JsonResponse({"error": "unrecognized update"}, status=400)

    parts = text.split()
    if len(parts) != 2:
        return JsonResponse({"error": "challenge required"}, status=400)
    token = parts[1]

    try:
        chat_id = int(chat["id"])
        telegram_user_id = int(sender["id"])
    except (KeyError, TypeError, ValueError):
        return JsonResponse({"error": "invalid Telegram identity"}, status=400)

    with transaction.atomic():
        try:
            challenge = TelegramLinkChallenge.objects.select_for_update().get(token=token)
        except TelegramLinkChallenge.DoesNotExist:
            return JsonResponse({"error": "challenge not found"}, status=404)

        if challenge.revoked_at is not None:
            return JsonResponse({"error": "challenge revoked"}, status=409)
        if challenge.consumed_at is not None:
            return JsonResponse({"error": "challenge already used"}, status=409)
        if timezone.now() >= challenge.expires_at:
            return JsonResponse({"error": "challenge expired"}, status=410)

        if chat_type != "private":
            return JsonResponse({"error": "private chat required"}, status=400)

        conflict = TelegramChatLink.objects.filter(
            revoked_at__isnull=True,
        ).filter(
            models.Q(telegram_user_id=telegram_user_id)
            | models.Q(private_chat_id=chat_id)
        ).exclude(account=challenge.account).exists()
        if conflict:
            return JsonResponse({"error": "Telegram chat belongs to another account"}, status=409)

        now = timezone.now()
        challenge.consumed_at = now
        challenge.telegram_user_id = telegram_user_id
        challenge.private_chat_id = chat_id
        challenge.save(update_fields=["consumed_at", "telegram_user_id", "private_chat_id"])

        TelegramChatLink.objects.update_or_create(
            account=challenge.account,
            defaults={
                "telegram_user_id": telegram_user_id,
                "private_chat_id": chat_id,
                "linked_at": now,
                "revoked_at": None,
            },
        )

    return JsonResponse({"linked": True})
