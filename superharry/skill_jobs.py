"""Bounded spool protocol shared by Django and the host skill worker."""
import hashlib
import base64
import json
import re
import time
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.db.models import F
from django.utils import timezone

from . import browser_handoff
from .sandbox_limits import envelope_limit
from .csv_protocol import publish, read_limited
from .account_state import lock_active_account
from .browser_tasks import consent_is_current, consent_path, validate_browser_url
from .models import ArtifactDelivery, ArtifactGroup, SkillArtifact, SkillOutbox, SkillPreparation, SkillRun


MAX_JOB_BYTES = 8 * 1024 * 1024
MAX_RESULT_BYTES = 100 * 1024
WORKER_HEARTBEAT_MAX_AGE_SECONDS = 15


def spool():
    return Path(settings.SKILL_SPOOL) if settings.SKILL_SPOOL else None


def worker_available(directory=None):
    if directory is None:
        directory = spool()
    if directory is None:
        return False
    try:
        heartbeat = directory / ".skill-worker-heartbeat"
        age = time.time() - heartbeat.stat().st_mtime
        return -5 <= age <= WORKER_HEARTBEAT_MAX_AGE_SECONDS
    except OSError:
        return False


def pending_network_requests(directory, job_id):
    if directory is None:
        return []
    pending = []
    for path in directory.glob(f"{job_id}.*.network-request"):
        try:
            request_id = UUID(path.name.split(".")[1])
            if path.name != f"{job_id}.{request_id}.network-request":
                continue
            if (directory / f"{job_id}.{request_id}.network-decision").exists():
                continue
            raw = read_limited(path, 64 * 1024)
            action = json.loads(raw)
            if (not isinstance(action, dict) or set(action) not in ({"method", "url", "body"}, {"method", "url", "body", "headers"})
                    or any(not isinstance(action[key], str) for key in ("method", "url", "body"))
                    or not isinstance(action.get("headers", {}), dict)
                    or any(not isinstance(k, str) or not isinstance(v, str) for k, v in action.get("headers", {}).items())):
                continue
            pending.append({
                "id": request_id, "digest": hashlib.sha256(raw).hexdigest(), **action,
                "display_url": json.dumps(action["url"], ensure_ascii=True),
                "display_body": json.dumps(action["body"], ensure_ascii=True),
                "display_headers": json.dumps(action.get("headers", {}), ensure_ascii=True, sort_keys=True),
            })
        except (OSError, ValueError, IndexError):
            continue
    return pending


def encode_job(payload):
    data = json.dumps(payload, ensure_ascii=True).encode("ascii")
    if len(data) > MAX_JOB_BYTES:
        raise ValueError("Skill job exceeds the size limit.")
    return data


