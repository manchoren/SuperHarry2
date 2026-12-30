"""Meaning and orchestration for locally managed Skill lifecycles."""

import hashlib
import base64
import json
import re
from pathlib import Path
from uuid import uuid4

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q

from .account_state import lock_account, lock_active_account
from .csv_protocol import read_limited
from .models import (
    ChatInput,
    SkillArtifact,
    SkillOutbox,
    SkillPreparation,
    SkillRun,
    UserProfile,
    VmSkill,
)
from .skill_jobs import (
    dispatch_lifecycle,
    dispatch_one,
    dispatch_pending,
    encode_job,
    resolve_uncertain,
    result,
    run_result,
    spool,
    worker_available,
)
from .text_skills import SKILLS_DIRECTORY, executable_handler_names, repository_path


class LifecycleError(Exception):
    def __init__(self, message, *, status):
        super().__init__(message)
        self.status = status


def definition_fingerprint(skill):
    value = [
        skill.name,
        skill.purpose,
        skill.instructions,
        skill.files,
        skill.dependencies,
        skill.operations,
        skill.references,
    ]
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=True).encode("ascii")
    ).hexdigest()


def preparation_outcome(preparation, directory=None):
    if directory is None:
        directory = spool()
    outcome = result(directory, preparation.job_id)
    if (
        outcome
        and preparation.lifecycle
        and outcome.get("generation", 0) < preparation.lifecycle_generation
    ):
        return None
    return outcome


def preparation_job_outcome(job_id, directory=None):
    preparation = SkillPreparation.objects.filter(job_id=job_id).first()
    if preparation is None:
        return {"status": "failed"}
    return preparation_outcome(preparation, directory)


def execution_outcome(run, directory=None):
    if directory is None:
        directory = spool()
    outcome = run_result(directory, run)
    if outcome is not None:
        from .telegram import finalize_telegram_reply_delivery_for_run
        finalize_telegram_reply_delivery_for_run(run.job_id, outcome)
    return outcome


def delivery_state(run, directory=None):
    if directory is None:
        directory = spool()
    delivery = (
        SkillOutbox.objects.filter(job_id=run.job_id)
        .values_list("state", flat=True)
        .first()
    )
    if (
        delivery == "publishing"
        and directory is not None
        and any(
            (directory / f"{run.job_id}.{suffix}").exists()
            for suffix in ("skill-input", "skill-running")
        )
    ):
        return "pending"
    return delivery


def run_status(run, directory=None):
    if directory is None:
        directory = spool()
    outcome = execution_outcome(run, directory)
    if outcome is not None:
        status = outcome.get("status")
        if status in {"complete", "failed", "timeout"}:
            return status
    if run.lifecycle in {"cancelled", "deleted"}:
        return "failed"
    if directory is not None and not worker_available(directory) and any(
        (directory / f"{run.job_id}.{suffix}").exists()
        for suffix in ("skill-input", "skill-running")
    ):
        return "offline"
    if run_is_current(run, directory):
        return "running"
    delivery = delivery_state(run, directory)
    if delivery in {"pending", "publishing", "running"}:
        return "running" if worker_available(directory) else "offline"
    return "queued"


def execution_uncertain(run, directory=None):
    if directory is None:
        directory = spool()
    if execution_outcome(run, directory) is not None:
        return False
    if run.lifecycle_uncertain:
        return True
    if run_is_current(run, directory) and worker_available(directory):
        return False
    if directory is not None and (
        (directory / f"{run.job_id}.skill-running").exists()
        or (directory / f"{run.job_id}.skill-external").exists()
    ):
        return True
    return delivery_state(run, directory) == "publishing"


def run_is_current(run, directory=None):
    if directory is None:
        directory = spool()
    if directory is None or run.lifecycle == "deleted":
        return False
    path = directory / f"{run.job_id}.skill-running"
    if (run.repository_skill and run.skill_name == "download" and not path.exists()
            and any(directory.glob(f"{run.job_id}.*.network-request"))):
        path = directory / f"{run.job_id}.skill-input"
    if run.lifecycle_generation == 0:
        return path.is_file()
    try:
        request = json.loads(
            read_limited(
                path,
                8 * 1024 * 1024,
            )
        )
        return (
            request.get("_lifecycle_generation", 0)
            == run.lifecycle_generation
        )
    except (OSError, ValueError, AttributeError):
        return False


