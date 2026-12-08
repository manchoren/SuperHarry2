import re
from datetime import timedelta
from pathlib import PurePath

from django.conf import settings
from django.utils import timezone

from superharry.models import ChatAuditAccess, ChatProcessingAudit


ERROR_MAPPINGS = {
    "tool_budget_exhausted": (
        "gateway_failure",
        "The bounded tool-call budget was exhausted. Submit a new Chat message to retry.",
    ),
    "unsupported_operation": (
        "validation_rejected",
        "The requested conversion operation is not supported.",
    ),
    "protected_pdf": (
        "validation_rejected",
        "The PDF is protected. Create an unprotected copy in a trusted local application and try again.",
    ),
    "skill_unavailable": (
        "validation_rejected",
        "The selected skill is unavailable or its input is invalid.",
    ),
    "malformed_request": (
        "validation_rejected",
        "The chat request is invalid.",
    ),
    "account_inactive": (
        "validation_rejected",
        "This account is not active for chat submission.",
    ),
    "submission_conflict": (
        "validation_rejected",
        "The submission conflicts with an existing chat attempt.",
    ),
    "daily_limit": (
        "validation_rejected",
        "The daily chat limit has been reached.",
    ),
    "gateway_failure": (
        "gateway_failure",
        "The selected model could not complete the request.",
    ),
    "context_limit": (
        "gateway_failure",
        "This request exceeds the context limit and there are no older messages to compact.",
    ),
    "context_compaction_limit": (
        "gateway_failure",
        "The request is still too large after context compaction; the original history is intact.",
    ),
    "quota_exhausted": (
        "gateway_failure",
        "The free route has exhausted its quota or rate limit.",
    ),
    "gateway_unavailable": (
        "gateway_failure",
        "The free route is currently unavailable.",
    ),
    "skill_failure": (
        "skill_failure",
        "The selected skill could not complete the request.",
    ),
    "interrupted": (
        "interrupted",
        "The chat attempt was interrupted. Retry when ready.",
    ),
    "cancelled": ("cancelled", "The chat attempt was cancelled."),
    "timeout": ("timeout", "The chat attempt timed out."),
}

_SAFE_EXTENSION = re.compile(r"^[a-z0-9][a-z0-9+_-]{0,15}$")
_INPUT_KINDS = {"input", "upload", "artifact"}
_EXCEPTION_CLASSES = {
    "ConnectionError",
    "CancelledError",
    "GatewayFailure",
    "OSError",
    "PermissionDenied",
    "RuntimeError",
    "TimeoutError",
    "ValidationError",
    "ValueError",
}


def _safe_extension(value):
    if not isinstance(value, str):
        return ""
    extension = PurePath(value).suffix.lstrip(".").lower()
    candidate = extension or value.lower()
    return candidate if _SAFE_EXTENSION.fullmatch(candidate) else ""


def _sanitize_inputs(selected_inputs):
    sanitized = []
    for item in list(selected_inputs or ())[: settings.CHAT_ATTACHMENT_MAX_COUNT]:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", ""))
        input_id = item.get("id")
        sanitized.append(
            {
                "id": (
                    input_id
                    if (
                        isinstance(input_id, int)
                        and not isinstance(input_id, bool)
                        and 0 < input_id <= 9_223_372_036_854_775_807
                    )
                    else None
                ),
                "kind": kind if kind in _INPUT_KINDS else "unknown",
                "extension": _safe_extension(item.get("extension", "")),
            }
        )
    return sanitized