def validate_repository_operation_dispatch(run, payload):
    if not isinstance(payload, dict):
        raise ValueError("The skill dispatch payload must be an object.")
    aliases = {
        "read-pdf": ("pdf", "read"),
        "create-pdf": ("pdf", "create"),
        "read-docx": ("docx", "read"),
        "create-docx": ("docx", "create"),
        "read-xlsx": ("xlsx", "read"),
        "create-xlsx": ("xlsx", "create"),
    }
    name = run.skill_name
    if name in aliases:
        name, fixed_operation = aliases[name]
    else:
        fixed_operation = None
    if name not in {"pdf", "docx", "xlsx"}:
        return
    if payload.get("operation") != "run":
        raise ValueError("The dispatch must invoke the repository skill run entrypoint.")
    if payload.get("dependencies") not in (None, []) or payload.get("wheels") not in (None, {}):
        raise ValueError("This repository skill declaration cannot add dependencies or host permissions.")
    if payload.get("entrypoint") != "main.py":
        raise ValueError("This repository skill declaration has an unknown entrypoint.")
    files = payload.get("files")
    if not isinstance(files, dict) or set(files) != {"main.py"} or not isinstance(files["main.py"], str):
        raise ValueError("This repository skill declaration has unknown handlers.")
    if fixed_operation is None:
        from .text_skills import SKILLS_DIRECTORY, repository_path
        try:
            approved_source = repository_path(SKILLS_DIRECTORY, name)
            if approved_source.name != "SKILL.md":
                raise ValueError("The repository skill executable is unavailable.")
            approved_source = (approved_source.parent / "main.py").read_text(encoding="utf-8")
        except (OSError, UnicodeError, ValueError):
            raise ValueError("The repository skill executable is unavailable.") from None
        if files["main.py"] != approved_source:
            raise ValueError("This repository skill declaration has an unknown handler.")
    try:
        request = json.loads(payload.get("input", ""))
    except (json.JSONDecodeError, TypeError):
        raise ValueError("The repository skill requires a valid JSON operation.") from None
    if not isinstance(request, dict):
        raise ValueError("The repository skill operation payload must be an object.")
    operation = request.get("operation")
    if fixed_operation is not None and operation != fixed_operation:
        raise ValueError(f"This hidden alias fixes operation {fixed_operation}.")
    if not isinstance(operation, str) or not operation:
        raise ValueError("Missing canonical operation.")
    if run.operation and run.operation != operation:
        raise ValueError("The validated operation changed during dispatch.")
    validated = payload.get("skill_operation") or payload.get("validated_operation") or operation
    if validated != operation:
        raise ValueError("The validated operation does not match the payload.")
    if name == "pdf":
        allowed_fields = {"operation"} if operation == "read" else {"operation", "filename", "text"}
        unknown_fields = set(request) - allowed_fields
        if unknown_fields:
            raise ValueError(f"Unknown payload field: {sorted(unknown_fields)[0]}.")
        if operation == "create":
            filename = request.get("filename", "document.pdf")
            text = request.get("text")
            if not isinstance(filename, str) or not filename or len(filename) > 120 or Path(filename).name != filename or any(char in filename for char in "\\/\x00\r\n") or not filename.lower().endswith(".pdf"):
                raise ValueError("filename must be a simple .pdf filename at most 120 characters.")
            if not isinstance(text, str) or len(text) > 20000:
                raise ValueError("text must be a string of at most 20,000 characters.")
            try:
                text.encode("latin-1")
            except UnicodeEncodeError:
                raise ValueError("PDF creation supports Latin-1 text only.") from None
    input_files = payload.get("input_files", [])
    if not isinstance(input_files, list):
        raise ValueError("The selected file payload is invalid.")
    selected_names = [item.get("name") for item in input_files if isinstance(item, dict)]
    if len(selected_names) != len(input_files):
        raise ValueError("The selected file payload is invalid.")
    if operation == "read":
        if len(selected_names) != 1 or not selected_names[0].lower().endswith(f".{name}"):
            raise ValueError(f"Select exactly one owned {name.upper()} file.")
        item = input_files[0]
        item_id = item.get("id")
        if isinstance(item_id, int):
            if item_id not in (run.selected_input_ids or []):
                raise ValueError("The selected input is not owned by or authorized for this run.")
        elif isinstance(item_id, str) and item_id.startswith("artifact-"):
            try:
                artifact_id = int(item_id.removeprefix("artifact-"))
            except ValueError:
                raise ValueError("The selected artifact is invalid.") from None
            if artifact_id not in (run.selected_artifact_ids or []):
                raise ValueError("The selected artifact is not owned by or authorized for this run.")
        else:
            raise ValueError("The selected file ID is invalid.")
    elif operation == "create":
        if selected_names:
            raise ValueError(f"{name} creation does not accept selected files.")
    else:
        raise ValueError(f"Unsupported {name} operation.")


