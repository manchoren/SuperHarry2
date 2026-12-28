"""Owner-scoped persistent storage for conversation workspaces."""

import shutil
import threading
import uuid
import hashlib
import inspect
import base64
import os
import stat
from pathlib import Path

from django.conf import settings
from django.db import DatabaseError, transaction
from django.db.models import Q
from django.utils import timezone

from .models import (
    ChatLimits,
    ChatInput,
    Conversation,
    ConversationWorkspace,
    ConversationWorkspaceInput,
    ArtifactDelivery,
    ArtifactGroup,
    Message,
    SkillArtifact,
    SkillRun,
    WorkspaceArtifactDelivery,
)


class WorkspaceError(Exception):
    status = 409


class WorkspaceBusy(WorkspaceError):
    pass


class WorkspaceDeletionClosed(WorkspaceError):
    pass


class WorkspaceQuotaExceeded(WorkspaceError):
    pass


class WorkspaceStaleResult(WorkspaceError):
    pass


MAX_WORKSPACE_RESULT_CHARS = 8192
_WORKSPACE_OPERATION_EVENTS = {}
_WORKSPACE_OPERATION_EVENTS_LOCK = threading.Lock()


def _request_workspace_cleanup(workspace):
    from django.conf import settings
    if not getattr(settings, "WORKSPACE_WORKER_URL", ""):
        return True
    try:
        from scripts.workspace_transport import request_workspace_cleanup
        identity = f"workspace-{hashlib.sha256(workspace.storage_key.encode('utf-8')).hexdigest()[:32]}"
        return request_workspace_cleanup(identity)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def bound_workspace_result(result):
    bounded = dict(result)
    truncated = bool(bounded.get("truncated"))
    for field in ("stdout", "stderr"):
        value = bounded.get(field, "")
        if not isinstance(value, str):
            value = str(value)
        if len(value.encode("utf-8")) > MAX_WORKSPACE_RESULT_CHARS:
            encoded = value.encode("utf-8")[:MAX_WORKSPACE_RESULT_CHARS]
            bounded[field] = encoded.decode("utf-8", "ignore")
            truncated = True
        else:
            bounded[field] = value
    bounded["truncated"] = truncated
    return bounded


def workspace_storage_path(workspace):
    root = getattr(settings, "CONVERSATION_WORKSPACE_ROOT", "") or ""
    if root:
        base = Path(root)
    elif getattr(settings, "SKILL_SPOOL", ""):
        base = Path(settings.SKILL_SPOOL) / "workspaces"
    else:
        raise OSError("Conversation workspace storage is not configured.")
    return base / str(workspace.owner_id) / str(workspace.conversation_id)


def provision_workspace(owner, conversation):
    if conversation.owner_id != owner.pk:
        raise WorkspaceDeletionClosed("The conversation workspace is not owned by this account.")
    workspace, _ = ConversationWorkspace.objects.get_or_create(
        conversation=conversation,
        defaults={
            "owner": owner,
            "storage_key": f"{owner.pk}:{conversation.pk}",
        },
    )
    if workspace.owner_id != owner.pk:
        raise WorkspaceDeletionClosed("The conversation workspace is not owned by this account.")
    base = workspace_storage_path(workspace)
    (base / "committed").mkdir(parents=True, exist_ok=True)
    for area in ("input", "working", "output"):
        (base / "committed" / area).mkdir(parents=True, exist_ok=True)
    recover_workspace(owner, conversation)
    return workspace


def _regular_usage(root):
    if not root.exists():
        return 0, 0
    files = [path for path in root.rglob("*") if path.is_file()]
    return sum(path.stat().st_size for path in files), len(files)


def _limits():
    limits = ChatLimits.objects.get(pk=1)
    return (
        limits.workspace_conversation_bytes,
        limits.workspace_conversation_files,
        limits.workspace_account_bytes,
        limits.workspace_account_files,
    )


def _account_usage(owner_id, excluding_workspace=None):
    total_bytes = 0
    total_files = 0
    workspaces = ConversationWorkspace.objects.filter(owner_id=owner_id)
    if excluding_workspace is not None:
        workspaces = workspaces.exclude(pk=excluding_workspace.pk)
    for workspace in workspaces:
        total_bytes += workspace.byte_count
        total_files += workspace.file_count
    return total_bytes, total_files