def preparation_status(skill):
    if repository_path(SKILLS_DIRECTORY, skill.name).exists():
        return "Name conflict"
    preparation = (
        SkillPreparation.objects.defer("payload").filter(skill=skill).first()
    )
    if (
        preparation is None
        or preparation.fingerprint != definition_fingerprint(skill)
    ):
        return "Preparation required"
    directory = spool()
    if directory is None:
        return "Preparation unavailable"
    outcome = preparation_outcome(preparation, directory)
    if outcome is None:
        if any(
            (directory / f"{preparation.job_id}.{suffix}").exists()
            for suffix in ("skill-input", "skill-running")
        ):
            return "Preparation pending"
        delivery = (
            SkillOutbox.objects.filter(job_id=preparation.job_id)
            .values_list("state", flat=True)
            .first()
        )
        if delivery == "pending":
            return "Delivery pending"
        if delivery == "publishing":
            return (
                "Delivery outcome uncertain or publication in progress; "
                "operator investigation required"
            )
        outcome = preparation_outcome(preparation, directory)
        if outcome is None:
            return "Preparation failed"
    if outcome.get("status") == "complete":
        if outcome.get("wheel_cache") and not (
            directory / f"{preparation.job_id}.skill-wheels"
        ).is_file():
            return "Prepared dependencies unavailable; prepare again"
        return "Prepared"
    if outcome.get("status") == "timeout":
        return "Preparation timed out"
    if outcome.get("reason") == "account_deactivated":
        return (
            "Preparation stopped while the account was inactive; "
            "prepare again after reactivation"
        )
    if outcome.get("reason") == "dependency_preparation_failed":
        return "Dependency preparation failed; check the supplied wheels and versions"
    if outcome.get("reason") == "cleanup_unverified":
        return "Worker cleanup requires recovery"
    if outcome.get("reason") == "invalid_request":
        return "Invalid skill files or dependency specifications"
    if outcome.get("reason") == "file_preparation_failed":
        return "Skill files could not be prepared"
    return "Preparation failed"


