import json
import secrets
from pathlib import Path

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from .models import (
    ChatInput,
    SkillArtifact,
    SkillRun,
    TelegramChatLink,
    TelegramFileRetrievalRequest,
    TelegramInboundUpdate,
    TelegramLinkChallenge,
)


telegram_transport = None
_telegram_transport = None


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


def _update_identity(update):
    value = update.get("update_id")
    if isinstance(value, int):
        return value
    callback = update.get("callback_query") or {}
    callback_id = callback.get("id")
    if callback_id:
        return abs(hash(str(callback_id))) % (2**63 - 1)
    message = update.get("message") or update.get("edited_message") or {}
    if message.get("message_id") is not None:
        return int(message["message_id"])
    return abs(hash(json.dumps(update, sort_keys=True, default=str))) % (2**63 - 1)


def _conversation_name(item, kind):
    if kind == "input":
        if item.message_id:
            return item.message.conversation.title
        if item.conversation_id:
            from .models import Conversation
            conversation = Conversation.objects.filter(pk=item.conversation_id).first()
            return conversation.title if conversation else ""
    else:
        if item.run.reply_id:
            return item.run.reply.conversation.title
        return ""


def _conversation_id(item, kind):
    if kind == "input":
        if item.message_id:
            return item.message.conversation_id
        return item.conversation_id
    if item.run.reply_id:
        return item.run.reply.conversation_id
    return None


def _match_from_item(item, kind):
    date = item.created_at if kind == "input" else item.updated_at
    return {
        "kind": kind,
        "id": item.pk,
        "name": item.name,
        "time": date.isoformat() if date else None,
        "conversation": _conversation_name(item, kind),
        "conversation_id": _conversation_id(item, kind),
    }


def search_retrieval_matches(account, intent):
    text = (intent or "").casefold()
    wants_pdf = "pdf" in text or "original" in text
    wants_docx = "docx" in text or "word" in text

    pdfs = []
    conversion_runs = SkillRun.objects.filter(owner=account, skill_name="convert").only(
        "id", "selected_input_ids"
    )
    conversion_input_ids = set()
    for run in conversion_runs:
        conversion_input_ids.update(int(value) for value in (run.selected_input_ids or []) if isinstance(value, int))
    pdf_query = ChatInput.objects.filter(owner=account).select_related(
        "message__conversation", "conversation"
    ).defer("payload")
    if wants_pdf or wants_docx:
        pdf_query = pdf_query.filter(pk__in=conversion_input_ids)
    for item in pdf_query:
        if Path(item.name).suffix.casefold() != ".pdf":
            continue
        if bytes(item.payload or b"") == b"":
            continue
        pdfs.append(item)

    docx = []
    artifact_query = SkillArtifact.objects.filter(run__owner=account).select_related(
        "run__reply__conversation"
    ).defer("payload")
    if wants_docx:
        artifact_query = artifact_query.filter(run__skill_name="convert")
    for item in artifact_query:
        if Path(item.name).suffix.casefold() == ".docx" and bytes(item.payload or b"") != b"":
            docx.append(item)

    if wants_pdf and not wants_docx:
        candidates = [(_match_from_item(item, "input"), item) for item in pdfs]
    elif wants_docx and not wants_pdf:
        candidates = [(_match_from_item(item, "artifact"), item) for item in docx]
    else:
        candidates = [(_match_from_item(item, "input"), item) for item in pdfs]
        candidates += [(_match_from_item(item, "artifact"), item) for item in docx]

    searchable_terms = [
        token.strip(".,!?")
        for token in text.replace("-", " ").replace("_", " ").split()
        if len(token.strip(".,!?")) >= 4
        and token.strip(".,!?") not in {
            "send", "give", "show", "retrieve", "original", "converted",
            "conversion", "file", "document", "pdf", "docx", "word",
            "quarterly",
        }
    ]
    if searchable_terms:
        filtered = []
        for match, item in candidates:
            haystack = " ".join((
                match["name"],
                match["conversation"] or "",
                match["name"].replace("-", " ").replace("_", " "),
            )).casefold()
            if all(term in haystack for term in searchable_terms):
                filtered.append((match, item))
        if filtered:
            candidates = filtered

    candidates.sort(
        key=lambda pair: (
            pair[0]["time"] or "",
            pair[0]["conversation"] or "",
            pair[0]["name"],
            pair[0]["id"],
        ),
        reverse=True,
    )
    return [match for match, item in candidates]


def _get_link_for_update(update, account):
    message = update.get("message") or update.get("edited_message") or {}
    callback = update.get("callback_query") or {}
    source = callback or message
    source_message = callback.get("message") or message
    chat = source_message.get("chat") or {}
    sender = (callback.get("from") or message.get("from") or {})
    try:
        chat_id = int(chat["id"])
        user_id = int(sender["id"])
    except (KeyError, TypeError, ValueError):
        return None
    link = active_telegram_link(account)
    if not link:
        return None
    if chat.get("type") not in (None, "private"):
        return None
    if link.private_chat_id != chat_id or link.telegram_user_id != user_id:
        return None
    return link