def enforce_workspace_quota(workspace, candidate_root):
    candidate_bytes, candidate_files = _regular_usage(candidate_root)
    conversation_bytes, conversation_files, account_bytes, account_files = _limits()
    existing_conversation_bytes = workspace.byte_count
    existing_conversation_files = workspace.file_count
    if candidate_bytes > conversation_bytes and candidate_bytes > existing_conversation_bytes:
        raise WorkspaceQuotaExceeded(
            f"Conversation workspace exceeds the {conversation_bytes} byte limit."
        )
    if candidate_files > conversation_files and candidate_files > existing_conversation_files:
        raise WorkspaceQuotaExceeded(
            f"Conversation workspace exceeds the {conversation_files} file limit."
        )
    other_bytes, other_files = _account_usage(workspace.owner_id, workspace)
    existing_account_bytes = other_bytes + existing_conversation_bytes
    existing_account_files = other_files + existing_conversation_files
    if (
        other_bytes + candidate_bytes > account_bytes
        and other_bytes + candidate_bytes > existing_account_bytes
    ):
        raise WorkspaceQuotaExceeded(
            f"Account workspace storage exceeds the {account_bytes} byte limit."
        )
    if (
        other_files + candidate_files > account_files
        and other_files + candidate_files > existing_account_files
    ):
        raise WorkspaceQuotaExceeded(
            f"Account workspace storage exceeds the {account_files} file limit."
        )
    return candidate_bytes, candidate_files


class WorkspaceOperation:
    def __init__(self, workspace, operation_id):
        self.workspace = workspace
        self.operation_id = operation_id
        self.finished = False
        self.cancelled_event = None

    def set_cancellation_event(self, cancelled_event):
        self.cancelled_event = cancelled_event
        with _WORKSPACE_OPERATION_EVENTS_LOCK:
            _WORKSPACE_OPERATION_EVENTS[self.operation_id] = cancelled_event

    def cancel(self):
        if self.cancelled_event is not None:
            self.cancelled_event.set()

    def finish(self):
        if self.finished:
            return
        with transaction.atomic():
            workspace = ConversationWorkspace.objects.select_for_update().get(pk=self.workspace.pk)
            if workspace.active_operation == self.operation_id:
                workspace.active_operation = ""
                workspace.save(update_fields=("active_operation",))
                if not workspace.admission_open or workspace.cleanup_pending:
                    from scripts.workspace_sandbox import remove_workspace_container
                    remove_workspace_container(workspace.storage_key)
                    shutil.rmtree(workspace_storage_path(workspace), ignore_errors=True)
                    cleaned = _request_workspace_cleanup(workspace)
                    workspace.cleanup_pending = not cleaned
                    workspace.save(update_fields=("cleanup_pending",))
        with _WORKSPACE_OPERATION_EVENTS_LOCK:
            _WORKSPACE_OPERATION_EVENTS.pop(self.operation_id, None)
        self.finished = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.finish()


def begin_workspace_operation(owner, conversation):
    workspace = ConversationWorkspace.objects.filter(
        conversation=conversation,
        owner=owner,
    ).first()
    if workspace is None:
        raise WorkspaceDeletionClosed("Workspace admission is closed.")
    operation_id = uuid.uuid4().hex
    with transaction.atomic():
        current = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
        if not current.admission_open:
            raise WorkspaceDeletionClosed("Conversation workspace admission is closed.")
        if current.active_operation:
            raise WorkspaceBusy("A conversation workspace operation is already active.")
        current.active_operation = operation_id
        current.save(update_fields=("active_operation",))
    return WorkspaceOperation(current, operation_id)


def regular_working_files(workspace):
    working = (workspace.committed_root / "working").resolve()
    if not working.exists():
        return []
    files = []
    for root, directories, names in os.walk(working, followlinks=False):
        directories[:] = [
            name for name in directories
            if not (Path(root) / name).is_symlink()
        ]
        for name in names:
            path = Path(root) / name
            try:
                if path.is_symlink() or not stat.S_ISREG(path.lstat().st_mode):
                    continue
                resolved = path.resolve(strict=True)
                if not resolved.is_relative_to(working):
                    continue
                relative = resolved.relative_to(working).as_posix()
                if not relative or len(relative.encode("utf-8")) > 255:
                    continue
                payload = resolved.read_bytes()
            except (OSError, RuntimeError):
                continue
            files.append((relative, payload))
    return sorted(files, key=lambda item: item[0])