def request_preparation(
    skill,
    requested_by,
    entrypoint,
    *,
    wheels=None,
    repository_directory=SKILLS_DIRECTORY,
):
    if repository_path(repository_directory, skill.name).exists():
        raise LifecycleError(
            "Resolve the skill name conflict before preparation.",
            status=409,
        )
    directory = spool()
    if directory is None:
        raise LifecycleError("Skill preparation is not configured.", status=503)
    previous = (
        SkillPreparation.objects.defer("payload").filter(skill=skill).first()
    )
    if previous and (
        SkillOutbox.objects.filter(job_id=previous.job_id).exists()
        or any(
            (directory / f"{previous.job_id}.{suffix}").exists()
            for suffix in ("skill-input", "skill-running")
        )
    ):
        raise LifecycleError(
            "Wait for the current preparation or worker recovery.",
            status=409,
        )
    if entrypoint not in skill.files or not entrypoint.lower().endswith(
        (".py",)
    ):
        raise LifecycleError(
            "Choose an existing skill file as the entrypoint.",
            status=400,
        )
    if wheels is None:
        wheels = {}
    if not isinstance(wheels, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in wheels.items()
    ):
        raise LifecycleError("Choose valid wheel files.", status=400)
    if not isinstance(skill.dependencies, list) or any(
        not isinstance(dependency, str)
        or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._-]*(?:==[A-Za-z0-9][A-Za-z0-9._+!-]*)?",
            dependency,
        )
        for dependency in skill.dependencies
    ):
        raise LifecycleError("Enter valid dependency specifications.", status=400)
    if skill.operations or skill.references:
        from .text_skills import (
            _guidance_text,
            _safe_guidance_reference,
            _shared_instructions,
            _validate_operation_declaration,
            executable_handler_names,
            normalize_operation_declarations,
        )
        try:
            declarations = normalize_operation_declarations(skill.operations)
            _shared_instructions(skill.instructions)
            references = skill.references or {}
            if not isinstance(references, dict) or set(references) - set(declarations):
                raise ValueError("Guidance references must name declared operations.")
            for operation, declaration in declarations.items():
                if set(declaration) - {"handler", "payload", "file_selection", "guidance", "description"}:
                    raise ValueError("Unsupported operation declaration.")
                _validate_operation_declaration(
                    operation,
                    declaration,
                    executable_handler_names(skill.files) | {operation},
                )
                schema = declaration.get("payload", {})
                if set(schema) - {
                    "allowed", "required", "filename_suffix", "text_encoding", "text_max_length",
                    "title_max_length", "sheets_max_count", "rows_max_count", "values_max_count",
                }:
                    raise ValueError("Unsupported operation payload constraint.")
                required = schema.get("required", ["operation"])
                allowed = schema.get("allowed", required)
                if (
                    not required or not allowed or "operation" not in required
                    or not set(required).issubset(allowed) or not all(allowed)
                ):
                    raise ValueError("Invalid operation payload fields.")
                selection = declaration.get("file_selection", {})
                if set(selection) - {"count", "formats"}:
                    raise ValueError("Unsupported file selection declaration.")
                if "count" in selection and selection["count"] is None:
                    raise ValueError("Invalid file selection count.")
                if "formats" in selection and (
                    not selection["formats"] or not all(fmt.isalnum() for fmt in selection["formats"])
                ):
                    raise ValueError("Invalid file selection formats.")
                reference = declaration.get("guidance", references.get(operation))
                if operation in references and references[operation] != reference:
                    raise ValueError(f"Conflicting guidance for operation {operation}.")
                if "guidance" in declaration or operation in references:
                    _safe_guidance_reference(reference)
                    if not isinstance(reference, str) or reference not in skill.files:
                        raise ValueError(
                            f"The guidance reference for {operation} is unavailable.",
                        )
                    _guidance_text(skill.files[reference])
        except ValueError as error:
            raise LifecycleError(str(error), status=400) from None
    payload = {
        "operation": "prepare",
        "files": skill.files,
        "entrypoint": entrypoint,
        "input": "",
        "dependencies": skill.dependencies,
        "wheels": wheels,
    }
    try:
        encode_job(payload)
    except ValueError:
        raise LifecycleError(
            "Skill job exceeds the size limit.",
            status=400,
        ) from None
    identifier = uuid4()
    with transaction.atomic():
        if not lock_active_account(skill.owner_id):
            raise LifecycleError("This account is inactive.", status=403)
        preparation, _ = SkillPreparation.objects.update_or_create(
            skill=skill,
            defaults={
                "job_id": identifier,
                "fingerprint": definition_fingerprint(skill),
                "payload": payload,
                "lifecycle": "",
                "lifecycle_generation": 0,
            },
        )
        SkillOutbox.objects.create(
            job_id=identifier,
            payload=payload,
            preparation=preparation,
            requested_by=requested_by,
        )
        transaction.on_commit(lambda: dispatch_one(identifier))
        return preparation