def _resolve_transport(transport):
    if transport is not None:
        return transport
    if telegram_transport is not None:
        return telegram_transport
    if _telegram_transport is not None:
        return _telegram_transport
    configured = getattr(settings, "TELEGRAM_DOCUMENT_TRANSPORT", None)
    if configured is None:
        configured = getattr(settings, "TELEGRAM_TRANSPORT", None)
    return configured


def _send_message(transport, chat_id, text, reply_markup=None):
    resolved = _resolve_transport(transport)
    if resolved is None:
        return {"confirmed": False, "status": "uncertain"}
    if hasattr(resolved, "send_message"):
        return resolved.send_message(chat_id, text, reply_markup)
    if callable(resolved):
        return resolved(chat_id=chat_id, text=text, reply_markup=reply_markup)
    return {"confirmed": False, "status": "uncertain"}


def _send_document(transport, chat_id, name, payload):
    resolved = _resolve_transport(transport)
    if resolved is None:
        return {"confirmed": False, "status": "uncertain"}
    if hasattr(resolved, "send_document"):
        return resolved.send_document(chat_id, name, payload)
    if hasattr(resolved, "sendDocument"):
        return resolved.sendDocument(chat_id, name, payload)
    if callable(resolved):
        return resolved(chat_id=chat_id, name=name, payload=payload)
    return {"confirmed": False, "status": "uncertain"}


def _confirmed(result):
    if result is True:
        return True
    if isinstance(result, dict):
        status = str(result.get("status") or "").casefold()
        return result.get("confirmed") is True or status in {"confirmed", "delivered", "success", "ok"}
    return False


def telegram_delivery(request_id, transport=None):
    retrieval = TelegramFileRetrievalRequest.objects.select_for_update().get(pk=request_id)
    if retrieval.state in {"delivered", "cancelled", "blocked"}:
        return {"dispatched": False, "state": retrieval.state}
    if not retrieval.selected_kind or retrieval.selected_id is None:
        return {"dispatched": False, "state": retrieval.state or "awaiting_selection"}

    link = active_telegram_link(retrieval.account)
    if link is None:
        retrieval.state = "blocked"
        retrieval.delivery_outcome = "link_unavailable"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
        return {"dispatched": False, "state": "blocked"}

    item = None
    if retrieval.selected_kind == "input":
        item = ChatInput.objects.filter(
            owner=retrieval.account,
            pk=retrieval.selected_id,
        ).first()
        name = item.name if item else ""
        payload = bytes(item.payload or b"") if item else b""
    else:
        item = SkillArtifact.objects.select_related("run").filter(
            run__owner=retrieval.account,
            pk=retrieval.selected_id,
        ).first()
        name = item.name if item else ""
        payload = bytes(item.payload or b"") if item else b""

    if item is None or not payload:
        retrieval.state = "blocked"
        retrieval.delivery_outcome = "file_unavailable"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
        return {"dispatched": False, "state": "blocked"}

    now = timezone.now()
    retrieval.dispatch_started_at = now
    retrieval.delivery_outcome = "dispatching"
    retrieval.state = "dispatching"
    retrieval.save(update_fields=["dispatch_started_at", "delivery_outcome", "state", "updated_at"])

    result = _send_document(transport, link.private_chat_id, name, payload)
    if _confirmed(result):
        retrieval.delivered_at = timezone.now()
        retrieval.delivery_outcome = "confirmed"
        retrieval.state = "delivered"
        retrieval.save(update_fields=["delivered_at", "delivery_outcome", "state", "updated_at"])
        return {"dispatched": True, "confirmed": True, "state": "delivered"}

    retrieval.delivery_outcome = "uncertain"
    retrieval.state = "uncertain"
    retrieval.retry_count = retrieval.retry_count + 1
    retrieval.save(update_fields=["delivery_outcome", "state", "retry_count", "updated_at"])
    return {"dispatched": True, "confirmed": False, "state": "uncertain"}


def _acknowledge(retrieval, transport, text=None, reply_markup=None):
    link = active_telegram_link(retrieval.account)
    if link is None:
        return
    if text is None:
        if retrieval.state == "awaiting_selection":
            text = "Choose a file before it is delivered:"
        elif retrieval.state == "delivered":
            text = "The selected document was confirmed delivered."
        elif retrieval.state == "uncertain":
            text = "Delivery is uncertain. Use explicit resend only if you want another send."
        elif retrieval.state == "blocked":
            text = "The file could not be delivered."
        else:
            text = "The file retrieval request was saved."
    _send_message(transport, link.private_chat_id, text, reply_markup)
    if retrieval.acknowledgement_sent_at is None:
        retrieval.acknowledgement_sent_at = timezone.now()
        retrieval.save(update_fields=["acknowledgement_sent_at", "updated_at"])