def _regular_output_files(workspace):
    output = (workspace.committed_root / "output").resolve()
    if not output.exists():
        return []
    files = []
    for root, directories, names in os.walk(output, followlinks=False):
        directories[:] = [
            name for name in directories
            if not (Path(root) / name).is_symlink()
        ]
        for name in names:
            path = Path(root) / name
            try:
                if not stat.S_ISREG(path.lstat().st_mode):
                    continue
                resolved = path.resolve(strict=True)
                if not resolved.is_relative_to(output):
                    continue
                relative = resolved.relative_to(output).as_posix()
                if not relative or len(relative.encode("utf-8")) > 255:
                    continue
                payload = resolved.read_bytes()
            except (OSError, RuntimeError):
                continue
            files.append((relative, payload))
    return sorted(files, key=lambda item: item[0])


def retry_pending_workspace_artifacts(owner, conversation):
    workspace = ConversationWorkspace.objects.filter(
        conversation=conversation,
        owner=owner,
    ).first()
    if workspace is None or not workspace.admission_open:
        return 0
    published = 0
    pending = list(
        WorkspaceArtifactDelivery.objects.filter(
            workspace=workspace,
            state="pending",
        ).order_by("revision", "pk")
    )
    for delivery in pending:
        try:
            if not delivery.reply_id or delivery.reply.conversation_id != conversation.pk:
                continue
            with transaction.atomic():
                workspace = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
                if not workspace.admission_open or workspace.conversation_id != conversation.pk:
                    continue
                current_outputs = {
                    relative: payload
                    for relative, payload in _regular_output_files(workspace)
                }
                current_payload = current_outputs.get(delivery.relative_path)
                current_md5 = hashlib.md5(current_payload).hexdigest() if current_payload is not None else None
                if (
                    current_payload is None
                    or current_md5 != delivery.md5
                    or bytes(delivery.payload) != current_payload
                ):
                    delivery.state = "superseded"
                    delivery.save(update_fields=("state",))
                    continue
                versions = dict(workspace.published_output_versions or {})
                if versions.get(delivery.relative_path) == delivery.md5:
                    delivery.state = "published"
                    delivery.save(update_fields=("state",))
                    continue
                run = SkillRun.objects.create(
                    owner=owner,
                    reply=delivery.reply,
                    skill_name="workspace-command",
                    repository_skill=True,
                    artifacts_imported=True,
                )
                key = hashlib.sha256(delivery.relative_path.casefold().encode("utf-8")).hexdigest()
                group, _ = ArtifactGroup.objects.get_or_create(
                    owner=owner,
                    conversation=conversation,
                    automatic_key=key,
                    defaults={"name": delivery.relative_path},
                )
                artifact = SkillArtifact.objects.create(
                    run=run,
                    group=group,
                    name=delivery.relative_path,
                    payload=bytes(delivery.payload),
                    updated_at=timezone.now(),
                )
                ArtifactDelivery.objects.create(
                    run=run,
                    artifact=artifact,
                    name=delivery.relative_path,
                )
                delivery.run = run
                delivery.artifact = artifact
                delivery.state = "published"
                delivery.save(update_fields=("run", "artifact", "state"))
                versions[delivery.relative_path] = delivery.md5
                workspace.published_output_versions = versions
                workspace.save(update_fields=("published_output_versions",))
                published += 1
        except (DatabaseError, OSError, ValueError, TypeError, KeyError):
            continue
    return published


def publish_workspace_outputs(owner, conversation, reply=None, workspace=None):
    if workspace is None:
        workspace = ConversationWorkspace.objects.filter(
            conversation=conversation,
            owner=owner,
        ).first()
    if workspace is None or not workspace.admission_open:
        return 0
    if reply is None:
        reply = (
            Message.objects.filter(
                conversation=conversation,
                role=Message.Role.ASSISTANT,
            ).order_by("-pk").first()
        )
    files = _regular_output_files(workspace)
    max_count = min(5, max(0, int(getattr(settings, "SKILL_OUTPUT_MAX_COUNT", 5))))
    max_bytes = settings.SKILL_OUTPUT_MAX_BYTES
    if len(files) > max_count or sum(len(payload) for _, payload in files) > max_bytes:
        return 0

    present = {relative for relative, _ in files}
    versions = dict(workspace.published_output_versions or {})
    changed = []
    for relative, payload in files:
        md5 = hashlib.md5(payload).hexdigest()
        already_pending = WorkspaceArtifactDelivery.objects.filter(
            workspace=workspace,
            relative_path=relative,
            md5=md5,
            state="pending",
        ).exists()
        if versions.get(relative) != md5 and not already_pending:
            changed.append((relative, md5, payload))

    removed = sorted(set(versions) - present)
    if removed:
        for relative in removed:
            versions.pop(relative, None)
        workspace.published_output_versions = versions
        workspace.save(update_fields=("published_output_versions",))

    for relative, md5, payload in changed:
        try:
            WorkspaceArtifactDelivery.objects.update_or_create(
                workspace=workspace,
                relative_path=relative,
                md5=md5,
                revision=workspace.revision,
                defaults={
                    "reply": reply,
                    "payload": payload,
                    "state": "pending",
                },
            )
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return retry_pending_workspace_artifacts(owner, conversation)