def request_execution(
    skill,
    requested_by,
    input_text,
    *,
    selected_files=(),
    selected_input_ids=(),
    repository_directory=SKILLS_DIRECTORY,
):
    if not lock_active_account(requested_by.pk):
        raise LifecycleError("This account is inactive.", status=403)
    if not lock_account(skill.owner_id):
        raise LifecycleError("Skill not found.", status=404)
    if not skill.owner.is_active:
        raise LifecycleError("The skill owner is inactive.", status=403)
    if UserProfile.objects.filter(
        user_id=skill.owner_id,
        deletion_pending=True,
    ).exists():
        raise LifecycleError(
            "This skill is being removed with its owner account.",
            status=409,
        )
    with transaction.atomic():
        if not VmSkill.objects.filter(pk=skill.pk).update(owner_id=F("owner_id")):
            raise LifecycleError("Skill not found.", status=404)
        skill.refresh_from_db()
        directory = spool()
        if directory is None:
            raise LifecycleError("Skill execution is not configured.", status=503)
        if repository_path(repository_directory, skill.name).exists():
            raise LifecycleError(
                "Resolve the skill name conflict before execution.",
                status=409,
            )
        preparation = SkillPreparation.objects.filter(skill=skill).first()
        if (
            preparation is None
            or preparation.fingerprint != definition_fingerprint(skill)
        ):
            raise LifecycleError("Prepare this skill before running it.", status=409)
        operation = ""
        if skill.operations:
            from .text_skills import normalize_operation_declarations
            try:
                declarations = normalize_operation_declarations(skill.operations)
            except ValueError as error:
                raise LifecycleError(str(error), status=400) from None
            try:
                request = json.loads(input_text)
            except (json.JSONDecodeError, TypeError):
                raise LifecycleError(
                    "This skill requires a valid JSON operation.",
                    status=400,
                ) from None
            if not isinstance(request, dict):
                raise LifecycleError(
                    "This skill requires a JSON operation object.",
                    status=400,
                )
            operation = request.get("operation")
            if not isinstance(operation, str) or not operation:
                raise LifecycleError(
                    "Missing canonical operation.",
                    status=400,
                )
            declaration = declarations.get(operation)
            if declaration is None:
                raise LifecycleError(
                    f"Unsupported operation: {operation}.",
                    status=400,
                )
            handler = declaration.get("handler")
            if handler is not None:
                if not isinstance(handler, str) or (
                    handler != operation
                    and handler not in executable_handler_names(skill.files)
                ):
                    raise LifecycleError(
                        f"Unknown handler for operation {operation}.",
                        status=400,
                    )
            file_selection = declaration.get("file_selection", {})
            if not isinstance(file_selection, dict):
                raise LifecycleError(
                    "Invalid operation file selection declaration.",
                    status=400,
                )
            count = file_selection.get("count")
            if count is not None:
                if type(count) is not int or count < 0 or count > 5:
                    raise LifecycleError(
                        "Invalid operation file selection declaration.",
                        status=400,
                    )
                if len(selected_files) != count:
                    raise LifecycleError(
                        f"This operation requires exactly {count} selected file(s).",
                        status=400,
                    )
            formats = file_selection.get("formats")
            if formats is not None:
                if not isinstance(formats, list) or not all(
                    isinstance(value, str) and value
                    for value in formats
                ):
                    raise LifecycleError(
                        "Invalid operation file selection declaration.",
                        status=400,
                    )
                allowed_suffixes = {f".{value.lower().lstrip('.')}" for value in formats}
                if any(
                    not item.name.lower().endswith(tuple(allowed_suffixes))
                    for item in selected_files
                ):
                    format_labels = sorted(
                        value.upper().lstrip(".")
                        for value in allowed_suffixes
                    )
                    expected = ", ".join(format_labels)
                    raise LifecycleError(
                        f"This operation requires one of these file formats: {expected}.",
                        status=400,
                    )
            payload = declaration.get("payload", {})
            if not isinstance(payload, dict):
                raise LifecycleError(
                    "Invalid operation payload declaration.",
                    status=400,
                )
            allowed = payload.get("allowed")
            required = payload.get("required", ["operation"])
            if allowed is not None and (
                not isinstance(allowed, list)
                or not all(isinstance(field, str) for field in allowed)
            ):
                raise LifecycleError(
                    "Invalid operation payload declaration.",
                    status=400,
                )
            if not isinstance(required, list) or not all(
                isinstance(field, str) for field in required
            ):
                raise LifecycleError(
                    "Invalid operation payload declaration.",
                    status=400,
                )
            if allowed is not None:
                unknown = set(request) - set(allowed)
                if unknown:
                    raise LifecycleError(
                        f"Unknown payload field: {sorted(unknown)[0]}.",
                        status=400,
                    )
            missing = [field for field in required if field not in request]
            if missing:
                raise LifecycleError(
                    f"Missing required payload field: {missing[0]}.",
                    status=400,
                )
            filename_suffix = payload.get("filename_suffix")
            if filename_suffix is not None and "filename" in request:
                filename = request["filename"]
                if (
                    not isinstance(filename, str)
                    or not filename
                    or len(filename) > 120
                    or Path(filename).name != filename
                    or any(char in filename for char in "\\/\x00\r\n")
                    or not filename.lower().endswith(filename_suffix)
                ):
                    raise LifecycleError(
                        f"filename must be a simple {filename_suffix} filename at most 120 characters.",
                        status=400,
                    )
            if "text" in request:
                text = request["text"]
                text_max = payload.get("text_max_length")
                if not isinstance(text, str) or (
                    isinstance(text_max, int) and len(text) > text_max
                ):
                    raise LifecycleError(
                        "text exceeds the declared operation limit.",
                        status=400,
                    )
                if payload.get("text_encoding") == "latin-1":
                    try:
                        text.encode("latin-1")
                    except UnicodeEncodeError:
                        raise LifecycleError(
                            "The text does not match the declared Latin-1 encoding.",
                            status=400,
                        ) from None
            if "title" in request:
                title = request["title"]
                title_max = payload.get("title_max_length")
                if not isinstance(title, str) or (
                    isinstance(title_max, int) and len(title) > title_max
                ):
                    raise LifecycleError(
                        "title exceeds the declared operation limit.",
                        status=400,
                    )
            if "sheets" in request:
                sheets = request["sheets"]
                sheets_max = payload.get("sheets_max_count", 5)
                rows_max = payload.get("rows_max_count", 1000)
                values_max = payload.get("values_max_count", 30)
                if not isinstance(sheets, list) or len(sheets) > sheets_max:
                    raise LifecycleError(
                        "sheets exceeds the declared operation limit.",
                        status=400,
                    )
                names = set()
                for sheet in sheets:
                    if not isinstance(sheet, dict) or not isinstance(sheet.get("rows"), list):
                        raise LifecycleError(
                            "The sheets payload is invalid.",
                            status=400,
                        )
                    sheet_name = sheet.get("name")
                    if (
                        not isinstance(sheet_name, str)
                        or not 1 <= len(sheet_name) <= 31
                        or any(char in sheet_name for char in r'\/*?:[]')
                        or sheet_name.casefold() in names
                    ):
                        raise LifecycleError(
                            "Sheet names must be unique, valid and at most 31 characters.",
                            status=400,
                        )
                    names.add(sheet_name.casefold())
                    if len(sheet["rows"]) > rows_max:
                        raise LifecycleError(
                            "A sheet exceeds the declared row limit.",
                            status=400,
                        )
                    for row in sheet["rows"]:
                        if (
                            not isinstance(row, list)
                            or len(row) > values_max
                            or any(
                                not isinstance(value, (str, int, float, bool, type(None)))
                                for value in row
                            )
                        ):
                            raise LifecycleError(
                                "A row exceeds the declared value limit.",
                                status=400,
                            )
        outcome = preparation_outcome(preparation, directory)
        if outcome is None or outcome.get("status") != "complete":
            raise LifecycleError("Prepare this skill before running it.", status=409)
        if len(input_text.encode("utf-8")) > 256 * 1024:
            raise LifecycleError(
                "Skill input exceeds the size limit.",
                status=400,
            )
        try:
            wheel_file = directory / f"{preparation.job_id}.skill-wheels"
            if outcome.get("wheel_cache") or wheel_file.exists():
                wheels = json.loads(
                    read_limited(wheel_file, 8 * 1024 * 1024)
                )
                if not isinstance(wheels, dict) or any(
                    not isinstance(key, str) or not isinstance(value, str)
                    for key, value in wheels.items()
                ):
                    raise ValueError("Invalid prepared dependencies")
            else:
                wheels = preparation.payload.get("wheels", {})
        except (OSError, ValueError):
            raise LifecycleError(
                "Prepared dependencies are unavailable; prepare this skill again.",
                status=409,
            ) from None
        if len(selected_files) > 5 or sum(
            len(item.payload) for item in selected_files
        ) > 4 * 1024 * 1024:
            raise LifecycleError(
                "Selected files exceed the skill input limit.",
                status=400,
            )
        selected_input_ids = [item.pk for item in selected_files if isinstance(item, ChatInput)]
        payload = {
            **preparation.payload,
            "operation": "run",
            "input": input_text,
            "wheels": wheels,
            "output_max_count": settings.SKILL_OUTPUT_MAX_COUNT,
            "output_max_bytes": settings.SKILL_OUTPUT_MAX_BYTES,
        }
        if operation:
            payload["skill_operation"] = operation
            payload["validated_operation"] = operation
            handler = declaration.get("handler")
            if isinstance(handler, str) and handler in executable_handler_names(skill.files):
                payload["entrypoint"] = handler
        if selected_files:
            payload["input_files"] = [
                {
                    "id": (
                        f"artifact-{item.pk}"
                        if isinstance(item, SkillArtifact)
                        else item.pk
                    ),
                    "name": item.name,
                    "data": base64.b64encode(bytes(item.payload)).decode("ascii"),
                }
                for item in selected_files
            ]
            payload["requires_file_inputs"] = True
        try:
            encode_job(payload)
        except ValueError:
            raise LifecycleError(
                "Skill job exceeds the size limit.",
                status=400,
            ) from None
        identifier = uuid4()
        retained_payload = {
            key: value for key, value in payload.items() if key != "input_files"
        }
        execution = SkillRun.objects.create(
            skill=skill,
            skill_name=skill.name,
            owner=requested_by,
            job_id=identifier,
            operation=operation,
            execution_payload=retained_payload,
            selected_input_ids=list(selected_input_ids),
            selected_artifact_ids=[
                item.pk for item in selected_files if isinstance(item, SkillArtifact)
            ],
        )
        SkillOutbox.objects.create(
            job_id=identifier,
            payload=payload,
            execution=execution,
            requested_by=requested_by,
        )
        transaction.on_commit(lambda: dispatch_one(identifier))
        return execution


