import re
from pathlib import PurePath

from django.conf import settings
from django.utils import timezone

from superharry.models import ChatProcessingAudit


ERROR_MAPPINGS = {
    "unsupported_operation": (
        "validation_rejected",
        "PDF-to-DOCX conversion is not implemented.",
    ),
    "protected_pdf": (
        "validation_rejected",
        (
            "Open the PDF in a trusted local application and export an unrestricted "
            "copy if you are authorized; otherwise ask the document owner."
        ),
    ),
    "skill_unavailable": (
        "validation_rejected",
        "The selected skill is unavailable or its input is invalid.",
    ),
    "malformed_request": (
        "validation_rejected",
        "The chat request is invalid.",
    ),
    "gateway_failure": (
        "gateway_failure",
        "The selected model could not complete the request.",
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
    "OSError",
    "PermissionDenied",
    "RuntimeError",
    "TimeoutError",
    "ValidationError",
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
                owner.is_staff
                or owner.is_superuser
                or owner.groups.exists()
                or owner.user_permissions.exists()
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
        terminal_at=now,
    )