def validate_local_operation_dispatch(run, payload):
    skill = run.skill
    if skill is None:
        return
    declarations = skill.operations
    if not declarations:
        return
    from .text_skills import normalize_operation_declarations
    try:
        operations = normalize_operation_declarations(declarations)
    except ValueError as error:
        raise ValueError(str(error)) from None
    try:
        request = json.loads(payload.get("input", ""))
    except (json.JSONDecodeError, TypeError):
        raise ValueError("The local skill requires a valid JSON operation.") from None
    if not isinstance(request, dict):
        raise ValueError("The local skill operation payload must be an object.")
    operation = request.get("operation")
    if operation not in operations:
        raise ValueError("The local skill operation is missing or unknown.")
    if run.operation and run.operation != operation:
        raise ValueError("The validated local operation changed during dispatch.")
    if payload.get("skill_operation") != operation or payload.get("validated_operation") != operation:
        raise ValueError("The validated local operation does not match the payload.")
    handler = operations[operation].get("handler")
    preparation = getattr(skill, "preparation", None)
    from .skill_lifecycle import definition_fingerprint
    if not preparation or preparation.fingerprint != definition_fingerprint(skill):
        raise ValueError("The skill preparation is stale.")
    expected_entrypoint = handler if handler in skill.files else (preparation.payload.get("entrypoint") if preparation else None)
    if not expected_entrypoint or payload.get("entrypoint") != expected_entrypoint:
        raise ValueError("The local operation handler changed during dispatch.")
    if payload.get("files") != skill.files:
        raise ValueError("The local skill files changed during dispatch.")
    from .models import ChatInput
    inputs = list(ChatInput.objects.filter(owner_id=run.owner_id, pk__in=run.selected_input_ids or []))
    artifacts = list(SkillArtifact.objects.filter(run__owner_id=run.owner_id, pk__in=run.selected_artifact_ids or []))
    if len(inputs) != len(run.selected_input_ids or []) or len(artifacts) != len(run.selected_artifact_ids or []):
        raise ValueError("A selected file is no longer available.")
    selected = inputs + artifacts
    expected = {str(item.pk) if isinstance(item, ChatInput) else f"artifact-{item.pk}": item for item in selected}
    delivered = payload.get("input_files", [])
    if not isinstance(delivered, list) or len(delivered) != len(expected):
        raise ValueError("The selected files changed during dispatch.")
    for entry in delivered:
        if not isinstance(entry, dict):
            raise ValueError("Invalid selected file.")
        item = expected.pop(str(entry.get("id")), None)
        if item is None or entry.get("name") != item.name or entry.get("data") != base64.b64encode(bytes(item.payload)).decode("ascii"):
            raise ValueError("The selected files changed during dispatch.")
    selection = operations[operation].get("file_selection", {})
    if not isinstance(selection, dict) or set(selection) - {"count", "formats"}:
        raise ValueError("Invalid file selection declaration.")
    if "count" in selection and (type(selection["count"]) is not int or len(selected) != selection["count"]):
        raise ValueError("Incorrect number of selected files.")
    formats = selection.get("formats")
    if formats is not None and (not isinstance(formats, list) or any(not isinstance(fmt, str) for fmt in formats) or any(item.name.rsplit(".", 1)[-1].lower() not in formats for item in selected)):
        raise ValueError("Unsupported selected file format.")


def enqueue(directory, job_id, payload):
    publish(directory / f"{job_id}.skill-input", encode_job(payload), replace=False)