def retry_execution(run, requested_by):
    if not lock_active_account(requested_by.pk):
        raise LifecycleError("This account is inactive.", status=403)
    with transaction.atomic():
        original = (
            SkillRun.objects.select_for_update()
            .filter(pk=run.pk, owner=requested_by)
            .first()
        )
        if original is None:
            raise LifecycleError("Skill run not found.", status=404)
        try:
            existing = original.retry_run
        except SkillRun.DoesNotExist:
            existing = None
        if existing is not None:
            return existing
        directory = spool()
        outcome = execution_outcome(original, directory)
        if outcome is not None:
            raise LifecycleError(
                "This skill run already has a confirmed outcome.",
                status=409,
            )
        uncertain = (
            original.lifecycle_uncertain
            or bool(
                directory
                and (
                    (directory / f"{original.job_id}.skill-running").exists()
                    or (directory / f"{original.job_id}.skill-external").exists()
                )
            )
            or delivery_state(original, directory) == "publishing"
        )
        if not uncertain:
            raise LifecycleError(
                "This skill run is not in an uncertain outcome state.",
                status=409,
            )
        conversation_id = (
            original.reply.conversation_id
            if original.reply_id is not None
            else None
        )
        input_ids = list(original.selected_input_ids or [])
        artifact_ids = list(original.selected_artifact_ids or [])
        inputs = list(
            ChatInput.objects.filter(owner=requested_by, pk__in=input_ids)
            .select_related("message")
        )
        if len(inputs) != len(set(input_ids)):
            raise LifecycleError(
                "The selected file is no longer available.",
                status=409,
            )
        if any(
            item.message_id is not None
            and item.message.conversation_id != conversation_id
            for item in inputs
        ):
            raise LifecycleError(
                "The selected file is outside the originating conversation.",
                status=409,
            )
        artifacts = list(
            SkillArtifact.objects.filter(
                run__owner=requested_by,
                pk__in=artifact_ids,
            ).select_related("run")
        )
        if len(artifacts) != len(set(artifact_ids)):
            raise LifecycleError(
                "The selected generated file is no longer available.",
                status=409,
            )
        if any(
            item.run.reply_id is not None
            and item.run.reply.conversation_id != conversation_id
            for item in artifacts
        ):
            raise LifecycleError(
                "The selected generated file is outside the originating conversation.",
                status=409,
            )
        if len(inputs) + len(artifacts) > 5:
            raise LifecycleError(
                "The selected files exceed the skill input limit.",
                status=400,
            )
        selected_files = inputs + artifacts
        if original.skill_id is not None:
            execution = request_execution(
                original.skill,
                requested_by,
                original.execution_payload.get("input", ""),
                selected_files=selected_files,
                selected_input_ids=input_ids,
            )
            execution.reply = original.reply
            execution.retry_of = original
            execution.selected_input_ids = input_ids
            execution.save(update_fields=("reply", "retry_of", "selected_input_ids"))
            return execution
        payload = original.execution_payload.copy()
        if original.repository_skill:
            payload.pop("input_files", None)
            if selected_files:
                payload["input_files"] = [
                    {
                        "id": (
                            f"artifact-{item.pk}"
                            if isinstance(item, SkillArtifact)
                            else item.pk
                        ),
                        "name": item.name,
                        "data": base64.b64encode(bytes(item.payload)).decode("ascii"),
                    }
                    for item in selected_files
                ]
                payload["requires_file_inputs"] = True
        try:
            encode_job(payload)
        except ValueError:
            raise LifecycleError(
                "The retry job exceeds the size limit.",
                status=400,
            ) from None
        identifier = uuid4()
        replacement = SkillRun.objects.create(
            owner=requested_by,
            reply=original.reply,
            retry_of=original,
            job_id=identifier,
            skill_name=original.skill_name,
            repository_skill=original.repository_skill,
            operation=original.operation,
            execution_payload={
                key: value for key, value in payload.items()
                if key != "input_files"
            },
            selected_input_ids=input_ids,
            selected_artifact_ids=artifact_ids,
        )
        SkillOutbox.objects.create(
            job_id=identifier,
            payload=payload,
            execution=replacement,
            requested_by=requested_by,
        )
        transaction.on_commit(lambda: dispatch_one(identifier))
        return replacement