def record(
    *,
    owner=None,
    conversation=None,
    submission=None,
    prompt_message=None,
    assistant_attempt=None,
    selected_model="",
    selected_skill="",
    operation="",
    stage,
    selected_inputs=None,
    request_key=None,
    outcome,
    error_code="",
    exception_class="",
):
    if stage not in ChatProcessingAudit.Stage.values:
        raise ValueError("Unsupported chat audit stage.")
    if outcome not in ChatProcessingAudit.Outcome.values:
        raise ValueError("Unsupported chat audit outcome.")
    if error_code not in ERROR_MAPPINGS and error_code:
        raise ValueError("Unsupported chat audit error code.")
    mapped_outcome, explanation = ERROR_MAPPINGS.get(
        error_code, ("", "")
    )
    if outcome == ChatProcessingAudit.Outcome.SUCCESS and error_code:
        raise ValueError("Successful chat audit records cannot have an error code.")
    if outcome != ChatProcessingAudit.Outcome.SUCCESS and not error_code:
        raise ValueError("Failed chat audit records require an error code.")
    if mapped_outcome and mapped_outcome != outcome:
        raise ValueError("Chat audit error code does not match the outcome.")
    inputs = _sanitize_inputs(selected_inputs)
    now = timezone.now()
    return ChatProcessingAudit.objects.create(
        owner=owner,
        owner_id_snapshot=owner.pk if owner else None,
        owner_username=owner.get_username() if owner else "",
        owner_is_privileged=bool(
            owner
            and (
                owner.is_superuser
                or (owner.is_staff and owner.groups.filter(name="Administrators").exists())
            )
        ),
        conversation=conversation,
        submission=submission,
        prompt_message=prompt_message,
        assistant_attempt=assistant_attempt,
        selected_model=selected_model[:255],
        selected_skill=selected_skill[:48],
        operation=operation[:64],
        stage=stage,
        selected_inputs=inputs,
        selected_input_count=len(inputs),
        outcome=outcome,
        error_code=error_code,
        exception_class=(
            exception_class if exception_class in _EXCEPTION_CLASSES else ""
        ),
        explanation=explanation,
        terminal_at=(
            now
            if outcome != ChatProcessingAudit.Outcome.SUCCESS
            or stage == ChatProcessingAudit.Stage.FINALIZATION
            else None
        ),
        request_key=request_key,
        state=(
            ChatProcessingAudit.State.TERMINAL
            if outcome != ChatProcessingAudit.Outcome.SUCCESS or stage == ChatProcessingAudit.Stage.FINALIZATION
            else ChatProcessingAudit.State.PROCESSING
        ),
    )


def update_processing_metadata(submission, *, selected_skill=None, operation=None, selected_inputs=None):
    audits = ChatProcessingAudit.objects.filter(
        submission=submission,
        state=ChatProcessingAudit.State.PROCESSING,
    ).order_by("-created_at", "-pk")
    audit = audits.first()
    if audit is None:
        return
    fields = []
    if selected_skill is not None:
        audit.selected_skill = selected_skill[:48]
        fields.append("selected_skill")
    if operation is not None:
        audit.operation = operation[:64]
        fields.append("operation")
    if selected_inputs is not None:
        audit.selected_inputs = _sanitize_inputs(selected_inputs)
        audit.selected_input_count = len(audit.selected_inputs)
        fields.extend(("selected_inputs", "selected_input_count"))
    if fields:
        audit.save(update_fields=(*fields, "updated_at"))


def attach_diagnostic_to_attempt(audit):
    if not audit or not audit.assistant_attempt_id or not audit.error_code:
        return
    attempt = audit.assistant_attempt
    marker = f"Diagnostic ID: {audit.diagnostic_id}"
    if marker in attempt.content:
        return
    suffix = f"\n\n{audit.explanation}\n{marker}"
    attempt.content += suffix
    attempt.save(update_fields=("content",))


def expired_before(now=None):
    return (now or timezone.now()) - timedelta(days=30)


def purge_expired(*, batch_size=500, now=None):
    if batch_size < 1 or batch_size > 10_000:
        raise ValueError("batch_size must be between 1 and 10000")
    cutoff = expired_before(now)
    removed = 0
    for model, date_field in (
        (ChatAuditAccess, "occurred_at"),
        (ChatProcessingAudit, "created_at"),
    ):
        while True:
            ids = list(
                model.objects.filter(**{f"{date_field}__lt": cutoff})
                .order_by("pk")
                .values_list("pk", flat=True)[:batch_size]
            )
            if not ids:
                break
            count, _ = model.objects.filter(pk__in=ids).delete()
            removed += count
    return removed