def dispatch_one(job_id):
    directory = spool()
    if directory is None or connection.in_atomic_block:
        return False
    try:
        claimed = bool(SkillOutbox.objects.filter(job_id=job_id, state="pending").update(state="publishing"))
        with transaction.atomic():
            # SQLite ignores select_for_update; the no-op update also obtains a write lock.
            if not SkillOutbox.objects.filter(job_id=job_id, state="publishing").update(state=F("state")):
                return False
            job = SkillOutbox.objects.select_for_update().filter(job_id=job_id, state="publishing").first()
            if job is None:
                return False
            owner_id = (
                job.preparation.skill.owner_id
                if job.preparation_id is not None
                else job.requested_by_id
            )
            if not lock_active_account(owner_id):
                lifecycle_model = SkillRun if job.execution_id is not None else SkillPreparation
                lifecycle_job = lifecycle_model.objects.select_for_update().filter(pk=job.execution_id if job.execution_id is not None else job.preparation_id).first()
                if lifecycle_job is not None:
                    lifecycle_job.lifecycle = "cancelled"
                    lifecycle_job.lifecycle_generation += 1
                    if isinstance(lifecycle_job, SkillRun):
                        lifecycle_job.lifecycle_uncertain = lifecycle_job.lifecycle_uncertain or (
                            directory / f"{job_id}.skill-external"
                        ).exists()
                        lifecycle_job.save(update_fields=("lifecycle", "lifecycle_generation", "lifecycle_uncertain"))
                    else:
                        lifecycle_job.save(update_fields=("lifecycle", "lifecycle_generation"))
                    transaction.on_commit(
                        lambda identifier=job_id, is_preparation=isinstance(lifecycle_job, SkillPreparation):
                        dispatch_lifecycle(identifier, preparation=is_preparation)
                    )
                job.delete()
                return False
            if any((directory / f"{job_id}.{suffix}").exists()
                   for suffix in ("skill-input", "skill-running", "skill-result")):
                job.delete()
                return True
            if job.preparation_id is not None:
                owner_job = SkillPreparation.objects.select_for_update().filter(pk=job.preparation_id).first()
                if owner_job is None or owner_job.job_id != job_id:
                    job.delete()
                    return False
            else:
                owner_job = SkillRun.objects.select_for_update().filter(pk=job.execution_id).first()
                if (owner_job is None or (owner_job.skill_id is None and not owner_job.repository_skill) or owner_job.job_id != job_id
                        or owner_job.owner_id != job.requested_by_id):
                    if owner_job is not None:
                        publish(directory / f"{job_id}.skill-result", b'{"status":"failed","reason":"skill_removed"}', replace=False)
                    job.delete()
                    return False
            if job.execution_id is not None and owner_job.skill_name == "playwright":
                from .models import TelegramChatLink, TelegramReplyDelivery
                telegram_delivery = (
                    TelegramReplyDelivery.objects.filter(
                        chat_submission__reply=owner_job.reply
                    ).first()
                    if owner_job.reply_id
                    else None
                )
                if telegram_delivery is not None:
                    telegram_link = TelegramChatLink.objects.filter(
                        account_id=owner_job.owner_id,
                        revoked_at__isnull=True,
                    ).first()
                    if telegram_link is None:
                        telegram_delivery.state = "blocked"
                        telegram_delivery.delivery_outcome = "link_unavailable"
                        telegram_delivery.save(update_fields=("state", "delivery_outcome", "updated_at"))
                        job.delete()
                        consent_path(directory, job_id).unlink(missing_ok=True)
                        publish(directory / f"{job_id}.skill-result", b'{"status":"failed","reason":"telegram_link_unavailable"}', replace=False)
                        return False
                payload = job.payload
                search_task = isinstance(payload, dict) and payload.get("search_task") is True
                base_keys = {"runtime", "search_task", "_browser_owner_id", "_browser_consent_token",
                             "browser_session", "browser_handoff"} if search_task else {
                    "runtime", "target_url", "_browser_owner_id", "_browser_consent_token",
                    "browser_session", "browser_handoff",
                }
                action_keys = {"action_request", "action_route_id"}
                continuation_keys = {"continue_with_model"}
                expected_payloads = {frozenset(base_keys)}
                if not search_task:
                    expected_payloads.update((frozenset(base_keys | continuation_keys),
                                              frozenset(base_keys | action_keys),
                                              frozenset(base_keys | action_keys | continuation_keys)))
                valid_browser_task = (
                    isinstance(payload, dict)
                    and frozenset(payload) in expected_payloads
                    and payload.get("runtime") == "playwright-browser"
                    and (not search_task or payload.get("browser_handoff") is False)
                    and payload.get("browser_session") is True
                    and type(payload.get("browser_handoff")) is bool
                    and ("continue_with_model" not in payload or type(payload.get("continue_with_model")) is bool)
                    and (not payload.get("continue_with_model") or payload.get("browser_handoff") is True)
                    and (not action_keys.issubset(payload) or (
                        payload.get("browser_handoff") is True
                        and isinstance(payload.get("action_request"), str)
                        and 1 <= len(payload["action_request"]) <= 1000
                        and isinstance(payload.get("action_route_id"), str)
                        and 1 <= len(payload["action_route_id"]) <= 255
                    ))
                    and payload.get("_browser_owner_id") == job.requested_by_id == owner_job.owner_id
                    and consent_is_current(
                        directory, job_id, job.requested_by_id, payload.get("_browser_consent_token")
                    )
                )
                try:
                    if valid_browser_task and search_task:
                        from .search_providers import validate_search_query
                        validate_search_query(owner_job.execution_payload.get("search_query"))
                    elif valid_browser_task:
                        validate_browser_url(payload["target_url"])
                except (TypeError, ValueError):
                    valid_browser_task = False
                if not valid_browser_task:
                    job.delete()
                    consent_path(directory, job_id).unlink(missing_ok=True)
                    publish(directory / f"{job_id}.skill-result", b'{"status":"failed","reason":"browser_consent_invalid"}', replace=False)
                    return False
            if job.execution_id is not None and owner_job.repository_skill:
                try:
                    validate_repository_operation_dispatch(owner_job, job.payload)
                except ValueError as error:
                    owner_job.operation = ""
                    owner_job.save(update_fields=("operation",))
                    publish(
                        directory / f"{job_id}.skill-result",
                        json.dumps({
                            "status": "failed",
                            "reason": "invalid_request",
                            "error_code": "invalid_dispatch",
                            "message": str(error),
                            "guidance": "Submit a valid operation payload for the selected owned skill.",
                        }, ensure_ascii=True).encode("ascii"),
                        replace=False,
                    )
                    job.delete()
                    return False
            elif job.execution_id is not None and owner_job.skill_id is not None:
                try:
                    validate_local_operation_dispatch(owner_job, job.payload)
                except ValueError as error:
                    owner_job.operation = ""
                    owner_job.save(update_fields=("operation",))
                    publish(
                        directory / f"{job_id}.skill-result",
                        json.dumps({
                            "status": "failed",
                            "reason": "invalid_request",
                            "error_code": "invalid_dispatch",
                            "message": str(error),
                            "guidance": "Submit a valid operation payload for the selected owned skill.",
                        }, ensure_ascii=True).encode("ascii"),
                        replace=False,
                    )
                    job.delete()
                    return False
            if not claimed:
                return False
            enqueue(directory, job_id, job.payload)
            job.delete()
            return True
    except (OSError, ValueError, DatabaseError):
        return False