def expire_live_approvals(*, reply_id=None):
    """Close only unapproved browser calls whose live turn can no longer consume a result."""
    with transaction.atomic():
        pending = SkillOutbox.objects.select_for_update().filter(
            state="awaiting_consent", execution__skill_name="playwright",
            execution__execution_payload__live_chat=True,
            execution__reply__in_progress=False,
        )
        if reply_id is not None:
            pending = pending.filter(execution__reply_id=reply_id)
        run_ids = list(pending.values_list("execution_id", flat=True))
        if run_ids:
            pending.delete()
            SkillRun.objects.filter(pk__in=run_ids).update(lifecycle="cancelled")


def cancel_reply_runs(reply):
    directory = spool()
    identifiers = []
    runs = SkillRun.objects.filter(
        reply=reply,
        lifecycle__in=("", "queued", "running", "preparing"),
    )
    for run in runs:
        outcome = result(directory, run.job_id)
        if outcome and outcome.get("generation", 0) >= run.lifecycle_generation:
            continue
        uncertainty = run.lifecycle_uncertain or bool(
            directory and (directory / f"{run.job_id}.skill-external").exists()
        )
        fields = []
        if run.lifecycle != "cancelled":
            run.lifecycle = "cancelled"
            run.lifecycle_generation += 1
            fields.extend(("lifecycle", "lifecycle_generation"))
        if uncertainty != run.lifecycle_uncertain:
            run.lifecycle_uncertain = uncertainty
            fields.append("lifecycle_uncertain")
        if fields:
            run.save(update_fields=fields)
        SkillOutbox.objects.filter(job_id=run.job_id).delete()
        identifiers.append(run.job_id)
    return identifiers


