import hashlib
import ipaddress
import json
import re
import secrets
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import models, transaction
from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import HttpRequest, JsonResponse, QueryDict
from django.utils.datastructures import MultiValueDict
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST
from django.views.decorators.csrf import csrf_exempt
from django.urls import reverse

from .models import (
    ChatInput,
    ChatSubmission,
    Conversation,
    SkillArtifact,
    SkillRun,
    TelegramChatLink,
    TelegramFileRetrievalRequest,
    TelegramInboundUpdate,
    TelegramLinkChallenge,
    TelegramReplyDelivery,
    SkillOutbox,
)


telegram_transport = None
_telegram_transport = None


def active_telegram_link(account):
    return (
        TelegramChatLink.objects.filter(
            account=account,
            revoked_at__isnull=True,
        ).first()
    )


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
    callback = update.get("callback_query") or {}
    callback_id = callback.get("id")
    if callback_id:
        digest = hashlib.sha256(str(callback_id).encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % (2**63 - 1)
    value = update.get("update_id")
    if isinstance(value, int):
        return value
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
    evidence = {
        "source": "conversion_history" if kind == "input" else "conversion_artifact",
        "owner_id": item.owner_id if kind == "input" else item.run.owner_id,
        "name": item.name,
        "media_type": item.media_type if kind == "input" else getattr(item, "media_type", "") or "",
        "conversation": _conversation_name(item, kind),
        "time": date.isoformat() if date else None,
    }
    if kind == "input":
        evidence["input_file"] = True
        evidence["conversion_artifact"] = False
    else:
        evidence["input_file"] = False
        evidence["conversion_artifact"] = True
        evidence["conversion_run_id"] = item.run_id
    return {
        "kind": kind,
        "id": item.pk,
        "name": item.name,
        "time": date.isoformat() if date else None,
        "conversation": _conversation_name(item, kind),
        "conversation_id": _conversation_id(item, kind),
        "evidence": evidence,
    }


def search_retrieval_matches(account, intent):
    text = (intent or "").casefold()
    wants_pdf = "pdf" in text or "original" in text
    wants_docx = "docx" in text or "word" in text

    pdfs = []
    conversion_runs = list(
        SkillRun.objects.filter(owner=account, skill_name="convert").only(
            "id", "selected_input_ids"
        )
    )
    conversion_input_ids = set()
    conversion_run_by_input = {}
    for run in conversion_runs:
        for value in run.selected_input_ids or []:
            if isinstance(value, int):
                conversion_input_ids.add(value)
                conversion_run_by_input[value] = run.pk
    pdf_query = ChatInput.objects.filter(owner=account).select_related(
        "message__conversation", "conversation"
    ).defer("payload").filter(pk__in=conversion_input_ids)
    for item in pdf_query:
        if Path(item.name).suffix.casefold() != ".pdf":
            continue
        if bytes(item.payload or b"") == b"":
            continue
        pdfs.append(item)

    docx = []
    artifact_query = SkillArtifact.objects.filter(
        run__owner=account,
        run__skill_name="convert",
    ).select_related(
        "run__reply__conversation"
    ).defer("payload")
    for item in artifact_query:
        if Path(item.name).suffix.casefold() == ".docx" and bytes(item.payload or b"") != b"":
            docx.append(item)

    if wants_pdf and not wants_docx:
        candidates = [(_match_from_item(item, "input"), item) for item in pdfs]
        if not candidates:
            candidates = [(_match_from_item(item, "artifact"), item) for item in docx]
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
        else:
            candidates = []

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


class BotApiTransport:
    def __init__(self, token):
        if not token:
            raise RuntimeError("Telegram bot token unavailable")
        self.token = token
        self.api_base = getattr(settings, "TELEGRAM_API_BASE", "https://api.telegram.org").rstrip("/")

    def download_document(self, file_id, limit):
        request = urllib.request.Request(
            f"{self.api_base}/bot{self.token}/getFile",
            data=urllib.parse.urlencode({"file_id": file_id}).encode(),
        )
        with urllib.request.urlopen(request, timeout=30) as response:
            metadata = json.load(response)["result"]
        path = metadata["file_path"]
        if not re.fullmatch(r"[A-Za-z0-9_/-]+[.][A-Za-z0-9]+", path) or metadata.get("file_size", 0) > limit:
            raise ValueError("Invalid Telegram file metadata")
        with urllib.request.urlopen(f"{self.api_base}/file/bot{self.token}/{path}", timeout=30) as response:
            return response.read(limit + 1)

    def send_message(self, chat_id, text, reply_markup=None):
        payload = {"chat_id": chat_id, "text": text}
        if reply_markup:
            payload["reply_markup"] = json.dumps(reply_markup)
        url = f"{self.api_base}/bot{self.token}/sendMessage"
        request = urllib.request.Request(
            url,
            data=urllib.parse.urlencode(payload).encode("utf-8"),
            method="POST",
        )
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("ok") is not True:
            return {"confirmed": False, "status": "uncertain", "telegram": result}
        return {"confirmed": True, "status": "confirmed", "result": result["result"]}

    def edit_message(self, chat_id, message_id, text):
        payload = {"chat_id": chat_id, "message_id": message_id, "text": text}
        request = urllib.request.Request(
            f"{self.api_base}/bot{self.token}/editMessageText",
            data=urllib.parse.urlencode(payload).encode("utf-8"),
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.loads(response.read().decode("utf-8"))

    def send_document(self, chat_id, name, payload):
        boundary = "superharry-webhook"
        headers = (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            f"{chat_id}\r\n"
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="document"; filename="{name}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode("utf-8")
        body = bytearray(headers)
        body.extend(bytes(payload))
        body.extend(f"\r\n--{boundary}--\r\n".encode("ascii"))
        url = f"{self.api_base}/bot{self.token}/sendDocument"
        request = urllib.request.Request(url, data=bytes(body), method="POST")
        request.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
        if result.get("ok") is not True:
            return {"confirmed": False, "status": "uncertain", "telegram": result}
        document = (result.get("result") or {}).get("document") or {}
        return {"confirmed": True, "status": "confirmed", "document": document, "result": result["result"]}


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
    receiver_mode = getattr(settings, "TELEGRAM_RECEIVER_MODE", "polling")
    if configured is None and receiver_mode in {"webhook", "polling"}:
        configured = BotApiTransport(getattr(settings, "TELEGRAM_BOT_TOKEN", ""))
    return configured


def _send_message(transport, chat_id, text, reply_markup=None, account=None):
    resolved = _resolve_transport(transport)
    if resolved is None:
        return {"confirmed": False, "status": "uncertain"}
    try:
        chunks = [text[index:index + 4096] for index in range(0, max(len(text), 1), 4096)]
        result = {"confirmed": True, "status": "confirmed"}
        all_confirmed = True
        for chunk in chunks:
            if account is not None:
                account.refresh_from_db(fields=("is_active",))
                if not account.is_active:
                    return {"confirmed": False, "status": "blocked", "delivery_outcome": "account_suspended"}
                if active_telegram_link(account) is None:
                    return {"confirmed": False, "status": "blocked", "delivery_outcome": "link_unavailable"}
            if hasattr(resolved, "send_message"):
                result = resolved.send_message(chat_id, chunk, reply_markup)
            elif callable(resolved):
                result = resolved(chat_id=chat_id, text=chunk, reply_markup=reply_markup)
            else:
                return {"confirmed": False, "status": "uncertain"}
            if not isinstance(result, dict) or not (
                result.get("confirmed") is True
                or result.get("ok") is True
                or result.get("success") is True
            ):
                all_confirmed = False
        if not all_confirmed:
            return {"confirmed": False, "status": "uncertain"}
        return result
    except Exception:
        return {"confirmed": False, "status": "uncertain"}
    return {"confirmed": False, "status": "uncertain"}


def _send_document(transport, chat_id, name, payload):
    resolved = _resolve_transport(transport)
    if resolved is None:
        return {"confirmed": False, "status": "uncertain"}
    try:
        if hasattr(resolved, "send_document"):
            return resolved.send_document(chat_id, name, payload)
        if hasattr(resolved, "sendDocument"):
            return resolved.sendDocument(chat_id, name, payload)
        if callable(resolved):
            return resolved(chat_id=chat_id, name=name, payload=payload)
    except Exception:
        return {"confirmed": False, "status": "uncertain"}
    return {"confirmed": False, "status": "uncertain"}


def _confirmed(result):
    if isinstance(result, dict):
        document = result.get("document")
        confirmed = result.get("confirmed") is True
        explicit_document_ack = (
            isinstance(document, dict)
            or result.get("document_acknowledged") is True
            or result.get("document_confirmed") is True
        )
        if confirmed and explicit_document_ack:
            return True
        if result.get("ok") is True:
            telegram_result = result.get("result")
            if isinstance(telegram_result, dict) and isinstance(telegram_result.get("document"), dict):
                return True
        if result.get("success") is True:
            if isinstance(document, dict):
                return True
            telegram_result = result.get("result")
            if isinstance(telegram_result, dict) and isinstance(telegram_result.get("document"), dict):
                return True
    return False


def _clear_retrieval_match(match, intent, match_count):
    if match_count != 1:
        return False
    evidence = match.get("evidence") or {}
    if match["kind"] == "input":
        if not evidence.get("source") == "conversion_history":
            return False
    elif match["kind"] == "artifact":
        if not evidence.get("source") == "conversion_artifact":
            return False
    text = (intent or "").casefold()
    wants_pdf = "pdf" in text or "original" in text
    wants_docx = "docx" in text or "word" in text
    if wants_pdf and match["kind"] != "input":
        return False
    if wants_docx and match["kind"] != "artifact":
        return False
    return True


def _review_proceed_hold_cancel_keyboard(request_id):
    return {
        "inline_keyboard": [[
            {"text": gettext("Proceed"), "callback_data": f"retrieval:{request_id}:proceed"},
            {"text": gettext("Hold"), "callback_data": f"retrieval:{request_id}:hold"},
            {"text": gettext("Cancel"), "callback_data": f"retrieval:{request_id}:cancel"},
        ]]
    }


def _clear_review_selection(retrieval):
    retrieval.selected_kind = ""
    retrieval.selected_id = None
    retrieval.conversation_id = None
    retrieval.proposed_name = ""
    retrieval.proposed_file = {}
    retrieval.matching_evidence = {}


def _apply_clarified_retrieval(retrieval, account, clarified_intent):
    matches = search_retrieval_matches(account, clarified_intent)
    retrieval.original_intent = clarified_intent
    retrieval.matches = matches

    if len(matches) == 1:
        match = matches[0]
        if _clear_retrieval_match(match, clarified_intent, 1):
            retrieval.selected_kind = match["kind"]
            retrieval.selected_id = match["id"]
            retrieval.conversation_id = match.get("conversation_id")
            retrieval.proposed_name = match["name"]
            retrieval.proposed_file = match
            retrieval.matching_evidence = match.get("evidence") or {}
        else:
            _clear_review_selection(retrieval)
            retrieval.matching_evidence = match.get("evidence") or {}
            retrieval.proposed_file = match
    else:
        _clear_review_selection(retrieval)
        if matches:
            retrieval.matching_evidence = [
                match.get("evidence") or {} for match in matches
            ]

    retrieval.review_hold = {
        "original_intent": clarified_intent,
        "proposed_file": retrieval.proposed_file,
        "matching_evidence": retrieval.matching_evidence,
        "resolution": "clarification",
    }
    retrieval.state = "review_hold"
    retrieval.delivery_outcome = "review_hold"
    retrieval.save(update_fields=[
        "original_intent", "matches", "selected_kind", "selected_id",
        "conversation_id", "proposed_name", "proposed_file",
        "matching_evidence", "review_hold", "state", "delivery_outcome",
        "updated_at",
    ])
    return matches


def telegram_delivery(request_id, transport=None):
    retrieval = TelegramFileRetrievalRequest.objects.select_for_update().get(pk=request_id)
    if retrieval.cancelled_at is not None or retrieval.state in {"delivered", "cancelled", "blocked", "held", "review_hold", "awaiting_selection"}:
        return {"dispatched": False, "state": retrieval.state}
    if not retrieval.selected_kind or retrieval.selected_id is None:
        return {"dispatched": False, "state": retrieval.state or "awaiting_selection"}

    retrieval.account.refresh_from_db(fields=("is_active",))
    if not retrieval.account.is_active:
        retrieval.state = "blocked"
        retrieval.delivery_outcome = "account_suspended"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
        return {"dispatched": False, "state": "blocked"}

    link = (
        TelegramChatLink.objects.select_for_update()
        .filter(account=retrieval.account, revoked_at__isnull=True)
        .first()
    )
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

    retrieval.refresh_from_db(fields=["cancelled_at", "state"])
    if retrieval.cancelled_at is not None or retrieval.state in {"cancelled", "delivered", "held", "review_hold", "awaiting_selection"}:
        if retrieval.state not in {"cancelled", "delivered"}:
            retrieval.state = "cancelled"
            retrieval.cancelled_at = retrieval.cancelled_at or timezone.now()
            retrieval.delivery_outcome = "cancelled"
            retrieval.save(update_fields=["cancelled_at", "state", "delivery_outcome", "updated_at"])
        return {"dispatched": False, "state": retrieval.state}

    retrieval.account.refresh_from_db(fields=("is_active",))
    if not retrieval.account.is_active:
        retrieval.state = "blocked"
        retrieval.delivery_outcome = "account_suspended"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
        return {"dispatched": False, "state": "blocked"}

    link = (
        TelegramChatLink.objects.select_for_update()
        .filter(account=retrieval.account, revoked_at__isnull=True)
        .first()
    )
    if link is None:
        retrieval.state = "blocked"
        retrieval.delivery_outcome = "link_revoked"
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
    resend_markup = {
        "inline_keyboard": [[
            {"text": gettext("Resend"), "callback_data": f"retrieval:{retrieval.pk}:resend"},
            {"text": gettext("Cancel"), "callback_data": f"retrieval:{retrieval.pk}:cancel"},
        ]]
    }
    if retrieval.retry_count < TELEGRAM_RETRIEVAL_RECOVERY_RETRY_BOUND:
        _acknowledge(
            retrieval,
            transport,
            gettext("Delivery is uncertain. No delivery is confirmed. Use Resend only if you want another explicit attempt."),
            resend_markup,
        )
    else:
        _acknowledge(
            retrieval,
            transport,
            "Delivery is uncertain. Retry limit reached; no more sends will be attempted.",
            {"inline_keyboard": [[{"text": "Cancel", "callback_data": f"retrieval:{retrieval.pk}:cancel"}]]},
        )
    return {"dispatched": True, "confirmed": False, "state": "uncertain"}


TELEGRAM_RETRIEVAL_RECOVERY_RETRY_BOUND = 3


def recover_telegram_retrieval_dispatch(request_id, account=None, transport=None):
    """Safely resume one persisted retrieval that is stranded in pending or dispatching."""
    with transaction.atomic():
        queryset = TelegramFileRetrievalRequest.objects.select_for_update()
        if account is not None:
            queryset = queryset.filter(account=account)
        retrieval = queryset.filter(pk=request_id).first()
        if retrieval is None:
            return {"dispatched": False, "outcome": "not_found", "state": "blocked"}

        if retrieval.cancelled_at is not None:
            retrieval.state = "cancelled"
            retrieval.delivery_outcome = "cancelled"
            retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
            return {"dispatched": False, "outcome": "cancelled", "state": "cancelled"}

        if retrieval.retry_count >= TELEGRAM_RETRIEVAL_RECOVERY_RETRY_BOUND:
            retrieval.state = "uncertain"
            retrieval.delivery_outcome = "exhausted"
            retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
            _acknowledge(
                retrieval,
                transport,
                gettext("Retry limit reached. No more sends will be attempted."),
            )
            return {"dispatched": False, "outcome": "exhausted", "state": "uncertain"}

        if retrieval.state == "uncertain":
            return {"dispatched": False, "outcome": "explicit_resend_required", "state": "uncertain"}

        if retrieval.state not in {"pending", "dispatching"}:
            return {
                "dispatched": False,
                "outcome": retrieval.delivery_outcome or retrieval.state,
                "state": retrieval.state,
            }

        retrieval.state = "dispatching"
        retrieval.delivery_outcome = "dispatching"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])

    result = telegram_delivery(retrieval.pk, transport=transport)
    retrieval.refresh_from_db()

    if result.get("confirmed"):
        return {"dispatched": True, "outcome": "confirmed", "state": "delivered"}

    if retrieval.retry_count >= TELEGRAM_RETRIEVAL_RECOVERY_RETRY_BOUND:
        retrieval.state = "uncertain"
        retrieval.delivery_outcome = "exhausted"
        retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
        _acknowledge(
            retrieval,
            transport,
            "Retry limit reached. No more sends will be attempted.",
        )
        return {"dispatched": True, "outcome": "exhausted", "state": "uncertain"}

    return {
        "dispatched": result["dispatched"],
        "outcome": retrieval.delivery_outcome,
        "state": retrieval.state,
    }


TELEGRAM_RETRIEVAL_RECOVERY_LIMIT = 25


def recover_telegram_retrieval_requests(limit=None, transport=None):
    """Bounded restart recovery for persisted Telegram retrieval dispatches."""
    try:
        limit = TELEGRAM_RETRIEVAL_RECOVERY_LIMIT if limit is None else int(limit)
    except (TypeError, ValueError):
        limit = TELEGRAM_RETRIEVAL_RECOVERY_LIMIT
    limit = max(0, min(limit, TELEGRAM_RETRIEVAL_RECOVERY_LIMIT))
    if limit == 0:
        return {"processed": 0, "results": []}

    ids = list(
        TelegramFileRetrievalRequest.objects.filter(
            state__in={"pending", "dispatching"},
        ).order_by("created_at", "pk").values_list("pk", flat=True)[:limit]
    )
    results = []
    for request_id in ids:
        results.append(recover_telegram_retrieval_dispatch(request_id, transport=transport))
    return {"processed": len(results), "results": results}


def _acknowledge(retrieval, transport, text=None, reply_markup=None):
    link = active_telegram_link(retrieval.account)
    if link is None:
        return
    if text is None:
        if retrieval.state == "awaiting_selection":
            text = gettext("Choose a file before it is delivered:")
        elif retrieval.state == "delivered":
            text = gettext("The selected document was confirmed delivered.")
        elif retrieval.state == "uncertain":
            text = gettext("Delivery is uncertain. Use explicit resend only if you want another send.")
        elif retrieval.state == "blocked":
            text = gettext("The file could not be delivered.")
        else:
            text = gettext("The file retrieval request was saved.")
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


def _is_retrieval_intent(text):
    normalized = (text or "").casefold()
    if re.search(r"\b(generate|create|make|write|compose|convert|produce)\b", normalized):
        return False
    has_file_type = any(
        term in normalized
        for term in (
            "pdf", "docx", "word", "document", "file", "report",
            "original", "converted", "spreadsheet", "xlsx",
        )
    )
    has_action = any(
        term in normalized
        for term in (
            "send ", "give ", "show ", "retrieve ", "download ",
            "deliver ", "use ",
        )
    )
    return has_file_type and has_action


TELEGRAM_REPLY_RETRY_BOUND = 3
TELEGRAM_REPLY_BLOCKED_STATES = frozenset({
    "awaiting_files",
    "awaiting_approval",
    "awaiting_execution",
    "denied",
    "blocked",
    "exhausted",
})


def telegram_reply_delivery_may_dispatch(delivery):
    return (
        delivery is not None
        and delivery.state not in TELEGRAM_REPLY_BLOCKED_STATES
        and delivery.state != "delivered"
        and delivery.retry_count < TELEGRAM_REPLY_RETRY_BOUND
    )


def _reply_chunks(answer, reply):
    # Keep the original answer immutable so retries reproduce the same chunk indexes.
    boundaries = {0, len(answer)}
    if reply and answer == reply.content.strip():
        from .timeline import reply_segments

        leading = len(reply.content) - len(reply.content.lstrip())
        cursor = -leading
        for text, rows in reply_segments(reply.content, reply.activity):
            cursor += len(text)
            if 0 < cursor < len(answer) and any(row.get("kind") == "tool" for row in rows):
                boundaries.add(cursor)
        for row in reply.activity:
            if row.get("kind") == "text":
                offset = row.get("offset", 0) - leading
                if 0 < offset < len(answer):
                    boundaries.add(offset)
    # Some gateways flatten multiple sentences into one streamed text segment.
    boundaries.update(match.start() for match in re.finditer(
        r"(?<=[.!?])(?=(?:The|Let|I|Here|This|It|Please|You|Now)(?:\s|['\u2019]))", answer
    ))
    cuts = sorted(boundaries)
    for start, end in zip(cuts, cuts[1:]):
        part = answer[start:end].strip()
        for index in range(0, len(part), 4096):
            yield part[index:index + 4096]


def telegram_reply_delivery(submission_id, transport=None):
    submission = (
        ChatSubmission.objects.select_related("reply", "reply__conversation", "owner")
        .filter(pk=submission_id)
        .first()
    )
    if submission is None:
        return {"dispatched": False, "state": "blocked"}

    delivery = TelegramReplyDelivery.objects.filter(chat_submission=submission).first()
    if delivery is None:
        delivery = TelegramReplyDelivery.objects.create(
            account=submission.owner,
            chat_submission=submission,
            original_answer=submission.reply.content if submission.reply else "",
        )
    if delivery.state == "delivered":
        return {"dispatched": False, "state": "delivered"}
    if delivery.state in TELEGRAM_REPLY_BLOCKED_STATES:
        return {"dispatched": False, "state": delivery.state}
    if delivery.retry_count >= TELEGRAM_REPLY_RETRY_BOUND:
        delivery.state = "exhausted"
        delivery.delivery_outcome = "exhausted"
        delivery.last_attempt_at = timezone.now()
        delivery.save(update_fields=("state", "delivery_outcome", "last_attempt_at", "updated_at"))
        return {"dispatched": False, "state": "exhausted"}
    if not submission.owner.is_active:
        delivery.state = "blocked"
        delivery.delivery_outcome = "account_suspended"
        delivery.last_attempt_at = timezone.now()
        delivery.save(update_fields=("state", "delivery_outcome", "last_attempt_at", "updated_at"))
        return {"dispatched": False, "state": "blocked"}

    link = active_telegram_link(submission.owner)
    if link is None:
        delivery.state = "blocked"
        delivery.delivery_outcome = "link_unavailable"
        delivery.last_attempt_at = timezone.now()
        delivery.save(update_fields=("state", "delivery_outcome", "last_attempt_at", "updated_at"))
        return {"dispatched": False, "state": "blocked"}

    answer = delivery.original_answer
    delivery.last_attempt_at = timezone.now()
    chunks = list(_reply_chunks(answer, submission.reply)) or [answer]
    chunk_outcomes = list(delivery.text_chunk_outcomes or [])
    chunk_outcomes_by_index = {
        item.get("index"): item
        for item in chunk_outcomes
        if isinstance(item, dict) and isinstance(item.get("index"), int)
    }
    all_chunks_confirmed = True
    blocked_outcome = ""
    resolved = _resolve_transport(transport)
    for index, chunk in enumerate(chunks):
        existing = chunk_outcomes_by_index.get(index)
        if existing is not None and existing.get("state") == "confirmed":
            # Approval can replace the draft. Only skip identical streamed text.
            digest = existing.get("streamed_sha256")
            if not digest or digest == hashlib.sha256(chunk.encode()).hexdigest():
                continue
        submission.owner.refresh_from_db(fields=("is_active",))
        if not submission.owner.is_active:
            outcome = {"index": index, "state": "blocked", "retry_count": delivery.retry_count + 1}
            chunk_outcomes_by_index[index] = outcome
            delivery.text_chunk_outcomes = [
                chunk_outcomes_by_index[i]
                for i in sorted(chunk_outcomes_by_index)
            ]
            blocked_outcome = "account_suspended"
            all_chunks_confirmed = False
            break
        active_link = active_telegram_link(submission.owner)
        if active_link is None:
            outcome = {"index": index, "state": "blocked", "retry_count": delivery.retry_count + 1}
            chunk_outcomes_by_index[index] = outcome
            delivery.text_chunk_outcomes = [
                chunk_outcomes_by_index[i]
                for i in sorted(chunk_outcomes_by_index)
            ]
            blocked_outcome = "link_unavailable"
            all_chunks_confirmed = False
            break
        if hasattr(resolved, "send_message"):
            result = resolved.send_message(active_link.private_chat_id, chunk, None)
        elif callable(resolved):
            result = resolved(chat_id=active_link.private_chat_id, text=chunk, reply_markup=None)
        else:
            result = {"confirmed": False, "status": "uncertain"}
        confirmed = (
            isinstance(result, dict)
            and (
                result.get("confirmed") is True
                or result.get("ok") is True
                or result.get("success") is True
            )
        )
        outcome = {
            "index": index,
            "state": "confirmed" if confirmed else "uncertain",
            "retry_count": delivery.retry_count + 1,
        }
        chunk_outcomes_by_index[index] = outcome
        delivery.text_chunk_outcomes = [
            chunk_outcomes_by_index[i]
            for i in sorted(chunk_outcomes_by_index)
        ]
        delivery.save(update_fields=("text_chunk_outcomes", "last_attempt_at", "updated_at"))
        if not confirmed:
            all_chunks_confirmed = False

    if blocked_outcome:
        delivery.state = "blocked"
        delivery.delivery_outcome = blocked_outcome
        delivery.save(update_fields=("state", "delivery_outcome", "text_chunk_outcomes", "last_attempt_at", "updated_at"))
        return {"dispatched": False, "state": "blocked"}

    file_outcomes = list(delivery.file_delivery_outcomes or [])
    file_outcomes_by_id = {
        item.get("artifact_id"): item
        for item in file_outcomes
        if isinstance(item, dict) and isinstance(item.get("artifact_id"), int)
    }
    if not file_outcomes_by_id:
        file_outcomes_by_id = {
            item.get("name"): item
            for item in file_outcomes
            if isinstance(item, dict) and isinstance(item.get("name"), str)
        }
    # Snapshot before reading artifacts so a concurrent import cannot be missed.
    awaiting_files = bool(_pending_file_runs(submission))
    all_files_confirmed = True
    artifacts = SkillArtifact.objects.filter(
        models.Q(run__reply=submission.reply) |
        models.Q(deliveries__run__reply=submission.reply, deliveries__run__owner=submission.owner),
        run__owner=submission.owner,
        run__reply__conversation=submission.reply.conversation,
        partial=False,
    ).exclude(payload=b"").distinct() if submission.reply_id else SkillArtifact.objects.none()
    for artifact in artifacts:
        existing = file_outcomes_by_id.get(artifact.pk) or file_outcomes_by_id.get(artifact.name)
        if existing is not None and existing.get("state") == "confirmed":
            continue
        submission.owner.refresh_from_db(fields=("is_active",))
        active_link = active_telegram_link(submission.owner)
        if not submission.owner.is_active or active_link is None:
            outcome = {
                "name": artifact.name,
                "artifact_id": artifact.pk,
                "state": "blocked",
                "retry_count": delivery.retry_count + 1,
            }
            file_outcomes_by_id[artifact.pk] = outcome
            all_files_confirmed = False
            continue
        file_result = _send_document(
            transport,
            active_link.private_chat_id,
            artifact.name,
            bytes(artifact.payload or b""),
        )
        submission.owner.refresh_from_db(fields=("is_active",))
        active_link_after = active_telegram_link(submission.owner)
        if not submission.owner.is_active or active_link_after is None:
            outcome = {
                "name": artifact.name,
                "artifact_id": artifact.pk,
                "state": "blocked",
                "retry_count": delivery.retry_count + 1,
            }
            file_outcomes_by_id[artifact.pk] = outcome
            delivery.file_delivery_outcomes = [
                file_outcomes_by_id[key]
                for key in sorted(file_outcomes_by_id, key=lambda value: str(value))
            ]
            delivery.state = "blocked"
            delivery.delivery_outcome = (
                "account_suspended"
                if not submission.owner.is_active
                else "link_unavailable"
            )
            delivery.save(update_fields=("state", "delivery_outcome", "file_delivery_outcomes", "last_attempt_at", "updated_at"))
            return {"dispatched": False, "state": "blocked"}
        confirmed = _confirmed(file_result)
        outcome = {
            "name": artifact.name,
            "artifact_id": artifact.pk,
            "state": "confirmed" if confirmed else "uncertain",
            "retry_count": delivery.retry_count + 1,
        }
        file_outcomes_by_id[artifact.pk] = outcome
        if not confirmed:
            all_files_confirmed = False
    delivery.file_delivery_outcomes = [
        file_outcomes_by_id[key]
        for key in sorted(file_outcomes_by_id, key=lambda value: str(value))
    ]
    delivery.save(update_fields=("file_delivery_outcomes", "last_attempt_at", "updated_at"))

    if all_chunks_confirmed and all_files_confirmed:
        if awaiting_files:
            delivery.state = "awaiting_files"
            delivery.delivery_outcome = "execution_pending"
            delivery.save(update_fields=("state", "delivery_outcome", "updated_at"))
            return {"dispatched": True, "confirmed": False, "state": delivery.state}
        delivery.delivered_at = timezone.now()
        delivery.state = "delivered"
        delivery.delivery_outcome = "confirmed"
        delivery.save(update_fields=("delivered_at", "state", "delivery_outcome", "last_attempt_at", "file_delivery_outcomes", "updated_at"))
        return {"dispatched": True, "confirmed": True, "state": "delivered"}

    delivery.retry_count += 1
    delivery.state = "uncertain"
    delivery.delivery_outcome = "uncertain"
    delivery.save(update_fields=("retry_count", "state", "delivery_outcome", "last_attempt_at", "file_delivery_outcomes", "updated_at"))
    return {"dispatched": True, "confirmed": False, "state": "uncertain"}


TELEGRAM_REPLY_RECOVERY_LIMIT = 25


def _pending_file_runs(submission):
    from .skill_jobs import expected_artifact_suffix

    if not submission.reply_id:
        return []
    runs = SkillRun.objects.filter(
        owner_id=submission.owner_id, reply_id=submission.reply_id,
        repository_skill=True, artifacts_imported=False,
    ).exclude(lifecycle__in=("deleted", "cancelled"))
    return [run for run in runs if expected_artifact_suffix(run)]


def recover_telegram_files(transport=None):
    """Import finished runs even when nobody polls the web chat."""
    from .skill_jobs import run_result, spool

    directory = spool()
    if directory is None:
        return
    waiting = TelegramReplyDelivery.objects.filter(state="awaiting_files")
    for delivery in waiting.select_related("chat_submission").order_by("updated_at")[:TELEGRAM_REPLY_RECOVERY_LIMIT]:
        runs = _pending_file_runs(delivery.chat_submission)
        for run in runs:
            run_result(directory, run)
        if any(not run.artifacts_imported for run in runs):
            waiting.filter(pk=delivery.pk).update(updated_at=timezone.now())
            continue
        if waiting.filter(pk=delivery.pk).update(
            state="pending", delivery_outcome="sending_files", updated_at=timezone.now(),
        ):
            telegram_reply_delivery(delivery.chat_submission_id, transport=transport)


def recover_telegram_reply_deliveries(limit=None, transport=None):
    try:
        limit = TELEGRAM_REPLY_RECOVERY_LIMIT if limit is None else int(limit)
    except (TypeError, ValueError):
        limit = TELEGRAM_REPLY_RECOVERY_LIMIT
    limit = max(0, min(limit, TELEGRAM_REPLY_RECOVERY_LIMIT))
    ids = list(
        TelegramReplyDelivery.objects.filter(
            state__in={"pending", "uncertain"},
            retry_count__lt=TELEGRAM_REPLY_RETRY_BOUND,
        ).order_by("created_at", "pk").values_list("chat_submission_id", flat=True)[:limit]
    )
    results = []
    for submission_id in ids:
        results.append(telegram_reply_delivery(submission_id, transport=transport))
    return {"processed": len(results), "results": results}


def resume_telegram_reply_delivery_for_run(job_id, transport=None):
    run = SkillRun.objects.select_related("reply").filter(job_id=job_id).first()
    if run is None or run.reply_id is None:
        return {"dispatched": False, "state": "blocked"}
    delivery = (
        TelegramReplyDelivery.objects.select_related("chat_submission", "account")
        .filter(chat_submission__reply=run.reply)
        .first()
    )
    if delivery is None:
        return {"dispatched": False, "state": "not_found"}
    if delivery.state == "delivered":
        return {"dispatched": False, "state": "delivered"}
    if delivery.state == "denied":
        return {"dispatched": False, "state": "denied"}
    if delivery.state == "blocked":
        return {"dispatched": False, "state": "blocked"}

    pending = SkillOutbox.objects.filter(
        job_id=job_id,
        execution=run,
        state="awaiting_consent",
    ).exists()
    if pending:
        delivery.state = "awaiting_approval"
        delivery.delivery_outcome = "approval_required"
        delivery.save(update_fields=("state", "delivery_outcome", "updated_at"))
        return {"dispatched": False, "state": "awaiting_approval"}

    if not run.reply.complete:
        delivery.state = "awaiting_execution"
        delivery.delivery_outcome = "execution_pending"
        delivery.save(update_fields=("state", "delivery_outcome", "updated_at"))
        return {"dispatched": False, "state": "awaiting_execution"}

    if delivery.state in {"awaiting_approval", "awaiting_execution"}:
        delivery.state = "pending"
        delivery.delivery_outcome = "approved_execution_complete"
        delivery.save(update_fields=("state", "delivery_outcome", "updated_at"))
    return telegram_reply_delivery(delivery.chat_submission_id, transport=transport)


def deny_telegram_reply_delivery_for_run(job_id):
    run = SkillRun.objects.filter(job_id=job_id).first()
    if run is None or run.reply_id is None:
        return {"dispatched": False, "state": "not_found"}
    delivery = TelegramReplyDelivery.objects.filter(chat_submission__reply=run.reply).first()
    if delivery is None:
        return {"dispatched": False, "state": "not_found"}
    delivery.state = "denied"
    delivery.delivery_outcome = "approval_denied"
    delivery.last_attempt_at = timezone.now()
    delivery.save(update_fields=("state", "delivery_outcome", "last_attempt_at", "updated_at"))
    return {"dispatched": False, "state": "denied"}


def finalize_telegram_reply_delivery_for_run(job_id, outcome, transport=None):
    run = SkillRun.objects.select_related("reply", "owner").filter(job_id=job_id).first()
    if run is None or run.reply_id is None:
        return {"dispatched": False, "state": "not_found"}
    delivery = (
        TelegramReplyDelivery.objects.select_related("chat_submission", "account")
        .filter(chat_submission__reply_id=run.reply_id)
        .first()
    )
    if delivery is None:
        return {"dispatched": False, "state": "not_found"}
    # The scheduler owns late files, including while the transport is in flight.
    if delivery.delivery_outcome == "sending_files" or delivery.state in {
        "delivered", "denied", "blocked", "awaiting_files",
    }:
        return {"dispatched": False, "state": delivery.state}
    if not isinstance(outcome, dict) or outcome.get("status") != "complete":
        delivery.state = "uncertain"
        delivery.delivery_outcome = "skill_not_complete"
        delivery.last_attempt_at = timezone.now()
        delivery.save(update_fields=("state", "delivery_outcome", "last_attempt_at", "updated_at"))
        return {"dispatched": False, "state": "uncertain"}

    run.reply.refresh_from_db(fields=("content",))
    final_answer = (run.reply.content or "").strip()
    if final_answer:
        delivery.original_answer = final_answer
    if delivery.state in {"awaiting_approval", "awaiting_execution"}:
        delivery.state = "pending"
        delivery.delivery_outcome = "approved_execution_complete"
    delivery.save(update_fields=("original_answer", "state", "delivery_outcome", "updated_at"))
    return telegram_reply_delivery(delivery.chat_submission_id, transport=transport)


class _TelegramProgress:
    """Flush public text at tool boundaries and edit the corresponding status."""

    def __init__(self, account, link, transport):
        self.account = account
        self.link = link
        self.transport = _resolve_transport(transport)
        self.sent = []
        self.running = {}
        self.stopped = False

    def update(self, row, reply):
        if self.stopped:
            return
        self.account.refresh_from_db(fields=("is_active",))
        current = active_telegram_link(self.account)
        if not self.account.is_active or current != self.link or current.private_chat_id != self.link.private_chat_id:
            self.stopped = True
            return
        if current.active_conversation_id not in (None, reply.conversation_id):
            self.stopped = True
            return

        chat_id = current.private_chat_id
        label = row["label"][:160]
        state = row["state"]
        status = f"{label} - {state.capitalize()}"
        if state == "running":
            chunks = list(_reply_chunks(reply.content.strip(), reply))
            for part in chunks[len(self.sent):]:
                result = _send_message(self.transport, chat_id, part, account=self.account)
                if not (result.get("confirmed") or result.get("ok") or result.get("success")):
                    self.stopped = True
                    return
                self.sent.append(part)
            if hasattr(self.transport, "edit_message"):
                result = _send_message(self.transport, chat_id, status, account=self.account)
                message = result.get("result")
                if isinstance(message, dict) and message.get("message_id"):
                    self.running[label] = message["message_id"]
            return

        message_id = self.running.pop(label, None)
        if message_id:
            try:
                result = self.transport.edit_message(chat_id, message_id, status)
                if result.get("ok") or result.get("confirmed"):
                    return
            except Exception:
                pass
        _send_message(self.transport, chat_id, status, account=self.account)


def _submit_regular_chat(account, link, text, update_id, transport, attachment=None):
    from .chat import send
    from .models import ChatSubmission, Conversation

    conversation = link.active_conversation
    if conversation is not None and conversation.owner_id != account.pk:
        conversation = None
        link.active_conversation = None
        link.save(update_fields=("active_conversation",))
    original_conversation_id = conversation.pk if conversation is not None else None
    original_conversation_title = conversation.title if conversation is not None else None
    active_conversation_id_at_start = link.active_conversation_id

    submission_key = UUID(int=(update_id & ((1 << 128) - 1)))
    request = HttpRequest()
    request.method = "POST"
    request.user = account
    request.POST = QueryDict(mutable=True)
    request.POST["message"] = text
    request.POST["submission_id"] = str(submission_key)
    if conversation is None:
        request.POST["model"] = link.saved_model
        request.POST["memory_enabled"] = "on" if link.saved_memory_enabled else "off"
    request.FILES = MultiValueDict({"attachment": [attachment]} if attachment else {})
    request.META["Idempotency-Key"] = str(submission_key)
    request.META["HTTP_IDEMPOTENCY_KEY"] = str(submission_key)

    progress = _TelegramProgress(account, link, transport)
    try:
        response = send(request, conversation.pk if conversation is not None else None)
        if getattr(response, "streaming", False):
            for chunk in response.streaming_content:
                for line in chunk.splitlines():
                    if not line.strip():
                        continue
                    row = json.loads(line).get("activity") or {}
                    if row.get("kind") == "tool":
                        turn = ChatSubmission.objects.select_related("reply").get(owner=account, key=submission_key)
                        progress.update(row, turn.reply)
    except Exception:
        _send_message(transport, link.private_chat_id, gettext("The chat response could not be completed."))
        return {"created": False, "state": "blocked", "dispatched": False}

    submission = (
        ChatSubmission.objects.select_related("reply", "reply__conversation")
        .filter(owner=account, key=submission_key)
        .first()
    )
    if submission is None:
        error = gettext("The chat request could not be admitted.")
        if getattr(response, "status_code", 200) == 403:
            error = gettext("This account cannot submit chat messages.")
        elif getattr(response, "status_code", 200) == 429:
            error = gettext("The account chat quota has been reached.")
        elif getattr(response, "status_code", 200) == 409:
            error = gettext("A chat response is already active.")
        _send_message(transport, link.private_chat_id, error)
        return {"created": False, "state": "blocked", "dispatched": False}

    target = submission.reply.conversation
    target.telegram_managed = True
    target.last_opened_at = timezone.now()
    target.save(update_fields=("telegram_managed", "last_opened_at"))
    link.refresh_from_db(fields=("active_conversation",))
    if active_conversation_id_at_start is None and link.active_conversation_id is None:
        link.active_conversation = target
        link.saved_model = target.preferred_model
        link.saved_memory_enabled = target.memory_enabled
        link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))

    submission.reply.refresh_from_db()
    account.refresh_from_db(fields=("is_active",))
    active_link = active_telegram_link(account)
    if not account.is_active or active_link is None:
        return {
            "created": False,
            "state": "blocked",
            "submission_id": str(submission.key),
            "dispatched": False,
        }

    reply_text = (submission.reply.content or "").strip()
    if not reply_text:
        reply_text = gettext("The chat response is still being processed.")
    origin_changed = (
        (original_conversation_id is not None and link.active_conversation_id != original_conversation_id)
        or (original_conversation_id is None and link.active_conversation_id != target.pk)
    )
    if origin_changed:
        if progress.sent:
            chunks = list(_reply_chunks(reply_text, submission.reply))
            if chunks[:len(progress.sent)] == progress.sent:
                reply_text = "\n".join(chunks[len(progress.sent):])
            progress.sent.clear()
        origin_title = original_conversation_title or target.title or gettext("Telegram conversation")
        reply_text = gettext("Conversation: %(title)s") % {"title": origin_title} + "\n\n" + reply_text

    confirmed = []
    for index, (sent, chunk) in enumerate(zip(progress.sent, _reply_chunks(reply_text, submission.reply))):
        if sent != chunk:
            break
        confirmed.append({
            "index": index, "state": "confirmed", "retry_count": 0,
            "streamed_sha256": hashlib.sha256(chunk.encode()).hexdigest(),
        })

    pending_approval = (
        SkillOutbox.objects.select_related("execution")
        .filter(
            execution__owner=account,
            execution__reply=submission.reply,
            state="awaiting_consent",
        )
        .first()
    )
    if pending_approval is not None:
        delivery, _ = TelegramReplyDelivery.objects.get_or_create(
            account=account,
            chat_submission=submission,
            defaults={"original_answer": reply_text, "state": "awaiting_approval", "text_chunk_outcomes": confirmed},
        )
        if delivery.state != "awaiting_approval":
            delivery.original_answer = reply_text
            delivery.state = "awaiting_approval"
            delivery.save(update_fields=("original_answer", "state", "updated_at"))
        approval_url = reverse("skill-run-detail", args=(pending_approval.job_id,))
        _send_message(
            transport,
            active_link.private_chat_id,
            f"Tool approval required. Review and approve or deny the existing web action: {approval_url}",
        )
        return {
            "created": True,
            "state": "awaiting_approval",
            "submission_id": str(submission.key),
            "conversation_id": target.pk,
            "dispatched": False,
            "approval_url": approval_url,
        }

    delivery, _ = TelegramReplyDelivery.objects.get_or_create(
        account=account,
        chat_submission=submission,
        defaults={"original_answer": reply_text, "state": "pending", "text_chunk_outcomes": confirmed},
    )
    if not delivery.original_answer:
        delivery.original_answer = reply_text
        delivery.save(update_fields=("original_answer", "updated_at"))
    reply_result = telegram_reply_delivery(submission.pk, transport=transport)

    return {
        "created": True,
        "state": reply_result["state"],
        "submission_id": str(submission.key),
        "conversation_id": target.pk,
        "dispatched": reply_result["dispatched"],
    }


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
            if inbound.chat_submission_id is not None:
                delivery = TelegramReplyDelivery.objects.filter(
                    chat_submission=inbound.chat_submission
                ).first()
                if delivery is not None:
                    return {
                        "created": False,
                        "state": delivery.state,
                        "submission_id": str(inbound.chat_submission.key),
                        "conversation_id": inbound.chat_submission.reply.conversation_id,
                        "dispatched": False,
                    }
                return {
                    "created": False,
                    "state": "delivered" if inbound.chat_submission.reply.complete else "pending",
                    "submission_id": str(inbound.chat_submission.key),
                    "conversation_id": inbound.chat_submission.reply.conversation_id,
                    "dispatched": False,
                }
            return {"created": False, "state": "blocked", "dispatched": False}

        link = (
            TelegramChatLink.objects.select_related("account")
            .filter(private_chat_id=chat_id, telegram_user_id=telegram_user_id)
            .first()
        )
        if link is None or link.revoked_at is not None:
            inbound.update_type = "blocked"
            inbound.save(update_fields=["update_type"])
            if link is not None:
                if callback:
                    callback_data = callback.get("data")
                    if isinstance(callback_data, str) and callback_data.startswith("telegram_reply:"):
                        callback_parts = callback_data.split(":")
                        if len(callback_parts) >= 3:
                            try:
                                submission_id = int(callback_parts[1])
                            except (TypeError, ValueError):
                                submission_id = None
                            action = callback_parts[2]
                            if submission_id is not None and action == "resend":
                                submission = ChatSubmission.objects.filter(
                                    pk=submission_id,
                                    owner=link.account,
                                ).first()
                                if submission is not None:
                                    inbound.chat_submission = submission
                                    inbound.save(update_fields=("chat_submission",))
                                    delivery = TelegramReplyDelivery.objects.filter(
                                        chat_submission=submission
                                    ).first()
                                    if delivery is not None and not telegram_reply_delivery_may_dispatch(delivery):
                                        state = (
                                            "exhausted"
                                            if delivery.retry_count >= TELEGRAM_REPLY_RETRY_BOUND
                                            else delivery.state
                                        )
                                        return {
                                            "created": False,
                                            "state": state,
                                            "submission_id": str(submission.key),
                                            "dispatched": False,
                                        }
                                    if telegram_reply_delivery_may_dispatch(delivery):
                                        result = telegram_reply_delivery(submission.pk, transport=transport)
                                    else:
                                        result = {"dispatched": False, "state": "exhausted"}
                                    return {
                                        "created": False,
                                        "state": result["state"],
                                        "submission_id": str(submission.key),
                                        "dispatched": result["dispatched"],
                                    }
                    parts = _callback_parts(callback.get("data"))
                    if parts:
                        try:
                            request_id = int(parts[1])
                        except (ValueError, IndexError):
                            request_id = None
                        if request_id is not None:
                            retrieval = TelegramFileRetrievalRequest.objects.select_for_update().filter(
                                pk=request_id,
                                account=link.account,
                            ).first()
                            if retrieval is not None:
                                retrieval.state = "blocked"
                                retrieval.delivery_outcome = "link_revoked"
                                retrieval.save(update_fields=["state", "delivery_outcome", "updated_at"])
                                inbound.request = retrieval
                                inbound.save(update_fields=["request"])
                intent = (message.get("text") or "").strip()
                if not callback:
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
        account.refresh_from_db(fields=("is_active",))
        if not account.is_active:
            inbound.update_type = "blocked"
            inbound.save(update_fields=("update_type",))
            return {"created": False, "state": "blocked", "dispatched": False}

        if callback:
            callback_data = callback.get("data")
            if isinstance(callback_data, str) and callback_data.startswith("telegram_reply:"):
                callback_parts = callback_data.split(":")
                if len(callback_parts) >= 3:
                    try:
                        submission_id = int(callback_parts[1])
                    except (TypeError, ValueError):
                        submission_id = None
                    action = callback_parts[2]
                    if submission_id is not None and action == "resend":
                        submission = ChatSubmission.objects.filter(
                            pk=submission_id,
                            owner=account,
                        ).first()
                        if submission is not None:
                            inbound.chat_submission = submission
                            inbound.save(update_fields=("chat_submission",))
                            delivery = TelegramReplyDelivery.objects.filter(
                                chat_submission=submission
                            ).first()
                            if delivery is not None and not telegram_reply_delivery_may_dispatch(delivery):
                                state = (
                                    "exhausted"
                                    if delivery.retry_count >= TELEGRAM_REPLY_RETRY_BOUND
                                    else delivery.state
                                )
                                return {
                                    "created": False,
                                    "state": state,
                                    "submission_id": str(submission.key),
                                    "dispatched": False,
                                }
                            if telegram_reply_delivery_may_dispatch(delivery):
                                result = telegram_reply_delivery(submission.pk, transport=transport)
                            else:
                                result = {"dispatched": False, "state": "exhausted"}
                            return {
                                "created": False,
                                "state": result["state"],
                                "submission_id": str(submission.key),
                                "dispatched": result["dispatched"],
                            }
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
                if retrieval.retry_count >= TELEGRAM_RETRIEVAL_RECOVERY_RETRY_BOUND:
                    retrieval.delivery_outcome = "exhausted"
                    retrieval.save(update_fields=["delivery_outcome", "updated_at"])
                    _acknowledge(retrieval, transport, "Retry limit reached. No more sends will be attempted.")
                    return {
                        "created": False,
                        "state": retrieval.state,
                        "request_id": retrieval.pk,
                        "dispatched": False,
                        "matches": retrieval.matches,
                    }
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

            if action == "hold" and retrieval.state == "review_hold":
                retrieval.state = "held"
                retrieval.delivery_outcome = "held"
                retrieval.review_hold["resolution"] = "held"
                retrieval.save(update_fields=["state", "delivery_outcome", "review_hold", "updated_at"])
                buttons = _review_proceed_hold_cancel_keyboard(retrieval.pk)
                _acknowledge(
                    retrieval,
                    transport,
                    "Retrieval held. Send a clarification, then review before delivery.",
                    buttons,
                )
                return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}

            if action == "proceed":
                if retrieval.cancelled_at is not None or retrieval.state in {"cancelled", "delivered", "held", "blocked"}:
                    return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}
                if retrieval.state != "review_hold" or not retrieval.selected_id:
                    return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}
                resolved_matches = search_retrieval_matches(retrieval.account, retrieval.original_intent)
                if not any(
                    match["kind"] == retrieval.selected_kind
                    and match["id"] == retrieval.selected_id
                    for match in resolved_matches
                ):
                    retrieval.state = "review_hold"
                    retrieval.delivery_outcome = "review_hold"
                    retrieval.review_hold["resolution"] = "stale_selection"
                    retrieval.matches = resolved_matches
                    _clear_review_selection(retrieval)
                    retrieval.save(update_fields=[
                        "state", "delivery_outcome", "review_hold", "matches",
                        "selected_kind", "selected_id", "conversation_id",
                        "proposed_name", "proposed_file", "matching_evidence",
                        "updated_at",
                    ])
                    _acknowledge(
                        retrieval,
                        transport,
                        "The proposed file is stale or no longer matches the clarified intent. Review is required.",
                        _review_proceed_hold_cancel_keyboard(retrieval.pk),
                    )
                    return {"created": False, "state": "review_hold", "request_id": retrieval.pk, "dispatched": False}
                retrieval.review_hold["resolution"] = "proceed"
                retrieval.state = "dispatching"
                retrieval.save(update_fields=["review_hold", "state", "updated_at"])
                result = telegram_delivery(retrieval.pk, transport=transport)
                return {
                    "created": False,
                    "state": result["state"],
                    "request_id": retrieval.pk,
                    "dispatched": result["dispatched"],
                    "matches": retrieval.matches,
                    "review_hold": retrieval.review_hold,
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
                retrieval.proposed_file = selected_match
                retrieval.matching_evidence = selected_match.get("evidence") or {}
                retrieval.review_hold = {
                    "original_intent": retrieval.original_intent,
                    "proposed_file": selected_match,
                    "matching_evidence": selected_match.get("evidence") or {},
                    "resolution": "pending",
                }
                retrieval.state = "review_hold"
                retrieval.save(update_fields=[
                    "selected_kind", "selected_id", "conversation_id", "proposed_name",
                    "proposed_file", "matching_evidence", "review_hold", "state", "updated_at",
                ])
                buttons = _review_proceed_hold_cancel_keyboard(retrieval.pk)
                evidence = selected_match.get("evidence") or {}
                _acknowledge(
                    retrieval,
                    transport,
                    (
                        f"Review before delivery: {selected_match['name']} — "
                        f"{selected_match['conversation'] or 'unknown conversation'} — "
                        f"{selected_match['time'] or 'unknown time'} "
                        f"(source: {evidence.get('source') or 'conversion metadata'})."
                    ),
                    buttons,
                )
                return {
                    "created": False,
                    "state": retrieval.state,
                    "request_id": retrieval.pk,
                    "dispatched": False,
                    "matches": retrieval.matches,
                    "review_hold": retrieval.review_hold,
                }

            return {"created": False, "state": retrieval.state, "request_id": retrieval.pk, "dispatched": False}

        text = (message.get("text") or "").strip()
        document = message.get("document")
        attachment = None
        if document:
            try:
                limit = settings.CHAT_ATTACHMENT_MAX_BYTES
                size = document.get("file_size")
                if size is not None and size > limit:
                    raise ValueError
                payload = _resolve_transport(transport).download_document(document["file_id"], limit)
                if not payload or len(payload) > limit or (size is not None and len(payload) != size):
                    raise ValueError
                name = Path((document.get("file_name") or "document").replace("\\", "/")).name
                attachment = SimpleUploadedFile(name, payload)
            except Exception:
                _send_message(transport, link.private_chat_id, gettext(
                    "Could not import this document. Check the file size and send it again."
                ))
                return {"created": False, "state": "blocked", "dispatched": False}
            text = (message.get("caption") or "").strip() or gettext("Uploaded a file.")
        elif not text or text.startswith("/start"):
            return {"created": False, "state": "blocked", "dispatched": False}

        if not attachment and text.casefold() in {"/reset", "/restart"}:
            previous = link.active_conversation
            model = previous.preferred_model if previous is not None else link.saved_model
            memory_enabled = previous.memory_enabled if previous is not None else link.saved_memory_enabled
            target = Conversation.objects.create(
                owner=account,
                title=gettext("Telegram conversation"),
                memory_enabled=memory_enabled,
                preferred_model=model,
                reasoning_effort=previous.reasoning_effort if previous is not None else "none",
                telegram_managed=True,
            )
            link.active_conversation = target
            link.saved_model = model
            link.saved_memory_enabled = memory_enabled
            link.save(update_fields=("active_conversation", "saved_model", "saved_memory_enabled"))
            _send_message(transport, link.private_chat_id, gettext("New Telegram conversation created."))
            inbound.update_type = "chat"
            inbound.save(update_fields=("update_type",))
            return {"created": True, "state": "reset", "conversation_id": target.pk, "dispatched": True}

        held = (
            TelegramFileRetrievalRequest.objects.select_for_update()
            .filter(account=account, state__in={"held", "review_hold"})
            .order_by("-created_at", "-pk")
            .first()
        )
        if not attachment and held is not None:
            matches = _apply_clarified_retrieval(held, account, text)
            buttons = _review_proceed_hold_cancel_keyboard(held.pk)
            proposed = held.proposed_file or {}
            evidence = held.matching_evidence or {}
            if len(matches) == 1:
                resolution_name = held.proposed_name or proposed.get("name") or "selected file"
            elif not matches:
                resolution_name = "no matching file"
            else:
                resolution_name = "multiple matching files"
            _acknowledge(
                held,
                transport,
                (
                    f"Clarification received. Review before delivery: "
                    f"{resolution_name} "
                    f"(source: {evidence.get('source') or 'conversion metadata'})."
                ),
                buttons,
            )
            return {
                "created": False,
                "state": "review_hold",
                "request_id": held.pk,
                "matches": held.matches,
                "dispatched": False,
                "review_hold": held.review_hold,
            }

        if not attachment and _is_retrieval_intent(text):
            return _start_retrieval(inbound, account, text, update_id, transport)

        inbound.update_type = "chat"
        inbound.save(update_fields=("update_type",))

    # Commit the update claim before streaming. The workspace cancellation watcher
    # reads the new chat submission through a separate database connection.
    result = _submit_regular_chat(account, link, text, update_id, transport, attachment)
    if result.get("submission_id"):
        submission = ChatSubmission.objects.select_related("reply").filter(
            owner=account,
            key=result["submission_id"],
        ).first()
        if submission is not None:
            inbound.chat_submission = submission
            inbound.save(update_fields=("chat_submission",))
    return result


def _start_retrieval(inbound, account, text, update_id, transport):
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
        retrieval.matching_evidence = [match.get("evidence") or {} for match in matches]
        retrieval.review_hold = {
            "original_intent": retrieval.original_intent,
            "proposed_file": None,
            "matching_evidence": retrieval.matching_evidence,
            "resolution": "pending",
        }
        retrieval.state = "review_hold"
        retrieval.save(update_fields=["matches", "matching_evidence", "review_hold", "state", "updated_at"])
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
        return {"created": True, "state": "review_hold", "request_id": retrieval.pk, "matches": matches, "dispatched": False, "review_hold": retrieval.review_hold}

    match = matches[0]
    if match["kind"] == "artifact":
        retrieval.matches = matches
        retrieval.matching_evidence = match.get("evidence") or {}
        retrieval.proposed_file = match
        retrieval.review_hold = {
            "original_intent": retrieval.original_intent,
            "proposed_file": match,
            "matching_evidence": match.get("evidence") or {},
            "resolution": "pending",
        }
        retrieval.state = "review_hold"
        retrieval.save(update_fields=["matches", "matching_evidence", "proposed_file", "review_hold", "state", "updated_at"])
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
        return {"created": True, "state": "review_hold", "request_id": retrieval.pk, "matches": matches, "dispatched": False, "review_hold": retrieval.review_hold}

    # A unique match is still not dispatch-authorized until the owner proceeds.
    retrieval.selected_kind = match["kind"]
    retrieval.selected_id = match["id"]
    retrieval.conversation_id = match.get("conversation_id")
    retrieval.proposed_name = match["name"]
    retrieval.matching_evidence = match.get("evidence") or {}
    retrieval.proposed_file = match
    retrieval.review_hold = {
        "original_intent": retrieval.original_intent,
        "proposed_file": match,
        "matching_evidence": match.get("evidence") or {},
        "resolution": "pending",
    }
    retrieval.state = "review_hold"
    retrieval.save(update_fields=[
        "matches", "selected_kind", "selected_id", "conversation_id", "proposed_name",
        "matching_evidence", "proposed_file", "review_hold", "state", "updated_at",
    ])
    buttons = _review_proceed_hold_cancel_keyboard(retrieval.pk)
    evidence = match.get("evidence") or {}
    _acknowledge(
        retrieval,
        transport,
        (
            f"Review before delivery: {match['name']} — "
            f"{match['conversation'] or 'unknown conversation'} — "
            f"{match['time'] or 'unknown time'} "
            f"(source: {evidence.get('source') or 'conversion metadata'})."
        ),
        buttons,
    )
    return {
        "created": True,
        "state": "review_hold",
        "request_id": retrieval.pk,
        "matches": matches,
        "dispatched": False,
        "review_hold": retrieval.review_hold,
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


@csrf_exempt
@require_POST
def telegram_update(request):
    receiver_mode = getattr(settings, "TELEGRAM_RECEIVER_MODE", "polling")
    if str(receiver_mode).strip().lower() != "webhook":
        return JsonResponse(
            {"error": "Telegram webhook is not enabled"},
            status=409,
        )
    if str(receiver_mode).strip().lower() == "webhook":
        host = request.get_host().lower().strip()
        forwarded_proto = request.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        if not request.is_secure() and forwarded_proto != "https":
            return JsonResponse({"error": "HTTPS required"}, status=400)
        hostname = host.split(":")[0].strip("[]").lower()
        try:
            address = ipaddress.ip_address(hostname)
        except ValueError:
            address = None
        allowed_hosts = {
            str(value).strip().strip("[]").lower()
            for value in getattr(settings, "ALLOWED_HOSTS", [])
            if str(value).strip()
        }
        configured_url = getattr(settings, "TELEGRAM_WEBHOOK_URL", "").strip()
        try:
            configured_hostname = urllib.parse.urlparse(configured_url).hostname
        except ValueError:
            configured_hostname = None
        configured_hostname = (
            configured_hostname.lower().rstrip(".")
            if configured_hostname
            else None
        )
        if (
            not configured_url
            or configured_hostname is None
            or hostname != configured_hostname
        ):
            return JsonResponse({"error": "webhook host does not match configured URL"}, status=400)
        if (
            not hostname
            or address is not None
            or hostname in {"localhost", "localhost.localdomain"}
            or hostname.endswith(".localhost")
            or hostname not in allowed_hosts
        ):
            return JsonResponse({"error": "invalid public webhook host"}, status=400)

    webhook_secret = getattr(settings, "TELEGRAM_WEBHOOK_SECRET", "")
    if str(receiver_mode).strip().lower() == "webhook" and not webhook_secret:
        return JsonResponse({"error": "webhook secret unavailable"}, status=503)
    bot_username = getattr(settings, "TELEGRAM_BOT_USERNAME", "").strip()
    if str(receiver_mode).strip().lower() == "webhook" and not bot_username:
        return JsonResponse({"error": "bot identity unavailable"}, status=503)
    supplied = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
    if webhook_secret:
        if not supplied or supplied != webhook_secret:
            return JsonResponse({"error": "invalid webhook secret"}, status=403)

    try:
        update = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "invalid update"}, status=400)
    if not isinstance(update, dict):
        return JsonResponse({"error": "invalid update object"}, status=400)

    return dispatch_telegram_update(update)


def dispatch_telegram_update(update, transport=None):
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
        return JsonResponse(handle_telegram_update(update, transport=transport))
    if not text.startswith("/start"):
        return JsonResponse(handle_telegram_update(update, transport=transport))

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