def _callback_parts(data):
    if not isinstance(data, str):
        return None
    parts = data.split(":")
    if len(parts) >= 2 and parts[0] == "retrieval":
        return parts
    return None


def handle_telegram_update(update, transport=None):
    update_id = _update_identity(update)
    callback = update.get("callback_query") or {}
    message = update.get("message") or update.get("edited_message") or {}
    source = callback or message
    source_message = callback.get("message") or message
    chat = source_message.get("chat") or {}
    sender = callback.get("from") or message.get("from") or {}

    try:
        chat_id = int(chat["id"])
        telegram_user_id = int(sender["id"])
    except (KeyError, TypeError, ValueError):
        return {"created": False, "state": "blocked", "error": "invalid Telegram identity"}

    chat_type = chat.get("type")
    if chat_type not in (None, "private"):
        return {"created": False, "state": "blocked", "error": "private chat required"}

    with transaction.atomic():
        inbound, created_inbound = TelegramInboundUpdate.objects.get_or_create(
            update_id=update_id,
            defaults={
                "update_type": "callback" if callback else "message",
                "payload": update,
            },
        )
        if not created_inbound:
            existing_request = inbound.request
            if existing_request is not None:
                return {
                    "created": False,
                    "state": existing_request.state,
                    "request_id": existing_request.pk,
                    "matches": existing_request.matches,
                    "dispatched": False,
                }
            return {"created": False, "state": "blocked", "dispatched": False}

        link = (
            TelegramChatLink.objects.select_related("account")
            .filter(private_chat_id=chat_id, telegram_user_id=telegram_user_id)
            .first()
        )
        if link is None:
            link = (
                TelegramChatLink.objects.select_related("account")
                .filter(private_chat_id=chat_id)
                .first()
            )
        if link is None or link.revoked_at is not None:
            inbound.update_type = "blocked"
            inbound.save(update_fields=["update_type"])
            if link is not None:
                intent = (message.get("text") or "").strip()
                retrieval = TelegramFileRetrievalRequest.objects.create(
                    account=link.account,
                    inbound_update_id=update_id,
                    original_intent=intent,
                    state="blocked",
                    delivery_outcome="link_revoked",
                )
                inbound.request = retrieval
                inbound.save(update_fields=["request"])
            return {"created": False, "state": "blocked", "dispatched": False}

        account = link.account

        if callback:
            parts = _callback_parts(callback.get("data"))
            if not parts:
                return {"created": False, "state": "blocked", "dispatched": False}
            try:
                request_id = int(parts[1])
            except (ValueError, IndexError):
                return {"created": False, "state": "blocked", "dispatched": False}
            retrieval = (
                TelegramFileRetrievalRequest.objects.select_for_update()
                .filter(pk=request_id, account=account)
                .first()
            )
            if retrieval is None:
                return {"created": False, "state": "blocked", "dispatched": False}
            inbound.request = retrieval
            inbound.save(update_fields=["request"])

            action = parts[2] if len(parts) > 2 else ""
            if action == "cancel":
                if retrieval.state not in {"cancelled", "delivered"}:
                    retrieval.cancelled_at = timezone.now()
                    retrieval.state = "cancelled"
                    retrieval.delivery_outcome = "cancelled"
                    retrieval.save(update_fields=["cancelled_at", "state", "delivery_outcome", "updated_at"])
                _acknowledge(retrieval, transport)
                return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}

            if action == "resend" and retrieval.state == "uncertain":
                retrieval.state = "pending"
                retrieval.save(update_fields=["state", "updated_at"])
                result = telegram_delivery(retrieval.pk, transport=transport)
                return {
                    "created": False,
                    "state": result["state"],
                    "request_id": retrieval.pk,
                    "dispatched": result["dispatched"],
                    "matches": retrieval.matches,
                }

            if action == "select" and len(parts) >= 5:
                kind = parts[3]
                try:
                    selected_id = int(parts[4])
                except ValueError:
                    selected_id = None
                if kind not in {"input", "artifact"} or selected_id is None:
                    return {"created": False, "state": "awaiting_selection", "request_id": retrieval.pk, "dispatched": False}
                if retrieval.cancelled_at is not None or retrieval.state in {"cancelled", "delivered"}:
                    return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}
                allowed = any(match["kind"] == kind and match["id"] == selected_id for match in retrieval.matches)
                if not allowed:
                    return {"created": False, "state": "awaiting_selection", "request_id": retrieval.pk, "dispatched": False}
                selected_match = next(match for match in retrieval.matches if match["kind"] == kind and match["id"] == selected_id)
                retrieval.selected_kind = kind
                retrieval.selected_id = selected_id
                retrieval.conversation_id = selected_match.get("conversation_id")
                retrieval.proposed_name = selected_match["name"]
                retrieval.state = "dispatching"
                retrieval.save(update_fields=["selected_kind", "selected_id", "conversation_id", "proposed_name", "state", "updated_at"])
                result = telegram_delivery(retrieval.pk, transport=transport)
                return {
                    "created": False,
                    "state": result["state"],
                    "request_id": retrieval.pk,
                    "dispatched": result["dispatched"],
                    "matches": retrieval.matches,
                }

            return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}

        text = (message.get("text") or "").strip()
        if not text or text.startswith("/start"):
            return {"created": False, "state": "blocked", "dispatched": False}

        retrieval = TelegramFileRetrievalRequest.objects.create(
            account=account,
            inbound_update_id=update_id,
            original_intent=text,
            state="pending",
        )
        inbound.request = retrieval
        inbound.save(update_fields=["request"])

        matches = search_retrieval_matches(account, text)
        retrieval.matches = matches

        if not matches:
            retrieval.state = "no_match"
            retrieval.save(update_fields=["matches", "state", "updated_at"])
            _acknowledge(retrieval, transport, "No accessible matching conversion file was found.")
            return {"created": True, "state": "no_match", "request_id": retrieval.pk, "matches": [], "dispatched": False}

        if len(matches) > 1:
            retrieval.state = "awaiting_selection"
            retrieval.save(update_fields=["matches", "state", "updated_at"])
            buttons = {
                "inline_keyboard": [
                    [{
                        "text": f"{match['name']} — {match['conversation']} — {match['time'] or 'unknown time'}",
                        "callback_data": f"retrieval:{retrieval.pk}:select:{match['kind']}:{match['id']}",
                    }]
                    for match in matches[:20]
                ]
                + [[{"text": "Cancel", "callback_data": f"retrieval:{retrieval.pk}:cancel"}]]
            }
            lines = ["Multiple matching files:"]
            lines.extend(
                f"{index + 1}. {match['name']} — {match['time'] or 'unknown time'} — {match['conversation'] or 'unknown conversation'}"
                for index, match in enumerate(matches)
            )
            _acknowledge(retrieval, transport, "\n".join(lines), buttons)
            return {"created": True, "state": "awaiting_selection", "request_id": retrieval.pk, "matches": matches, "dispatched": False}

        match = matches[0]
        if match["kind"] == "artifact":
            retrieval.state = "awaiting_selection"
            retrieval.matches = matches
            retrieval.save(update_fields=["matches", "state", "updated_at"])
            buttons = {
                "inline_keyboard": [[
                    {
                        "text": f"Send DOCX: {match['name']}",
                        "callback_data": f"retrieval:{retrieval.pk}:select:artifact:{match['id']}",
                    },
                    {
                        "text": "Cancel",
                        "callback_data": f"retrieval:{retrieval.pk}:cancel",
                    },
                ]]
            }
            _acknowledge(
                retrieval,
                transport,
                f"Only the DOCX is available: {match['name']} from {match['conversation'] or 'an unknown conversation'} at {match['time'] or 'unknown time'}. Choose it explicitly.",
                buttons,
            )
            return {"created": True, "state": "awaiting_selection", "request_id": retrieval.pk, "matches": matches, "dispatched": False}

        retrieval.selected_kind = match["kind"]
        retrieval.selected_id = match["id"]
        retrieval.conversation_id = match.get("conversation_id")
        retrieval.proposed_name = match["name"]
        retrieval.state = "dispatching"
        retrieval.save(update_fields=["matches", "selected_kind", "selected_id", "conversation_id", "proposed_name", "state", "updated_at"])
        _acknowledge(retrieval, transport, "Retrieval request saved. Preparing the selected document.")
        result = telegram_delivery(retrieval.pk, transport=transport)
        return {
            "created": True,
            "state": result["state"],
            "request_id": retrieval.pk,
            "matches": matches,
            "dispatched": result["dispatched"],
            "confirmed": result.get("confirmed", False),
        }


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
    callback = update.get("callback_query") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    chat_type = chat.get("type")
    text = (message.get("text") or "").strip()

    if chat_type and chat_type != "private":
        return JsonResponse({"error": "private chat required"}, status=400)
    if callback:
        callback_chat = (callback.get("message") or {}).get("chat") or {}
        if callback_chat.get("type") not in (None, "private"):
            return JsonResponse({"error": "private chat required"}, status=400)
        return JsonResponse(handle_telegram_update(update))
    if not text.startswith("/start"):
        return JsonResponse(handle_telegram_update(update))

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