def cancel_account_work(account, *, include_shared_skills=False):
    directory = spool()
    identifiers = []
    runs = SkillRun.objects.filter(owner=account)
    if include_shared_skills:
        runs = SkillRun.objects.filter(
            Q(owner=account) | Q(skill__owner=account)
        ).distinct()
    for run in runs:
        outcome = result(directory, run.job_id)
        if outcome and outcome.get("generation", 0) >= run.lifecycle_generation:
            continue
        fields = []
        if run.lifecycle != "cancelled":
            run.lifecycle = "cancelled"
            run.lifecycle_generation += 1
            fields.extend(("lifecycle", "lifecycle_generation"))
        uncertainty = run.lifecycle_uncertain or bool(
            directory and (directory / f"{run.job_id}.skill-external").exists()
        )
        if uncertainty != run.lifecycle_uncertain:
            run.lifecycle_uncertain = uncertainty
            fields.append("lifecycle_uncertain")
        if fields:
            run.save(update_fields=fields)
        SkillOutbox.objects.filter(job_id=run.job_id).delete()
        identifiers.append((run.job_id, False))

    preparations = (
        SkillPreparation.objects.filter(skill__owner=account)
        .select_related("skill")
    )
    for preparation in preparations:
        outcome = result(directory, preparation.job_id)
        if (
            outcome
            and outcome.get("generation", 0) >= preparation.lifecycle_generation
        ):
            continue
        if preparation.lifecycle != "cancelled":
            preparation.lifecycle = "cancelled"
            preparation.lifecycle_generation += 1
            preparation.save(update_fields=("lifecycle", "lifecycle_generation"))
        SkillOutbox.objects.filter(job_id=preparation.job_id).delete()
        identifiers.append((preparation.job_id, True))
    return identifiers


def pending_account_cancellations(account_id, *, include_shared_skills=False):
    directory = spool()
    pending = 0
    runs = SkillRun.objects.filter(owner_id=account_id, lifecycle="cancelled")
    if include_shared_skills:
        runs = SkillRun.objects.filter(
            Q(owner_id=account_id) | Q(skill__owner_id=account_id),
            lifecycle="cancelled",
        ).distinct()
    preparations = SkillPreparation.objects.filter(
        skill__owner_id=account_id,
        lifecycle="cancelled",
    )
    for job in list(runs) + list(preparations):
        outcome = result(directory, job.job_id)
        if (
            not outcome
            or outcome.get("generation", 0) < job.lifecycle_generation
        ):
            pending += 1
    return pending