def execute_workspace_command(owner, conversation, command, timeout=30, cancelled=None, runner=None, reply=None,
                              download_id=None):
    """Execute one command against a private candidate and commit it only on success."""
    if not isinstance(command, str) or not command.strip() or len(command.encode("utf-8")) > 32 * 1024:
        return {
            "status": "failed",
            "reason": "invalid_command",
            "stdout": "",
            "stderr": "",
            "exit_status": None,
            "truncated": False,
            "timed_out": False,
            "cancelled": False,
        }
    if not isinstance(timeout, (int, float)) or isinstance(timeout, bool) or not 0.1 <= timeout <= 150:
        return {
            "status": "failed",
            "reason": "invalid_timeout",
            "stdout": "",
            "stderr": "",
            "exit_status": None,
            "truncated": False,
            "timed_out": False,
            "cancelled": False,
        }
    cancelled_event = cancelled if isinstance(cancelled, threading.Event) else threading.Event()

    operation = begin_workspace_operation(owner, conversation)
    operation.set_cancellation_event(cancelled_event)
    workspace = operation.workspace
    with transaction.atomic():
        workspace = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
        if workspace.owner_id != owner.pk or workspace.conversation.owner_id != owner.pk:
            raise WorkspaceDeletionClosed("Conversation workspace owner mismatch.")
        if not workspace.admission_open:
            raise WorkspaceDeletionClosed("Conversation workspace admission is closed.")
        if workspace.active_operation != operation.operation_id:
            raise WorkspaceBusy("The conversation workspace operation is no longer active.")
        committed_revision = workspace.revision
        workspace_identity = f"workspace-{hashlib.sha256(workspace.storage_key.encode('utf-8')).hexdigest()[:32]}"
    if runner is None:
        from functools import partial
        from scripts.workspace_sandbox import run_workspace_command

        runner = partial(
            run_workspace_command,
            job_id=workspace_identity,
            workspace_identity=workspace_identity,
            operation_id=operation.operation_id,
            committed_revision=committed_revision,
        )
    candidate = prepare_workspace_candidate(workspace)
    try:
        signature_runner = getattr(runner, "side_effect", None) or runner
        parameters = inspect.signature(signature_runner).parameters
        accepts_kwargs = any(parameter.kind == inspect.Parameter.VAR_KEYWORD for parameter in parameters.values())
        extras = {
            "workspace_identity": workspace_identity,
            "operation_id": operation.operation_id,
            "committed_revision": committed_revision,
            "job_id": workspace_identity,
        }
        extra_kwargs = {
            name: value for name, value in extras.items()
            if accepts_kwargs or name in parameters
        }
        if download_id is not None:
            artifact = SkillArtifact.objects.filter(
                pk=download_id, partial=False, run__repository_skill=True, run__skill_name="download",
                run__owner=owner, run__reply__conversation=conversation,
            ).first()
            if artifact is None:
                raise ValueError("Download unavailable in this conversation.")
            download = candidate / "input" / "download"
            with download.open("xb") as target:
                target.write(bytes(artifact.payload))
        result = runner(candidate, command, timeout, cancelled_event, **extra_kwargs)
        if download_id is not None:
            download.unlink()
        if not isinstance(result, dict):
            raise ValueError("Workspace command runner returned an invalid result.")
        status = result.get("status")
        if status not in {"complete", "failed", "timeout", "cancelled"}:
            shutil.rmtree(candidate, ignore_errors=True)
            candidate = None
            return bound_workspace_result({
                "status": "failed",
                "reason": "invalid_worker_result",
                "stdout": "",
                "stderr": "",
                "exit_status": None,
                "truncated": False,
                "timed_out": False,
                "cancelled": False,
            })
        if cancelled_event.is_set():
            shutil.rmtree(candidate, ignore_errors=True)
            candidate = None
            return bound_workspace_result({
                "status": "cancelled",
                "reason": "cancelled",
                "stdout": "",
                "stderr": "",
                "exit_status": None,
                "truncated": bool(result.get("truncated")),
                "timed_out": False,
                "cancelled": True,
            })
        with transaction.atomic():
            current = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
            if not current.admission_open:
                raise WorkspaceDeletionClosed("Conversation workspace admission is closed.")
            if current.owner_id != owner.pk or current.conversation.owner_id != owner.pk:
                raise WorkspaceDeletionClosed("Conversation workspace owner mismatch.")
            if current.active_operation != operation.operation_id:
                raise WorkspaceBusy("The conversation workspace operation is no longer active.")
            if current.revision != committed_revision:
                shutil.rmtree(candidate, ignore_errors=True)
                candidate = None
                return bound_workspace_result({
                    "status": "failed",
                    "reason": "stale_worker_result",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                })
        if status == "complete":
            candidate_files = result.get("candidate_files")
            if candidate_files is not None:
                if not isinstance(candidate_files, dict):
                    shutil.rmtree(candidate, ignore_errors=True)
                    candidate = None
                    return bound_workspace_result({
                        "status": "failed",
                        "reason": "invalid_worker_result",
                        "stdout": "",
                        "stderr": "",
                        "exit_status": None,
                        "truncated": False,
                        "timed_out": False,
                        "cancelled": False,
                    })
                try:
                    for area in ("working", "output"):
                        payload = candidate_files.get(area, {})
                        if not isinstance(payload, dict):
                            raise ValueError("Invalid candidate output.")
                        area_root = candidate / area
                        if area_root.exists():
                            shutil.rmtree(area_root)
                        area_root.mkdir(parents=True)
                        total = 0
                        count = 0
                        for relative, encoded in payload.items():
                            if (not isinstance(relative, str) or not relative
                                    or "\\" in relative or "\x00" in relative
                                    or relative in {".", ".."}
                                    or any(part in {"", ".", ".."} for part in relative.split("/"))
                                    or len(relative.encode("utf-8")) > 255
                                    or not isinstance(encoded, str)):
                                raise ValueError("Unsafe candidate path.")
                            data = base64.b64decode(encoded.encode("ascii"), validate=True)
                            count += 1
                            total += len(data)
                            if count > 1000 or total > 64 * 1024 * 1024:
                                raise ValueError("Candidate change is too large.")
                            target = area_root / relative
                            target.parent.mkdir(parents=True, exist_ok=True)
                            target.write_bytes(data)
                except (OSError, ValueError, TypeError):
                    shutil.rmtree(candidate, ignore_errors=True)
                    candidate = None
                    return bound_workspace_result({
                        "status": "failed",
                        "reason": "invalid_candidate",
                        "stdout": "",
                        "stderr": "",
                        "exit_status": None,
                        "truncated": False,
                        "timed_out": False,
                        "cancelled": False,
                    })
            try:
                commit_workspace_candidate(
                    workspace,
                    owner,
                    candidate,
                    "complete",
                    expected_revision=committed_revision,
                    expected_operation=operation.operation_id,
                )
            except WorkspaceQuotaExceeded as error:
                shutil.rmtree(candidate, ignore_errors=True)
                return bound_workspace_result({
                    "status": "failed",
                    "reason": "workspace_quota",
                    "stdout": str(result.get("stdout", ""))[:16384],
                    "stderr": str(error),
                    "exit_status": result.get("exit_status"),
                    "truncated": bool(result.get("truncated")),
                    "timed_out": False,
                    "cancelled": False,
                })
            except WorkspaceStaleResult:
                shutil.rmtree(candidate, ignore_errors=True)
                candidate = None
                return bound_workspace_result({
                    "status": "failed",
                    "reason": "stale_worker_result",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                })
            except ValueError:
                shutil.rmtree(candidate, ignore_errors=True)
                candidate = None
                return bound_workspace_result({
                    "status": "failed",
                    "reason": "invalid_candidate",
                    "stdout": "",
                    "stderr": "",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": False,
                })
            except WorkspaceDeletionClosed:
                shutil.rmtree(candidate, ignore_errors=True)
                candidate = None
                return bound_workspace_result({
                    "status": "failed",
                    "reason": "workspace_deleted",
                    "stdout": "",
                    "stderr": "The conversation workspace is no longer available.",
                    "exit_status": None,
                    "truncated": False,
                    "timed_out": False,
                    "cancelled": True,
                })
            candidate = None
            try:
                publish_workspace_outputs(owner, conversation, reply=reply, workspace=workspace)
            except (DatabaseError, OSError, ValueError, TypeError, KeyError, WorkspaceDeletionClosed):
                pass
            return bound_workspace_result(result)
        shutil.rmtree(candidate, ignore_errors=True)
        candidate = None
        return bound_workspace_result(result)
    except WorkspaceDeletionClosed:
        if candidate is not None:
            shutil.rmtree(candidate, ignore_errors=True)
        return bound_workspace_result({
            "status": "failed",
            "reason": "workspace_deleted",
            "stdout": "",
            "stderr": "The conversation workspace is no longer available.",
            "exit_status": None,
            "truncated": False,
            "timed_out": False,
            "cancelled": cancelled_event.is_set(),
        })
    except Exception as error:
        if candidate is not None:
            shutil.rmtree(candidate, ignore_errors=True)
        return {
            "status": "failed",
            "reason": "execution_failed",
            "stdout": "",
            "stderr": str(error)[:16384],
            "exit_status": None,
            "truncated": False,
            "timed_out": False,
            "cancelled": cancelled_event.is_set(),
        }
    finally:
        operation.finish()