def dispatch_pending():
    ids = list(SkillOutbox.objects.order_by("state", "job_id").values_list("job_id", flat=True))
    delivered = sum(dispatch_one(job_id) for job_id in ids)
    for job_id in SkillRun.objects.exclude(lifecycle="").values_list("job_id", flat=True):
        dispatch_lifecycle(job_id)
    for job_id in SkillPreparation.objects.exclude(lifecycle="").values_list("job_id", flat=True):
        dispatch_lifecycle(job_id, preparation=True)
    return delivered


def dispatch_lifecycle(job_id, *, preparation=False):
    directory = spool()
    if directory is None or connection.in_atomic_block:
        return False
    lifecycle_model = SkillPreparation if preparation else SkillRun
    try:
        with transaction.atomic():
            if not lifecycle_model.objects.filter(job_id=job_id).exclude(lifecycle="").update(lifecycle=F("lifecycle")):
                return False
            lifecycle_job = lifecycle_model.objects.get(job_id=job_id)
            if (not preparation and lifecycle_job.skill_name == "playwright"
                    and lifecycle_job.execution_payload.get("browser_handoff") is True):
                browser_handoff.clear(job_id)
            outcome = result(directory, job_id)
            if outcome and outcome.get("generation", 0) >= lifecycle_job.lifecycle_generation:
                return True
            for suffix in ("skill-control", "skill-applying", "skill-input", "skill-running"):
                try:
                    queued = json.loads(read_limited(directory / f"{job_id}.{suffix}", MAX_JOB_BYTES))
                    generation = queued.get("generation", 0) if suffix in ("skill-control", "skill-applying") else queued.get("_lifecycle_generation", 0)
                    if generation >= lifecycle_job.lifecycle_generation:
                        return True
                except (OSError, ValueError, AttributeError, TypeError):
                    continue
            outcome = result(directory, job_id)
            if outcome and outcome.get("generation", 0) >= lifecycle_job.lifecycle_generation:
                return True
            control = {"action": lifecycle_job.lifecycle, "generation": lifecycle_job.lifecycle_generation}
            if lifecycle_job.lifecycle == "updated":
                control["payload"] = lifecycle_job.execution_payload
                control["uncertain"] = lifecycle_job.lifecycle_uncertain
            elif lifecycle_job.lifecycle == "cancelled":
                control["uncertain"] = getattr(lifecycle_job, "lifecycle_uncertain", False)
            publish(directory / f"{job_id}.skill-control", json.dumps(control, ensure_ascii=True).encode("ascii"), replace=True)
            return True
    except (OSError, ValueError, DatabaseError):
        return False