def _original_run_payload(directory, run):
    if run.execution_payload:
        return run.execution_payload.copy()
    outbox = SkillOutbox.objects.filter(job_id=run.job_id).first()
    if outbox:
        return outbox.payload.copy()
    if directory is not None:
        for suffix in ("skill-input", "skill-running"):
            try:
                payload = json.loads(
                    read_limited(
                        directory / f"{run.job_id}.{suffix}",
                        8 * 1024 * 1024,
                    )
                )
                if isinstance(payload, dict) and isinstance(
                    payload.get("input"), str
                ):
                    return payload
            except (OSError, ValueError):
                pass
    return {}


def _active_preparation(skill, directory):
    preparation = (
        SkillPreparation.objects.defer("payload").filter(skill=skill).first()
    )
    return bool(
        preparation
        and (
            SkillOutbox.objects.filter(job_id=preparation.job_id).exists()
            or directory is None
            or any(
                (directory / f"{preparation.job_id}.{suffix}").exists()
                for suffix in ("skill-input", "skill-running")
            )
        )
    )


def update_definition(skill, fields):
    directory = spool()
    with transaction.atomic():
        if _active_preparation(skill, directory):
            raise LifecycleError(
                "Wait for active skill jobs to finish.",
                status=409,
            )
        updates = []
        for run in SkillRun.objects.filter(skill=skill):
            if execution_outcome(run, directory) is not None:
                continue
            uncertain = run.lifecycle_uncertain or (
                not run.execution_payload
                and directory is not None
                and (
                    (directory / f"{run.job_id}.skill-running").exists()
                    or (
                        not (directory / f"{run.job_id}.skill-input").exists()
                        and not SkillOutbox.objects.filter(
                            job_id=run.job_id
                        ).exists()
                    )
                )
            )
            payload = _original_run_payload(directory, run)
            if payload.get("entrypoint") not in fields["files"]:
                payload = {}
            else:
                if payload.get("dependencies") != fields["dependencies"]:
                    payload["wheels"] = {}
                payload["files"] = fields["files"]
                payload["dependencies"] = fields["dependencies"]
            try:
                encode_job(
                    {
                        "action": "updated",
                        "generation": run.lifecycle_generation + 1,
                        "payload": payload,
                        "uncertain": uncertain,
                    }
                )
            except ValueError:
                raise LifecycleError(
                    "Updated skill job exceeds the size limit.",
                    status=400,
                ) from None
            updates.append((run, payload, uncertain))
        for run, payload, uncertain in updates:
            run.execution_payload = payload
            run.lifecycle_uncertain = uncertain
            run.lifecycle = "updated"
            run.lifecycle_generation += 1
            run.artifacts_imported = False
            run.save(
                update_fields=(
                    "execution_payload",
                    "lifecycle",
                    "lifecycle_generation",
                    "lifecycle_uncertain",
                    "artifacts_imported",
                )
            )
            SkillOutbox.objects.filter(job_id=run.job_id).delete()
            transaction.on_commit(
                lambda identifier=run.job_id: dispatch_lifecycle(identifier)
            )
        for field, value in fields.items():
            setattr(skill, field, value)
        skill.save(update_fields=tuple(fields))
        return skill


def delete_definition(skill):
    directory = spool()
    with transaction.atomic():
        if _active_preparation(skill, directory):
            raise LifecycleError(
                "Wait for active skill jobs to finish.",
                status=409,
            )
        runs = list(SkillRun.objects.filter(skill=skill))
        if directory is None and runs:
            raise LifecycleError(
                "Skill execution is not configured.",
                status=503,
            )
        for run in runs:
            if execution_outcome(run, directory) is not None:
                continue
            SkillOutbox.objects.filter(job_id=run.job_id).delete()
            run.lifecycle = "deleted"
            run.execution_payload = {}
            run.lifecycle_generation += 1
            run.save(
                update_fields=(
                    "lifecycle",
                    "lifecycle_generation",
                    "execution_payload",
                )
            )
            transaction.on_commit(
                lambda identifier=run.job_id: dispatch_lifecycle(identifier)
            )
        skill.delete()


def recover_dispatch():
    return dispatch_pending()


def resolve_uncertain_delivery(job_id):
    return resolve_uncertain(job_id)
