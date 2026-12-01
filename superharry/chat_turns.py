"""Coordination for one admitted chat turn."""

from contextlib import closing, nullcontext
from dataclasses import dataclass
from http.client import HTTPException

from django.db import OperationalError, transaction
from django.utils import timezone

from .gateway import GatewayFailure
from .models import ChatSubmission, Message
from .skill_lifecycle import preparation_status


@dataclass(frozen=True)
class ChatTurnOutcome:
    status: str
    error: str = ""


@dataclass(frozen=True)
class CoordinatedToolResult:
    status: str
    text: str = ""
    error: str = ""


def execute_coordinated_message(
    submission,
    route_id,
    max_response_characters,
    skill,
    *,
    reasoning_effort="none",
    scheduled=False,
    inputs=None,
    selected_skill=None,
    skill_mentions=None,
):
    from .chat import ChatOutcome, execute_message

    with closing(
        execute_message(
            submission,
            route_id,
            max_response_characters,
            skill,
            reasoning_effort=reasoning_effort,
            scheduled=scheduled,
            inputs=inputs,
            selected_skill=selected_skill,
            skill_mentions=skill_mentions,
        )
    ) as execution:
        for event in execution:
            if isinstance(event, ChatOutcome):
                yield ChatTurnOutcome(event.status, event.error)
            else:
                yield event


def _submission_can_continue(submission):
    return ChatSubmission.objects.filter(
        pk=submission.pk,
        owner__is_active=True,
        cancel_requested_at__isnull=True,
    ).exists()


def _cancellation_check(submission):
    try:
        return _submission_can_continue(submission)
    except OperationalError:
        return True


def _gateway_outcome(failure):
    text = str(failure)
    lowered = text.casefold()
    if "quota" in lowered or "rate limit" in lowered:
        return "quota", text
    if "unavailable" in lowered or "not configured" in lowered:
        return "unavailable", text
    return "failed", text


def execute_coordinated_turn(
    submission,
    *,
    route_id,
    max_response_characters,
    messages,
    gateway=None,
    reasoning_effort="none",
    tools=None,
    tool_handler=None,
    required_local_skill=None,
):
    if gateway is None:
        from .chat import stream_reply

        gateway = stream_reply

    reply = submission.reply
    complete = False
    outcome = ChatTurnOutcome("incomplete", "The model reply was interrupted.")
    cancelled = False
    upstream = None

    try:
        yield
        can_run = True
        if not _submission_can_continue(submission):
            cancelled = True
            outcome = ChatTurnOutcome("cancelled")
            can_run = False
        if can_run and (
            required_local_skill is not None
            and preparation_status(required_local_skill) != "Prepared"
        ):
            outcome = ChatTurnOutcome(
                "unavailable",
                "The selected local skill is not prepared.",
            )
            can_run = False
        if can_run:
            from .chat import _STREAM_CANCELLATION_CHECK

            cancellation_token = _STREAM_CANCELLATION_CHECK.set(
                lambda: _cancellation_check(submission)
            )
            try:
                upstream = gateway(
                    messages,
                    route_id=route_id,
                    reasoning_effort=reasoning_effort,
                    on_submit=submission.mark_submitted,
                    tools=tools,
                )
            finally:
                _STREAM_CANCELLATION_CHECK.reset(cancellation_token)
            stream_context = (
                closing(upstream)
                if hasattr(upstream, "close")
                else nullcontext(upstream)
            )
            with stream_context:
                for event in upstream:
                    if not _cancellation_check(submission):
                        cancelled = True
                        outcome = ChatTurnOutcome("cancelled")
                        break
                    if isinstance(event, str):
                        remaining = max_response_characters - len(reply.content)
                        text = event[:remaining]
                        if text:
                            reply.content += text
                            reply.save(update_fields=("content",))
                            yield {"text": text}
                        if len(reply.content) >= max_response_characters:
                            complete = True
                            break
                        continue
                    if not isinstance(event, dict):
                        raise ValueError("The model stream returned an invalid event.")
                    if "effective_model" in event:
                        effective = event.get("effective_model")
                        if (
                            reply.conversation.preferred_model == "auto"
                            and isinstance(effective, str)
                            and effective
                        ):
                            yield {"model_event": f"Auto used {effective}"}
                        elif reply.conversation.preferred_model == "auto":
                            yield {"model_event": "Auto model is unknown"}
                        continue
                    if "reasoning" in event:
                        reasoning = event.get("reasoning")
                        if not isinstance(reasoning, str):
                            raise ValueError(
                                "The model stream returned invalid reasoning."
                            )
                        if reasoning:
                            yield {"reasoning": reasoning}
                        continue
                    if "tool_call" in event:
                        if tool_handler is None:
                            raise ValueError("The requested tool is unavailable.")
                        tool_result = tool_handler(event["tool_call"])
                        if not isinstance(tool_result, CoordinatedToolResult):
                            raise ValueError("The tool returned an invalid outcome.")
                        if tool_result.text:
                            remaining = max_response_characters - len(reply.content)
                            text = tool_result.text[:remaining]
                            reply.content += text
                            reply.save(update_fields=("content",))
                            output = {"text": text}
                            if tool_result.status == "needs_user_input":
                                output["needs_user_input"] = True
                            yield output
                        if tool_result.status != "continue":
                            outcome = ChatTurnOutcome(
                                tool_result.status,
                                tool_result.error,
                            )
                            break
                        continue
                    raise ValueError("The model stream returned an unknown event.")
                else:
                    complete = True
            if complete and not cancelled:
                outcome = ChatTurnOutcome("complete")
    except GatewayFailure as failure:
        status, error = _gateway_outcome(failure)
        outcome = ChatTurnOutcome(status, error)
    except TimeoutError:
        outcome = ChatTurnOutcome("timeout", "The model reply timed out.")
    except (OSError, HTTPException):
        outcome = ChatTurnOutcome("incomplete", "The model reply was interrupted.")
    except ValueError:
        outcome = ChatTurnOutcome("failed", "The model stream returned invalid data.")
    finally:
        with transaction.atomic():
            if not _submission_can_continue(submission):
                cancelled = True
                complete = False
                outcome = ChatTurnOutcome("cancelled")
            persisted_reply = Message.objects.select_for_update().filter(
                pk=reply.pk
            ).first()
            if persisted_reply is not None:
                persisted_reply.complete = complete and not cancelled
                persisted_reply.in_progress = False
                persisted_reply.completed_at = (
                    timezone.now() if persisted_reply.complete else None
                )
                persisted_reply.save(
                    update_fields=("complete", "in_progress", "completed_at")
                )
            persisted_submission = (
                ChatSubmission.objects.select_for_update()
                .filter(pk=submission.pk)
                .first()
            )
            if persisted_submission is not None:
                persisted_submission.active = False
                fields = ["active"]
                if (
                    persisted_submission.cancel_requested_at
                    and not persisted_submission.cancellation_confirmed_at
                ):
                    persisted_submission.cancellation_confirmed_at = timezone.now()
                    fields.append("cancellation_confirmed_at")
                persisted_submission.save(update_fields=fields)
    yield outcome