def resolve_uncertain(job_id):
    directory = spool()
    if directory is None:
        raise ValueError("Skill spool is not configured.")
    with transaction.atomic():
        # This update locks the row against an in-flight publisher, including on SQLite.
        if not SkillOutbox.objects.filter(job_id=job_id, state="publishing").update(state="resolving"):
            raise ValueError("The job is not awaiting uncertain-delivery resolution.")
        job = SkillOutbox.objects.select_for_update().get(job_id=job_id, state="resolving")
        if any((directory / f"{job_id}.{suffix}").exists() for suffix in ("skill-input", "skill-running")):
            raise ValueError("The job is queued or running; do not resolve it yet.")
        outcome = directory / f"{job_id}.skill-result"
        if not outcome.exists():
            publish(outcome, b'{"status":"failed","reason":"delivery_uncertain"}', replace=False)
        job.delete()


def result(directory, job_id):
    if directory is None:
        return None
    try:
        value = json.loads(read_limited(directory / f"{job_id}.skill-result", MAX_RESULT_BYTES))
        if not isinstance(value, dict) or value.get("status") not in ("complete", "failed", "timeout"):
            return {"status": "failed"}
        return value
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"status": "failed"}


def run_result(directory, run):
    outcome = result(directory, run.job_id)
    if outcome and run.lifecycle and outcome.get("generation", 0) < run.lifecycle_generation:
        return None
    if run.execution_payload.get("browser_handoff") is True:
        if directory is not None:
            discard_artifact_spool(directory / f"{run.job_id}.skill-artifacts")
        if not run.artifacts_imported:
            SkillRun.objects.filter(pk=run.pk, artifacts_imported=False).update(artifacts_imported=True)
            run.artifacts_imported = True
        return outcome
    if outcome and not run.artifacts_imported and not _browser_session_is_active(directory, run):
        import_artifacts(directory, run, outcome)
    elif outcome and run.artifacts_imported and directory is not None:
        discard_artifact_spool(directory / f"{run.job_id}.skill-artifacts")
    expected = {
        ("pdf", "create"): ".pdf", ("docx", "create"): ".docx", ("xlsx", "create"): ".xlsx",
        ("convert", "office-to-pdf"): ".pdf", ("convert", "pdf-to-docx"): ".docx",
    }.get((run.skill_name, run.operation))
    if (expected and outcome and outcome.get("status") == "complete" and run.repository_skill
            and not run.artifact_deliveries.filter(partial=False, name__iendswith=expected).exists()):
        return {"status": "failed", "reason": "missing_artifact",
                "message": "The skill finished without delivering the requested file."}
    return outcome


def _browser_session_is_active(directory, run):
    if (directory is None or run.skill_name != "playwright" or not run.repository_skill):
        return False
    try:
        request = json.loads(read_limited(directory / f"{run.job_id}.skill-running", MAX_JOB_BYTES))
    except (OSError, ValueError):
        return False
    return bool(
        isinstance(request, dict) and request.get("runtime") == "playwright-browser"
        and request.get("browser_session") is True and type(request.get("browser_handoff")) is bool
        and request.get("_browser_owner_id") == run.owner_id
        and consent_is_current(directory, run.job_id, run.owner_id, request.get("_browser_consent_token"))
    )