def close_workspace_admission(owner, conversation):
    workspace = ConversationWorkspace.objects.filter(
        conversation=conversation,
        owner=owner,
    ).first()
    if workspace is None:
        return None
    active_operation_id = ""
    with transaction.atomic():
        workspace = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
        active_operation_id = workspace.active_operation
        workspace.admission_open = False
        workspace.cleanup_pending = True
        workspace.save(update_fields=("admission_open", "cleanup_pending"))
    if active_operation_id:
        with _WORKSPACE_OPERATION_EVENTS_LOCK:
            cancelled_event = _WORKSPACE_OPERATION_EVENTS.get(active_operation_id)
        if cancelled_event is not None:
            cancelled_event.set()
    from scripts.workspace_sandbox import remove_workspace_container
    remove_workspace_container(workspace.storage_key)
    base = workspace_storage_path(workspace)
    for name in ("staging", "previous"):
        path = base / name
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
    if not workspace.active_operation:
        shutil.rmtree(base, ignore_errors=True)
        cleaned = _request_workspace_cleanup(workspace)
        workspace.cleanup_pending = not cleaned
        workspace.save(update_fields=("cleanup_pending",))
    return workspace


def recover_workspace(owner, conversation):
    workspace = ConversationWorkspace.objects.filter(
        conversation=conversation,
        owner=owner,
    ).first()
    if workspace is None:
        return provision_workspace(owner, conversation)
    base = workspace_storage_path(workspace)
    staging = base / "staging"
    previous = base / "previous"
    committed = base / "committed"
    if not workspace.admission_open:
        from scripts.workspace_sandbox import remove_workspace_container
        remove_workspace_container(workspace.storage_key)
        for path in (staging, previous):
            if path.exists():
                shutil.rmtree(path, ignore_errors=True)
        if not workspace.active_operation:
            shutil.rmtree(base, ignore_errors=True)
            cleaned = _request_workspace_cleanup(workspace)
            workspace.cleanup_pending = not cleaned
            workspace.save(update_fields=("cleanup_pending",))
        return workspace
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    if previous.exists():
        if not committed.exists():
            previous.rename(committed)
        else:
            shutil.rmtree(previous, ignore_errors=True)
    committed.mkdir(parents=True, exist_ok=True)
    for area in ("input", "working", "output"):
        (committed / area).mkdir(parents=True, exist_ok=True)
    sync_attached_inputs(workspace)
    byte_count, file_count = _regular_usage(committed)
    workspace.byte_count = byte_count
    workspace.file_count = file_count
    workspace.save(update_fields=("byte_count", "file_count"))
    return workspace


