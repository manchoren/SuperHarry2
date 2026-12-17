import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from uuid import uuid4

from superharry.chat_turns import (
    ChatTurnOutcome,
    CoordinatedToolResult,
    SkillInvocationRejection,
    execute_coordinated_turn,
)
from superharry.gateway import GatewayFailure
from superharry.models import ChatSubmission, Conversation, Message, SkillRun, VmSkill


class CoordinatedTurnTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user(username="owner")
        conversation = Conversation.objects.create(owner=owner, title="Turn")
        prompt = conversation.messages.create(
            role=Message.Role.USER,
            content="Hello",
        )
        reply = conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content="",
            complete=False,
            in_progress=True,
        )
        self.submission = ChatSubmission.objects.create(
            owner=owner,
            reply=reply,
            fingerprint="fingerprint",
        )

    def test_pdf_alias_and_operation_contract_rejects_invalid_calls(self):
        from superharry.chat_turns import (
            normalize_document_skill_invocation,
            validate_action_document_skill,
        )

        name, normalized, operation = normalize_document_skill_invocation(
            "read-pdf",
            '{"operation":"read"}',
        )
        self.assertEqual(name, "pdf")
        self.assertEqual(operation, "read")
        self.assertEqual(json.loads(normalized)["operation"], "read")

        with self.assertRaises(SkillInvocationRejection) as conflict:
            normalize_document_skill_invocation(
                "read-pdf",
                '{"operation":"create","text":"wrong"}',
            )
        self.assertEqual(conflict.exception.payload["error_code"], "alias_conflict")
        self.assertEqual(conflict.exception.payload["suggested_skill"], "pdf")
        self.assertEqual(conflict.exception.payload["suggested_operation"], "read")

        with self.assertRaises(SkillInvocationRejection) as missing:
            validate_action_document_skill("pdf", "{}")
        self.assertEqual(missing.exception.payload["error_code"], "missing_operation")

        with self.assertRaises(SkillInvocationRejection) as unknown:
            validate_action_document_skill("pdf", '{"operation":"merge"}')
        self.assertEqual(unknown.exception.payload["error_code"], "unsupported_operation")

        with self.assertRaises(SkillInvocationRejection) as invalid:
            validate_action_document_skill("pdf", '{"operation":"create","filename":"report.txt","text":"ok"}')
        self.assertEqual(invalid.exception.payload["error_code"], "invalid_parameters")

    def test_xlsx_alias_and_operation_contract_rejects_invalid_calls_and_limits(self):
        from types import SimpleNamespace

        from superharry.chat_turns import (
            normalize_document_skill_invocation,
            validate_action_document_skill,
        )

        name, normalized, operation = normalize_document_skill_invocation(
            "read-xlsx",
            '{"operation":"read"}',
        )
        self.assertEqual(name, "xlsx")
        self.assertEqual(operation, "read")
        self.assertEqual(json.loads(normalized)["operation"], "read")

        with self.assertRaises(SkillInvocationRejection) as conflict:
            normalize_document_skill_invocation(
                "read-xlsx",
                '{"operation":"create","sheets":[{"name":"Data","rows":[["Synthetic"]]}]}',
            )
        self.assertEqual(conflict.exception.payload["error_code"], "alias_conflict")
        self.assertEqual(conflict.exception.payload["suggested_skill"], "xlsx")
        self.assertEqual(conflict.exception.payload["suggested_operation"], "read")

        with self.assertRaises(SkillInvocationRejection) as missing:
            validate_action_document_skill("xlsx", "{}", [])
        self.assertEqual(missing.exception.payload["error_code"], "missing_operation")

        with self.assertRaises(SkillInvocationRejection) as no_file:
            validate_action_document_skill("xlsx", '{"operation":"read"}', [])
        self.assertEqual(no_file.exception.payload["error_code"], "no_eligible_file")

        with self.assertRaises(SkillInvocationRejection) as wrong_file:
            validate_action_document_skill(
                "xlsx",
                '{"operation":"read"}',
                [SimpleNamespace(name="notes.docx")],
            )
        self.assertEqual(wrong_file.exception.payload["error_code"], "invalid_parameters")

        valid_read = validate_action_document_skill(
            "xlsx",
            '{"operation":"read"}',
            [SimpleNamespace(name="workbook.xlsx")],
        )
        self.assertEqual(valid_read, "read")

        with self.assertRaises(SkillInvocationRejection) as conversion:
            validate_action_document_skill(
                "xlsx",
                '{"operation":"office-to-pdf"}',
                [SimpleNamespace(name="workbook.xlsx")],
            )
        self.assertEqual(conversion.exception.payload["error_code"], "wrong_skill")
        self.assertEqual(conversion.exception.payload["suggested_skill"], "convert")

        for sheets in (
            [{"name": f"Sheet{i}", "rows": []} for i in range(6)],
            [{"name": "Data", "rows": [["Synthetic"]] * 1001}],
            [{"name": "Data", "rows": [["Synthetic"] * 31]}],
        ):
            with self.subTest(sheets=sheets[:1]):
                with self.assertRaises(SkillInvocationRejection) as limit:
                    validate_action_document_skill(
                        "xlsx",
                        json.dumps({"operation": "create", "sheets": sheets}),
                        [],
                    )
                self.assertEqual(limit.exception.payload["error_code"], "invalid_parameters")

    def test_xlsx_dispatch_validates_aliases_payloads_limits_and_owned_inputs(self):
        from pathlib import Path

        from django.contrib.auth import get_user_model

        from superharry.models import ChatInput, SkillRun
        from superharry.skill_jobs import validate_repository_operation_dispatch

        owner = get_user_model().objects.create_user(username="xlsx-owner")
        other = get_user_model().objects.create_user(username="xlsx-other")
        owned = ChatInput.objects.create(
            owner=owner,
            name="owned.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            payload=b"PK synthetic XLSX",
        )
        foreign = ChatInput.objects.create(
            owner=other,
            name="foreign.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            payload=b"PK foreign XLSX",
        )
        source = Path("superharry/skills/xlsx/main.py").read_text(encoding="utf-8")

        def payload(request, input_files=()):
            return {
                    "operation": "run",
                    "files": {"main.py": source},
                    "entrypoint": "main.py",
                    "input": json.dumps(request),
                    "dependencies": [],
                    "wheels": {},
                    "input_files": list(input_files),
            }

        run = SkillRun.objects.create(
            owner=owner,
            skill_name="xlsx",
            repository_skill=True,
            selected_input_ids=[owned.pk],
            operation="read",
        )
        validate_repository_operation_dispatch(
            run,
            payload({"operation": "read"}, [{"id": owned.pk, "name": "owned.xlsx"}]),
        )

        run.selected_input_ids = [owned.pk]
        run.operation = "read"
        with self.assertRaises(ValueError) as foreign_denied:
            validate_repository_operation_dispatch(
                    run,
                    payload({"operation": "read"}, [{"id": foreign.pk, "name": "foreign.xlsx"}]),
            )
        self.assertIn("owned by or authorized", str(foreign_denied.exception))

        run.operation = "create"
        with self.assertRaises(ValueError) as too_many_sheets:
            validate_repository_operation_dispatch(
                    run,
                    payload({
                        "operation": "create",
                        "filename": "workbook.xlsx",
                        "sheets": [{"name": f"Sheet{i}", "rows": []} for i in range(6)],
                    }),
            )
        self.assertIn("five sheets", str(too_many_sheets.exception))

        alias_run = SkillRun.objects.create(
            owner=owner,
            skill_name="read-xlsx",
            repository_skill=True,
            selected_input_ids=[owned.pk],
            operation="read",
        )
        validate_repository_operation_dispatch(
            alias_run,
            {
                    "operation": "run",
                    "files": {"main.py": "historical executable"},
                    "entrypoint": "main.py",
                    "input": json.dumps({"operation": "read"}),
                    "dependencies": [],
                    "wheels": {},
                    "input_files": [{"id": owned.pk, "name": "owned.xlsx"}],
            },
        )
        with self.assertRaises(ValueError) as alias_conflict:
            validate_repository_operation_dispatch(
                    alias_run,
                    payload({"operation": "create", "filename": "wrong.xlsx", "sheets": [{"name": "Data", "rows": []}]}),
            )
        self.assertIn("hidden alias fixes operation read", str(alias_conflict.exception))

    def test_xlsx_operation_guidance_is_declared_and_bounded(self):
        from superharry.text_skills import load_skill_operation_guidance

        read_guidance = load_skill_operation_guidance("xlsx", "read")
        self.assertEqual(read_guidance["skill"], "xlsx")
        self.assertEqual(read_guidance["operation"], "read")
        self.assertIn("5 sheets", read_guidance["guidance"])
        self.assertIn("1,000 rows", read_guidance["guidance"])
        self.assertIn("30 columns", read_guidance["guidance"])

        create_guidance = load_skill_operation_guidance("xlsx", "create")
        self.assertEqual(create_guidance["operation"], "create")
        self.assertIn("stored formulas", create_guidance["guidance"].lower())


    def test_turn_streams_events_in_order_and_persists_completion(self):
        calls = []

        def gateway(messages, **kwargs):
            calls.append((messages, kwargs))
            kwargs["on_submit"]()
            yield "Hello"
            yield {"reasoning": "Checking"}
            yield " world"

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Hello"}],
            gateway=gateway,
        ))

        self.submission.refresh_from_db()
        self.submission.reply.refresh_from_db()
        self.assertIsNone(events[0])
        self.assertIn({"text": "Hello"}, events)
        self.assertIn({"reasoning": "Checking"}, events)
        self.assertIn({"text": " world"}, events)
        self.assertIn(
            {"activity": {"kind": "reasoning", "label": "Reasoning", "state": "running", "segments": ["Checking"]}},
            events,
        )
        self.assertEqual(events[-1], ChatTurnOutcome("complete"))
        self.assertEqual(self.submission.reply.content, "Hello world")
        self.assertTrue(self.submission.reply.complete)
        self.assertFalse(self.submission.active)
        self.assertIsNotNone(self.submission.submitted_day)
        self.assertEqual(len(calls), 1)

    def test_early_close_preserves_partial_reply_and_releases_submission(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield "Partial"
            yield " discarded"

        execution = execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Hello"}],
            gateway=gateway,
        )
        next(execution)
        self.assertEqual(next(execution), {"text": "Partial"})
        execution.close()

        self.submission.refresh_from_db()
        self.submission.reply.refresh_from_db()
        self.assertEqual(self.submission.reply.content, "Partial")
        self.assertFalse(self.submission.reply.complete)
        self.assertFalse(self.submission.reply.in_progress)
        self.assertFalse(self.submission.active)

    def test_queued_tool_activity_keeps_owner_scoped_run_link(self):
        identifier = uuid4()

        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": "{}",
                }
            }

        def tool_handler(call):
            from superharry.models import SkillRun
            SkillRun.objects.create(
                owner=self.submission.owner,
                reply=self.submission.reply,
                skill_name="demo",
                repository_skill=True,
                job_id=identifier,
            )
            return CoordinatedToolResult(
                "continue",
                f"Skill run queued. View its result at /skill-runs/{identifier}/.",
            )

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Queue it"}],
            gateway=gateway,
            tool_handler=tool_handler,
        ))

        activity_events = [
            event["activity"] for event in events
            if isinstance(event, dict) and "activity" in event
        ]
        self.assertEqual(
            [(row["state"], row.get("url")) for row in activity_events],
            [
                ("running", None),
                ("queued", f"/skill-runs/{identifier}/"),
            ],
        )
        run_status_events = [
            event["run_status"] for event in events
            if isinstance(event, dict) and "run_status" in event
        ]
        self.assertEqual(
            [(row["job_id"], row["status"], row["skill_name"]) for row in run_status_events],
            [(str(identifier), "queued", "demo")],
        )
        self.submission.reply.refresh_from_db()
        tool_rows = [
            row for row in self.submission.reply.activity
            if row.get("kind") == "tool"
        ]
        self.assertEqual(
            tool_rows,
            [{
                "kind": "tool",
                "label": "Run skill",
                "name": "invoke_skill",
                "state": "queued",
                "url": f"/skill-runs/{identifier}/",
            }],
        )

    def test_cancelled_tool_state_is_persistent_and_not_failed(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": '{"name":"demo","input":"public task"}',
                }
            }

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Cancel it"}],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult("cancelled", '{"status":"cancelled"}'),
        ))

        completed = next(
            event["activity"] for event in events
            if isinstance(event, dict)
            and isinstance(event.get("activity"), dict)
            and event["activity"].get("state") == "cancelled"
        )
        self.assertEqual(completed["name"], "invoke_skill")
        self.assertEqual(completed["outcome"], "Cancelled")

    def test_queued_tool_link_requires_owned_run(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": "{}",
                }
            }

        other_owner = get_user_model().objects.create_user(username="other-owner")
        identifier = uuid4()
        from superharry.models import SkillRun
        SkillRun.objects.create(
            owner=other_owner,
            reply=self.submission.reply,
            skill_name="demo",
            repository_skill=True,
            job_id=identifier,
        )

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Queue it"}],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult(
                "continue",
                f"Waiting. /skill-runs/{identifier}/",
            ),
        ))

        completed = next(
            event["activity"] for event in events
            if isinstance(event, dict)
            and isinstance(event.get("activity"), dict)
            and event["activity"].get("state") == "queued"
        )
        self.assertNotIn("url", completed)

    def test_workspace_tool_dispatch_persists_approved_details_and_outcome(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "execute_workspace_command",
                    "arguments": '{"command":"printf ok","timeout":30,"secret":"do-not-persist"}',
                }
            }

        def tool_handler(call):
            return CoordinatedToolResult(
                "continue",
                "Workspace command completed.",
                operation="printf ok",
                parameters={"command": "printf ok", "timeout": 30},
                outcome="Completed successfully",
                exit_code=0,
                result_url="/workspace/results/example/",
            )

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Run printf"}],
            gateway=gateway,
            tool_handler=tool_handler,
        ))

        activity_events = [
            event["activity"] for event in events
            if isinstance(event, dict) and "activity" in event
        ]
        self.assertEqual(
            [(row["label"], row["state"]) for row in activity_events],
            [("Execute workspace command", "running"), ("Execute workspace command", "complete")],
        )
        running, completed = activity_events
        self.assertEqual(running["name"], "execute_workspace_command")
        self.assertEqual(running["operation"], "printf ok")
        self.assertEqual(running["parameters"], {"command": "printf ok", "timeout": 30})
        self.assertEqual(completed["operation"], "printf ok")
        self.assertEqual(completed["outcome"], "Completed successfully")
        self.assertEqual(completed["exit_code"], 0)
        self.assertEqual(completed["url"], "/workspace/results/example/")

        self.submission.reply.refresh_from_db()
        serialized = str(self.submission.reply.activity)
        self.assertNotIn("do-not-persist", serialized)
        self.assertNotIn("secret", serialized)

    def test_external_result_link_and_sensitive_nested_parameters_are_not_persisted(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "create_skill",
                    "arguments": '{"name":"safe-name","purpose":"Safe purpose","dependencies":["password=secret"],"instructions":"Use --token secret","files":{"main.py":"print(1)"}}',
                }
            }

        def tool_handler(call):
            return CoordinatedToolResult(
                "continue",
                "Completed.",
                parameters={
                    "name": "safe-name",
                    "purpose": "Safe purpose",
                    "dependencies": ["password=<redacted>", "safe"],
                    "instructions": "Use <redacted>",
                    "files": {"main.py": "print(1)"},
                },
                result_url="https://evil.example/result",
            )

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Create it"}],
            gateway=gateway,
            tool_handler=tool_handler,
        ))

        completed = next(
            event["activity"] for event in events
            if isinstance(event, dict)
            and isinstance(event.get("activity"), dict)
            and event["activity"].get("state") == "complete"
        )
        self.assertNotIn("url", completed)
        self.assertNotIn("secret", str(completed))
        self.assertEqual(completed["name"], "create_skill")

    def test_structured_failed_workspace_result_is_not_rendered_complete(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "execute_workspace_command",
                    "arguments": '{"command":"curl -u user:password https://example.com","timeout":30}',
                }
            }

        def tool_handler(call):
            return CoordinatedToolResult(
                "continue",
                '{"status":"failed","reason":"worker_error","exit_status":7}',
            )

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Run the command"}],
            gateway=gateway,
            tool_handler=tool_handler,
        ))

        activity_events = [
            event["activity"] for event in events
            if isinstance(event, dict) and "activity" in event
        ]
        completed = activity_events[-1]
        self.assertEqual(completed["state"], "failed")
        self.assertEqual(completed["exit_code"], 7)
        serialized = str(self.submission.reply.activity)
        self.assertNotIn("password", serialized)
        self.assertNotIn("user:", serialized)

    def test_invoke_skill_dispatch_persists_only_approved_sanitized_parameters(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": '{"name":"csv-summary","input":"Summarize sales.csv","action_request":"Attach the report","input_ids":[7],"secret":"do-not-persist"}',
                }
            }

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Summarize the file"}],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult("continue", "Completed."),
        ))

        running = next(
            event["activity"] for event in events
            if isinstance(event, dict)
            and isinstance(event.get("activity"), dict)
            and event["activity"].get("state") == "running"
        )
        self.assertEqual(running["operation"], "csv-summary: Summarize sales.csv")
        self.assertEqual(running["parameters"], {
            "name": "csv-summary",
            "input": "Summarize sales.csv",
            "action_request": "Attach the report",
            "input_ids": [7],
        })
        serialized = str(self.submission.reply.activity)
        self.assertNotIn("do-not-persist", serialized)
        self.assertNotIn("secret", serialized)

    def test_early_close_marks_running_tool_activity_interrupted(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": "{}",
                }
            }

        execution = execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Run it"}],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult("continue", "unreachable"),
        )
        next(execution)
        running = next(execution)
        self.assertEqual(
            running,
            {"activity": {"kind": "tool", "label": "Run skill", "state": "running", "name": "invoke_skill"}},
        )
        execution.close()

        self.submission.reply.refresh_from_db()
        self.assertEqual(
            self.submission.reply.activity,
            [{"kind": "tool", "label": "Run skill", "state": "interrupted", "name": "invoke_skill"}],
        )

    def test_early_close_tolerates_conversation_deletion(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield "Partial"

        execution = execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[],
            gateway=gateway,
        )
        next(execution)
        self.submission.reply.conversation.delete()

        execution.close()

    def test_repeated_reply_run_cancellation_does_not_raise_lifecycle_generation(self):
        run = SkillRun.objects.create(
            owner=self.submission.owner,
            reply=self.submission.reply,
            skill_name="demo",
            lifecycle="cancelled",
            lifecycle_generation=3,
        )
        from superharry.skill_lifecycle import cancel_reply_runs

        cancel_reply_runs(self.submission.reply)
        cancel_reply_runs(self.submission.reply)

        run.refresh_from_db()
        self.assertEqual(run.lifecycle_generation, 3)

    def test_cancellation_before_tool_dispatch_prevents_handler_and_reports_cancelled(self):
        called = False

        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": '{"name":"demo","input":"must not run"}',
                }
            }

        def tool_handler(call):
            nonlocal called
            called = True
            return CoordinatedToolResult("continue", "unexpected")

        execution = execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[{"role": "user", "content": "Cancel before tool"}],
            gateway=gateway,
            tool_handler=tool_handler,
        )
        next(execution)
        self.submission.cancel_requested_at = timezone.now()
        self.submission.save(update_fields=("cancel_requested_at",))

        outcomes = list(execution)
        self.assertFalse(called)
        self.assertIn(ChatTurnOutcome("cancelled"), outcomes)
        self.submission.refresh_from_db()
        self.assertIsNotNone(self.submission.cancellation_confirmed_at)

    def test_cancellation_is_an_observable_final_outcome(self):
        execution = execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[],
            gateway=lambda messages, **kwargs: iter(()),
        )
        next(execution)
        self.submission.cancel_requested_at = timezone.now()
        self.submission.save(update_fields=("cancel_requested_at",))

        self.assertEqual(list(execution), [ChatTurnOutcome("cancelled")])
        self.submission.refresh_from_db()
        self.assertIsNotNone(self.submission.cancellation_confirmed_at)

    def test_adapter_failures_keep_their_distinct_outcomes(self):
        cases = [
            (GatewayFailure("The free route has exhausted its quota."), "quota"),
            (GatewayFailure("The free route is currently unavailable."), "unavailable"),
            (TimeoutError(), "timeout"),
            (ValueError("malformed"), "failed"),
            (OSError("closed"), "incomplete"),
        ]

        for error, expected in cases:
            with self.subTest(expected=expected):
                self.submission.active = True
                self.submission.cancel_requested_at = None
                self.submission.cancellation_confirmed_at = None
                self.submission.reply.complete = False
                self.submission.reply.in_progress = True
                self.submission.reply.save(update_fields=("complete", "in_progress"))
                self.submission.save(
                    update_fields=(
                        "active",
                        "cancel_requested_at",
                        "cancellation_confirmed_at",
                    )
                )

                def gateway(messages, **kwargs):
                    raise error
                    yield

                events = list(execute_coordinated_turn(
                    self.submission,
                    route_id="test/model",
                    max_response_characters=200,
                    messages=[],
                    gateway=gateway,
                ))
                self.assertEqual(events[-1].status, expected)

    def test_tool_waiting_state_is_persisted_without_completing_reply(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "request_user_input",
                    "arguments": '{"question":"Choose"}',
                }
            }

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult(
                "needs_user_input",
                "Choose one.",
            ),
        ))

        self.assertIn(
            {"text": "Choose one.", "needs_user_input": True},
            events,
        )
        self.assertEqual(events[-1], ChatTurnOutcome("needs_user_input"))
        self.submission.reply.refresh_from_db()
        self.assertFalse(self.submission.reply.complete)

    def test_reasoning_tool_text_boundaries_are_persisted_in_chronological_order(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {"reasoning": "First private phase"}
            yield {
                "tool_call": {
                    "name": "discover_skills",
                    "arguments": "{}",
                }
            }
            yield "Visible answer"
            yield {"reasoning": "Second private phase"}
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": "{}",
                }
            }

        with mock.patch("superharry.chat_turns.time.monotonic", side_effect=[100.0, 101.25, 102.0, 103.5]):
            events = list(execute_coordinated_turn(
                self.submission,
                route_id="test/model",
                max_response_characters=200,
                messages=[],
                gateway=gateway,
                tool_handler=lambda call: CoordinatedToolResult(
                    "continue" if call["name"] == "discover_skills" else "failed",
                    "Search complete" if call["name"] == "discover_skills" else "Could not run",
                ),
            ))

        activity_events = [
            event["activity"] for event in events
            if isinstance(event, dict) and "activity" in event
        ]
        reasoning_running = [row for row in activity_events if row.get("kind") == "reasoning" and row["state"] == "running"]
        reasoning_complete = [row for row in activity_events if row.get("kind") == "reasoning" and row["state"] == "complete"]
        self.assertEqual(len(reasoning_running), 2)
        self.assertEqual([row["duration_ms"] for row in reasoning_complete], [1250, 1500])

        self.submission.reply.refresh_from_db()
        self.assertEqual(
            [(row["kind"], row.get("state")) for row in self.submission.reply.activity],
            [
                ("reasoning", "complete"),
                ("tool", "complete"),
                ("text", None),
                ("reasoning", "complete"),
                ("tool", "failed"),
                ("text", None),
            ],
        )
        reasoning_segments = [
            row["segments"]
            for row in self.submission.reply.activity
            if row["kind"] == "reasoning"
        ]
        self.assertEqual(reasoning_segments, [
            ["First private phase"],
            ["Second private phase"],
        ])

    def test_incomplete_reasoning_segment_is_restored_with_interrupted_state(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {"reasoning": "Partial private reasoning"}
            raise GatewayFailure("stream closed")

        with mock.patch("superharry.chat_turns.time.monotonic", side_effect=[100.0, 101.25]):
            events = list(execute_coordinated_turn(
                self.submission,
                route_id="test/model",
                max_response_characters=200,
                messages=[],
                gateway=gateway,
            ))

        self.submission.reply.refresh_from_db()
        reasoning_rows = [
            row for row in self.submission.reply.activity
            if row["kind"] == "reasoning"
        ]
        self.assertEqual(len(reasoning_rows), 1)
        self.assertEqual(reasoning_rows[0]["state"], "interrupted")
        self.assertEqual(reasoning_rows[0]["segments"], ["Partial private reasoning"])

    def test_reasoning_only_success_closes_the_phase_with_duration(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {"reasoning": "Private reasoning only"}

        with mock.patch("superharry.chat_turns.time.monotonic", side_effect=[100.0, 101.25]):
            list(execute_coordinated_turn(
                self.submission,
                route_id="test/model",
                max_response_characters=200,
                messages=[],
                gateway=gateway,
            ))

        self.submission.reply.refresh_from_db()
        reasoning_rows = [
            row for row in self.submission.reply.activity
            if row["kind"] == "reasoning"
        ]
        self.assertEqual(len(reasoning_rows), 1)
        self.assertEqual(reasoning_rows[0]["state"], "complete")
        self.assertEqual(reasoning_rows[0]["duration_ms"], 1250)
        self.assertEqual(reasoning_rows[0]["segments"], ["Private reasoning only"])

    def test_consecutive_tool_outcomes_are_sanitized_and_persisted_in_order(self):
        def gateway(messages, **kwargs):
            kwargs["on_submit"]()
            yield {
                "tool_call": {
                    "name": "discover_skills",
                    "arguments": '{"secret":"raw arguments"}',
                }
            }
            yield {
                "tool_call": {
                    "name": "invoke_skill",
                    "arguments": '{"private":"raw output"}',
                }
            }

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[],
            gateway=gateway,
            tool_handler=lambda call: CoordinatedToolResult(
                "failed" if call["name"] == "invoke_skill" else "continue",
                "raw exception text" if call["name"] == "invoke_skill" else "raw output",
            ),
        ))

        activity_events = [event["activity"] for event in events if isinstance(event, dict) and "activity" in event]
        self.assertEqual(
            [(row["label"], row["state"]) for row in activity_events],
            [
                ("Discover skills", "running"),
                ("Discover skills", "complete"),
                ("Run skill", "running"),
                ("Run skill", "failed"),
            ],
        )
        self.submission.reply.refresh_from_db()
        self.assertEqual(
            [
                (row["kind"], row["label"], row["state"])
                for row in self.submission.reply.activity
                if row["kind"] == "tool"
            ],
            [
                ("tool", "Discover skills", "complete"),
                ("tool", "Run skill", "failed"),
            ],
        )
        serialized = str(self.submission.reply.activity)
        self.assertNotIn("raw arguments", serialized)
        self.assertNotIn("raw input", serialized)
        self.assertNotIn("raw output", serialized)
        self.assertNotIn("raw exception", serialized)
        self.assertEqual(events[-1], ChatTurnOutcome("failed"))
        self.submission.reply.refresh_from_db()
        self.assertFalse(self.submission.reply.complete)

    def test_unprepared_local_skill_never_reaches_the_gateway(self):
        skill = VmSkill.objects.create(
            owner=self.submission.owner,
            name="report",
            purpose="Report",
            instructions="Draft",
            files={"main.py": "print('ok')"},
        )
        called = False

        def gateway(messages, **kwargs):
            nonlocal called
            called = True
            yield "unexpected"

        events = list(execute_coordinated_turn(
            self.submission,
            route_id="test/model",
            max_response_characters=200,
            messages=[],
            gateway=gateway,
            required_local_skill=skill,
        ))

        self.assertFalse(called)
        self.assertEqual(
            events[-1],
            ChatTurnOutcome(
                "unavailable",
                "The selected local skill is not prepared.",
            ),
        )