def discard_artifact_spool(path):
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def discard_orphan_artifacts(directory):
    if directory is None:
        return
    for path in directory.glob("*.skill-artifacts"):
        try:
            identifier = UUID(path.name.removesuffix(".skill-artifacts"))
        except ValueError:
            continue
        if not (directory / f"{identifier}.skill-result").exists() or (directory / f"{identifier}.skill-running").exists():
            continue
        if not SkillRun.objects.filter(job_id=identifier).exists():
            discard_artifact_spool(path)


def artifact_group_label(name):
    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, ""
    stem = re.sub(r"_ver(?:[2-9]|[1-9][0-9]+)$", "", stem, flags=re.IGNORECASE)
    return stem + ("." + extension if extension else "")


def import_artifacts(directory, run, outcome):
    if directory is None:
        return
    path = directory / f"{run.job_id}.skill-artifacts"
    try:
        raw = read_limited(path, envelope_limit(settings.SKILL_OUTPUT_MAX_BYTES))
    except FileNotFoundError:
        raw = None
    except (OSError, ValueError):
        return
    try:
        envelope = json.loads(raw) if raw is not None else {"generation": outcome.get("generation", 0), "files": []}
        files = envelope["files"]
        if not isinstance(files, list) or len(files) > 5 or envelope.get("generation", 0) != outcome.get("generation", 0):
            return
        decoded = []
        names = set()
        total = 0
        for item in files:
            name = item["name"]
            if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 255 or name in names or any(char in name for char in ("/", "\\", "\x00")):
                raise ValueError
            content = base64.b64decode(item["data"], validate=True)
            total += len(content)
            if total > settings.SKILL_OUTPUT_MAX_BYTES:
                raise ValueError
            names.add(name)
            decoded.append((name, content))
        with transaction.atomic():
            SkillRun.objects.filter(pk=run.pk).update(artifacts_imported=F("artifacts_imported"))
            current = SkillRun.objects.select_for_update().filter(pk=run.pk).first()
            if current is None:
                return
            if not current.artifacts_imported:
                for name, content in decoded:
                    artifact = None
                    group = None
                    if current.reply_id:
                        conversation = current.reply.conversation
                        matches = SkillArtifact.objects.filter(run__owner=current.owner, run__reply__conversation=conversation, name=name).order_by("pk")
                        selected = list(matches.filter(pk__in=current.selected_artifact_ids)[:2])
                        if len(selected) == 1:
                            artifact = selected[0]
                        elif not selected:
                            existing = list(matches[:2])
                            if len(existing) == 1:
                                artifact = existing[0]
                    partial = outcome.get("status") != "complete"
                    if artifact is not None:
                        if bytes(artifact.payload) == content:
                            continue
                        artifact.payload = content
                        artifact.partial = partial
                        artifact.updated_at = timezone.now()
                        artifact.save(update_fields=("payload", "partial", "updated_at"))
                    else:
                        if current.reply_id:
                            label = artifact_group_label(name)
                            key = hashlib.sha256(label.casefold().encode("utf-8")).hexdigest()
                            group, _ = ArtifactGroup.objects.get_or_create(owner=current.owner, conversation=conversation, automatic_key=key, defaults={"name": label})
                        artifact = SkillArtifact.objects.create(run=current, name=name, payload=content, partial=partial, group=group)
                    ArtifactDelivery.objects.update_or_create(run=current, name=name, defaults={"artifact": artifact, "partial": partial})
                current.artifacts_imported = True
                current.save(update_fields=("artifacts_imported",))
            run.artifacts_imported = True
            if raw is not None:
                transaction.on_commit(lambda: discard_artifact_spool(path))
    except (DatabaseError, KeyError, TypeError, ValueError, UnicodeError, OSError):
        return