def prepare_workspace_candidate(workspace):
    base = workspace_storage_path(workspace)
    staging = base / "staging"
    candidate = staging / uuid.uuid4().hex
    if candidate.exists():
        shutil.rmtree(candidate)
    candidate.mkdir(parents=True)
    committed = base / "committed"
    if committed.exists():
        shutil.copytree(committed, candidate, dirs_exist_ok=True)
    for area in ("input", "working", "output"):
        (candidate / area).mkdir(parents=True, exist_ok=True)
    return candidate


def _validate_commit_candidate(candidate):
    candidate = Path(candidate)
    try:
        root = candidate.resolve(strict=True)
        if not root.is_dir():
            return False
        total_bytes = 0
        total_files = 0
        for area_name in ("input", "working", "output"):
            area = root / area_name
            if area.exists():
                if area.is_symlink() or not area.is_dir():
                    return False
                for path in area.rglob("*"):
                    if path.is_symlink():
                        return False
                    if path.is_dir():
                        continue
                    if not stat.S_ISREG(path.lstat().st_mode):
                        return False
                    relative = path.relative_to(area).as_posix()
                    if (not relative or "\\" in relative or "\x00" in relative
                            or relative in {".", ".."}
                            or any(part in {"", ".", ".."} for part in relative.split("/"))
                            or len(relative.encode("utf-8")) > 255):
                        return False
                    total_files += 1
                    total_bytes += path.stat().st_size
                    if total_files > 1000 or total_bytes > 64 * 1024 * 1024:
                        return False
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _input_snapshot(root):
    root = Path(root)
    snapshot = {}
    if not root.exists():
        return snapshot
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError("Unsafe workspace input.")
        if path.is_dir():
            continue
        if not stat.S_ISREG(path.lstat().st_mode):
            raise ValueError("Unsupported workspace input.")
        relative = path.relative_to(root).as_posix()
        snapshot[relative] = path.read_bytes()
    return snapshot


def commit_workspace_candidate(workspace, owner, candidate, outcome,
                              expected_revision=None, expected_operation=None):
    with transaction.atomic():
        workspace = ConversationWorkspace.objects.select_for_update().get(pk=workspace.pk)
        if workspace.owner_id != owner.pk or workspace.conversation.owner_id != owner.pk:
            raise WorkspaceDeletionClosed("Conversation workspace owner mismatch.")
        if not workspace.admission_open:
            raise WorkspaceDeletionClosed("Conversation workspace admission is closed.")
        if expected_revision is not None and workspace.revision != expected_revision:
            raise WorkspaceStaleResult("The workspace revision changed during execution.")
        if expected_operation is not None and workspace.active_operation != expected_operation:
            raise WorkspaceDeletionClosed("The workspace operation is no longer active.")
        if outcome not in {"complete", "success"}:
            shutil.rmtree(candidate, ignore_errors=True)
            raise ValueError("The workspace change was rejected.")
        if not _validate_commit_candidate(candidate):
            shutil.rmtree(candidate, ignore_errors=True)
            raise ValueError("The candidate contains unsafe or unsupported changes.")
        if expected_operation is not None:
            base = workspace_storage_path(workspace)
            committed_input = _input_snapshot(base / "committed" / "input")
            candidate_input = _input_snapshot(Path(candidate) / "input")
            if committed_input != candidate_input:
                shutil.rmtree(candidate, ignore_errors=True)
                raise ValueError("The candidate changed read-only workspace inputs.")
        byte_count, file_count = enforce_workspace_quota(workspace, candidate)
        base = workspace_storage_path(workspace)
        committed = base / "committed"
        previous = base / "previous"
        if previous.exists():
            shutil.rmtree(previous)
        if committed.exists():
            committed.rename(previous)
        try:
            candidate.rename(committed)
        except Exception:
            if previous.exists():
                if committed.exists():
                    shutil.rmtree(committed)
                previous.rename(committed)
            raise
        try:
            workspace.revision += 1
            workspace.byte_count = byte_count
            workspace.file_count = file_count
            workspace.save(update_fields=("revision", "byte_count", "file_count"))
        except Exception:
            if committed.exists():
                shutil.rmtree(committed)
            if previous.exists():
                previous.rename(committed)
            raise
        if committed.exists():
            shutil.rmtree(previous)
    return workspace


def commit_file_change(workspace, owner, relative_path, payload, outcome):
    candidate = prepare_workspace_candidate(workspace)
    target = candidate / relative_path
    if target.parent.name == "" or target.resolve().is_relative_to((candidate / "input").resolve()):
        raise PermissionError("The input area is read-only.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return commit_workspace_candidate(workspace, owner, candidate, outcome)


def write_workspace_file(workspace, owner, relative_path, payload):
    if relative_path.startswith("input/") or relative_path == "input":
        raise PermissionError("The input area is read-only.")
    candidate = prepare_workspace_candidate(workspace)
    target = candidate / relative_path
    try:
        target.resolve().relative_to(candidate.resolve())
    except ValueError:
        raise PermissionError("Workspace paths must remain inside the workspace.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return commit_workspace_candidate(workspace, owner, candidate, "complete")


def read_workspace_file(workspace, relative_path):
    base = workspace_storage_path(workspace)
    target = (base / "committed" / relative_path).resolve()
    try:
        target.relative_to((base / "committed").resolve())
    except ValueError:
        raise PermissionError("Workspace paths must remain inside the workspace.")
    if not target.is_file():
        raise FileNotFoundError(relative_path)
    return target.read_bytes()


def _collision_name(directory, name):
    candidate = directory / name
    if not candidate.exists():
        return name
    path = Path(name)
    index = 2
    while True:
        if path.suffix:
            alternate = f"{path.stem} ({index}){path.suffix}"
        else:
            alternate = f"{path.name} ({index})"
        if not (directory / alternate).exists():
            return alternate
        index += 1


def copy_workspace_input(workspace, owner, name, payload):
    return _stage_workspace_input_payload(workspace, owner, name, payload)


def _stage_workspace_input_payload(workspace, owner, name, payload):
    if workspace.owner_id != owner.pk:
        raise WorkspaceDeletionClosed("Conversation workspace owner mismatch.")
    candidate = prepare_workspace_candidate(workspace)
    input_root = candidate / "input"
    input_root.mkdir(parents=True, exist_ok=True)
    safe_name = Path(name).name
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("The input filename is invalid.")
    resolved_name = _collision_name(input_root, safe_name)
    (input_root / resolved_name).write_bytes(payload)
    commit_workspace_candidate(workspace, owner, candidate, "complete")
    ConversationWorkspaceInput.objects.update_or_create(
        workspace=workspace,
        name=resolved_name,
        defaults={"chat_input": None},
    )
    return resolved_name


def import_authorized_workspace_input(workspace, owner, chat_input):
    if workspace.owner_id != owner.pk or workspace.conversation.owner_id != owner.pk:
        raise WorkspaceDeletionClosed("Conversation workspace owner mismatch.")
    if not isinstance(chat_input, ChatInput) or chat_input.owner_id != owner.pk:
        raise WorkspaceDeletionClosed("The imported input is not owned by this account.")
    if chat_input.message_id is not None:
        if chat_input.message.conversation.owner_id != owner.pk:
            raise WorkspaceDeletionClosed("The imported input is outside an owned conversation.")
    safe_name = Path(chat_input.name).name
    if not safe_name or safe_name in {".", ".."}:
        raise ValueError("The input filename is invalid.")
    return _stage_workspace_input_payload(workspace, owner, safe_name, bytes(chat_input.payload))


def sync_attached_inputs(workspace):
    """Add saved attachments for the conversation; removals do not affect working copies."""
    base = workspace_storage_path(workspace)
    input_root = base / "committed" / "input"
    input_root.mkdir(parents=True, exist_ok=True)
    conversation = workspace.conversation
    attachments = ChatInput.objects.filter(
        owner=workspace.owner,
    ).filter(
        Q(message__conversation=conversation) | Q(conversation=conversation)
    ).exclude(name="")
    active_attachment_ids = set(attachments.values_list("pk", flat=True))
    keep_names = set(
        ConversationWorkspaceInput.objects.filter(
            workspace=workspace,
            chat_input__isnull=True,
        ).values_list("name", flat=True)
    )
    keep_names.update(
        ConversationWorkspaceInput.objects.filter(
            workspace=workspace,
            chat_input_id__in=active_attachment_ids,
        ).values_list("name", flat=True)
    )
    for path in input_root.rglob("*"):
        if path.is_file() and path.name not in keep_names:
            path.unlink(missing_ok=True)
    for link in ConversationWorkspaceInput.objects.filter(
        workspace=workspace,
        chat_input__isnull=False,
    ).exclude(chat_input_id__in=active_attachment_ids):
        (input_root / link.name).unlink(missing_ok=True)
        link.delete()
    for attachment in attachments:
        existing = ConversationWorkspaceInput.objects.filter(
            workspace=workspace,
            chat_input=attachment,
        ).first()
        if existing is not None:
            target = input_root / existing.name
            if not target.exists():
                target.write_bytes(bytes(attachment.payload))
            continue
        safe_name = Path(attachment.name).name
        resolved_name = _collision_name(input_root, safe_name)
        (input_root / resolved_name).write_bytes(bytes(attachment.payload))
        ConversationWorkspaceInput.objects.update_or_create(
            workspace=workspace,
            chat_input=attachment,
            defaults={"name": resolved_name},
        )
