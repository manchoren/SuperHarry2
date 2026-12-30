import json
import base64
import os
import re
import unittest
from collections import deque
from datetime import datetime, time, timezone
from io import StringIO
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from tempfile import TemporaryDirectory
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.core.management import call_command
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, SimpleTestCase, TestCase, TransactionTestCase
from superharry.soul import guidance


class ContextUsageTests(SimpleTestCase):
    def test_new_chat_has_zero_context_usage_even_with_a_response_reservation(self):
        from superharry.compaction import context_state
        from superharry.models import ChatLimits

        route = "test/model"
        state = context_state(
            None, route, route, {route: {"context_length": 8192}},
            ChatLimits(response_reservation_tokens=2048),
        )

        self.assertEqual(state["context_used_percent"], 0)
        self.assertEqual(state["response_reservation_tokens"], 2048)


class TitleWorkerTests(TransactionTestCase):
    def test_background_title_reaches_sidebar(self):
        from threading import Event
        from superharry import conversation_titles
        from superharry.models import Conversation, Message

        owner = get_user_model().objects.create_user(username="title-owner")
        self.client.force_login(owner)
        conversation = Conversation.objects.create(owner=owner, title="Trip ideas")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Trip ideas")
        reply = conversation.messages.create(role=Message.Role.ASSISTANT, prompt=prompt, content="OK")
        started, release = Event(), Event()

        def delayed_title(*args, **kwargs):
            started.set()
            if not release.wait(5):
                return []
            return ["Travel plans"]

        with patch.object(conversation_titles, "stream_reply", delayed_title):
            future = conversation_titles.generate_first_title(reply, "test/model")
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(future.done())
                self.assertEqual(self.client.get("/chat/status/").json()["conversations"][0]["title"], "Trip ideas")
            finally:
                release.set()
                future.result(timeout=5)
        self.assertEqual(self.client.get("/chat/status/").json()["conversations"][0]["title"], "Travel plans")


def run_title_inline(worker, *args):
    from superharry.conversation_titles import _request_title

    _request_title(*args)


class ChatTests(TestCase):
    def test_partial_assistant_response_has_independent_rendered_raw_and_copy_controls(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Original Markdown")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Show source")
        source = "  # Héllo  \n\nLiteral <tag>  \n\nTrailing\ttext\n"
        retry_source = "Retry\n\n**Exact** <b>markdown</b>\n"
        interrupted = conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content=source,
            complete=False,
            in_progress=False,
        )
        retried = conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content=retry_source,
            complete=True,
            in_progress=False,
        )

        page = self.client.get(f"/chat/{conversation.pk}/")
        html = page.content.decode()

        self.assertIn('class="assistant-response-controls"', html)
        self.assertIn('data-view="rendered"', html)
        self.assertIn('data-view-action="raw"', html)
        self.assertIn('data-copy-response', html)
        self.assertIn("Héllo", html)
        self.assertIn("&lt;tag&gt;", html)
        self.assertIn("Trailing", html)
        self.assertIn("Retry", html)

    def test_clock_skill_returns_live_time_in_configured_zone(self):
        from datetime import datetime
        from superharry.chat import available_chat_skills
        from superharry.text_skills import text_skill

        self.assertIn("clock", {item["name"] for item in available_chat_skills()})
        with self.settings(TIME_ZONE="America/New_York"), patch("django.utils.timezone.now", side_effect=[
            datetime.fromisoformat("2026-07-01T02:30:00+00:00"),
            datetime.fromisoformat("2026-12-01T02:30:00+00:00"),
        ]):
            self.assertIn("2026-06-30T22:30:00-04:00 (America/New_York)", text_skill("/clock")[0])
            self.assertIn("2026-11-30T21:30:00-05:00 (America/New_York)", text_skill("/clock now")[0])

    def test_clock_invocation_preserves_the_original_question(self):
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "clock", "function": {
            "name": "invoke_skill", "arguments": json.dumps({"name": "clock", "input": "now"}),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        question = "What time will it be in two hours?"
        with self.settings(TIME_ZONE="Asia/Kathmandu"):
            response = self.client.post("/chat/send/", {"message": question})
            b"".join(response.streaming_content)
        messages = self.requests[1][2]["messages"]
        self.assertTrue(any(question in m["content"] for m in messages if m["role"] == "user"))
        self.assertTrue(any("+05:45 (Asia/Kathmandu)" in m["content"] for m in messages if m["role"] == "tool"))

    def test_title_runs_after_reply_and_retries_timeout(self):
        from superharry.models import Conversation

        with patch("superharry.conversation_titles._executor.submit") as submit:
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post("/chat/send/", {"message": "Trip ideas"})
                b"".join(response.streaming_content)
            self.assertEqual(len(self.requests), 1)
            submit.assert_called_once()
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.title, "Trip ideas")
        _, *args = submit.call_args.args
        from superharry.conversation_titles import _request_title
        with patch("superharry.conversation_titles.stream_reply",
                   side_effect=[TimeoutError(), ["Travel plans"]]) as stream:
            _request_title(*args)
        self.assertEqual(stream.call_count, 2)
        self.assertEqual(stream.call_args.kwargs["total_timeout"], 120)
        conversation.refresh_from_db()
        self.assertEqual(conversation.title, "Travel plans")

    @patch("superharry.conversation_titles._executor.submit", side_effect=run_title_inline)
    def test_precreated_telegram_conversation_gets_english_title(self, submit):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(
            owner=self.user, title="Telegram conversation", telegram_managed=True,
        )
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Trip ideas"})
            b"".join(response.streaming_content)
        conversation.refresh_from_db()
        self.assertIn("English", self.requests[-1][2]["messages"][0]["content"])
        self.assertEqual(conversation.title, "Hello there")

    @patch("superharry.conversation_titles._executor.submit", side_effect=run_title_inline)
    def test_title_timeout_preserves_saved_answer_and_fallback(self, submit):
        from superharry.models import Conversation

        with patch("superharry.conversation_titles.stream_reply", side_effect=TimeoutError):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post("/chat/send/", {"message": "Trip ideas"})
                b"".join(response.streaming_content)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.title, "Trip ideas")
        self.assertEqual(conversation.messages.order_by("pk").last().content, "Hello there")

    @patch("superharry.conversation_titles._executor.submit", side_effect=run_title_inline)
    def test_first_title_uses_chat_route_and_profile_language_once(self, submit):
        from superharry.models import Conversation, UserProfile

        UserProfile.objects.update_or_create(user=self.user, defaults={"interface_language": "es-419"})
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post("/chat/send/", {"message": "Plan\nmy trip", "model": "test/alternate"})
            self.assertEqual(response["X-Conversation-Title"], "Plan my trip")
            b"".join(response.streaming_content)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.title, "Hello there")
        self.assertEqual(len(self.requests), 2)
        payload = self.requests[1][2]
        self.assertEqual(payload["model"], "test/alternate")
        self.assertIn("Spanish", payload["messages"][0]["content"])
        self.assertEqual(payload["messages"][1:], [{"role": "user", "content": "Plan\nmy trip"}])
        self.assertNotIn("tools", payload)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "More"})
            b"".join(response.streaming_content)
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(conversation.messages.count(), 4)

    def test_new_chat_keeps_send_when_another_conversation_can_be_cancelled(self):
        from superharry.models import ChatSubmission, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Cancellable")
        reply = conversation.messages.create(
            role=Message.Role.ASSISTANT, content="Partial", complete=False, in_progress=True,
        )
        submission = ChatSubmission.objects.create(
            owner=self.user, reply=reply, fingerprint="cancellable",
        )

        active_chat = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(
            active_chat,
            f'<button class="sh-button sh-button-primary sh-send sh-cancel-attempt" '
            f'type="button" data-cancel-url="/chat/submissions/{submission.key}/cancel/">Cancel</button>',
            html=True,
        )
        self.assertContains(
            self.client.get("/"),
            '<button class="sh-button sh-button-primary sh-send" type="submit">Send</button>',
            html=True,
            msg_prefix="A separate active conversation should leave the new composer ready to send",
        )

    def test_owner_can_request_and_repeat_chat_attempt_cancellation(self):
        from superharry.models import ChatSubmission, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Cancellable")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Keep working")
        reply = conversation.messages.create(
            prompt=prompt,
            role=Message.Role.ASSISTANT,
            content="Partial",
            complete=False,
            in_progress=True,
        )
        submission = ChatSubmission.objects.create(
            owner=self.user,
            reply=reply,
            fingerprint="cancellable",
            active=True,
        )

        cancel_url = f"/chat/submissions/{submission.key}/cancel/"
        first = self.client.post(cancel_url)
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "cancelling")

        repeated = self.client.post(cancel_url)
        self.assertEqual(repeated.status_code, 200)
        self.assertEqual(repeated.json()["status"], "cancelling")

        submission.refresh_from_db()
        self.assertIsNotNone(submission.cancel_requested_at)
        self.assertTrue(submission.active)
        self.assertTrue(reply.in_progress)

        foreign = Client()
        foreign.force_login(get_user_model().objects.create_user(username="cancellation-other"))
        denied = foreign.post(cancel_url)
        self.assertEqual(denied.status_code, 404)

    def test_cancel_endpoint_resolves_a_completion_race_to_the_actual_terminal_outcome(self):
        from superharry.models import ChatSubmission, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Completed race")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Finish")
        reply = conversation.messages.create(
            prompt=prompt,
            role=Message.Role.ASSISTANT,
            content="Completed answer",
            complete=False,
            in_progress=True,
        )
        submission = ChatSubmission.objects.create(
            owner=self.user,
            reply=reply,
            fingerprint="completed-race",
            active=True,
        )
        response = self.client.post(f"/chat/submissions/{submission.key}/cancel/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "cancelling")
        reply.complete = True
        reply.in_progress = False
        reply.save(update_fields=("complete", "in_progress"))
        status = self.client.get(f"/chat/submissions/{submission.key}/cancel/")
        self.assertEqual(status.status_code, 200)
        self.assertEqual(status.json()["status"], "complete")
        submission.refresh_from_db()
        self.assertIsNotNone(submission.cancel_requested_at)
        self.assertFalse(submission.active)

    def test_failed_pdf_run_cannot_trigger_a_false_success_followup(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(owner=self.user, title="Failed PDF")
        request = {"name": "pdf", "input": json.dumps({
            "operation": "create", "filename": "hola_mundo.pdf", "text": "hola mundo",
        })}
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "pdf", "function": {
            "name": "invoke_skill", "arguments": json.dumps(request),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Created successfully"}}]}\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
            "superharry.skill_lifecycle.execution_outcome",
            return_value={"status": "failed", "reason": "invalid_request"},
        ):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Create a PDF with hola mundo"})
            events = [json.loads(chunk) for chunk in response.streaming_content]
        self.assertTrue(any("skill_failure" in event for event in events), events)
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn("Created successfully", conversation.messages.last().content)

    def test_chat_renders_recorded_skill_failure_beside_reply(self):
        from superharry.models import Conversation, Message, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Recorded failure")
        reply = Message.objects.create(conversation=conversation, role="assistant", content="The skill did not finish.")
        run = SkillRun.objects.create(owner=self.user, reply=reply, skill_name="report", repository_skill=True)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            (Path(directory) / f"{run.job_id}.skill-result").write_text(json.dumps({
                "status": "failed",
                "reason": "worker_error",
                "message": "The worker could not open the input.",
            }))
            page = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(page, "Skill failed")
        self.assertContains(page, "report")
        self.assertContains(page, "The worker could not open the input.")
        self.assertContains(page, f"/skill-runs/{run.job_id}/")
        self.assertContains(page, "sh-notice-error")

    def test_timeline_recovers_legacy_text_boundaries(self):
        from superharry.timeline import reply_segments

        tool = {"kind": "tool", "state": "failed", "label": "Search"}
        rows = [{"kind": "text"}, tool, {"kind": "text", "offset": 6}]
        self.assertEqual(list(reply_segments("First.Second.", rows)), [
            ("First.", []), ("", [tool]), ("Second.", []),
        ])

    def test_timeline_preserves_tool_positions_across_reload_and_long_turns(self):
        from superharry.chat_turns import _update_activity
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Timeline")
        reply = conversation.messages.create(role=Message.Role.ASSISTANT, content="First paragraph.")
        for index in range(51):
            row = {"kind": "tool", "label": f"Attempt {index}"}
            _update_activity(reply, {**row, "state": "running"})
            _update_activity(reply, {**row, "state": "failed"})
            reply.content += f"Fallback {index}."
        reply.save(update_fields=("content",))
        html = self.client.get(f"/chat/{conversation.pk}/").content.decode()
        markers = ["First paragraph.", "Attempt 0", "Fallback 0.", "Attempt 50", "Fallback 50."]
        positions = [html.index(marker) for marker in markers]
        self.assertEqual(positions, sorted(positions))
        self.assertEqual(html.count('class="assistant-activity-group"'), 51)

    def test_chat_history_restores_queued_and_interrupted_tool_activity(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Tool activity history")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Run and stop tools")
        conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content="A queued result is tracked separately.",
            activity=[
                {
                    "kind": "tool",
                    "label": "Run skill",
                    "state": "queued",
                    "url": "/skill-runs/11111111-1111-1111-1111-111111111111/",
                },
            ],
        )
        conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content="The next attempt was incomplete.",
            complete=False,
            activity=[
                {"kind": "tool", "label": "Browse page", "state": "interrupted"},
            ],
        )

        page = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(page, "Queued; view run")
        self.assertContains(page, "/skill-runs/11111111-1111-1111-1111-111111111111/")
        self.assertContains(page, "Interrupted")
        self.assertContains(page, "Browse page")

    def test_chat_history_renders_persistent_sanitized_tool_details_for_owner(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Workspace details")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Run a command")
        conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content="The command finished.",
            complete=True,
            activity=[
                {
                    "kind": "tool",
                    "label": "Execute workspace command",
                    "state": "complete",
                    "parameters": {"command": "printf ok", "timeout": 30},
                    "operation": "printf ok",
                    "outcome": "Completed successfully",
                    "exit_code": 0,
                    "url": "/workspace/results/example/",
                },
            ],
        )

        page = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(page, "Execute workspace command")
        self.assertContains(page, "printf ok")
        self.assertContains(page, "Timeout")
        self.assertContains(page, "30")
        self.assertContains(page, "Exit code")
        self.assertContains(page, "0")
        self.assertContains(page, "Completed successfully")
        self.assertContains(page, "/workspace/results/example/")

        other = Client()
        other.force_login(get_user_model().objects.create_user(username="details-other"))
        denied = other.get(f"/chat/{conversation.pk}/")
        self.assertEqual(denied.status_code, 404)

    def test_saved_assistant_markdown_is_rendered_safely_without_changing_source(self):
        from superharry.models import Conversation, Message

        source = """# Release

**Bold** and ~~old~~

- [safe](https://example.com)
- [relative](../docs/guide)
- [fragment](#details)
- [network-path](//example.net/page)
- [blocked](javascript:alert(1))

| Name | Value |
| --- | --- |
| A | 1 |

<script>alert("raw")</script>

```python
print("ok")
```"""
        conversation = Conversation.objects.create(owner=self.user, title="Markdown")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Show formatting")
        reply = conversation.messages.create(
            role=Message.Role.ASSISTANT,
            prompt=prompt,
            content=source,
            complete=True,
        )

        page = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(page, "<h1>Release</h1>", html=True)
        self.assertContains(page, "<strong>Bold</strong>", html=True)
        self.assertContains(page, "<del>old</del>", html=True)
        self.assertContains(page, 'href="https://example.com"', html=False)
        self.assertContains(page, 'href="../docs/guide"', html=False)
        self.assertContains(page, 'href="#details"', html=False)
        self.assertNotContains(page, 'href="//example.net/page"', html=False)
        self.assertNotContains(page, 'href="javascript:')
        self.assertContains(page, "<table>", html=False)
        self.assertContains(page, "&lt;script&gt;", html=False)
        self.assertContains(page, "<pre>", html=False)
        reply.refresh_from_db()
        self.assertEqual(reply.content, source)

    def test_assistant_markdown_url_and_table_edge_cases(self):
        from superharry.markdown import _safe_link, render_assistant_markdown

        self.assertIsNone(_safe_link("java&#x73;cript:alert(1)"))
        self.assertIsNone(_safe_link("java&amp;#x73;cript:alert(1)"))
        self.assertIsNone(_safe_link("javascript&#58;alert(1)"))
        self.assertIsNone(_safe_link("javascript:alert(1)"))
        self.assertIsNone(_safe_link("java\\script:alert(1)"))
        self.assertIsNone(_safe_link("https://example.com/\u007f"))
        self.assertIsNone(_safe_link("http://["))
        self.assertEqual(_safe_link("https://example.com/a"), "https://example.com/a")

        rendered = render_assistant_markdown("| Only |\n| --- |\n| Value |")
        self.assertIn("<table>", rendered)
        self.assertIn("<th>Only</th>", rendered)
        self.assertIn("<td>Value</td>", rendered)

    def test_conversation_delete_requires_owner_and_cascades(self):
        from superharry.models import Conversation, ConversationEvent, Message
        conversation = Conversation.objects.create(owner=self.user, title="Delete me")
        Message.objects.create(conversation=conversation, role="user", content="synthetic")
        ConversationEvent.objects.create(conversation=conversation, content="synthetic")
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="delete-other"))
        self.assertEqual(other.post(f"/chat/{conversation.pk}/delete/", {"confirmed": "1"}).status_code, 404)
        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())
        response = self.client.post(f"/chat/{conversation.pk}/delete/", {"confirmed": "1"})
        self.assertRedirects(response, "/")
        self.assertFalse(Message.objects.filter(conversation_id=conversation.pk).exists())
        self.assertFalse(ConversationEvent.objects.filter(conversation_id=conversation.pk).exists())

    def test_conversation_delete_requires_server_side_confirmation(self):
        from superharry.models import Conversation
        conversation = Conversation.objects.create(owner=self.user, title="Keep until confirmed")

        response = self.client.post(f"/chat/{conversation.pk}/delete/")

        self.assertEqual(response.status_code, 400)
        self.assertTrue(Conversation.objects.filter(pk=conversation.pk).exists())

    def test_deleting_another_conversation_returns_to_open_chat(self):
        from superharry.models import Conversation
        open_conversation = Conversation.objects.create(owner=self.user, title="Keep open")
        deleted_conversation = Conversation.objects.create(owner=self.user, title="Delete other")
        response = self.client.post(
            f"/chat/{deleted_conversation.pk}/delete/",
            {"return_to_conversation": open_conversation.pk, "confirmed": "1"},
        )
        self.assertRedirects(response, f"/chat/{open_conversation.pk}/")
        self.assertTrue(Conversation.objects.filter(pk=open_conversation.pk).exists())
        self.assertFalse(Conversation.objects.filter(pk=deleted_conversation.pk).exists())

    def test_delete_conversation_rejects_return_target_owned_by_another_user(self):
        from superharry.models import Conversation
        other_user = get_user_model().objects.create_user(username="return-target-other")
        foreign_conversation = Conversation.objects.create(owner=other_user, title="Foreign chat")
        own_conversation = Conversation.objects.create(owner=self.user, title="Delete mine")
        response = self.client.post(
            f"/chat/{own_conversation.pk}/delete/",
            {"return_to_conversation": foreign_conversation.pk, "confirmed": "1"},
        )
        self.assertRedirects(response, "/")

    def test_unknown_auto_model_event_is_stored_but_not_rendered(self):
        from superharry.models import Conversation, ConversationEvent
        conversation = Conversation.objects.create(owner=self.user, title="Events")
        event = ConversationEvent.objects.create(conversation=conversation, content="Auto model is unknown")
        response = self.client.get(f"/chat/{conversation.pk}/")
        self.assertNotContains(response, "Auto model is unknown")
        self.assertTrue(ConversationEvent.objects.filter(pk=event.pk, content="Auto model is unknown").exists())
        self.assertNotContains(response, 'id="conversation-events"')

    def test_model_favorite_is_user_scoped_and_visibility_is_enforced(self):
        from superharry.models import ModelFavorite, ModelVisibility
        ModelVisibility.objects.create(model_id="test/alternate", enabled=True)
        response = self.client.post("/chat/models/favorite/", {"model": "test/alternate"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["favorite"])
        self.assertTrue(ModelFavorite.objects.filter(user=self.user, model_id="test/alternate").exists())
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="favorite-other"))
        self.assertNotContains(other.get("/"), 'aria-pressed="true"')
        self.gateway_responses.append((200, b"data: [DONE]\n\n"))
        self.client.post("/chat/send/", {"message": "First accepted", "model": "test/alternate"})
        page = self.client.get("/")
        self.assertLess(page.content.index(b'value="test/alternate"'), page.content.index(b'value="free"'))
        ModelVisibility.objects.filter(model_id="test/alternate").update(enabled=False)
        self.assertEqual(self.client.post("/chat/models/favorite/", {"model": "test/alternate"}).status_code, 400)
        from superharry.models import Conversation
        conversation = Conversation.objects.create(owner=self.user, title="Existing", preferred_model="test/alternate")
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, 'value="test/alternate"')
        self.assertContains(page, 'data-catalog-disabled="true"')
        self.assertNotContains(page, 'class="model-favorite" data-model="test/alternate"')
        self.gateway_responses.append((200, b"data: [DONE]\n\n"))
        continued = self.client.post(
            f"/chat/{conversation.pk}/send/",
            {"message": "Continue on the existing route"},
        )
        self.assertEqual(continued.status_code, 200)
        list(continued.streaming_content)
        switched = self.client.post(f"/chat/{conversation.pk}/model/", {"model": "auto", "confirmed": "1"})
        self.assertEqual(switched.status_code, 200)
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertNotContains(page, 'value="test/alternate"')

    def test_model_picker_exposes_search_empty_state_and_favorited_alias_route(self):
        from superharry.models import ModelFavorite

        ModelFavorite.objects.create(user=self.user, model_id="test/free-model")
        response = self.client.get("/")

        self.assertContains(response, 'id="model-picker-search"')
        self.assertContains(response, 'data-model-picker-list')
        self.assertNotContains(response, 'data-model-picker-empty')
        self.assertNotContains(response, 'data-model-picker-clear')
        self.assertContains(response, 'value="free"')
        self.assertContains(response, 'value="test/free-model"')
        self.assertContains(
            response,
            'class="model-favorite" data-model="test/free-model"',
        )

    def test_model_picker_exposes_unfavorited_alias_backed_concrete_route(self):
        response = self.client.get("/")

        self.assertContains(response, 'value="auto"')
        self.assertContains(response, 'value="free"')
        self.assertContains(response, 'value="test/free-model"')
        self.assertContains(response, 'value="test/alternate"')
        self.assertContains(response, 'data-route="test/free-model"')

    def test_admin_route_page_removes_duplicate_model_visibility_link(self):
        from unittest.mock import patch
        admin_client = Client()
        admin_client.force_login(get_user_model().objects.create_superuser(username="models-admin"))
        with (
            patch("superharry.route_admin.available_routes", return_value=["test/free-model"]),
            patch("superharry.route_admin.provider_connections", return_value=[]),
        ):
            page = admin_client.get("/admin/superharry/chatroute/")
        self.assertContains(page, "test/free-model")
        self.assertNotContains(page, "Manage user model visibility")
        self.assertEqual(
            admin_client.get("/admin/superharry/chatroute/models/").status_code,
            404,
        )

    def test_user_profile_model_preference_defaults_to_auto(self):
        from superharry.models import UserProfile
        UserProfile.objects.get_or_create(user=self.user)
        self.assertEqual(UserProfile.objects.get(user=self.user).preferred_model, "auto")

    def test_rejected_new_chat_does_not_change_saved_model_preference(self):
        from superharry.models import ModelVisibility, UserProfile
        profile, _ = UserProfile.objects.get_or_create(user=self.user)
        profile.preferred_model = "auto"
        profile.save(update_fields=("preferred_model",))
        ModelVisibility.objects.create(model_id="test/alternate", enabled=False)
        response = self.client.post("/chat/send/", {"message": "Rejected model", "model": "test/alternate"})
        self.assertEqual(response.status_code, 400)
        profile.refresh_from_db()
        self.assertEqual(profile.preferred_model, "auto")

    def test_settings_exposes_profile_and_agent_sections(self):
        response = self.client.get("/settings/")
        self.assertContains(response, 'class="sh-tabs"')
        self.assertContains(response, 'href="#profile"')
        self.assertNotContains(response, 'href="#security"')
        self.assertContains(response, 'href="#agent"')
        self.assertContains(response, 'id="soul-viewer"')


    def test_same_named_files_with_overlapping_ids_require_qualified_identity(self):
        from superharry.chat import AmbiguousFileSelection, require_unambiguous_file_choice
        from superharry.models import ChatInput, SkillArtifact
        uploaded = ChatInput(pk=1, name='same.pdf')
        generated = SkillArtifact(pk=1, name='same.pdf')
        with self.assertRaises(AmbiguousFileSelection):
            require_unambiguous_file_choice('Use same.pdf #1', [generated], [uploaded, generated])
        require_unambiguous_file_choice('Use artifact#1', [generated], [uploaded, generated])

    def test_skill_receives_only_selected_conversation_files(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun, VmSkill
        skill = VmSkill.objects.create(owner=self.user, name='file-reader', purpose='Read files', instructions='Read selected files', files={'main.py': 'print(input())'})
        conversation = Conversation.objects.create(owner=self.user, title='Files')
        prompt = Message.objects.create(conversation=conversation, role='user', content='Files')
        selected = ChatInput.objects.create(owner=self.user, message=prompt, name='chosen.txt', media_type='text/plain', payload=b'chosen secret')
        ChatInput.objects.create(owner=self.user, message=prompt, name='other.txt', media_type='text/plain', payload=b'other secret')
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'files', 'function': {'name': 'invoke_skill', 'arguments': json.dumps({'name': skill.name, 'input': 'Read chosen.txt', 'input_ids': [selected.pk]})}}]}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post('/skills/file-reader/prepare/', {'entrypoint': 'main.py'})
            skill.refresh_from_db()
            (Path(directory) / f'{skill.preparation.job_id}.skill-result').write_text('{"status":"complete"}')
            response = self.client.post(f'/chat/{conversation.pk}/send/', {'message': 'Read chosen.txt'})
            events = [json.loads(chunk) for chunk in response.streaming_content]
            run = SkillRun.objects.get(owner=self.user, skill_name=skill.name)
            payload = SkillOutbox.objects.get(execution=run).payload
            self.assertEqual([item['name'] for item in payload['input_files']], ['chosen.txt'])
            self.assertEqual(base64.b64decode(payload['input_files'][0]['data']), b'chosen secret')
            queued_activity = [
                event["activity"] for event in events
                if isinstance(event, dict)
                and event.get("activity", {}).get("state") == "queued"
            ]
            self.assertTrue(queued_activity)
            self.assertEqual(
                queued_activity[-1]["url"],
                f"/skill-runs/{run.job_id}/",
            )
            self.assertNotIn('input_files', run.execution_payload)
            self.assertNotIn('chosen secret', json.dumps(self.requests))
            self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))
            ambiguous = self.client.post(f'/chat/{conversation.pk}/send/', {'message': 'Read my file'})
            output = ''.join(json.loads(chunk).get('text', '') for chunk in ambiguous.streaming_content)
            self.assertIn('Which file should I use?', output)
            self.assertEqual(SkillRun.objects.filter(owner=self.user, skill_name=skill.name).count(), 1)

    def test_skill_invocation_limit(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Rejected conversion retries")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier PDF")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.pdf",
            media_type="application/pdf",
            payload=b"%PDF- synthetic",
        )

        for index in range(51):
            args = {
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"filename": f"file{index}.docx"}}),
                "input_ids": [selected.pk],
            }
            call = {"index": 0, "id": str(index), "function": {"name": "invoke_skill", "arguments": json.dumps(args)}}
            event = {"choices": [{"delta": {"tool_calls": [call]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Done"}}]}\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
            "superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Ready"}
        ):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Convert the PDF repeatedly"})
            list(response.streaming_content)
        self.assertEqual(SkillRun.objects.filter(owner=self.user).count(), 50)
        self.assertIn("retry_budget_exhausted", str(self.requests[-1][2]["messages"]))

    def test_convert_invalid_parameter_and_duplicate_retry_are_structured(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Rejected conversion retries")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier PDF")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.pdf",
            media_type="application/pdf",
            payload=b"%PDF- synthetic",
        )

        invalid = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"dpi": 301}}),
            "input_ids": [selected.pk],
        }
        invalid_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "invalid",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(invalid)},
                }]},
            }],
        }
        completion = {"choices": [{"delta": {"content": "No job was queued."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(invalid_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert with DPI 301"},
            )
            list(response.streaming_content)
        rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(rejection["error_code"], "invalid_parameters")
        self.assertEqual(rejection["field"], "dpi")
        self.assertFalse(SkillRun.objects.filter(owner=self.user, skill_name="convert").exists())
        self.assertFalse(SkillOutbox.objects.exists())

        duplicate = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"filename": "selected.docx"}}),
            "input_ids": [selected.pk],
        }
        first_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "first",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(duplicate)},
                }]},
            }],
        }
        duplicate_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "duplicate",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(duplicate)},
                }]},
            }],
        }
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(first_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(duplicate_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Ready"}):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert it again identically"},
            )
            list(response.streaming_content)
        duplicate_rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(duplicate_rejection["error_code"], "duplicate_retry")
        self.assertEqual(SkillRun.objects.filter(owner=self.user, skill_name="convert").count(), 1)
        self.assertEqual(SkillOutbox.objects.count(), 1)

    def test_unavailable_converter_worker_is_reported_without_a_job(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Unavailable converter")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier DOCX")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            payload=b"PK synthetic",
        )
        request = {
            "name": "convert",
            "input": json.dumps({"operation": "office-to-pdf"}),
            "input_ids": [selected.pk],
        }
        event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "convert",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(request)},
                }]},
            }],
        }
        completion = {"choices": [{"delta": {"content": "The converter is unavailable."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        with self.settings(SKILL_SPOOL=""):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert selected.docx"},
            )
            list(response.streaming_content)
        rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(rejection["error_code"], "worker_unavailable")
        self.assertTrue(rejection["runtime_blocker"])
        self.assertFalse(SkillRun.objects.filter(owner=self.user, skill_name="convert").exists())
        self.assertFalse(SkillOutbox.objects.exists())

    def test_correctable_converter_rejection_can_be_corrected_in_same_turn(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Corrected conversion")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier PDF")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.pdf",
            media_type="application/pdf",
            payload=b"%PDF- synthetic",
        )
        invalid = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"dpi": 301}}),
            "input_ids": [selected.pk],
        }
        corrected = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"dpi": 150}}),
            "input_ids": [selected.pk],
        }

        def event(arguments):
            return {
                "choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": "convert",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(arguments)},
                }]}}],
            }

        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(event(invalid)).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(event(corrected)).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b'data: {"choices":[{"delta":{"content":"Conversion queued."}}]}\n\ndata: [DONE]\n\n'),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert selected.pdf"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(rejection["error_code"], "invalid_parameters")
        self.assertEqual(rejection["field"], "dpi")
        self.assertTrue(rejection["retryable"])
        self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name="convert").exists())
        self.assertTrue(SkillOutbox.objects.exists())
        self.assertTrue(any("Skill convert is running" in event.get("text", "") for event in events))
        self.assertEqual(len(self.gateway_responses), 1)

    def test_out_of_scope_file_rejection_is_actionable(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(owner=self.user, title="Out of scope")
        invoke = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx"}),
            "input_ids": [999999],
        }
        event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "convert",
            "function": {"name": "invoke_skill", "arguments": json.dumps(invoke)},
        }]}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b'data: {"choices":[{"delta":{"content":"No file was used."}}]}\n\ndata: [DONE]\n\n'),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert missing.pdf"},
            )
            list(response.streaming_content)

        rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(rejection["error_code"], "file_out_of_scope")
        self.assertTrue(rejection["retryable"])
        self.assertIn("conversation", rejection["guidance"].lower())

    def test_docx_read_rejects_foreign_owned_input(self):
        from superharry.models import ChatInput, Conversation, Message, SkillRun

        foreign_owner = get_user_model().objects.create_user(username="docx-foreign")
        foreign_conversation = Conversation.objects.create(owner=foreign_owner, title="Foreign DOCX")
        foreign_prompt = Message.objects.create(conversation=foreign_conversation, role="user", content="Private upload")
        foreign = ChatInput.objects.create(
            owner=foreign_owner,
            message=foreign_prompt,
            name="foreign.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            payload=b"PK synthetic foreign",
        )
        conversation = Conversation.objects.create(owner=self.user, title="Own DOCX")
        invoke = {
            "name": "read-docx",
            "input": json.dumps({"operation":"read"}),
            "input_ids": [foreign.pk],
        }
        event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "read-docx",
            "function": {"name": "invoke_skill", "arguments": json.dumps(invoke)},
        }]}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b'data: {"choices":[{"delta":{"content":"No file was used."}}]}\n\ndata: [DONE]\n\n'),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Read foreign.docx"},
            )
            list(response.streaming_content)

        rejection = next(
            json.loads(message["content"])
            for message in self.requests[-1][2]["messages"]
            if message.get("role") == "tool"
            and '"error_code"' in message["content"]
        )
        self.assertEqual(rejection["error_code"], "file_out_of_scope")
        self.assertFalse(SkillRun.objects.exists())

    def test_tool_budget_exhaustion_has_a_clear_chat_outcome(self):
        from superharry.models import ChatProcessingAudit

        for index in range(9):
            call = {
                "choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"discover-{index}",
                    "function": {
                        "name": "discover_skills",
                        "arguments": "{}",
                    },
                }]}}],
            }
            self.gateway_responses.append((
                200,
                b"data: " + json.dumps(call).encode() + b"\n\ndata: [DONE]\n\n",
            ))

        response = self.client.post("/chat/send/", {"message": "Discover skills repeatedly"})
        events = [json.loads(chunk) for chunk in response.streaming_content]
        text = "".join(event.get("text", "") for event in events)

        self.assertIn("tool-call budget", text)
        audit = ChatProcessingAudit.objects.latest("pk")
        self.assertEqual(audit.error_code, "tool_budget_exhausted")
        self.assertIn("new Chat message", audit.explanation)

    def test_workspace_commands_run_sequentially_and_reuse_the_workspace_in_later_turn(self):
        from superharry.models import Conversation, ConversationWorkspace

        conversation = Conversation.objects.create(owner=self.user, title="Workspace turn reuse")

        def runner(candidate, command, timeout, cancelled, **metadata):
            self.assertIn("workspace_identity", metadata)
            from pathlib import Path
            working = Path(candidate) / "working"
            if "create.py" in command:
                (working / "sequence.txt").write_text("first", encoding="utf-8")
                stdout = "created"
            else:
                stdout = (working / "sequence.txt").read_text(encoding="utf-8")
            return {
                "status": "complete",
                "stdout": stdout,
                "stderr": "",
                "exit_status": 0,
                "truncated": False,
                "timed_out": False,
                "cancelled": False,
            }

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            first = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "workspace-1", "function": {
                "name": "execute_workspace_command",
                "arguments": json.dumps({"command": "python3 create.py"}),
            }}]}}]}
            second = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "workspace-2", "function": {
                "name": "execute_workspace_command",
                "arguments": json.dumps({"command": "python3 read.py"}),
            }}]}}]}
            self.gateway_responses.extend((
                (200, b"data: " + json.dumps(first).encode() + b"\n\ndata: [DONE]\n\n"),
                (200, b"data: " + json.dumps(second).encode() + b"\n\ndata: [DONE]\n\n"),
                (200, b'data: {"choices":[{"delta":{"content":"Both commands completed."}}]}\n\ndata: [DONE]\n\n'),
            ))

            with patch("scripts.workspace_sandbox.run_workspace_command", side_effect=runner):
                response = self.client.post(
                    f"/chat/{conversation.pk}/send/",
                    {"message": "Create, then read a workspace file"},
                )
                events = [json.loads(chunk) for chunk in response.streaming_content]

            text = "".join(event.get("text", "") for event in events)
            self.assertIn("Both commands completed.", text)
            workspace = ConversationWorkspace.objects.get()
            self.assertEqual(workspace.revision, 2)

            later = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "workspace-3", "function": {
                "name": "execute_workspace_command",
                "arguments": json.dumps({"command": "python3 read-later.py"}),
            }}]}}]}
            self.gateway_responses.extend((
                (200, b"data: " + json.dumps(later).encode() + b"\n\ndata: [DONE]\n\n"),
                (200, b'data: {"choices":[{"delta":{"content":"Later turn reused it."}}]}\n\ndata: [DONE]\n\n'),
            ))
            with patch("scripts.workspace_sandbox.run_workspace_command", side_effect=runner):
                response = self.client.post(
                    f"/chat/{conversation.pk}/send/",
                    {"message": "Read it again later"},
                )
                events = [json.loads(chunk) for chunk in response.streaming_content]

            text = "".join(event.get("text", "") for event in events)
            self.assertIn("Later turn reused it.", text)
            workspace.refresh_from_db()
            self.assertEqual(workspace.revision, 3)

    def test_workspace_turn_budget_exhaustion_stops_later_model_command_requests(self):
        runner_calls = []

        def runner(candidate, command, timeout, cancelled):
            runner_calls.append(command)
            return {
                "status": "complete",
                "stdout": "one",
                "stderr": "",
                "exit_status": 0,
                "truncated": False,
                "timed_out": False,
                "cancelled": False,
            }

        first = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "budget-1", "function": {
            "name": "execute_workspace_command",
            "arguments": json.dumps({"command": "python3 first.py", "timeout": 150}),
        }}]}}]}
        second = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "budget-2", "function": {
            "name": "execute_workspace_command",
            "arguments": json.dumps({"command": "python3 second.py", "timeout": 150}),
        }}]}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(first).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(second).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b'data: {"choices":[{"delta":{"content":"Stopped at the budget."}}]}\n\ndata: [DONE]\n\n'),
        ))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            monotonic_calls = []
            def monotonic_values():
                monotonic_calls.append(1)
                return 100.0 if len(monotonic_calls) == 1 else 250.0
            with patch("scripts.workspace_sandbox.run_workspace_command", side_effect=runner), patch(
                "superharry.chat_turns.time.monotonic",
                side_effect=lambda: monotonic_values(),
            ):
                response = self.client.post("/chat/send/", {"message": "Use the workspace twice"})
                events = [json.loads(chunk) for chunk in response.streaming_content]

        text = "".join(event.get("text", "") for event in events)
        self.assertIn("Stopped at the budget.", text)
        self.assertEqual(runner_calls, ["python3 first.py"])
        serialized_requests = json.dumps(self.requests)
        self.assertIn("turn_budget_exhausted", serialized_requests)

    def test_confirmed_chat_deletion_cancels_active_workspace_command_without_late_commit(self):
        from superharry.conversation_workspaces import close_workspace_admission
        from superharry.models import Conversation, ConversationWorkspace

        conversation = Conversation.objects.create(owner=self.user, title="Delete during command")
        conversation_id = conversation.pk
        workspace = None
        deletion_status = []
        runner_calls = []

        def runner(candidate, command, timeout, cancelled):
            nonlocal workspace
            runner_calls.append(command)
            close_workspace_admission(self.user, conversation)
            (candidate / "working" / "late.txt").write_text("late", encoding="utf-8")
            cancelled.set()
            workspace = ConversationWorkspace.objects.filter(owner=self.user).first()
            return {
                "status": "complete",
                "stdout": "late",
                "stderr": "",
                "exit_status": 0,
                "truncated": False,
                "timed_out": False,
                "cancelled": False,
            }

        call = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "delete-active", "function": {
            "name": "execute_workspace_command",
            "arguments": json.dumps({"command": "python3 delete-me.py"}),
        }}]}}]}
        self.gateway_responses.append((
            200,
            b"data: " + json.dumps(call).encode() + b"\n\ndata: [DONE]\n\n",
        ))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("scripts.workspace_sandbox.run_workspace_command", side_effect=runner):
                response = self.client.post(
                    f"/chat/{conversation.pk}/send/",
                    {"message": "Run then delete this conversation"},
                )
                events = [json.loads(chunk) for chunk in response.streaming_content]

            deletion_status.append(self.client.post(
                f"/chat/{conversation_id}/delete/",
                {"confirmed": "1"},
            ).status_code)

        self.assertEqual(runner_calls, ["python3 delete-me.py"])
        self.assertEqual(deletion_status, [302])
        self.assertFalse(Conversation.objects.filter(pk=conversation_id).exists())
        self.assertFalse(any(event.get("text") == "late" for event in events))

    def test_legacy_document_skill_invocation_resolves_by_operation(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Legacy document reference")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier DOCX")
        pdf = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.pdf",
            media_type="application/pdf",
            payload=b"%PDF-1.4 synthetic",
        )
        docx = ChatInput.objects.create(owner=self.user, message=prompt, name="selected.docx", media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document", payload=b"synthetic docx")
        xlsx = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.xlsx",
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            payload=b"PK synthetic XLSX",
        )
        cases = (
            ("read-pdf", {"operation": "read"}, "pdf", [pdf.pk]),
            ("create-pdf", {"operation": "create", "filename": "report.pdf", "text": "Legacy call"}, "pdf", []),
            ("read-docx", {"operation": "read"}, "docx", [docx.pk]),
            ("create-docx", {"operation": "create", "filename": "report.docx", "text": "Legacy call"}, "docx", []),
            ("read-xlsx", {"operation": "read"}, "xlsx", [xlsx.pk]),
            ("create-xlsx", {"operation": "create", "filename": "report.xlsx", "sheets": [{"name": "Sheet", "rows": [["value"]]}]}, "xlsx", []),
            ("pdf", {"operation": "create", "filename": "report.pdf", "text": "Canonical call"}, "pdf", []),
            ("xlsx", {"operation": "create", "filename": "canonical.xlsx", "sheets": [{"name": "Data", "rows": [["Canonical", 1]]}]}, "xlsx", []),
        )
        for legacy, payload, canonical, input_ids in cases:
            with self.subTest(legacy=legacy):
                prior = SkillRun.objects.filter(owner=self.user, skill_name=canonical).count()
                request = {
                    "name": legacy,
                    "input": json.dumps(payload),
                }
                if input_ids:
                    request["input_ids"] = input_ids
                event = {
                    "choices": [{
                        "delta": {"tool_calls": [{
                            "index": 0,
                            "id": legacy,
                            "function": {"name": "invoke_skill", "arguments": json.dumps(request)},
                        }]},
                    }],
                }
                self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
                with TemporaryDirectory() as directory, self.settings(
                    SKILL_SPOOL=directory,
                    SKILL_INTERACTIVE_WAIT_SECONDS=0,
                ):
                    response = self.client.post(
                        f"/chat/{conversation.pk}/send/",
                        {"message": f"Use legacy {legacy} reference"},
                    )
                    list(response.streaming_content)
                self.assertEqual(SkillRun.objects.filter(owner=self.user, skill_name=canonical).count(), prior + 1)

    def test_legacy_document_alias_rejects_conflicting_operation_before_dispatch(self):
        from superharry.models import Conversation, SkillRun

        for family in ("pdf", "docx", "xlsx"):
            for action, conflict in (("read", "create"), ("create", "read")):
                with self.subTest(family=family, action=action):
                    conversation = Conversation.objects.create(owner=self.user, title="Alias conflict")
                    request = {"name": f"{action}-{family}", "input": json.dumps({"operation": conflict})}
                    event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "conflict", "function": {"name": "invoke_skill", "arguments": json.dumps(request)}}]}}]}
                    completion = {"choices": [{"delta": {"content": "Please correct the operation."}}]}
                    self.gateway_responses.extend((
                        (200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"),
                        (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
                    ))
                    with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0):
                        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Use the document skill"})
                        list(response.streaming_content)
                    results = [json.loads(message["content"]) for message in self.requests[-1][2]["messages"] if message.get("role") == "tool"]
                    self.assertTrue(any(result.get("error_code") == "alias_conflict" for result in results))
                    self.assertFalse(SkillRun.objects.filter(reply__conversation=conversation).exists())

    def test_wrong_document_skill_is_rejected_then_convert_recovers_in_one_submission(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Document recovery")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier upload")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="selected.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            payload=b"PK synthetic DOCX content",
        )

        wrong = {
            "name": "read-docx",
            "input": json.dumps({"operation": "office-to-pdf"}),
            "input_ids": [selected.pk],
        }
        recovered = {
            "name": "convert",
            "input": json.dumps({"operation": "office-to-pdf", "parameters": {"filename": "selected.pdf"}}),
            "input_ids": [selected.pk],
        }
        wrong_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "wrong",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(wrong)},
                }]},
            }],
        }
        recovered_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "convert",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(recovered)},
                }]},
            }],
        }
        completion = {"choices": [{"delta": {"content": "The PDF is ready."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(wrong_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(recovered_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert selected.docx to PDF"},
            )
            list(response.streaming_content)

            rejection = next(
                json.loads(message["content"])
                for message in self.requests[-1][2]["messages"]
                if message.get("role") == "tool"
                and '"error_code"' in message["content"]
            )
            self.assertEqual(rejection["error_code"], "wrong_skill")
            self.assertTrue(rejection["retryable"])
            self.assertEqual(rejection["suggested_skill"], "convert")
            self.assertEqual(rejection["suggested_operation"], "office-to-pdf")
            self.assertEqual(SkillRun.objects.filter(owner=self.user, skill_name="convert").count(), 1)
            self.assertEqual(SkillOutbox.objects.count(), 1)

    def test_convert_queues_selected_owned_office_file_and_publishes_private_pdf(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title='Conversion')
        prompt = Message.objects.create(conversation=conversation, role='user', content='Earlier upload')
        original = b'PK synthetic DOCX content'
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name='selected.docx',
            media_type='application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            payload=original,
        )
        request = {
            'name': 'convert',
            'input': json.dumps({'operation': 'office-to-pdf', 'parameters': {'filename': 'selected.pdf'}}),
            'input_ids': [selected.pk],
        }
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'convert', 'function': {
            'name': 'invoke_skill', 'arguments': json.dumps(request),
        }}]}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f'/chat/{conversation.pk}/send/',
                {'message': 'Convert selected.docx to PDF'},
            )
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name='convert')
            queued = SkillOutbox.objects.get(execution=run).payload
            self.assertEqual(queued['runtime'], 'office-converter')
            self.assertEqual(queued['input'], request['input'])
            self.assertEqual(
                [(item['id'], item['name']) for item in queued['input_files']],
                [(selected.pk, selected.name)],
            )
            self.assertNotIn('source', queued)
            self.assertNotIn('files', queued)

    def test_convert_routes_owned_pdf_to_docx_and_bounds_docx_output(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title='PDF conversion')
        prompt = Message.objects.create(conversation=conversation, role='user', content='Earlier PDF')
        original = b'%PDF- synthetic text PDF'
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name='selected.pdf',
            media_type='application/pdf',
            payload=original,
        )
        request = {
            'name': 'convert',
            'input': json.dumps({
                'operation': 'pdf-to-docx',
                'parameters': {'filename': 'selected.docx', 'dpi': 150},
            }),
            'input_ids': [selected.pk],
        }
        event = {
            'choices': [{
                'delta': {
                    'tool_calls': [{
                        'index': 0,
                        'id': 'convert',
                        'function': {
                            'name': 'invoke_skill',
                            'arguments': json.dumps(request),
                        },
                    }],
                },
            }],
        }
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f'/chat/{conversation.pk}/send/',
                {'message': 'Convert selected.pdf to DOCX'},
            )
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name='convert')
            queued = SkillOutbox.objects.get(execution=run).payload
            self.assertEqual(queued['runtime'], 'office-converter')
            self.assertEqual(queued['output_max_bytes'], 8 * 1024 * 1024)
            self.assertEqual(
                [(item['id'], item['name']) for item in queued['input_files']],
                [(selected.pk, selected.name)],
            )

            pdf = b'%PDF-1.7\nsynthetic conversion output\n%%EOF\n'
            (Path(directory) / f'{run.job_id}.skill-result').write_text(
                json.dumps({'status': 'complete', 'output': 'Created selected.pdf.'}),
                encoding='utf-8',
            )
            (Path(directory) / f'{run.job_id}.skill-artifacts').write_text(
                json.dumps({
                    'generation': 0,
                    'files': [{'name': 'selected.pdf', 'data': base64.b64encode(pdf).decode('ascii')}],
                }),
                encoding='utf-8',
            )
            artifacts = self.client.get(f'/skill-runs/{run.job_id}/artifacts/').json()['artifacts']
            self.assertEqual(len(artifacts), 1)
            self.assertEqual(artifacts[0]['name'], 'selected.pdf')
            self.assertEqual(self.client.get(artifacts[0]['url']).content, pdf)
            other = Client()
            other.force_login(get_user_model().objects.create_user(username='conversion-other'))
            self.assertEqual(other.get(artifacts[0]['url']).status_code, 404)
            selected.refresh_from_db()
            self.assertEqual(bytes(selected.payload), original)

    def test_protected_pdf_to_docx_returns_mapped_diagnostic(self):
        from superharry.models import ChatInput, ChatProcessingAudit, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="PDF conversion")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Private prompt")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="private-source.pdf",
            media_type="application/pdf",
            payload=b"synthetic encrypted PDF fixture",
        )
        request = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx"}),
            "input_ids": [selected.pk],
        }
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill", "arguments": json.dumps(request),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        protected_outcome = {
            "status": "failed",
            "stage": "execution",
            "reason": "skill_reported_error",
            "error_code": "protected_pdf",
        }
        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value=protected_outcome):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert this PDF to DOCX"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        audit = ChatProcessingAudit.objects.get()
        self.assertEqual(audit.selected_skill, "convert")
        self.assertEqual(audit.operation, "pdf-to-docx")
        self.assertEqual(audit.selected_inputs, [{"id": selected.pk, "kind": "input", "extension": "pdf"}])
        self.assertEqual(
            (audit.outcome, audit.error_code, events),
            (ChatProcessingAudit.Outcome.VALIDATION_REJECTED, "protected_pdf", events),
        )
        self.assertEqual(
            audit.explanation,
            "The PDF is protected. Create an unprotected copy in a trusted local application and try again.",
        )
        self.assertEqual(events[-1]["diagnostic_id"], str(audit.diagnostic_id))
        self.assertFalse(audit.assistant_attempt.content.find("private-source.pdf") >= 0)
        self.assertNotIn("synthetic encrypted PDF fixture", audit.assistant_attempt.content)

    def test_pdf_to_docx_reaches_converter_and_audits_success(self):
        from superharry.models import ChatInput, ChatProcessingAudit, Conversation, Message, SkillOutbox

        conversation = Conversation.objects.create(owner=self.user, title="PDF conversion success")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Private PDF prompt")
        selected = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="private-source.pdf",
            media_type="application/pdf",
            payload=b"synthetic PDF fixture",
        )
        ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="notes.txt",
            media_type="text/plain",
            payload=b"synthetic notes",
        )
        request = {
            "name": "convert",
            "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"filename": "converted.docx"}}),
            "input_ids": [selected.pk],
        }
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill", "arguments": json.dumps(request),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "The PDF was converted."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        success_outcome = {"status": "complete", "output": "Created converted.docx."}

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value=success_outcome):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Convert the PDF to DOCX"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        audit = ChatProcessingAudit.objects.get()
        payload = SkillOutbox.objects.get().payload
        self.assertEqual(payload["runtime"], "office-converter")
        self.assertEqual(audit.selected_skill, "convert")
        self.assertEqual(audit.operation, "pdf-to-docx")
        self.assertEqual(audit.selected_inputs, [{"id": selected.pk, "kind": "input", "extension": "pdf"}])
        self.assertEqual(audit.state, ChatProcessingAudit.State.TERMINAL)
        self.assertEqual(audit.outcome, ChatProcessingAudit.Outcome.SUCCESS)
        self.assertNotIn("private-source.pdf", audit.explanation)
        self.assertEqual(events[-1], {"done": True})
    def test_skill_cannot_select_file_from_another_conversation(self):
        from superharry.models import ChatInput, Conversation, Message, SkillRun, VmSkill
        skill = VmSkill.objects.create(owner=self.user, name='file-reader', purpose='Read files', instructions='Read', files={'main.py': 'print(input())'})
        other = Conversation.objects.create(owner=self.user, title='Other')
        prompt = Message.objects.create(conversation=other, role='user', content='Private')
        attachment = ChatInput.objects.create(owner=self.user, message=prompt, name='private.txt', media_type='text/plain', payload=b'private')
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'files', 'function': {'name': 'invoke_skill', 'arguments': json.dumps({'name': skill.name, 'input': 'Read', 'input_ids': [attachment.pk]})}}]}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post('/skills/file-reader/prepare/', {'entrypoint': 'main.py'})
            skill.refresh_from_db()
            (Path(directory) / f'{skill.preparation.job_id}.skill-result').write_text('{"status":"complete"}')
            response = self.client.post('/chat/send/', {'message': 'Read the file'})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.filter(skill=skill).exists())

    def test_explicit_file_search_returns_owned_match_metadata_only(self):
        from superharry.models import ChatInput, Conversation, Message

        other_conversation = Conversation.objects.create(owner=self.user, title="Budget archive")
        other_prompt = Message.objects.create(
            conversation=other_conversation,
            role="user",
            content="Q4 budget upload",
        )
        owned_match = ChatInput.objects.create(
            owner=self.user,
            message=other_prompt,
            name="quarterly-budget.pdf",
            media_type="application/pdf",
            payload=b"%PDF-owned-secret",
        )
        foreign_account = get_user_model().objects.create_user(username="search-other-account")
        foreign_conversation = Conversation.objects.create(owner=foreign_account, title="Other budget")
        foreign_prompt = Message.objects.create(
            conversation=foreign_conversation,
            role="user",
            content="Foreign budget upload",
        )
        ChatInput.objects.create(
            owner=foreign_account,
            message=foreign_prompt,
            name="quarterly-budget.pdf",
            media_type="application/pdf",
            payload=b"%PDF-foreign-secret",
        )

        search_call = {
            "name": "search_conversation_files",
            "arguments": json.dumps({"query": "quarterly-budget"}),
        }
        search_event = {
            "choices": [{
                "delta": {"tool_calls": [{
                    "index": 0,
                    "id": "file-search",
                    "function": {
                        "name": search_call["name"],
                        "arguments": search_call["arguments"],
                    },
                }]},
            }],
        }
        self.gateway_responses.extend((
            (200, b'data: ' + json.dumps(search_event).encode() + b'\n\ndata: [DONE]\n\n'),
            (200, b'data: {"choices":[{"delta":{"content":"I found one owned match."}}]}\n\ndata: [DONE]\n\n'),
        ))

        response = self.client.post(
            "/chat/send/",
            {"message": "Find my quarterly-budget file in another conversation"},
        )
        list(response.streaming_content)

        search_result_request = next(
            request_payload
            for _, _, request_payload in reversed(self.requests)
            if any(
                message.get("role") == "tool"
                and "quarterly-budget.pdf" in message.get("content", "")
                for message in request_payload["messages"]
            )
        )
        tool_result = next(
            message["content"]
            for message in search_result_request["messages"]
            if message.get("role") == "tool"
        )
        self.assertIn("Budget archive", tool_result)
        self.assertIn(str(other_conversation.pk), tool_result)
        self.assertIn(str(owned_match.pk), tool_result)
        self.assertNotIn("Other budget", tool_result)
        self.assertNotIn("%PDF-owned-secret", tool_result)
        self.assertNotIn("%PDF-foreign-secret", tool_result)
        self.assertNotIn("search-other-account", tool_result)

    def test_explicit_file_search_handles_no_matches(self):
        from superharry.models import ChatInput, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Current")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Upload")
        ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="notes.txt",
            media_type="text/plain",
            payload=b"not the searched file",
        )
        search_event = {
            "choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "file-search",
                "function": {
                    "name": "search_conversation_files",
                    "arguments": json.dumps({"query": "missing.pdf"}),
                },
            }]}}],
        }
        self.gateway_responses.extend((
            (200, b'data: ' + json.dumps(search_event).encode() + b'\n\ndata: [DONE]\n\n'),
            (200, b'data: {"choices":[{"delta":{"content":"No match was found."}}]}\n\ndata: [DONE]\n\n'),
        ))

        response = self.client.post(
            f"/chat/{conversation.pk}/send/",
            {"message": "Find missing.pdf in my other conversations"},
        )
        list(response.streaming_content)

        tool_result = next(
            message["content"]
            for _, _, request_payload in reversed(self.requests)
            for message in request_payload["messages"]
            if message.get("role") == "tool"
        )
        self.assertIn('"status": "no_matches"', tool_result)
        self.assertIn('"count": 0', tool_result)
        self.assertIn("untrusted", tool_result)

    def test_explicit_file_search_handles_multiple_owned_matches(self):
        from superharry.models import ChatInput, Conversation, Message

        current = Conversation.objects.create(owner=self.user, title="Current")
        first = Conversation.objects.create(owner=self.user, title="Research notes")
        second = Conversation.objects.create(owner=self.user, title="Project archive")
        for conversation, filename in (
            (first, "report-final.pdf"),
            (second, "report-draft.pdf"),
        ):
            prompt = Message.objects.create(conversation=conversation, role="user", content="Upload")
            ChatInput.objects.create(
                owner=self.user,
                message=prompt,
                name=filename,
                media_type="application/pdf",
                payload=b"%PDF-must-not-leave-search",
            )

        search_event = {
            "choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "file-search",
                "function": {
                    "name": "search_conversation_files",
                    "arguments": json.dumps({"query": "report"}),
                },
            }]}}],
        }
        self.gateway_responses.extend((
            (200, b'data: ' + json.dumps(search_event).encode() + b'\n\ndata: [DONE]\n\n'),
            (200, b'data: {"choices":[{"delta":{"content":"I found two matches."}}]}\n\ndata: [DONE]\n\n'),
        ))

        response = self.client.post(
            f"/chat/{current.pk}/send/",
            {"message": "Search my other conversations for report files"},
        )
        list(response.streaming_content)

        tool_result = next(
            message["content"]
            for _, _, request_payload in reversed(self.requests)
            for message in request_payload["messages"]
            if message.get("role") == "tool"
        )
        self.assertIn('"count": 2', tool_result)
        self.assertIn("report-final.pdf", tool_result)
        self.assertIn("report-draft.pdf", tool_result)
        self.assertIn("Research notes", tool_result)
        self.assertIn("Project archive", tool_result)
        self.assertNotIn("must-not-leave-search", tool_result)

    def test_explicit_search_and_read_use_clear_match_once(self):
        from superharry.models import ChatInput, Conversation, Message, SkillRun, VmSkill

        other = Conversation.objects.create(owner=self.user, title="Search result source")
        prompt = Message.objects.create(conversation=other, role="user", content="Upload")
        match = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="private.csv",
            media_type="text/plain",
            payload=b"secret-value\n42\n",
        )
        skill = VmSkill.objects.create(
            owner=self.user,
            name="file-reader",
            purpose="Read files",
            instructions="Read",
            files={"main.py": "print(input())"},
        )

        search_event = {
            "choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "file-search",
                "function": {
                    "name": "search_conversation_files",
                    "arguments": json.dumps({"query": "private.csv"}),
                },
            }]}}],
        }
        invoke_event = {
            "choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": "process-search-result",
                "function": {
                    "name": "invoke_skill",
                    "arguments": json.dumps({
                        "name": skill.name,
                        "input": "Read the search result",
                        "input_ids": [match.pk],
                    }),
                },
            }]}}],
        }
        self.gateway_responses.extend((
            (200, b'data: ' + json.dumps(search_event).encode() + b'\n\ndata: [DONE]\n\n'),
            (200, b'data: ' + json.dumps(invoke_event).encode() + b'\n\ndata: [DONE]\n\n'),
        ))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post("/skills/file-reader/prepare/", {"entrypoint": "main.py"})
            skill.refresh_from_db()
            (Path(directory) / f"{skill.preparation.job_id}.skill-result").write_text('{"status":"complete"}')
            response = self.client.post(
                "/chat/send/",
                {"message": "Search for private.csv, then read the result"},
            )
            list(response.streaming_content)

        self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name=skill.name).exists())

    def test_default_model_context_only_includes_current_conversation_files(self):
        from superharry.models import ChatInput, Conversation, Message, SkillArtifact, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Current")
        current_prompt = Message.objects.create(conversation=conversation, role="user", content="Upload")
        ChatInput.objects.create(
            owner=self.user,
            message=current_prompt,
            name="current.pdf",
            media_type="application/pdf",
            payload=b"%PDF synthetic",
        )
        current_reply = Message.objects.create(conversation=conversation, role="assistant", content="Generated")
        run = SkillRun.objects.create(owner=self.user, reply=current_reply, skill_name="convert", repository_skill=True)
        SkillArtifact.objects.create(run=run, name="converted.docx", payload=b"synthetic docx")

        other = Conversation.objects.create(owner=self.user, title="Other")
        other_prompt = Message.objects.create(conversation=other, role="user", content="Private upload")
        ChatInput.objects.create(
            owner=self.user,
            message=other_prompt,
            name="other-private.pdf",
            media_type="application/pdf",
            payload=b"%PDF private",
        )
        other_account = get_user_model().objects.create_user(username="file-context-other")
        ChatInput.objects.create(
            owner=other_account,
            name="other-account.pdf",
            media_type="application/pdf",
            payload=b"%PDF account private",
        )

        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n'))
        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Convert the PDF"})
        list(response.streaming_content)

        messages = json.dumps(self.requests[-1][2]["messages"])
        self.assertIn("current.pdf", messages)
        self.assertIn("converted.docx", messages)
        self.assertNotIn("other-private.pdf", messages)
        self.assertNotIn("other-account.pdf", messages)

    def test_explicit_cross_conversation_file_search_returns_owner_owned_source_metadata(self):
        from superharry.models import ChatInput, Conversation, Message

        current = Conversation.objects.create(owner=self.user, title="Current")
        Message.objects.create(conversation=current, role="user", content="Convert the receipt")

        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Uploaded records")
        match = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF owner data",
        )
        other_account = get_user_model().objects.create_user(username="search-other")
        other_source = Conversation.objects.create(owner=other_account, title="Private")
        other_prompt = Message.objects.create(conversation=other_source, role="user", content="Private upload")
        ChatInput.objects.create(
            owner=other_account,
            message=other_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF other account",
        )

        search = {
            "choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
                "name": "search_files",
                "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
            }}]}}]
        }
        self.gateway_responses.append((200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"I found the receipt PDF."}}]}\n\ndata: [DONE]\n\n'))

        response = self.client.post(
            f"/chat/{current.pk}/send/",
            {"message": "Find my receipt PDF and convert it"},
        )
        events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        self.assertEqual(len(self.requests), 2)
        followup_messages = self.requests[-1][2]["messages"]
        tool_result = json.dumps(followup_messages)
        self.assertIn("receipt.pdf", tool_result)
        self.assertIn("Taxes", tool_result)
        self.assertIn(str(match.pk), tool_result)
        self.assertNotIn("other account", tool_result)
        self.assertNotIn("Private", tool_result)

    def test_explicit_search_and_use_of_clear_cross_conversation_match_reaches_converter(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Uploaded receipt")
        match = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF cross conversation",
        )

        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
        }}]}}]}
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx"}),
                "input_ids": [match.pk],
            }),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "The receipt was converted."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Created receipt.docx."}):
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Find my receipt PDF and convert it"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        payload = SkillOutbox.objects.get().payload
        input_files = payload["input_files"]
        self.assertEqual(len(input_files), 1)
        self.assertEqual(input_files[0]["id"], match.pk)
        self.assertEqual(input_files[0]["name"], "receipt.pdf")

    def test_explicit_cross_conversation_search_choice_persists_for_ordinal_follow_up(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Uploaded records")
        ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="second.pdf",
            media_type="application/pdf",
            payload=b"%PDF second",
        )
        displayed_first = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="first.pdf",
            media_type="application/pdf",
            payload=b"%PDF first",
        )

        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "pdf"}),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "I found the PDF choices."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        response = self.client.post(f"/chat/{current.pk}/send/", {"message": "Search for my PDFs"})
        list(response.streaming_content)

        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx"}),
            }),
        }}]}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Created first.docx."}):
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Convert the first one"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        payload = SkillOutbox.objects.get().payload
        self.assertEqual(payload["input_files"][0]["id"], displayed_first.pk)

    def test_persisted_cross_conversation_choice_rejects_stale_id(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Uploaded records")
        stale = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF stale",
        )
        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "Search complete."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        response = self.client.post(f"/chat/{current.pk}/send/", {"message": "Find the receipt"})
        list(response.streaming_content)

        stale_id = stale.pk
        stale.delete()
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx"}),
                "input_ids": [stale_id],
            }),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Convert the first one"},
            )
            list(response.streaming_content)

        self.assertFalse(SkillOutbox.objects.exists())

    def test_persisted_cross_conversation_choice_rejects_foreign_id(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Owned record")
        ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF owned",
        )
        foreign_user = get_user_model().objects.create_user(username="foreign-choice-user")
        foreign_source = Conversation.objects.create(owner=foreign_user, title="Private")
        foreign_prompt = Message.objects.create(conversation=foreign_source, role="user", content="Foreign record")
        foreign = ChatInput.objects.create(
            owner=foreign_user,
            message=foreign_prompt,
            name="private.pdf",
            media_type="application/pdf",
            payload=b"%PDF foreign",
        )

        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "Search complete."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        response = self.client.post(f"/chat/{current.pk}/send/", {"message": "Find the receipt"})
        list(response.streaming_content)

        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx"}),
                "input_ids": [foreign.pk],
            }),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Convert the private first one"},
            )
            list(response.streaming_content)

        self.assertFalse(SkillOutbox.objects.exists())

    def test_persisted_cross_conversation_choice_rejects_different_operation(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox, VmSkill

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Owned record")
        match = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF owned",
        )
        skill = VmSkill.objects.create(
            owner=self.user,
            name="file-reader",
            purpose="Read files",
            instructions="Read",
            files={"main.py": "print(input())"},
        )

        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "Search complete."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        response = self.client.post(f"/chat/{current.pk}/send/", {"message": "Find the receipt"})
        list(response.streaming_content)

        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "read", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": skill.name,
                "input": "Read the selected PDF",
                "input_ids": [match.pk],
            }),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Read the first one"},
            )
            list(response.streaming_content)

        self.assertFalse(SkillOutbox.objects.exists())

    def test_cross_conversation_match_does_not_authorize_a_different_skill_operation(self):
        from superharry.models import ChatInput, Conversation, Message, SkillRun, VmSkill

        current = Conversation.objects.create(owner=self.user, title="Current")
        source = Conversation.objects.create(owner=self.user, title="Taxes")
        source_prompt = Message.objects.create(conversation=source, role="user", content="Uploaded receipt")
        match = ChatInput.objects.create(
            owner=self.user,
            message=source_prompt,
            name="receipt.pdf",
            media_type="application/pdf",
            payload=b"%PDF cross conversation",
        )
        skill = VmSkill.objects.create(
            owner=self.user,
            name="file-reader",
            purpose="Read files",
            instructions="Read",
            files={"main.py": "print(input())"},
        )

        search = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "search", "function": {
            "name": "search_files",
            "arguments": json.dumps({"query": "receipt", "use": "pdf-to-docx"}),
        }}]}}]}
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "read", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "file-reader",
                "input": "Read the selected PDF",
                "input_ids": [match.pk],
            }),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "The file was read."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(search).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post("/skills/file-reader/prepare/", {"entrypoint": "main.py"})
            skill.refresh_from_db()
            (Path(directory) / f"{skill.preparation.job_id}.skill-result").write_text('{"status":"complete"}')
            response = self.client.post(
                f"/chat/{current.pk}/send/",
                {"message": "Find my receipt PDF and convert it"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertFalse(SkillRun.objects.filter(owner=self.user, skill_name=skill.name).exists())

    def test_csv_skill_reuses_an_earlier_conversation_attachment(self):
        from superharry.models import ChatInput, Conversation, Message, SkillRun
        conversation = Conversation.objects.create(owner=self.user, title='CSV')
        prompt = Message.objects.create(conversation=conversation, role='user', content='Earlier upload')
        item = ChatInput.objects.create(owner=self.user, message=prompt, name='sales.csv', media_type='text/plain', payload=b'a\n1\n')
        args = json.dumps({'name': 'csv-summary', 'input': str(item.pk)})
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'csv', 'function': {'name': 'invoke_skill', 'arguments': args}}]}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(f'/chat/{conversation.pk}/send/', {'message': 'Summarize sales.csv'})
            list(response.streaming_content)
            self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name='csv-summary').exists())

    def test_skill_cannot_select_generated_file_from_another_conversation(self):
        from superharry.models import Conversation, Message, SkillArtifact, SkillRun, VmSkill
        skill = VmSkill.objects.create(owner=self.user, name='file-reader', purpose='Read', instructions='Read', files={'main.py': 'print(input())'})
        other = Conversation.objects.create(owner=self.user, title='Other')
        reply = Message.objects.create(conversation=other, role='assistant', content='Private')
        prior = SkillRun.objects.create(owner=self.user, reply=reply, skill_name='old', repository_skill=True)
        artifact = SkillArtifact.objects.create(run=prior, name='private.txt', payload=b'private')
        event = {'choices': [{'delta': {'tool_calls': [{'index': 0, 'id': 'file', 'function': {'name': 'invoke_skill', 'arguments': json.dumps({'name': skill.name, 'input': 'Read', 'artifact_ids': [artifact.pk]})}}]}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(event).encode() + b'\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post('/skills/file-reader/prepare/', {'entrypoint': 'main.py'})
            skill.refresh_from_db()
            (Path(directory) / f'{skill.preparation.job_id}.skill-result').write_text('{"status":"complete"}')
            response = self.client.post('/chat/send/', {'message': 'Read private.txt'})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.filter(skill=skill).exists())

    def test_multiple_attachments_are_private_and_removed_with_conversation(self):
        from superharry.models import Conversation
        files = [SimpleUploadedFile('table.csv', b'a,b\n1,2\n'), SimpleUploadedFile('report.pdf', b'%PDF synthetic')]
        response = self.client.post('/chat/send/', {'message': 'Save these', 'attachment': files})
        list(response.streaming_content)
        conversation = Conversation.objects.get(pk=response['X-Conversation-Id'])
        items = list(ChatInput.objects.filter(message__conversation=conversation).order_by('pk'))
        self.assertEqual([item.name for item in items], ['table.csv', 'report.pdf'])
        self.assertContains(self.client.get(response['Location']), 'aria-label="Conversation attachments"')
        self.assertContains(self.client.get(response['Location']), 'report.pdf')
        self.assertContains(self.client.get(response['Location']), f'/inputs/{items[1].pk}/download/')
        self.assertEqual(self.client.get(f'/inputs/{items[1].pk}/download/').content, b'%PDF synthetic')
        other = Client()
        other.force_login(get_user_model().objects.create_user(username='attachment-other'))
        self.assertEqual(other.get(f'/inputs/{items[1].pk}/download/').status_code, 404)
        conversation.delete()
        self.assertFalse(ChatInput.objects.filter(pk__in=[item.pk for item in items]).exists())

    def test_attachment_limits_reject_without_saving(self):
        from superharry.models import ChatInput
        with self.settings(CHAT_ATTACHMENT_MAX_COUNT=1, CHAT_ATTACHMENT_MAX_BYTES=3):
            files = [SimpleUploadedFile('a.txt', b'a'), SimpleUploadedFile('b.txt', b'b')]
            self.assertEqual(self.client.post('/chat/send/', {'message': 'test', 'attachment': files}).status_code, 400)
            self.assertEqual(self.client.post('/chat/send/', {'message': 'test', 'attachment': SimpleUploadedFile('large.txt', b'1234')}).status_code, 400)
        self.assertFalse(ChatInput.objects.exists())

    def test_direct_upload_from_new_chat_creates_only_after_a_successful_source_upload(self):
        from superharry.models import ChatInput, Conversation

        with self.settings(CHAT_ATTACHMENT_MAX_BYTES=3):
            rejected = self.client.post(
                '/chat/sources/upload/',
                {'attachment': SimpleUploadedFile('large.txt', b'too large')},
            )
            self.assertEqual(rejected.status_code, 400)
            self.assertFalse(Conversation.objects.exists())
            self.assertFalse(ChatInput.objects.exists())

        with TemporaryDirectory() as directory, self.settings(
            CONVERSATION_WORKSPACE_ROOT=directory,
            CHAT_ATTACHMENT_MAX_BYTES=1024,
        ):
            response = self.client.post(
                '/chat/sources/upload/',
                {'attachment': SimpleUploadedFile('source.txt', b'owned source')},
            )
            self.assertEqual(response.status_code, 200)
            payload = response.json()
            conversation = Conversation.objects.get(pk=payload['conversation_id'])
            source = ChatInput.objects.get(conversation=conversation)
            self.assertEqual(source.name, 'source.txt')
            self.assertEqual(payload['title'], 'source.txt')
            self.assertEqual(payload['redirect_url'], f'/chat/{conversation.pk}/')
            self.assertEqual(conversation.messages.count(), 0)
            self.assertEqual(
                (Path(directory) / str(self.user.pk) / str(conversation.pk) / 'committed' / 'input' / 'source.txt').read_bytes(),
                b'owned source',
            )
            page = self.client.get(f"/chat/{conversation.pk}/")
            self.assertContains(page, 'Sources')
            self.assertContains(page, 'source.txt')
            self.assertContains(page, 'Files')

    def test_direct_upload_for_existing_conversation_is_owner_scoped_and_assistant_idle(self):
        from superharry.models import ChatInput, Conversation

        conversation = Conversation.objects.create(owner=self.user, title='Direct source')
        response = self.client.post(
            f'/chat/{conversation.pk}/sources/upload/',
            {'attachment': SimpleUploadedFile('table.csv', b'a,b\n1,2\n')},
        )
        self.assertEqual(response.status_code, 200)
        source = ChatInput.objects.get(conversation=conversation)
        self.assertIsNone(source.message)
        self.assertEqual(conversation.messages.count(), 0)
        self.assertContains(self.client.get(f'/chat/{conversation.pk}/'), 'table.csv')

        other = Client()
        other.force_login(get_user_model().objects.create_user(username='direct-source-other'))
        denied = other.post(
            f'/chat/{conversation.pk}/sources/upload/',
            {'attachment': SimpleUploadedFile('private.txt', b'private')},
        )
        self.assertEqual(denied.status_code, 404)

    def test_legacy_selected_skill_is_sent_with_the_message(self):
        page = self.client.get('/')
        self.assertContains(page, 'value="summarize"')
        self.assertEqual(len(self.requests), 0)
        response = self.client.post('/chat/send/', {'message': 'Help me', 'selected_skill': 'summarize'})
        list(response.streaming_content)
        self.assertIn('"name": "summarize"', self.requests[-1][2]['messages'][1]['content'])
        self.assertIn('Use it for this request', self.requests[-1][2]['messages'][1]['content'])
        self.assertContains(self.client.get(response['Location']), '/summarize')
        self.assertEqual(self.client.post('/chat/send/', {'message': 'Help', 'selected_skill': 'missing'}).status_code, 400)

    def test_contextual_skill_mentions_are_requests_without_legacy_selector(self):
        response = self.client.post('/chat/send/', {'message': '/summarize please summarize this'})
        self.assertEqual(response.status_code, 200)
        list(response.streaming_content)
        self.assertIn('does not by itself authorize or trigger code execution', self.requests[-1][2]['messages'][1]['content'])

    def test_chat_renders_skill_insertion_menu_without_separate_selection(self):
        page = self.client.get('/')
        self.assertContains(page, 'id="skill-menu-search"')
        self.assertNotContains(page, 'id="selected-skill"')
        self.assertNotContains(page, 'id="selected-skill-label"')

    def test_permission_mode_persists_for_new_turns_until_revoked(self):
        from superharry.models import Message

        response = self.client.post("/chat/send/", {"message": "First turn", "permission_mode": "full"})
        list(response.streaming_content)
        first = Message.objects.get(role="user")
        self.assertTrue(first.full_access)
        url = f"/chat/{first.conversation_id}/"
        response = self.client.post(url + "send/", {"message": "Second turn"})
        list(response.streaming_content)
        self.assertTrue(Message.objects.get(content="Second turn").full_access)
        self.assertIn("Full access is enabled", json.dumps(self.requests[-1][2]["messages"]))
        self.client.post(url + "permissions/", {"permission_mode": "interactive"})
        current = self.client.get(url + "permissions/").json()
        self.assertEqual(current["permission_mode"], "interactive")
        self.assertTrue(current["csrf_token"])
        conflict = self.client.post(url + "send/", {
            "message": "Stale tab", "permission_mode": "full",
        })
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(conflict.json()["permission_mode"], "interactive")
        self.assertFalse(Message.objects.filter(content="Stale tab").exists())
        response = self.client.post(url + "send/", {"message": "Third turn"})
        list(response.streaming_content)
        self.assertFalse(Message.objects.get(content="Third turn").full_access)
        self.assertNotIn("Full access is enabled", json.dumps(self.requests[-1][2]["messages"]))

    def test_playwright_auto_accept_dispatches_public_reads_only_for_opted_in_chat(self):
        from superharry.models import SkillRun
        from superharry.browser_tasks import consent_is_current

        for value in ("https://example.com/", "public search question"):
            request_start = len(self.requests)
            args = json.dumps({"name": "playwright", "input": value})
            event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "read", "function": {
                "name": "invoke_skill", "arguments": args,
            }}]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
            outcome = {"status": "complete", "output": "Page excerpt", "citations": ["https://example.org/source"]}
            with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
                "superharry.skill_lifecycle.execution_outcome", return_value=outcome
            ):
                with self.captureOnCommitCallbacks(execute=True):
                    response = self.client.post("/chat/send/", {
                        "message": value, "selected_skill": "playwright", "permission_mode": "full",
                    })
                    list(response.streaming_content)
                run = SkillRun.objects.latest("pk")
                self.assertEqual(run.outbox.state, "pending")
                payload = run.outbox.payload
                self.assertFalse(payload["browser_handoff"])
                self.assertNotIn("search_query", payload)
                self.assertTrue(consent_is_current(Path(directory), run.job_id, self.user.pk,
                                                   payload["_browser_consent_token"]))
                self.assertNotIn("waiting for your task-specific approval", run.reply.content)
                followups = [message for _, _, body in self.requests[request_start:]
                             for message in body.get("messages", []) if message["role"] == "tool"]
                self.assertIn("https://example.org/source", json.dumps(followups))
                checked = 'value="full" selected'
                self.assertContains(self.client.get(f"/chat/{run.reply.conversation_id}/"), checked)
                self.assertNotContains(self.client.get("/"), checked)

    def test_live_browser_failure_reaches_agent_then_changed_query_and_download_succeed(self):
        from superharry.models import SkillRun

        download = json.dumps({"url": "https://example.org/dog.jpg", "filename": "dog.jpg"})
        for index, (name, value) in enumerate([
            ("playwright", "dog image"), ("playwright", "puppy photo"), ("download", download),
        ]):
            args = json.dumps({"name": name, "input": value})
            event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": str(index), "function": {
                "name": "invoke_skill", "arguments": args,
            }}]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Recovered."}}]}\n\ndata: [DONE]\n\n'))
        outcomes = [
            {"status": "failed", "stage": "synthesis", "reason": "search_answer_unavailable"},
            {"status": "complete", "output": "https://example.org/dog.jpg", "citations": ["https://example.org/"]},
            {"status": "complete", "output": "Downloaded dog.jpg"},
        ]
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3), patch(
            "superharry.skill_lifecycle.execution_outcome", side_effect=[item for item in outcomes for _ in range(2)]
        ):
            response = self.client.post("/chat/send/", {
                "message": "Find and download a puppy photo", "permission_mode": "full", "live_skills": "1",
            })
            events = [json.loads(chunk) for chunk in response.streaming_content]
            self.assertTrue(any(event.get("text") == "Recovered." for event in events), events)
            self.assertEqual(SkillRun.objects.filter(owner=self.user).count(), 3)
            failure = json.loads(self.requests[1][2]["messages"][-1]["content"])
            self.assertEqual(failure["reason"], "search_answer_unavailable")
            self.assertEqual(failure["stage"], "synthesis")
            self.assertTrue(failure["retryable"])
            self.assertIn("Downloaded dog.jpg", self.requests[3][2]["messages"][-1]["content"])

    def test_failed_image_search_guides_single_subject_retry(self):
        self.queue_browser_query("images: 5 dog breeds")
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Retry."}}]}\n\ndata: [DONE]\n\n'))
        outcome = {"status": "failed", "stage": "search", "reason": "no_search_results"}
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
            "superharry.skill_lifecycle.execution_outcome", return_value=outcome,
        ):
            response = self.client.post("/chat/send/", {
                "message": "Find dog pictures", "permission_mode": "full", "live_skills": "1",
            })
            b"".join(response.streaming_content)
            failure = json.loads(self.requests[1][2]["messages"][-1]["content"])
            self.assertTrue(failure["retryable"])
            self.assertIn("images: Labrador retriever", failure["guidance"])

    def test_download_rejects_skill_name(self):
        from superharry.models import SkillRun

        args = json.dumps({"name": "download", "input": "playwright"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "download", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Retry."}}]}\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=1):
            response = self.client.post("/chat/send/", {
                "message": "Download the photo", "selected_skill": "download", "live_skills": "1",
            })
            b"".join(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())
            failure = json.loads(self.requests[1][2]["messages"][-1]["content"])
            self.assertEqual(failure["error_code"], "invalid_download_input")
            self.assertTrue(failure["retryable"])

    def test_live_download_timeout_explains_expiry_without_retry(self):
        args = json.dumps({"name": "download", "input": json.dumps({
            "url": "https://example.org/dog.jpg", "filename": "dog.jpg",
        })})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "download", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Approval expired."}}]}\n\ndata: [DONE]\n\n'))
        outcome = {"status": "failed", "reason": "approval_timeout", "message": "Approval expired after four hours."}
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
            "superharry.skill_lifecycle.execution_outcome", return_value=outcome
        ):
            response = self.client.post("/chat/send/", {
                "message": "Download the photo", "selected_skill": "download", "live_skills": "1",
            })
            self.assertIn("Approval expired.", b"".join(response.streaming_content).decode())
            body = self.requests[1][2]
            self.assertFalse(body.get("tools"))
            failure = json.loads(body["messages"][-1]["content"])
            self.assertFalse(failure["retryable"])
            self.assertEqual(failure["reason"], "approval_timeout")
            self.assertEqual(failure["message"], outcome["message"])

    def test_live_browser_denial_allows_only_an_explanation(self):
        args = json.dumps({"name": "playwright", "input": "puppy photo"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Permission denied."}}]}\n\ndata: [DONE]\n\n'))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3):
            response = self.client.post("/chat/send/", {
                "message": "Find a puppy photo", "selected_skill": "playwright", "live_skills": "1",
            })
            events = iter(response.streaming_content)
            first = next(json.loads(chunk) for chunk in events if b'"run_status"' in chunk)
            identifier = first["run_status"]["job_id"]
            decision = self.client.post(f"/skill-runs/{identifier}/browser-decision/", {"decision": "deny"})
            self.assertEqual(decision.status_code, 302)
            self.assertIn("Permission denied.", b"".join(events).decode())
            body = self.requests[1][2]
            self.assertFalse(body.get("tools"))
            failure = json.loads(body["messages"][-1]["content"])
            self.assertFalse(failure["retryable"])
            self.assertEqual(failure["reason"], "browser_consent_denied")

    def queue_browser_query(self, query):
        args = json.dumps({"name": "playwright", "input": query})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

    def test_playwright_stops_after_repeated_malformed_searches(self):
        from superharry.models import SkillRun

        self.queue_browser_query('{"name":"download","input":"dog"}')
        self.queue_browser_query('{"input": {"query":"dog photo"}}')
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": "Find a dog photo", "selected_skill": "playwright", "live_skills": "1",
            })
            b"".join(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())
            self.assertEqual(len(self.requests), 3)
            self.assertNotIn("tools", self.requests[-1][2])
            self.assertIn("Stop retrying", json.dumps(self.requests[-1][2]["messages"]))

    def test_playwright_normalizes_chat_91_before_approval(self):
        from superharry.models import SkillRun

        self.queue_browser_query(json.dumps({
            "name": "playwright", "input": "dog breed image", "search_keywords": "Newfoundland dog photo",
        }))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3):
            response = self.client.post("/chat/send/", {
                "message": "Find a dog photo", "selected_skill": "playwright", "live_skills": "1",
            })
            self.addCleanup(response.close)
            next(chunk for chunk in response.streaming_content if b'"run_status"' in chunk)
            self.assertEqual(SkillRun.objects.get().execution_payload["search_query"], "Newfoundland dog photo")
            response.close()

    def test_playwright_rejects_nested_action_then_routes_image_search(self):
        from urllib.parse import parse_qs, urlsplit
        from superharry.models import SkillRun

        self.queue_browser_query('{"name":"playwright","input":"dog","action_request":"submit"}')
        self.queue_browser_query("images: Newfoundland dog & cat")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3):
            response = self.client.post("/chat/send/", {
                "message": "Find a dog photo", "selected_skill": "playwright", "live_skills": "1",
            })
            self.addCleanup(response.close)
            next(chunk for chunk in response.streaming_content if b'"run_status"' in chunk)
            self.assertIn("invalid_browser_input", json.dumps(self.requests[1][2]["messages"]))
            url = urlsplit(SkillRun.objects.get().execution_payload["target_url"])
            self.assertEqual(url.hostname, "commons.wikimedia.org")
            self.assertEqual(parse_qs(url.query)["gsrsearch"], ["Newfoundland dog & cat"])
            response.close()

    def test_live_search_rephrases_verbose_input_before_approval(self):
        from superharry.models import SkillRun, SkillOutbox, ChatSubmission

        self.queue_browser_query("Find a public image of a puppy and return the exact link to the file and the original source page with a short description")
        self.queue_browser_query("puppy photo")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3):
            response = self.client.post("/chat/send/", {
                "message": "Find a puppy photo", "selected_skill": "playwright", "live_skills": "1",
            })
            self.addCleanup(response.close)
            next(chunk for chunk in response.streaming_content if b'"run_status"' in chunk)
            self.assertIn("verbose_search_query", json.dumps(self.requests[1][2]["messages"]))
            run = SkillRun.objects.get()
            self.assertEqual(run.execution_payload["search_query"], "puppy photo")
            response.close()
            self.assertFalse(SkillOutbox.objects.exists())
            self.assertFalse(ChatSubmission.objects.get().active)

    def test_interrupted_live_approval_expires_on_restart_and_retry_stays_live(self):
        from django.core.management import call_command
        from superharry.models import SkillRun, SkillOutbox

        self.queue_browser_query("puppy photo")
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=3):
            response = self.client.post("/chat/send/", {
                "message": "Find a puppy photo", "selected_skill": "playwright", "live_skills": "1",
            })
            self.addCleanup(response.close)
            next(chunk for chunk in response.streaming_content if b'"run_status"' in chunk)
            run = SkillRun.objects.get()
            call_command("recover_chat_attempts")
            self.assertFalse(SkillOutbox.objects.filter(execution=run).exists())
            decision = self.client.post(f"/skill-runs/{run.job_id}/browser-decision/",
                                        {"decision": "approve"}, HTTP_ACCEPT="application/json")
            self.assertEqual(decision.status_code, 409)
            response.close()
            self.queue_browser_query("puppy photo")
            retry = self.client.post(response["Location"] + f"retry/{run.reply_id}/", {"live_skills": "1"})
            self.addCleanup(retry.close)
            next(chunk for chunk in retry.streaming_content if b'"run_status"' in chunk)
            replacement = SkillRun.objects.latest("pk")
            self.assertTrue(replacement.execution_payload["live_chat"])
            self.assertNotEqual(replacement.job_id, run.job_id)
            self.assertEqual(replacement.outbox.state, "awaiting_consent")
            retry.close()

    def test_live_browser_waits_for_approval_then_resumes_with_evidence(self):
        from superharry.models import SkillRun

        args = json.dumps({"name": "playwright", "input": "puppy photo"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Here is the puppy."}}]}\n\ndata: [DONE]\n\n'))
        result = {"status": "complete", "output": "https://example.org/dog.jpg", "citations": ["https://example.org/"]}
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0), patch(
            "superharry.skill_lifecycle.execution_outcome", side_effect=[None, None, result]
        ):
            response = self.client.post("/chat/send/", {
                "message": "Find a puppy photo", "selected_skill": "playwright", "live_skills": "1",
            })
            events = iter(response.streaming_content)
            first = next(json.loads(chunk) for chunk in events if b'"run_status"' in chunk)
            run = SkillRun.objects.get(job_id=first["run_status"]["job_id"])
            self.assertEqual(run.outbox.state, "awaiting_consent")
            blocked = self.client.post(f"/chat/{run.reply.conversation_id}/send/", {"message": "Another request"})
            self.assertEqual(blocked.status_code, 409)
            self.assertTrue(blocked.json()["active_reply"]["awaiting_approval"])
            self.assertEqual(blocked.json()["active_reply"]["conversation_id"], run.reply.conversation_id)
            self.assertEqual(len(self.requests), 1)
            decision = self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {"decision": "approve"})
            self.assertEqual(decision.status_code, 302)
            self.assertIn("Here is the puppy.", b"".join(events).decode())
            self.assertIn("dog.jpg", json.dumps(self.requests[1][2]["messages"]))
            self.assertNotIn("is running", SkillRun.objects.get(pk=run.pk).reply.content)

    def test_playwright_run_waits_for_owner_approval_and_revokes_consent_on_cancel(self):
        from superharry.models import SkillOutbox, SkillRun

        args = json.dumps({"name": "playwright", "input": "https://example.com/"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": "Open https://example.com/ and tell me what it says.",
                "selected_skill": "playwright",
            })
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
            outbox = SkillOutbox.objects.get(execution=run)
            self.assertEqual(outbox.state, "awaiting_consent")
            self.assertEqual(outbox.payload, {"runtime": "playwright-browser", "target_url": "https://example.com/",
                                              "browser_handoff": False})
            self.assertEqual(run.execution_payload["target_url"], "https://example.com/")
            self.assertFalse((Path(directory) / f"{run.job_id}.skill-input").exists())
            self.assertContains(self.client.get(f"/skill-runs/{run.job_id}/"), "Approve read-only browsing for this task")
            self.assertContains(self.client.get(f"/skill-runs/{run.job_id}/"), "https://example.com/")

            other_client = Client()
            other_client.force_login(get_user_model().objects.create_user(username="browser-other"))
            self.assertEqual(other_client.get(f"/skill-runs/{run.job_id}/").status_code, 404)
            self.assertEqual(other_client.get(f"/skill-runs/{run.job_id}/artifacts/").status_code, 404)
            self.assertEqual(other_client.post(f"/skill-runs/{run.job_id}/browser-decision/", {"decision": "approve"}).status_code, 404)

            with patch("superharry.skill_views.dispatch_one") as dispatch:
                with self.captureOnCommitCallbacks(execute=True):
                    self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                        "decision": "approve",
                    }).status_code, 302)
                self.assertRedirects(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                    "decision": "approve",
                }), f"/skill-runs/{run.job_id}/", fetch_redirect_response=False)
                dispatch.assert_called_once_with(run.job_id)
            outbox.refresh_from_db()
            self.assertEqual(outbox.state, "pending")
            self.assertEqual(outbox.payload["_browser_owner_id"], self.user.pk)
            consent = json.loads((Path(directory) / f"{run.job_id}.browser-consent").read_text(encoding="utf-8"))
            self.assertEqual(consent["owner_id"], self.user.pk)
            self.assertEqual(consent["token"], outbox.payload["_browser_consent_token"])
            self.assertNotIn("token", run.execution_payload)

            self.assertContains(self.client.get(f"/skill-runs/{run.job_id}/"), "Stop this browser task")
            self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                "decision": "cancel",
            }).status_code, 302)
            run.refresh_from_db()
            self.assertEqual(run.lifecycle, "cancelled")
            self.assertFalse((Path(directory) / f"{run.job_id}.browser-consent").exists())
            self.assertFalse(SkillOutbox.objects.filter(job_id=run.job_id).exists())
            result = json.loads((Path(directory) / f"{run.job_id}.skill-result").read_text(encoding="utf-8"))
            self.assertEqual(result["reason"], "browser_cancelled")

    def test_agent_prepared_playwright_action_requires_explicit_handoff_and_discloses_scope(self):
        from superharry.models import SkillOutbox, SkillRun

        action_request = "Set my display name to Ada"
        args = json.dumps({
            "name": "playwright", "input": "https://example.com/profile",
            "action_request": action_request,
        })
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser-action", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": "Change my profile display name to Ada at https://example.com/profile",
                "permission_mode": "full",
                "selected_skill": "playwright",
            })
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
            outbox = SkillOutbox.objects.get(execution=run)
            approval = self.client.get(f"/skill-runs/{run.job_id}/")
            self.assertContains(approval, action_request)
            self.assertContains(approval, "HTTPS browser handoff")
            self.assertContains(approval, "up to five relevant links with GET in your authenticated session")
            self.assertContains(approval, "authenticated page text may contain private account information")
            self.assertContains(approval, "test/free-model")
            self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                "decision": "approve",
            }).status_code, 400, "Agent preparation must require explicit HTTPS handoff consent")

            with patch("superharry.skill_views.dispatch_one") as dispatch:
                with self.captureOnCommitCallbacks(execute=True):
                    self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                        "decision": "approve", "owner_handoff": "on", "continue_with_model": "on",
                    }).status_code, 302)
                dispatch.assert_called_once_with(run.job_id)
            outbox.refresh_from_db()
            self.assertEqual(outbox.payload["action_request"], action_request)
            self.assertEqual(outbox.payload["action_route_id"], "test/free-model")
            self.assertIs(outbox.payload["browser_handoff"], True)
            self.assertIs(outbox.payload["continue_with_model"], True)
            run.refresh_from_db()
            self.assertEqual(run.execution_payload["action_request"], action_request)
            self.assertIs(run.execution_payload["continue_with_model"], True)
            self.assertEqual(run.execution_payload["answer_route_id"], "test/free-model")

    def test_playwright_denial_does_not_dispatch_or_retain_consent(self):
        from superharry.models import SkillOutbox, SkillRun

        args = json.dumps({"name": "playwright", "input": "https://example.com/"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": "Read the public page https://example.com/", "selected_skill": "playwright",
            })
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
            self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                "decision": "approve", "continue_with_model": "on",
            }).status_code, 400, "Authenticated page sharing must also require HTTPS handoff consent")
            with patch("superharry.skill_views.dispatch_one") as dispatch:
                self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                    "decision": "deny",
                }).status_code, 302)
                dispatch.assert_not_called()
            self.assertFalse(SkillOutbox.objects.filter(job_id=run.job_id).exists())
            self.assertFalse((Path(directory) / f"{run.job_id}.browser-consent").exists())
            self.assertFalse((Path(directory) / f"{run.job_id}.skill-input").exists())
            result = json.loads((Path(directory) / f"{run.job_id}.skill-result").read_text(encoding="utf-8"))
            self.assertEqual(result["reason"], "browser_consent_denied")

    def test_inline_network_approval_is_owner_scoped_one_use_and_bound_to_request(self):
        import hashlib
        from uuid import uuid4
        from superharry.models import SkillRun

        job = SkillRun.objects.create(owner=self.user, repository_skill=True, skill_name="download")
        request_id = uuid4()
        base = f"/skill-runs/{job.job_id}/"
        url = base + f"network/{request_id}/"
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            prefix = Path(directory) / str(job.job_id)
            prefix.with_suffix(".skill-running").write_text("{}")
            raw = json.dumps({"method": "GET", "url": "https://example.org/dog.png", "body": "<script>bad()</script>"}).encode()
            prefix.with_suffix(f".{request_id}.network-request").write_bytes(raw)
            approval = self.client.get(base + "artifacts/").json()["approval"]
            self.assertIn(url, approval["html"])
            self.assertIn("https://example.org/dog.png", approval["html"])
            self.assertNotIn("<script>", approval["html"])
            body = {"decision": "approve", "digest": hashlib.sha256(raw).hexdigest()}
            other = Client()
            other.force_login(get_user_model().objects.create_user(username="other-download"))
            self.assertEqual(other.post(url, body, HTTP_ACCEPT="application/json").status_code, 404)
            self.assertEqual(self.client.post(url, dict(body, digest="stale"), HTTP_ACCEPT="application/json").status_code, 409)
            self.assertEqual(self.client.post(url, body, HTTP_ACCEPT="application/json").json(), {"decision": "approve"})
            self.assertIsNone(self.client.get(base + "artifacts/").json()["approval"])
            self.assertEqual(self.client.post(url, body, HTTP_ACCEPT="application/json").status_code, 409)

    def test_playwright_search_requires_approval_and_keeps_query_out_of_worker_spool(self):
        from superharry.models import SkillOutbox, SkillRun

        query = "public library opening hours"
        args = json.dumps({"name": "playwright", "input": query})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": f"Search for {query}", "selected_skill": "playwright",
            })
            events = [json.loads(chunk) for chunk in response.streaming_content]
            run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
            status_url = f"/skill-runs/{run.job_id}/artifacts/"
            self.assertTrue(any(e.get("run_status", {}).get("status_url") == status_url for e in events))
            approval = self.client.get(status_url).json()["approval"]
            self.assertIn(query, approval["html"])
            self.assertIn("Mwmbl", approval["html"])
            self.assertIn("csrfmiddlewaretoken", approval["html"])
            outbox = SkillOutbox.objects.get(execution=run)
            self.assertEqual(outbox.state, "awaiting_consent")
            self.assertEqual(run.execution_payload["search_query"], query)
            self.assertEqual(outbox.payload["search_query"], query)
            self.assertFalse((Path(directory) / f"{run.job_id}.skill-input").exists())
            approval_page = self.client.get(f"/skill-runs/{run.job_id}/")
            self.assertContains(approval_page, query)
            self.assertContains(approval_page, "Mwmbl")
            self.assertContains(approval_page, "CC BY-NC-SA 4.0")
            with patch("superharry.skill_views.dispatch_one") as dispatch:
                with self.captureOnCommitCallbacks(execute=True):
                    approved = self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                        "decision": "approve",
                    }, HTTP_ACCEPT="application/json")
                self.assertEqual(approved.json(), {"decision": "approve"})
                self.assertIsNone(self.client.get(status_url).json()["approval"])
                self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                    "decision": "approve",
                }, HTTP_ACCEPT="application/json").status_code, 409)
                dispatch.assert_called_once_with(run.job_id)
            outbox.refresh_from_db()
            self.assertEqual(outbox.payload["search_task"], True)
            self.assertNotIn("search_query", outbox.payload)
            self.assertNotIn("target_urls", outbox.payload)
            self.assertEqual(run.execution_payload["search_query"], query)
            self.assertFalse((Path(directory) / f"{run.job_id}.skill-input").exists())
            result = {"status": "complete", "output": "Public opening hours [1]", "citations": ["https://example.org/"]}
            (Path(directory) / f"{run.job_id}.skill-result").write_text(json.dumps(result))
            for _ in range(2):
                status = self.client.get(status_url).json()
                self.assertEqual(status["browser_result"]["output"], result["output"])
                self.assertIsNone(status["approval"])
            run.reply.refresh_from_db()
            self.assertEqual(run.reply.content.count(result["output"]), 1)

    def _enqueue_approved_search_for_host_tests(self, directory, query):
        from superharry.models import SkillOutbox, SkillRun
        from superharry.skill_jobs import enqueue

        args = json.dumps({"name": "playwright", "input": query})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {
            "message": f"Search for {query}", "selected_skill": "playwright",
        })
        list(response.streaming_content)
        run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
        outbox = SkillOutbox.objects.get(execution=run)
        with patch("superharry.skill_views.dispatch_one") as dispatch:
            with self.captureOnCommitCallbacks(execute=True):
                approved = self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {"decision": "approve"})
            self.assertEqual(approved.status_code, 302)
            dispatch.assert_called_once_with(run.job_id)
        outbox.refresh_from_db()
        self.assertEqual(outbox.state, "pending")
        enqueue(Path(directory), run.job_id, outbox.payload)
        return run

    def test_approved_search_expiry_before_host_dispatch_prevents_provider_and_browser_calls(self):
        from superharry.browser_tasks import consent_path
        from superharry.csv_protocol import read_limited, publish
        from scripts.run_skill_jobs import process_queue
        from time import time as current_time

        query = "synthetic expired search"
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            run = self._enqueue_approved_search_for_host_tests(directory, query)
            consent_file = consent_path(Path(directory), run.job_id)
            consent = json.loads(read_limited(consent_file, 2048))
            consent["expires_at"] = current_time() - 1
            publish(consent_file, json.dumps(consent).encode("ascii"), replace=True)
            mediator = type("Mediator", (), {"retrieve_browser": lambda *_args, **_kwargs: self.fail("Expired task made a provider or page request")})()
            with patch("scripts.run_skill_jobs.urllib.request.urlopen") as bridge_request, \
                    patch("scripts.run_skill_jobs.search_mwmbl_urls") as provider, \
                    patch("scripts.run_skill_jobs.run_skill") as browser_worker:
                process_queue(Path(directory), mediator=mediator)
            bridge_request.assert_not_called()
            provider.assert_not_called()
            browser_worker.assert_not_called()
            result = json.loads(read_limited(Path(directory) / f"{run.job_id}.skill-result", 100 * 1024))
            self.assertEqual(result["reason"], "browser_consent_expired")
            self.assertNotIn("citations", result)
            self.assertNotIn("output", result)
            self.assertFalse((Path(directory) / f"{run.job_id}.skill-running").exists())
            run.refresh_from_db()
            self.assertNotIn("citations", run.execution_payload)

    def test_approved_search_provider_failure_reports_without_synthesis_or_citations(self):
        from scripts.run_skill_jobs import process_queue
        from superharry.csv_protocol import read_limited

        query = "synthetic provider failure"

        class UnavailableMwmbl:
            calls = []

            def retrieve_browser(self, action, *, authorized=None, cancelled=None):
                self.calls.append(action)
                if cancelled is not None and cancelled.is_set():
                    raise PermissionError("Cancelled")
                if authorized is not None and not authorized():
                    raise PermissionError("Consent ended")
                return {"status": 503, "headers": {"content-type": "application/json"},
                        "body": b'{"error":"synthetic upstream outage"}'}

        mediator = UnavailableMwmbl()
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), \
                patch.dict(os.environ, {"MWMBL_SHARED_LEDGER_DIRECTORY": str(Path(directory) / "shared-ledger")}):
            run = self._enqueue_approved_search_for_host_tests(directory, query)
            with patch("scripts.run_skill_jobs.read_approved_search_query", return_value=query) as query_reader, \
                    patch("scripts.run_skill_jobs.run_skill") as browser_worker:
                process_queue(Path(directory), mediator=mediator)
            query_reader.assert_called_once()
            browser_worker.assert_not_called()
            self.assertEqual(len(mediator.calls), 1)
            self.assertEqual(mediator.calls[0]["method"], "GET")
            self.assertIn("q=synthetic+provider+failure", mediator.calls[0]["url"])
            result = json.loads(read_limited(Path(directory) / f"{run.job_id}.skill-result", 100 * 1024))
            self.assertEqual(result["reason"], "search_provider_unavailable")
            self.assertEqual(result["message"], "Mwmbl search returned HTTP 503.")
            self.assertNotIn("citations", result)
            self.assertNotIn("output", result)
            detail = self.client.get(f"/skill-runs/{run.job_id}/")
            self.assertContains(detail, "Mwmbl search could not run")
            self.assertContains(detail, "Mwmbl search returned HTTP 503.")
            self.assertNotContains(detail, "Verified source URLs")

    def test_playwright_result_page_renders_only_the_worker_citations(self):
        from superharry.models import Conversation, Message, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Browser citations")
        prompt = Message.objects.create(conversation=conversation, role=Message.Role.USER, content="Read page")
        reply = Message.objects.create(conversation=conversation, prompt=prompt, role=Message.Role.ASSISTANT, content="Task completed.")
        run = SkillRun.objects.create(
            owner=self.user, reply=reply, skill_name="playwright", repository_skill=True,
            execution_payload={"runtime": "playwright-browser", "target_url": "https://public.example/"},
        )
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            (Path(directory) / f"{run.job_id}.skill-result").write_text(json.dumps({
                "status": "complete", "output": "A public page.",
                "citations": ["https://public.example/article"],
            }), encoding="utf-8")
            page = self.client.get(f"/skill-runs/{run.job_id}/")
            self.assertContains(page, "Sources opened")
            self.assertContains(page, 'href="https://public.example/article"')
            self.assertNotContains(page, "https://unverified.example/")
            reply.refresh_from_db()
            self.assertIn("Read-only browser result", reply.content)
            self.assertIn("Verified source URLs:\n[1] https://public.example/article", reply.content)
            self.assertNotIn("unverified.example", reply.content)
            self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "https://public.example/article")

    def test_skill_mentions_are_deduplicated_persisted_and_sent_without_auto_execution(self):
        from superharry.models import Message, SkillRun
        from superharry.chat import skill_mentions_in_text

        prompt_text = "Review /summarize, mention /missing, and remember /summarize."
        self.assertEqual(skill_mentions_in_text(prompt_text), ["summarize", "missing"])
        response = self.client.post("/chat/send/", {"message": prompt_text})
        list(response.streaming_content)

        prompt = Message.objects.get(role=Message.Role.USER)
        self.assertEqual(prompt.selected_skills, ["summarize", "missing"])
        messages = self.requests[-1][2]["messages"]
        mention_context = next(message["content"] for message in messages if "prompt mentions these skills" in message["content"])
        descriptions = json.loads(mention_context.split("Mentions: ", 1)[1])
        self.assertEqual([item["name"] for item in descriptions], ["summarize", "missing"])
        self.assertTrue(descriptions[0]["available"])
        self.assertIn("instructions", descriptions[0])
        self.assertFalse(descriptions[1]["available"])
        self.assertIn("does not by itself authorize or trigger code execution", mention_context)
        self.assertEqual(SkillRun.objects.count(), 0)

        history = self.client.get(response["Location"])
        self.assertContains(history, 'class="skill-mention"')
        self.assertContains(history, 'class="skill-mention is-unavailable"')
        self.assertContains(history, prompt_text)

    def test_retry_preserves_available_and_unavailable_skill_mentions(self):
        from superharry.models import Message

        self.gateway_responses.append((503, b""))
        response = self.client.post(
            "/chat/send/", {"message": "Please consider /summarize and /missing."}
        )
        list(response.streaming_content)
        reply = Message.objects.get(role=Message.Role.ASSISTANT)
        prompt = reply.prompt
        self.assertEqual(prompt.selected_skills, ["summarize", "missing"])

        retry = self.client.post(f"/chat/{reply.conversation_id}/retry/{reply.pk}/")
        list(retry.streaming_content)

        messages = self.requests[-1][2]["messages"]
        mention_context = next(message["content"] for message in messages if "prompt mentions these skills" in message["content"])
        descriptions = json.loads(mention_context.split("Mentions: ", 1)[1])
        self.assertEqual([item["name"] for item in descriptions], ["summarize", "missing"])
        self.assertEqual(prompt.selected_skills, ["summarize", "missing"])

    def test_retry_preserves_selected_skill(self):
        self.gateway_responses.append((503, b''))
        response = self.client.post('/chat/send/', {'message': 'Help me', 'selected_skill': 'summarize'})
        list(response.streaming_content)
        from superharry.models import Message
        reply = Message.objects.get(role=Message.Role.ASSISTANT)
        retry = self.client.post(f'/chat/{reply.conversation_id}/retry/{reply.pk}/')
        list(retry.streaming_content)
        self.assertIn('"name": "summarize"', self.requests[-1][2]['messages'][1]['content'])

    def test_assistant_attempt_streams_and_saves_generic_reasoning_activity(self):
        from superharry.models import Message

        self.gateway_responses.append((
            200,
            b'data: {"choices":[{"delta":{"reasoning":"private chain"}}]}\n\n'
            b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
            b'data: [DONE]\n\n',
        ))
        response = self.client.post("/chat/send/", {"message": "Think briefly"})
        events = [json.loads(chunk) for chunk in response.streaming_content]

        reply = Message.objects.get(role=Message.Role.ASSISTANT)
        self.assertTrue(any(event.get("activity", {}).get("kind") == "reasoning" for event in events))
        reasoning_rows = [row for row in reply.activity if row.get("kind") == "reasoning"]
        self.assertEqual(len(reasoning_rows), 1)
        self.assertEqual(reasoning_rows[0]["state"], "complete")
        self.assertGreaterEqual(reasoning_rows[0]["duration_ms"], 0)
        self.assertEqual(reasoning_rows[0]["segments"], ["private chain"])
        self.assertEqual(reply.content, "Hello")
        audit = __import__("superharry.models", fromlist=["ChatProcessingAudit"]).ChatProcessingAudit.objects.get()
        audit_fields = json.dumps({
            "outcome": audit.outcome,
            "explanation": audit.explanation,
            "selected_skill": audit.selected_skill,
            "operation": audit.operation,
        })
        self.assertNotIn("private chain", audit_fields)
        for request in self.requests:
            serialized_request = json.dumps(request)
            self.assertNotIn("private chain", serialized_request)
        history = self.client.get(response["Location"])
        self.assertContains(history, "private chain")
        self.assertContains(history, 'class="sh-reasoning-disclosure"')

    def test_saved_activity_groups_restore_reasoning_tool_text_boundaries_in_order(self):
        from superharry.chat import saved_activity_groups

        groups = saved_activity_groups([
            {"kind": "reasoning", "label": "Reasoning", "state": "complete", "duration_ms": 1250},
            {"kind": "tool", "label": "Discover skills", "state": "complete"},
            {"kind": "text"},
            {"kind": "reasoning", "label": "Reasoning", "state": "complete", "duration_ms": 1500},
            {"kind": "tool", "label": "Run skill", "state": "failed"},
        ])

        self.assertEqual(groups, [
            {"kind": "reasoning", "label": "Reasoning", "state": "complete", "duration_ms": 1250},
            {"kind": "tools", "actions": [
                {"kind": "tool", "label": "Discover skills", "state": "complete"},
            ], "failed": 0},
            {"kind": "reasoning", "label": "Reasoning", "state": "complete", "duration_ms": 1500},
            {"kind": "tools", "actions": [
                {"kind": "tool", "label": "Run skill", "state": "failed"},
            ], "failed": 1},
        ])

    def test_saved_activity_groups_keep_informational_notices_in_arrival_order(self):
        from superharry.chat import saved_activity_groups

        groups = saved_activity_groups([
            {"kind": "notice", "label": "Conversation context compacted automatically.", "state": "complete"},
            {"kind": "notice", "label": "Auto used test/free-model", "state": "complete"},
            {"kind": "tool", "label": "Discover skills", "state": "complete"},
        ])

        self.assertEqual(groups, [
            {"kind": "notices", "actions": [
                {"kind": "notice", "label": "Conversation context compacted automatically.", "state": "complete"},
                {"kind": "notice", "label": "Auto used test/free-model", "state": "complete"},
            ]},
            {"kind": "tools", "actions": [
                {"kind": "tool", "label": "Discover skills", "state": "complete"},
            ], "failed": 0},
        ])

    def test_informational_activity_is_grouped_beside_attempt_in_notice_order_and_closed(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Grouped notices")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Use the alternate route")
        conversation.messages.create(
            prompt=prompt,
            role=Message.Role.ASSISTANT,
            content="Done",
            activity=[
                {"kind": "notice", "label": ""},
                {"kind": "notice", "label": "Conversation context compacted automatically."},
                {"kind": "tool", "label": "Search skills", "state": "complete"},
                {"kind": "notice", "label": "Auto used test/alternate"},
            ],
        )

        response = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(response, 'class="assistant-activity-notices sh-assistant-activity-notices"', count=1)
        self.assertNotContains(response, 'class="assistant-activity-notices sh-assistant-activity-notices" open')
        notice_markup = response.content.decode()
        compacted_index = notice_markup.index("Conversation context compacted automatically.")
        fallback_index = notice_markup.index("Auto used test/alternate")
        tool_index = notice_markup.index("Search skills")
        self.assertLess(compacted_index, tool_index)
        self.assertLess(compacted_index, fallback_index)

    def test_retry_keeps_activity_isolated_from_the_prior_assistant_attempt(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Retry activity")
        prompt = conversation.messages.create(role=Message.Role.USER, content="Retry me")
        prior = conversation.messages.create(
            prompt=prompt,
            role=Message.Role.ASSISTANT,
            activity=[
                {"kind": "reasoning", "label": "Reasoning", "state": "complete", "duration_ms": 900, "segments": ["Prior private phase"]},
                {"kind": "tool", "label": "Search skills", "state": "complete"},
                {"kind": "tool", "label": "Run skill", "state": "failed"},
            ],
        )
        retry = conversation.messages.create(
            prompt=prompt,
            role=Message.Role.ASSISTANT,
            complete=False,
            in_progress=False,
        )

        history = self.client.get(f"/chat/{conversation.pk}/")

        self.assertContains(history, "Search skills")
        self.assertContains(history, "2 tool actions")
        self.assertContains(history, "1 failed")
        self.assertContains(history, "Run skill")
        self.assertEqual(retry.activity, [])
        self.assertEqual(prior.activity[1]["label"], "Search skills")
        self.assertContains(history, "Prior private phase")

    def test_soul_guidance_is_sent_and_visible_read_only(self):
        response = self.client.post('/chat/send/', {'message': 'Hello'})
        list(response.streaming_content)
        self.assertEqual(self.requests[-1][2]['messages'][0], {'role': 'system', 'content': guidance()})
        page = self.client.get('/settings/')
        self.assertContains(page, 'Agent guidance')
        self.assertContains(page, 'Respect user privacy')
        self.assertEqual(self.client.post('/settings/', {'soul': 'changed'}).status_code, 400)
        self.assertRedirects(Client().get('/settings/'), '/login/?next=/settings/')

    def test_explicit_csv_request_queues_the_selected_owned_file(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name,amount\nA,4\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Summarize my CSV file"})
            output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name="csv-summary")
            self.assertIn(str(run.job_id), output)
            self.assertContains(self.client.get(response["Location"]), f'href="/skill-runs/{run.job_id}/"')

    def test_agent_cannot_summarize_without_a_user_request(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Here is my file"})
            output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())
            self.assertIn("explicitly ask", output)

    def test_mentioning_a_summary_does_not_authorize_a_csv_run(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Here is the summary from yesterday."})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_negated_request_does_not_authorize_csv_run(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "I didn't ask you to summarize this CSV."})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_question_about_summarizing_does_not_authorize_csv_run(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "How would you summarize a CSV?"})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_request_to_summarize_text_does_not_authorize_csv_run(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Summarize this text: the meeting is tomorrow."})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_user_can_request_a_summary_in_natural_language(self):
        from superharry.models import ChatInput, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Please provide a summary of my CSV."})
            list(response.streaming_content)
            self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name="csv-summary").exists())

    def test_csv_skill_cannot_access_another_users_input(self):
        from superharry.models import ChatInput, SkillRun
        other = get_user_model().objects.create_user(username="other-csv")
        item = ChatInput.objects.create(owner=other, name="secret.csv", media_type="text/plain", payload=b"secret\nvalue\n")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Summarize my CSV"})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_csv_skill_cannot_substitute_another_owned_file_for_the_attachment(self):
        from superharry.models import ChatInput, SkillRun
        old = ChatInput.objects.create(owner=self.user, name="old.csv", media_type="text/plain", payload=b"old\n1\n")
        args = json.dumps({"name": "csv-summary", "input": str(old.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Summarize my CSV", "attachment":
                SimpleUploadedFile("new.csv", b"new\n2\n", content_type="text/csv")})
            list(response.streaming_content)
            self.assertFalse(SkillRun.objects.exists())

    def test_scheduled_csv_skill_cannot_use_an_unselected_owned_input(self):
        from superharry.models import ChatInput, Conversation, Schedule, SkillRun
        item = ChatInput.objects.create(owner=self.user, name="sales.csv", media_type="text/plain", payload=b"name\nA\n")
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Summarize my CSV",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        args = json.dumps({"name": "csv-summary", "input": str(item.pk)})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "csv-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
                call_command("run_schedules", stdout=StringIO())
            self.assertFalse(SkillRun.objects.exists())

    def test_chat_attachment_is_available_without_automatically_running_a_skill(self):
        from superharry.models import ChatInput, SkillRun
        response = self.client.post("/chat/send/", {"message": "Here is my file", "attachment":
            SimpleUploadedFile("sales.csv", b"name,amount\nA,4\n", content_type="text/csv")})
        list(response.streaming_content)
        self.assertEqual(ChatInput.objects.get(owner=self.user).name, "sales.csv")
        self.assertFalse(SkillRun.objects.exists())

    def test_chat_updates_skill_with_pending_run(self):
        from superharry.models import SkillPreparation, VmSkill
        from superharry.skill_lifecycle import definition_fingerprint

        skill = VmSkill.objects.create(owner=self.user, name="owned", purpose="Original", instructions="Original", files={"main.py": "print(input())"})
        payload = {"operation": "prepare", "files": skill.files, "entrypoint": "main.py", "input": "", "dependencies": [], "wheels": {}}
        preparation = SkillPreparation.objects.create(skill=skill, fingerprint=definition_fingerprint(skill), payload=payload)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            (Path(directory) / f"{preparation.job_id}.skill-result").write_text('{"status":"complete","output":""}')
            self.assertEqual(self.client.post("/skills/owned/run/", {"input": "original"}).status_code, 302)
            args = json.dumps({"name": "owned", "purpose": "Revised", "instructions": "Revised", "files": {"main.py": "print('new', input())"}, "dependencies": []})
            event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "edit-1", "function": {"name": "update_skill", "arguments": args}}]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
            response = self.client.post("/chat/send/", {"message": "Update my skill"})
            output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
            self.assertIn("Skill updated", output)
            self.assertEqual(VmSkill.objects.get(name="owned").instructions, "Revised")

    def test_chat_updates_its_own_skill(self):
        from superharry.models import VmSkill
        VmSkill.objects.create(owner=self.user, name="owned", purpose="Original", instructions="Original")
        args = json.dumps({"name": "owned", "purpose": "Revised", "instructions": "Revised", "files": {}, "dependencies": ["packaging==26.0"]})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "edit-1", "function": {"name": "update_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Update my skill"})
        self.assertIn("Skill updated", "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content))
        self.assertEqual(VmSkill.objects.get(name="owned").dependencies, ["packaging==26.0"])

    def test_chat_rejects_conflicting_skill_names(self):
        from superharry.models import SkillRun, VmSkill
        VmSkill.objects.create(owner=self.user, name="summarize", purpose="Conflict", instructions="Conflict", files={"main.py": "print('bad')"})
        args = json.dumps({"name": "summarize", "input": "text"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "run-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Summarize"})
            output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
        self.assertIn("conflict", output.lower())
        self.assertFalse(SkillRun.objects.exists())

    def test_scheduled_preparation_is_pending_until_the_worker_finishes(self):
        from superharry.models import Conversation, Schedule, VmSkill
        skill = VmSkill.objects.create(owner=self.user, name="prepare-demo", purpose="Demo", instructions="Demo", files={"main.py": "print('ok')"})
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Prepare demo",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "prepare-1", "function": {
            "name": "prepare_skill", "arguments": json.dumps({"name": "prepare-demo", "entrypoint": "main.py"})}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
                call_command("run_schedules", stdout=StringIO())
            occurrence = schedule.occurrences.get()
            self.assertEqual(occurrence.status, "awaiting_preparation")
            (Path(directory) / f"{skill.preparation.job_id}.skill-result").write_text('{"status":"failed"}')
            call_command("run_schedules", stdout=StringIO())
            occurrence.refresh_from_db()
            self.assertEqual(occurrence.status, "failed")
            self.assertIn("preparation failed", occurrence.reply.content.lower())

    def test_scheduled_unknown_skill_is_reported_as_failed(self):
        from superharry.models import Conversation, Schedule
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Run missing skill",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "run-1", "function": {
            "name": "invoke_skill", "arguments": json.dumps({"name": "missing", "input": "data"})}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(schedule.occurrences.get().status, "failed")

    def test_scheduled_skill_run_is_pending_until_the_worker_finishes(self):
        from superharry.models import Conversation, Schedule, VmSkill
        VmSkill.objects.create(owner=self.user, name="greet", purpose="Greet", instructions="Greet", files={"main.py": "print(input())"})
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Greet",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        args = json.dumps({"name": "greet", "input": "chosen"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "run-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            self.client.post("/skills/greet/prepare/", {"entrypoint": "main.py"})
            preparation = VmSkill.objects.get(name="greet").preparation
            (Path(directory) / f"{preparation.job_id}.skill-result").write_text('{"status":"complete"}')
            with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
                call_command("run_schedules", stdout=StringIO())
            occurrence = schedule.occurrences.get()
            self.assertEqual(occurrence.status, "awaiting_skill")
            (Path(directory) / f"{occurrence.skill_run.job_id}.skill-result").write_text('{"status":"complete","output":"Hello"}')
            call_command("run_schedules", stdout=StringIO())
            occurrence.refresh_from_db()
            self.assertEqual(occurrence.status, "complete")
            self.assertIn("Hello", occurrence.reply.content)

    def test_scheduled_skill_worker_failure_is_reported(self):
        from superharry.models import Conversation, Message, Schedule, ScheduleOccurrence, SkillRun, VmSkill
        skill = VmSkill.objects.create(owner=self.user, name="greet", purpose="Greet", instructions="Greet")
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Greet", timezone="UTC")
        reply = Message.objects.create(conversation=conversation, role="assistant", content="Queued")
        run = SkillRun.objects.create(owner=self.user, skill=skill, skill_name=skill.name)
        occurrence = ScheduleOccurrence.objects.create(schedule=schedule, due_at=datetime(2099, 1, 1, tzinfo=timezone.utc), status="awaiting_skill", skill_run=run, reply=reply)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            (Path(directory) / f"{run.job_id}.skill-result").write_text('{"status":"timeout"}')
            call_command("run_schedules", stdout=StringIO())
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.status, "failed")
        self.assertIn("timed out", occurrence.reply.content)

    def test_scheduled_skill_output_respects_the_response_limit(self):
        from superharry.models import Conversation, Message, Schedule, ScheduleOccurrence, SkillRun, UserChatLimits, VmSkill
        UserChatLimits.objects.create(user=self.user, max_response_characters=10)
        skill = VmSkill.objects.create(owner=self.user, name="greet", purpose="Greet", instructions="Greet")
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Greet", timezone="UTC")
        reply = Message.objects.create(conversation=conversation, role="assistant", content="Queued")
        run = SkillRun.objects.create(owner=self.user, skill=skill, skill_name=skill.name)
        occurrence = ScheduleOccurrence.objects.create(schedule=schedule, due_at=datetime(2099, 1, 1, tzinfo=timezone.utc), status="awaiting_skill", skill_run=run, reply=reply)
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            (Path(directory) / f"{run.job_id}.skill-result").write_text('{"status":"complete","output":"abcdefghijklmnop"}')
            call_command("run_schedules", stdout=StringIO())
        occurrence.refresh_from_db()
        self.assertEqual(occurrence.reply.content, "Queued\nabc")


    def test_scheduled_chat_does_not_run_an_unprepared_skill(self):
        from superharry.models import Conversation, Schedule, SkillRun, VmSkill
        VmSkill.objects.create(owner=self.user, name="draft", purpose="Draft", instructions="Draft", files={"main.py": "print(input())"})
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Run the draft",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        args = json.dumps({"name": "draft", "input": "chosen"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "run-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
                call_command("run_schedules", stdout=StringIO())
        self.assertFalse(SkillRun.objects.exists())
        self.assertIn("Prepare this skill", schedule.occurrences.get().reply.content)
        self.assertEqual(schedule.occurrences.get().status, "failed")

    def test_scheduled_chat_creates_skill_for_schedule_owner(self):
        from superharry.models import Conversation, Schedule, VmSkill
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Create a greeting skill",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        args = json.dumps({"name": "scheduled-greet", "purpose": "Greet", "instructions": "Greet", "files": {"main.py": "print(input())"}, "dependencies": []})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "create-1", "function": {"name": "create_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(VmSkill.objects.get(name="scheduled-greet").owner, self.user)
        self.assertEqual(schedule.occurrences.get().status, "complete")

    def test_chat_invokes_a_prepared_shared_vm_skill(self):
        from superharry.models import VmSkill
        owner = get_user_model().objects.create_user(username="skill-owner")
        VmSkill.objects.create(owner=owner, name="greet", purpose="Greet", instructions="Greet", files={"main.py": "print(input())"})
        other = Client()
        other.force_login(owner)
        args = json.dumps({"name": "greet", "input": "chosen input"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "run-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            other.post("/skills/greet/prepare/", {"entrypoint": "main.py"})
            preparation = VmSkill.objects.get(name="greet").preparation
            (Path(directory) / f"{preparation.job_id}.skill-result").write_text('{"status":"complete"}')
            response = self.client.post("/chat/send/", {"message": "Greet me"})
            output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
            self.assertIn("/skill-runs/", output)
            self.assertIn("/skill-runs/", json.dumps(self.requests[-1][2]["messages"]))

    def test_chat_cannot_update_another_users_skill(self):
        from superharry.models import VmSkill
        owner = get_user_model().objects.create_user(username="other-owner")
        VmSkill.objects.create(owner=owner, name="private", purpose="Original", instructions="Original")
        args = json.dumps({"name": "private", "purpose": "Changed", "instructions": "Changed", "files": {}, "dependencies": []})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "edit-1", "function": {"name": "update_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Update private"})
        list(response.streaming_content)
        self.assertEqual(VmSkill.objects.get(name="private").purpose, "Original")
        self.assertIn("cannot update", json.dumps(self.requests[-1][2]["messages"]))

    def test_chat_can_prepare_an_owned_skill(self):
        from superharry.models import VmSkill
        VmSkill.objects.create(owner=self.user, name="greet", purpose="Greet", instructions="Greet", files={"main.py": "print(input())"})
        args = json.dumps({"name": "greet", "entrypoint": "main.py"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "prepare-1", "function": {"name": "prepare_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {"message": "Prepare my greeting skill"})
            list(response.streaming_content)
            self.assertContains(self.client.get("/skills/greet/"), "Preparation")
            self.assertTrue(VmSkill.objects.get(name="greet").preparation)

    def test_chat_creates_an_owned_skill_from_a_request(self):
        args = json.dumps({"name": "greet", "purpose": "Greet", "instructions": "Greet the user", "files": {"main.py": "print(input())"}, "dependencies": []})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "create-1", "function": {"name": "create_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Create a greeting skill"})
        output = "".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content)
        self.assertIn("Created skill greet", output)
        self.assertContains(self.client.get("/skills/greet/"), "Greet")
        from superharry.models import VmSkill
        self.assertEqual(VmSkill.objects.get(name="greet").owner, self.user)

    def test_chat_queues_download_with_no_workspace_files_or_browser_consent(self):
        from superharry.models import SkillOutbox, SkillRun

        request = json.dumps({"url": "https://example.org/photo.png", "filename": "photo.png"})
        args = json.dumps({"name": "download", "input": request})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "fetch", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0):
            response = self.client.post("/chat/send/", {"message": "Descarga https://example.org/photo.png"})
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, repository_skill=True, skill_name="download")
            job = SkillOutbox.objects.get(execution=run)
            self.assertEqual(job.payload["input"], request)
            self.assertNotIn("input_files", job.payload)
            self.assertNotIn("browser_handoff", job.payload)
            self.assertIn("request_bytes", job.payload["files"]["main.py"])
            from superharry.skill_jobs import expected_artifact_suffix
            self.assertEqual(expected_artifact_suffix(run), ".png")
            self.assertEqual(job.payload["runtime"], "public-download")

    def test_chat_invokes_repository_skill_without_a_slash_command(self):
        args = json.dumps({"name": "summarize", "input": "A short note"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "skill-1", "function": {"name": "invoke_skill", "arguments": args}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Summarize my note"})
        list(response.streaming_content)
        self.assertEqual(self.requests[-1][2]["messages"][-1]["content"], "A short note")
        self.assertNotIn("tools", self.requests[-1][2])

    def test_chat_discovers_skills_for_a_natural_language_request(self):
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "skills-1", "function": {"name": "discover_skills", "arguments": "{}"}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Find a way to summarize this text"})
        self.assertEqual("".join(json.loads(chunk).get("text", "") for chunk in response.streaming_content), "Hello there")
        self.assertIn("summarize", json.dumps(self.requests[-1][2]["messages"]))

    def test_suggestion_limit_and_conversion_formats(self):
        from superharry.chat import available_chat_skills
        from superharry.compaction import estimate_tokens
        from superharry.skill_discovery import suggest

        catalog = available_chat_skills(routing=True)
        self.assertIsNone(suggest(catalog, "Convert", ["old.doc"], []))
        hint = suggest(catalog, "Convert", ["file.pdf", "a.docx", "b.xlsx", "c.csv"], [])
        self.assertLessEqual(estimate_tokens([hint]), 300)
        rows = [json.loads(line) for line in hint["content"].splitlines()[1:]]
        self.assertLessEqual(len(rows), 3)
        self.assertEqual(rows[0]["name"], "convert")
        self.assertEqual(rows[0]["operations"], ["office-to-pdf", "pdf-to-docx"])
        self.assertNotIn("usage", hint["content"])

    def test_conversation_skill_hints_survive_retries_and_prioritize_current_request(self):
        from superharry.models import Conversation, SkillRun

        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        conversation = Conversation.objects.create(owner=self.user, preferred_model=route)
        with patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            for prompt in ["Probemos PlayWright", "Gracias", "worker arrancado, vuelve a intentarlo", "hora actual"]:
                response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": prompt})
                list(response.streaming_content)
                payload = self.requests[-1][2]
                hints = [m["content"] for m in payload["messages"] if m["content"].startswith("Relevant skills")]
                self.assertEqual(len(hints), 1)
                self.assertIn('"name":"playwright"', hints[0])
                self.assertIn("invoke_skill", [t["function"]["name"] for t in payload["tools"]])
        self.assertEqual(json.loads(hints[0].splitlines()[1])["name"], "clock")
        self.assertFalse(SkillRun.objects.exists())

    def test_playwright_default_guidance_uses_repository_instructions(self):
        from superharry.text_skills import load_skill_operation_guidance

        result = load_skill_operation_guidance("playwright", "default", owner=self.user)
        self.assertEqual(result["status"], "guidance")
        self.assertIn("download", result["instructions"])
        with self.assertRaises(ValueError):
            load_skill_operation_guidance("playwright", "undeclared", owner=self.user)

    def test_skill_names_and_browser_keywords(self):
        from superharry.chat import available_chat_skills
        from superharry.skill_discovery import suggest

        catalog = available_chat_skills(routing=True)
        for prompt in ("navega", "open a browser", "Busca en línea", "PLAYWRIGHT"):
            self.assertIn('"name":"playwright"', suggest(catalog, prompt, [], [])["content"])
        custom = [{"name": "sample-tool", "purpose": "Example"}]
        self.assertTrue(suggest(custom, "Use SAMPLE TOOL!", [], []))
        self.assertIsNone(suggest(custom, "sample toolbox", [], []))

    def test_qwen_retry_can_invoke_browser_directly_and_still_requires_consent(self):
        from superharry.models import Conversation, Message, SkillOutbox

        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        conversation = Conversation.objects.create(owner=self.user, preferred_model=route)
        Message.objects.create(conversation=conversation, role="user", content="Prueba Playwright en example.com")
        args = json.dumps({"name": "playwright", "input": "https://example.com/"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory), patch(
            "superharry.chat.available_route_catalog", return_value={route: {"id": route}},
        ):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Vuelve a intentarlo"})
            list(response.streaming_content)
        self.assertIn("workspace has no Internet access", self.requests[0][2]["messages"][0]["content"])
        job = SkillOutbox.objects.get()
        self.assertEqual(job.state, "awaiting_consent")
        self.assertEqual(job.payload["runtime"], "playwright-browser")

    def test_direct_upload_suggestions_persist_in_conversation(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox
        from superharry.compaction import estimate_tokens

        conversation = Conversation.objects.create(owner=self.user)
        ChatInput.objects.create(owner=self.user, conversation=conversation, name="report.DOCX",
                                 media_type="application/octet-stream", payload=b"synthetic")

        def hints(prompt):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": prompt})
            list(response.streaming_content)
            return [m for m in self.requests[-1][2]["messages"]
                    if m["role"] == "system" and m["content"].startswith("Relevant skills")]

        first = hints("What can I do with this?")
        self.assertEqual(len(first), 1)
        self.assertLessEqual(estimate_tokens(first), 300)
        self.assertIn("office-to-pdf", first[0]["content"])
        self.assertIn('"name":"docx"', first[0]["content"])
        self.assertIn("office-to-pdf", hints("Hola")[0]["content"])
        self.assertIn("office-to-pdf", hints("Convierte el archivo anterior")[0]["content"])
        self.assertFalse(SkillOutbox.objects.exists())

    def test_skill_lookup_filters_then_loads_only_requested_usage(self):
        for index, (name, args) in enumerate([
            ("discover_skills", {"extension": ".docx"}),
            ("load_skill_guidance", {"name": "pdf", "operation": "read"}),
        ]):
            event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": str(index),
                     "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Find applicable skills"})
        list(response.streaming_content)
        catalog, detail = [json.loads(m["content"]) for m in self.requests[-1][2]["messages"] if m["role"] == "tool"]
        self.assertEqual({item["name"] for item in catalog}, {"convert", "docx"})
        self.assertTrue(all("usage" not in item for item in catalog))
        self.assertEqual(detail["skill"], "pdf")
        self.assertEqual(detail["operation"], "read")
        self.assertIn("exactly one owned PDF", detail["guidance"])

    def test_chat_catalog_exposes_one_pdf_family_and_hides_legacy_aliases(self):
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "skills-1", "function": {"name": "discover_skills", "arguments": "{}"}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        response = self.client.post("/chat/send/", {"message": "What document skills can I use?"})
        list(response.streaming_content)

        catalog_message = next(
            message["content"]
            for message in reversed(self.requests[-1][2]["messages"])
            if message.get("role") == "tool"
        )
        catalog = json.loads(catalog_message)
        names = {item["name"] for item in catalog}

        self.assertTrue({"pdf", "docx", "xlsx", "convert"}.issubset(names))
        self.assertTrue({
            "read-pdf",
            "create-pdf",
            "read-docx",
            "create-docx",
            "read-xlsx",
            "create-xlsx",
        }.isdisjoint(names))

    def test_provider_capture_exposes_exact_document_families_without_aliases(self):
        from superharry.models import ChatInput, Conversation

        discover_event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "exact-families",
            "function": {"name": "discover_skills", "arguments": "{}"},
        }]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(discover_event).encode() + b"\n\ndata: [DONE]\n\n"))

        start = len(self.requests)
        response = self.client.post("/chat/send/", {"message": "List document skills"})
        list(response.streaming_content)

        catalog_payload = next(
            message["content"]
            for _, _, payload in self.requests[start:]
            for message in payload["messages"]
            if message.get("role") == "tool"
        )
        catalog = json.loads(catalog_payload)
        document_names = {
            item["name"] for item in catalog
            if item["name"] in {"pdf", "docx", "xlsx"}
        }
        aliases = {
            "read-pdf", "create-pdf",
            "read-docx", "create-docx",
            "read-xlsx", "create-xlsx",
        }
        self.assertEqual(document_names, {"pdf", "docx", "xlsx"})
        self.assertTrue(aliases.isdisjoint({item["name"] for item in catalog}))

        conversation = Conversation.objects.create(owner=self.user, title="Exact captured families")
        create_payloads = (
            ("pdf", {"operation": "create", "filename": "captured.pdf", "text": "Synthetic"}),
            ("docx", {"operation": "create", "filename": "captured.docx", "title": "Synthetic", "text": "Synthetic"}),
            ("xlsx", {"operation": "create", "filename": "captured.xlsx", "sheets": [{"name": "Data", "rows": [["Synthetic"]]}]}),
        )
        captured_invocation_names = set()
        for family, payload in create_payloads:
            captured_invocation_names.add(family)
            event = {"choices": [{"delta": {"tool_calls": [{
                "index": 0,
                "id": f"capture-{family}",
                "function": {
                    "name": "invoke_skill",
                    "arguments": json.dumps({"name": family, "input": json.dumps(payload)}),
                },
            }]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
            with TemporaryDirectory() as directory, self.settings(
                SKILL_SPOOL=directory,
                SKILL_INTERACTIVE_WAIT_SECONDS=0,
            ):
                response = self.client.post(
                    f"/chat/{conversation.pk}/send/",
                    {"message": f"Create a {family} file"},
                )
                list(response.streaming_content)

        captured = json.dumps(self.requests, ensure_ascii=False)
        self.assertEqual(captured_invocation_names, {"pdf", "docx", "xlsx"})
        self.assertTrue(captured_invocation_names.isdisjoint(aliases))
        for alias in aliases:
            self.assertFalse(alias in captured)

    def test_scheduled_gateway_quota_failure_is_visible_in_the_conversation(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        self.gateway_responses.append((429, b'{}'))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, "The free route has exhausted its quota or rate limit.")
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "failed")
        self.assertEqual(occurrence.failure_reason, "The free route has exhausted its quota or rate limit.")

    def test_scheduled_interrupted_stream_preserves_partial_reply(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(
            owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC",
            repetition="once", preferred_model="test/free-model",
        )
        self.gateway_responses.append(
            (200, b'data: {"choices":[{"delta":{"content":"Partial reply"}}]}\n\n')
        )
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        occurrence = schedule.occurrences.get()
        self.assertEqual(occurrence.status, "interrupted")
        self.assertEqual(occurrence.failure_reason, "")
        self.assertTrue(occurrence.reply.content.startswith("Partial reply"))
        self.assertIn("Diagnostic ID:", occurrence.reply.content)
        self.assertFalse(occurrence.reply.complete)

    def test_empty_gateway_error_remains_an_error_event(self):
        from superharry.gateway import GatewayFailure

        with patch("superharry.chat.stream_reply", side_effect=GatewayFailure("")):
            response = self.client.post("/chat/send/", {"message": "Hello"})
            event = [json.loads(chunk) for chunk in response.streaming_content][-1]
            self.assertEqual(event["error"], "The selected model could not complete the request.")
            self.assertTrue(event["diagnostic_id"])

    def test_initial_recurring_time_in_dst_gap_uses_first_valid_instant(self):
        arguments = json.dumps({"prompt": "Review", "due_at": "2026-03-08T02:30:00-05:00", "timezone": "America/New_York", "repetition": "daily"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.chat.timezone.now", return_value=datetime(2026, 3, 1, tzinfo=timezone.utc)):
            response = self.client.post("/chat/send/", {"message": "Review every day at 2:30"})
            notice = b"".join(response.streaming_content).decode()
        self.assertIn("2026-03-08T07:00:00+00:00", notice)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2026, 3, 8, 7, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        page = self.client.get(response["Location"])
        self.assertContains(page, "2026-03-09 02:30")

    def test_scheduling_tool_provides_the_current_time_and_deployment_zone(self):
        with patch("superharry.chat.timezone.now", return_value=datetime(2026, 1, 15, 15, tzinfo=timezone.utc)):
            response = self.client.post("/chat/send/", {"message": "Choose a time for a follow-up"})
            list(response.streaming_content)
        tools = self.requests[-1][2]["tools"]
        description = next(tool["function"]["description"] for tool in tools if tool["function"]["name"] == "create_schedule")
        self.assertIn("2026-01-15T10:00:00-05:00", description)
        self.assertIn("America/Guayaquil", description)

    def test_required_decision_is_visible_even_when_response_cap_is_small(self):
        from superharry.models import Conversation, Schedule, UserChatLimits

        UserChatLimits.objects.create(user=self.user, max_response_characters=5)
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "decision-1", "function": {"name": "request_user_input", "arguments": json.dumps({"question": "Which option should I choose?"})}}]}}]}
        payload = b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"
        self.gateway_responses.extend([(200, payload), (200, payload)])
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "Which option should I choose?")

    def test_tool_free_scheduled_skill_cannot_create_a_child_even_if_gateway_requests_it(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="/summarize Notes",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        arguments = json.dumps({"prompt": "Unauthorized child", "due_at": "2099-01-02T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertFalse(Schedule.objects.filter(prompt="Unauthorized child").exists())

    def test_child_schedule_shares_the_owners_active_schedule_cap(self):
        from superharry.models import ChatLimits, Conversation, Schedule

        ChatLimits.objects.filter(pk=1).update(max_active_schedules=1)
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        parent = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Follow up",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="daily",
            wall_time=time(12), preferred_model="test/free-model")
        arguments = json.dumps({"prompt": "Child follow up", "due_at": "2099-01-03T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        payload = b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"
        self.gateway_responses.append((200, payload))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertFalse(Schedule.objects.filter(prompt="Child follow up").exists())
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "active schedule limit")
        ChatLimits.objects.filter(pk=1).update(max_active_schedules=2)
        self.gateway_responses.append((200, payload))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 2, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertTrue(Schedule.objects.filter(prompt="Child follow up", created_by__schedule=parent).exists())
        self.gateway_responses.append((200, payload))
        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Schedule another"})
        self.assertIn("schedule limit", b"".join(response.streaming_content).decode().lower())

    def test_scheduled_run_creates_an_independent_child_visible_to_its_owner(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        parent = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Follow up",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        arguments = json.dumps({"prompt": "Child follow up", "due_at": "2099-01-02T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "child-1", "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertIn("create_schedule", [tool["function"]["name"] for tool in self.requests[-1][2]["tools"]])
        menu = self.client.get("/schedules/")
        self.assertContains(menu, "Child follow up")
        self.assertContains(menu, f"Created by scheduled task #{parent.pk}")
        child = Schedule.objects.get(prompt="Child follow up")
        self.assertEqual(child.owner, self.user)
        self.assertEqual(child.conversation, conversation)
        self.client.post(f"/schedules/{parent.pk}/cancel/")
        child.refresh_from_db()
        self.assertFalse(child.canceled)
        self.assertIsNotNone(child.next_run)
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(other.post(f"/schedules/{child.pk}/cancel/").status_code, 404)
        self.assertEqual(self.client.post(f"/schedules/{child.pk}/cancel/").status_code, 302)

    def test_required_decision_shows_partial_work_and_keeps_daily_timetable(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="daily",
            wall_time=time(12), preferred_model="test/free-model")
        arguments = json.dumps({"question": "Which contract should I sign?"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "decision-1", "function": {"name": "request_user_input", "arguments": arguments}}]}}]}
        payload = b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Prepared the report."}}]}\n\n' + payload))
        self.gateway_responses.append((200, payload))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(schedule.occurrences.get().status, "needs_user_input")
        schedule.refresh_from_db()
        self.assertEqual(schedule.next_run, datetime(2099, 1, 2, 12, tzinfo=timezone.utc))
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, "Prepared the report.")
        self.assertContains(page, "Needs user input: Which contract should I sign?")
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 2, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(list(schedule.occurrences.order_by("due_at").values_list("status", flat=True)), ["needs_user_input", "complete"])

    def test_scheduled_model_receives_unavailable_user_guidance_and_can_continue(self):
        from superharry.models import ChatSubmission, Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Check the report",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        arguments = json.dumps({"question": "Which format should I use?"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "decision-1", "function": {"name": "request_user_input", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Used the recommended format."}}]}\n\ndata: [DONE]\n\n'))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(len(self.requests), 2)
        messages = self.requests[-1][2]["messages"]
        self.assertEqual(messages[-1]["role"], "tool")
        self.assertIn("The user is unavailable right now", messages[-1]["content"])
        self.assertEqual(schedule.occurrences.get().status, "complete")
        self.assertEqual(ChatSubmission.objects.filter(owner=self.user, submitted_day__isnull=False).count(), 1)
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "Used the recommended format.")

    def test_model_cannot_schedule_another_users_input(self):
        from superharry.models import ChatInput

        other = get_user_model().objects.create_user(username="other")
        item = ChatInput.objects.create(owner=other, name="private.txt", media_type="text/plain", payload=b"hidden")
        arguments = json.dumps({"prompt": "Review", "due_at": "2099-01-01T12:00:00Z", "input_ids": [item.pk]})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Schedule a review"})
        notice = b"".join(response.streaming_content).decode()
        self.assertIn("could not be created", notice)
        self.assertNotIn("private.txt", notice)
        self.assertNotIn("hidden", notice)
        self.assertEqual(self.client.post(f"/inputs/{item.pk}/delete/").status_code, 404)

    def test_model_cannot_schedule_input_from_another_conversation(self):
        from superharry.models import ChatInput, Conversation, Message

        other = Conversation.objects.create(owner=self.user, title="Other")
        prompt = Message.objects.create(conversation=other, role="user", content="Private")
        item = ChatInput.objects.create(
            owner=self.user,
            message=prompt,
            name="private.txt",
            media_type="text/plain",
            payload=b"hidden",
        )
        arguments = json.dumps({"prompt": "Review", "due_at": "2099-01-01T12:00:00Z", "input_ids": [item.pk]})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Schedule a review"})
        notice = b"".join(response.streaming_content).decode()
        self.assertIn("could not be created", notice)
        self.assertNotIn("private.txt", notice)
        self.assertNotIn("hidden", notice)

    def test_scheduled_text_route_strips_image_input(self):
        from superharry.models import ChatInput

        png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO7nFQAAAABJRU5ErkJggg==")
        self.client.post("/inputs/", {"file": SimpleUploadedFile("pixel.png", png, content_type="image/png")})
        selected = ChatInput.objects.get(owner=self.user)
        arguments = json.dumps({"prompt": "Inspect this image", "due_at": "2099-01-01T12:00:00Z", "input_ids": [selected.pk]})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Inspect the uploaded image later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        outbound = json.dumps(self.requests[-1][2])
        self.assertNotIn("data:image/png;base64,", outbound)
        self.assertEqual(self.requests[-1][2]["model"], "test/free-model")

    def test_schedule_reports_input_that_changed_ownership_without_exposing_contents(self):
        from superharry.models import ChatInput, Conversation, Schedule

        other = get_user_model().objects.create_user(username="other")
        item = ChatInput.objects.create(owner=self.user, name="private.txt", media_type="text/plain", payload=b"Private secret content")
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once",
            preferred_model="test/free-model", input_ids=[item.pk])
        item.owner = other
        item.save(update_fields=("owner",))
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(self.requests, [])
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, f"input #{item.pk} is missing or inaccessible")
        self.assertNotContains(page, "Private secret content")
        self.assertNotContains(page, "private.txt")

    def test_schedule_reports_a_deleted_input(self):
        from superharry.models import ChatInput, Conversation, Schedule

        item = ChatInput.objects.create(owner=self.user, name="report.txt", media_type="text/plain", payload=b"report")
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once",
            preferred_model="test/free-model", input_ids=[item.pk])
        item_id = item.pk
        item.delete()
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(self.requests, [])
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), f"input #{item_id} is missing or inaccessible")

    def test_scheduled_run_receives_only_the_selected_owned_input(self):
        from superharry.models import ChatInput

        self.client.post("/inputs/", {"file": SimpleUploadedFile("report.txt", b"Quarterly report", content_type="text/plain")})
        selected = ChatInput.objects.get(owner=self.user)
        arguments = json.dumps({"prompt": "Review the selected report", "due_at": "2099-01-01T12:00:00Z", "input_ids": [selected.pk]})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Review the uploaded report later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        outbound = json.dumps(self.requests[-1][2], ensure_ascii=False)
        self.assertIn("Quarterly report", outbound)
        self.assertIn("Review the selected report", outbound)
        self.assertContains(self.client.get(response["Location"]), "Hello there")

    def test_user_can_upload_a_private_text_input_for_scheduled_work(self):
        upload = SimpleUploadedFile("report.txt", b"Quarterly report", content_type="text/plain")
        response = self.client.post("/inputs/", {"file": upload})
        self.assertEqual(response.status_code, 302)
        page = self.client.get("/inputs/")
        self.assertContains(page, "report.txt")
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other"))
        self.assertNotContains(other.get("/inputs/"), "report.txt")

    def test_completed_one_time_schedule_releases_its_limit_slot(self):
        from superharry.models import ChatLimits, Conversation, Schedule

        ChatLimits.objects.filter(pk=1).update(max_active_schedules=1)
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="First",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        arguments = json.dumps({"prompt": "Second", "due_at": "2099-01-02T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Schedule second"})
        self.assertIn("Scheduled task #", b"".join(response.streaming_content).decode())

    def test_schedule_cap_can_be_configured_and_canceling_releases_a_slot(self):
        from django.forms import model_to_dict
        from superharry.models import ChatLimits, Conversation, Schedule

        admin = Client()
        admin.force_login(get_user_model().objects.create_superuser(username="limit-admin"))
        result = admin.post("/admin/superharry/chatlimits/1/change/", {
            **{key: value for key, value in model_to_dict(ChatLimits.objects.get(pk=1)).items() if value is not None},
            "daily_messages": 50, "max_response_characters": 12000, "max_active_schedules": 1,
            "response_reservation_tokens": 2048, "auto_context_window_tokens": 8192,
            "unknown_context_window_tokens": "", "preserve_first_messages": 1, "preserve_recent_messages": 3,
        })
        self.assertEqual(result.status_code, 302)
        conversation = Conversation.objects.create(owner=self.user, title="Work")
        existing = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="First",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        arguments = json.dumps({"prompt": "Second", "due_at": "2099-01-02T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        payload = b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"
        self.gateway_responses.append((200, payload))
        first = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Schedule second"})
        self.assertIn("schedule limit", b"".join(first.streaming_content).decode().lower())
        self.assertEqual(self.client.post(f"/schedules/{existing.pk}/cancel/").status_code, 302)
        self.gateway_responses.append((200, payload))
        second = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Schedule second again"})
        self.assertIn("Scheduled task #", b"".join(second.streaming_content).decode())

    def test_scheduled_run_reports_a_model_that_is_no_longer_available(self):
        from superharry.models import Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/removed")
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(self.requests, [])
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "Scheduled task failed: The preferred model is unavailable.")

    def test_owner_can_change_schedule_model_or_use_active_model(self):
        from superharry.models import ChatRoute, Conversation, Schedule

        conversation = Conversation.objects.create(owner=self.user, title="Work")
        schedule = Schedule.objects.create(owner=self.user, conversation=conversation, prompt="Review",
            next_run=datetime(2099, 1, 1, 12, tzinfo=timezone.utc), timezone="UTC", repetition="once", preferred_model="test/free-model")
        stranger = Client()
        stranger.force_login(get_user_model().objects.create_user(username="other"))
        self.assertEqual(stranger.post(f"/schedules/{schedule.pk}/model/", {"model": "test/alternate"}).status_code, 404)
        self.assertEqual(self.client.post(f"/schedules/{schedule.pk}/model/", {"model": "test/alternate"}).status_code, 302)
        self.assertContains(self.client.get(f"/schedules/{schedule.pk}/"), "test/alternate")
        self.assertNotContains(self.client.get("/schedules/"), "test/alternate")
        self.assertEqual(self.client.post(f"/schedules/{schedule.pk}/model/", {"model": ""}).status_code, 302)
        ChatRoute.select("test/alternate")
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(self.requests[-1][2]["model"], "test/alternate")

    def test_weekly_schedule_uses_first_occurrence_of_ambiguous_local_time(self):
        arguments = json.dumps({"prompt": "Review", "due_at": "2026-11-01T06:30:00Z", "timezone": "America/New_York", "repetition": "weekly"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.chat.timezone.now", return_value=datetime(2026, 10, 1, tzinfo=timezone.utc)):
            response = self.client.post("/chat/send/", {"message": "Review weekly"})
            notice = b"".join(response.streaming_content).decode()
        page = self.client.get(response["Location"])
        self.assertContains(page, "Weekly")
        self.assertIn("2026-11-01T05:30:00+00:00", notice)

    def test_schedule_expired_during_generation_can_be_corrected(self):
        from superharry.models import Message, Schedule

        for due in ("2026-12-21T16:18:00-05:00", "2099-01-01T12:00:00Z"):
            arguments = json.dumps({"prompt": "Report the time", "due_at": due, "repetition": "once"})
            function = {"name": "create_schedule", "arguments": arguments}
            event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": function}]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.chat.timezone.now", return_value=datetime(2026, 12, 21, 21, 18, 2, tzinfo=timezone.utc)):
            response = self.client.post("/chat/send/", {"message": "Schedule a time check soon"})
            notice = b"".join(response.streaming_content).decode()
        self.assertIn("Scheduled task #", notice)
        self.assertEqual(Schedule.objects.get().next_run.year, 2099)
        self.assertIn("21:18:02", self.requests[-1][2]["messages"][-1]["content"])
        self.assertEqual([a["state"] for a in Message.objects.last().activity if a["kind"] == "tool"],
                         ["failed", "complete"])

    def test_model_creates_a_daily_schedule_in_the_requested_time_zone(self):
        arguments = json.dumps({"prompt": "Review the report", "due_at": "2099-01-01T14:00:00Z", "timezone": "America/New_York", "repetition": "daily"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Review it daily"})
        notice = b"".join(response.streaming_content).decode()
        self.assertIn("daily", notice)
        page = self.client.get(response["Location"])
        self.assertContains(page, "Review the report")
        self.assertContains(page, "America/New_York")
        self.assertContains(page, "Daily")
        self.assertContains(page, "View task details")

    def test_schedule_uses_the_explicit_configured_model(self):
        arguments = json.dumps({"prompt": "Review the report", "due_at": "2099-01-01T12:00:00Z", "preferred_model": "test/alternate"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Review it later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertEqual(self.requests[-1][2]["model"], "test/alternate")
        self.assertContains(self.client.get(response["Location"]), "Hello there")

    def test_schedule_with_unavailable_text_skill_reports_failure(self):
        arguments = json.dumps({"prompt": "/missing-skill notes", "due_at": "2099-01-01T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Do this later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        self.assertContains(self.client.get(response["Location"]), "Scheduled task failed: Unknown text skill.")

    def test_scheduled_text_skill_uses_the_same_instructions_as_chat(self):
        arguments = json.dumps({"prompt": "/summarize First draft notes", "due_at": "2099-01-01T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Summarize these notes later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        outbound = self.requests[-1][2]
        self.assertEqual(outbound["messages"][-1], {"role": "user", "content": "First draft notes"})
        self.assertIn("Summarize the user", outbound["messages"][1]["content"])
        self.assertContains(self.client.get(response["Location"]), "Hello there")

    def test_model_creates_one_time_schedule_from_chat(self):
        arguments = json.dumps({"prompt": "Check the report", "due_at": "2099-01-01T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1", "type": "function", "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Check the report later"})
        list(response.streaming_content)
        page = self.client.get(response["Location"])
        self.assertContains(page, "Check the report")
        self.assertContains(page, "America/Guayaquil")
        self.assertContains(page, "View task details")

    def test_created_schedule_runs_and_reply_is_identified_in_chat(self):
        arguments = json.dumps({"prompt": "Review the report", "due_at": "2099-01-01T12:00:00Z"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "call-1", "type": "function", "function": {"name": "create_schedule", "arguments": arguments}}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        response = self.client.post("/chat/send/", {"message": "Review it later"})
        list(response.streaming_content)
        with patch("superharry.scheduler.timezone.now", return_value=datetime(2099, 1, 1, 12, 1, tzinfo=timezone.utc)):
            call_command("run_schedules", stdout=StringIO())
        page = self.client.get(response["Location"])
        self.assertContains(page, "Scheduled task #")
        self.assertContains(page, "Hello there")
        self.assertEqual(self.requests[-1][2]["model"], "test/free-model")
        self.assertEqual(self.requests[-1][2]["messages"][-1]["content"], "Review the report")

    def setUp(self):
        self.user = get_user_model().objects.create_user(username="chat-user")
        self.client.force_login(self.user)
        self.requests = []
        self.gateway_responses = deque()
        self.gateway_headers = {}
        requests = self.requests
        gateway_responses = self.gateway_responses
        gateway_headers = self.gateway_headers
        self.extra_routes = extra_routes = []

        class Gateway(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"data": [
                    *extra_routes,
                    {"id": "test/alternate", "capabilities": {
                        "supportsThinking": True, "thinking": True, "effort_tiers": ["low", "medium"],
                    }},
                    {"id": "test/free-model", "capabilities": {"supportsThinking": False, "thinking": False}},
                ]}).encode())

            def do_POST(self):
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                requests.append((self.path, self.headers.get("Authorization"), payload))
                status, body = gateway_responses.popleft() if gateway_responses else (
                    200,
                    b'data: {"choices":[{"delta":{"content":"Hello"}}]}\n\n'
                    b'data: {"choices":[{"delta":{"content":" there"}}]}\n\n'
                    b"data: [DONE]\n\n",
                )
                self.send_response(status)
                self.send_header(
                    "Content-Type", "text/event-stream" if status == 200 else "application/json"
                )
                for name, value in gateway_headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Gateway)
        self.addCleanup(server.server_close)
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.enterContext(self.settings(
            OMNIROUTE_URL=f"http://127.0.0.1:{server.server_port}",
            OMNIROUTE_API_KEY="test-gateway-key",
            CHAT_MODEL="test/free-model",
        ))

    def configure_limits(self, daily_messages, max_response_characters):
        admin = Client()
        admin.force_login(get_user_model().objects.create_superuser(username="limit-owner"))
        from superharry.models import ChatLimits
        limits = ChatLimits.objects.get(pk=1)
        result = admin.post("/admin/superharry/chatlimits/1/change/", {
            **{field.name: field.value_from_object(limits) for field in limits._meta.fields
               if field.name.startswith(("local_", "workspace_"))},
            "daily_messages": daily_messages,
            "max_response_characters": max_response_characters,
            "max_active_schedules": 10,
            "response_reservation_tokens": 2048,
            "auto_context_window_tokens": 8192,
            "unknown_context_window_tokens": "",
            "preserve_first_messages": 1,
            "preserve_recent_messages": 3,
        })
        self.assertRedirects(result, "/admin/superharry/chatlimits/")

    def test_direct_pdf_call_needs_no_guidance_lookup_and_executes(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Direct PDF")
        source = ChatInput.objects.create(
            owner=self.user,
            conversation=conversation,
            name="source.pdf",
            media_type="application/pdf",
            payload=b"%PDF- synthetic",
        )
        invoke = {
            "name": "pdf",
            "input": json.dumps({"operation": "read"}),
            "input_ids": [source.pk],
        }
        event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "direct-pdf",
            "function": {"name": "invoke_skill", "arguments": json.dumps(invoke)},
        }]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Read source.pdf"},
            )
            list(response.streaming_content)

        captured = json.dumps(self.requests, ensure_ascii=False)
        direct_calls = [
            call["function"]["name"]
            for _, _, payload in self.requests
            for message in payload["messages"]
            for call in message.get("tool_calls", ())
        ]
        self.assertNotIn("load_skill_guidance", direct_calls)
        self.assertNotIn("CREATE.md", captured)
        self.assertNotIn("UPSTREAM-SKILL.md", captured)
        self.assertNotIn("LICENSE.txt", captured)
        run = SkillRun.objects.get(owner=self.user, skill_name="pdf")
        self.assertEqual(run.operation, "read")
        self.assertTrue(SkillOutbox.objects.filter(job_id=run.job_id).exists())

    def test_provider_capture_for_document_families_separates_direct_and_guided_context(self):
        from superharry.models import ChatInput, Conversation, SkillRun

        for family, media_type, filename in (
            ("pdf", "application/pdf", "source.pdf"),
            ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "source.docx"),
            ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "source.xlsx"),
        ):
            with self.subTest(family=family, mode="direct"):
                conversation = Conversation.objects.create(owner=self.user, title=f"Direct {family}")
                source = ChatInput.objects.create(
                    owner=self.user,
                    conversation=conversation,
                    name=filename,
                    media_type=media_type,
                    payload=b"synthetic",
                )
                invocation = {
                    "name": family,
                    "input": json.dumps({"operation": "read"}),
                    "input_ids": [source.pk],
                }
                event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"direct-{family}",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(invocation)},
                }]}}]}
                self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
                start = len(self.requests)
                with TemporaryDirectory() as directory, self.settings(
                    SKILL_SPOOL=directory,
                    SKILL_INTERACTIVE_WAIT_SECONDS=0,
                ):
                    response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": f"Read {filename}"})
                    list(response.streaming_content)
                direct_payloads = [payload for _, _, payload in self.requests[start:]]
                direct_names = [
                    call["function"]["name"]
                    for payload in direct_payloads
                    for message in payload["messages"]
                    for call in message.get("tool_calls", ())
                ]
                direct_capture = json.dumps(direct_payloads, ensure_ascii=False)
                self.assertNotIn("load_skill_guidance", direct_names)
                self.assertNotIn("UPSTREAM-SKILL.md", direct_capture)
                self.assertNotIn("LICENSE.txt", direct_capture)
                self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name=family, operation="read").exists())

            with self.subTest(family=family, mode="guided"):
                conversation = Conversation.objects.create(owner=self.user, title=f"Guided {family}")
                source = ChatInput.objects.create(
                    owner=self.user,
                    conversation=conversation,
                    name=filename,
                    media_type=media_type,
                    payload=b"synthetic",
                )
                lookup = {"name": family, "operation": "read"}
                invocation = {
                    "name": family,
                    "input": json.dumps({"operation": "read"}),
                    "input_ids": [source.pk],
                }
                lookup_event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"lookup-{family}",
                    "function": {"name": "load_skill_guidance", "arguments": json.dumps(lookup)},
                }]}}]}
                invoke_event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"guided-{family}",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(invocation)},
                }]}}]}
                self.gateway_responses.extend((
                    (200, b"data: " + json.dumps(lookup_event).encode() + b"\n\ndata: [DONE]\n\n"),
                    (200, b"data: " + json.dumps(invoke_event).encode() + b"\n\ndata: [DONE]\n\n"),
                ))
                start = len(self.requests)
                with TemporaryDirectory() as directory, self.settings(
                    SKILL_SPOOL=directory,
                    SKILL_INTERACTIVE_WAIT_SECONDS=0,
                ):
                    response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": f"Guided read {filename}"})
                    list(response.streaming_content)
                guided_payloads = [payload for _, _, payload in self.requests[start:]]
                tool_contents = [
                    message["content"]
                    for payload in guided_payloads
                    for message in payload["messages"]
                    if message.get("role") == "tool"
                ]
                guidance = next(
                    content for content in tool_contents
                    if '"status": "guidance"' in content
                )
                parsed = json.loads(guidance)
                self.assertEqual(parsed["skill"], family)
                self.assertEqual(parsed["operation"], "read")
                self.assertNotIn("UPSTREAM-SKILL.md", guidance)
                self.assertNotIn("LICENSE.txt", guidance)
                self.assertNotIn("20,000", guidance)

            with self.subTest(family=family, mode="guided-create"):
                conversation = Conversation.objects.create(owner=self.user, title=f"Guided create {family}")
                create_input = {
                    "operation": "create",
                    "filename": f"guided.{family}",
                }
                if family == "docx":
                    create_input.update({"title": "Guided title", "text": "Guided create text"})
                elif family == "xlsx":
                    create_input["sheets"] = [{"name": "Guided", "rows": [["Synthetic", 308]]}]
                else:
                    create_input["text"] = "Guided create text"
                lookup = {"name": family, "operation": "create"}
                invocation = {"name": family, "input": json.dumps(create_input)}
                lookup_event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"lookup-create-{family}",
                    "function": {"name": "load_skill_guidance", "arguments": json.dumps(lookup)},
                }]}}]}
                invoke_event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0,
                    "id": f"guided-create-{family}",
                    "function": {"name": "invoke_skill", "arguments": json.dumps(invocation)},
                }]}}]}
                self.gateway_responses.extend((
                    (200, b"data: " + json.dumps(lookup_event).encode() + b"\n\ndata: [DONE]\n\n"),
                    (200, b"data: " + json.dumps(invoke_event).encode() + b"\n\ndata: [DONE]\n\n"),
                ))
                start = len(self.requests)
                with TemporaryDirectory() as directory, self.settings(
                    SKILL_SPOOL=directory,
                    SKILL_INTERACTIVE_WAIT_SECONDS=0,
                ):
                    response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": f"Guided create {family}"})
                    list(response.streaming_content)
                guided_payloads = [payload for _, _, payload in self.requests[start:]]
                tool_contents = [
                    message["content"]
                    for payload in guided_payloads
                    for message in payload["messages"]
                    if message.get("role") == "tool"
                ]
                guidance = next(content for content in tool_contents if '"status": "guidance"' in content)
                parsed = json.loads(guidance)
                self.assertEqual(parsed["skill"], family)
                self.assertEqual(parsed["operation"], "create")
                self.assertNotIn("UPSTREAM-SKILL.md", guidance)
                self.assertNotIn("LICENSE.txt", guidance)
                self.assertTrue(SkillRun.objects.filter(owner=self.user, skill_name=family, operation="create").exists())

    def test_conversion_guidance_is_dedicated_and_starts_no_run(self):
        from superharry.models import SkillOutbox, SkillRun

        lookup = {"name": "docx", "operation": "office-to-pdf"}
        lookup_event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "conversion-guidance",
            "function": {"name": "load_skill_guidance", "arguments": json.dumps(lookup)},
        }]}}]}
        completion = {"choices": [{"delta": {"content": "Use the convert skill."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(lookup_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))
        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post("/chat/send/", {"message": "Convert this DOCX to PDF"})
            list(response.streaming_content)

        tool_results = [
            message["content"]
            for _, _, payload in self.requests
            for message in payload["messages"]
            if message.get("role") == "tool"
        ]
        rejection = next(content for content in tool_results if '"error_code"' in content)
        parsed = json.loads(rejection)
        self.assertIn(parsed["error_code"], {"guidance_unavailable", "wrong_skill", "unsupported_operation"})
        self.assertFalse(SkillRun.objects.filter(owner=self.user).exists())
        self.assertFalse(SkillOutbox.objects.filter(requested_by=self.user).exists())

    def test_guided_pdf_lookup_excludes_create_details_then_executes(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox, SkillRun

        conversation = Conversation.objects.create(owner=self.user, title="Guided PDF")
        source = ChatInput.objects.create(
            owner=self.user,
            conversation=conversation,
            name="source.pdf",
            media_type="application/pdf",
            payload=b"%PDF- synthetic",
        )
        lookup = {
            "name": "pdf",
            "operation": "read",
        }
        invoke = {
            "name": "pdf",
            "input": json.dumps({"operation": "read"}),
            "input_ids": [source.pk],
        }
        lookup_event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "lookup-pdf",
            "function": {"name": "load_skill_guidance", "arguments": json.dumps(lookup)},
        }]}}]}
        invoke_event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "guided-pdf",
            "function": {"name": "invoke_skill", "arguments": json.dumps(invoke)},
        }]}}]}
        completion = {"choices": [{"delta": {"content": "The PDF was read."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(lookup_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(invoke_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "Read source.pdf"},
            )
            list(response.streaming_content)

        guidance_messages = [
            message["content"]
            for _, _, payload in self.requests
            for message in payload["messages"]
            if message.get("role") == "tool"
        ]
        guidance = next(
            content for content in guidance_messages
            if '"status": "guidance"' in content
        )
        parsed = json.loads(guidance)
        self.assertEqual(parsed["skill"], "pdf")
        self.assertEqual(parsed["operation"], "read")
        self.assertIn("exactly one", parsed["guidance"].lower())
        self.assertNotIn("filename", parsed["guidance"].lower())
        self.assertNotIn("20,000", parsed["guidance"])
        self.assertNotIn("Latin-1", parsed["guidance"])
        self.assertNotIn("UPSTREAM-SKILL.md", guidance)
        self.assertNotIn("LICENSE.txt", guidance)
        run = SkillRun.objects.get(owner=self.user, skill_name="pdf")
        self.assertEqual(run.operation, "read")
        self.assertTrue(SkillOutbox.objects.filter(job_id=run.job_id).exists())

    def test_guidance_lookup_rejects_caller_supplied_path_and_starts_no_run(self):
        from superharry.models import SkillOutbox, SkillRun

        lookup = {
            "name": "pdf",
            "operation": "read",
            "path": "references/CREATE.md",
        }
        lookup_event = {"choices": [{"delta": {"tool_calls": [{
            "index": 0,
            "id": "caller-path",
            "function": {"name": "load_skill_guidance", "arguments": json.dumps(lookup)},
        }]}}]}
        completion = {"choices": [{"delta": {"content": "No guidance was accepted."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(lookup_event).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        response = self.client.post("/chat/send/", {"message": "Look up PDF read guidance"})
        list(response.streaming_content)

        tool_results = [
            message["content"]
            for _, _, payload in self.requests
            for message in payload["messages"]
            if message.get("role") == "tool"
        ]
        rejection = next(
            content for content in tool_results
            if '"error_code": "guidance_unavailable"' in content
        )
        self.assertIn("guidance_unavailable", rejection)
        self.assertFalse(SkillRun.objects.exists())
        self.assertFalse(SkillOutbox.objects.exists())

    def test_disabling_tool_discovery_omits_tools_and_survives_retry(self):
        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        self.gateway_responses.append((500, b"{}"))
        with patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            self.assertContains(
                self.client.get("/"),
                '<input id="auto-tool-discovery" type="checkbox" name="auto_tool_discovery" value="on" checked>',
                html=True,
            )
            response = self.client.post("/chat/send/", {
                "message": "Convert the PDF to Word", "model": route, "auto_tool_discovery": "off",
            })
            list(response.streaming_content)

        self.assertNotIn("Relevant skills", json.dumps(self.requests[0][2]["messages"]))
        self.assertNotIn("tools", self.requests[0][2])
        location = response["Location"]
        page = self.client.get(location)
        self.assertContains(
            page, '<input id="auto-tool-discovery" type="checkbox" name="auto_tool_discovery" value="on">',
            html=True,
        )
        reply = page.context["history"][1]
        retry = self.client.post(f"{location}retry/{reply.pk}/")
        self.assertEqual(retry.status_code, 200)
        list(retry.streaming_content)
        self.assertNotIn("tools", self.requests[1][2])

    def test_disabling_tool_discovery_limits_invocation_to_explicit_skill(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox

        for name in ("csv-summary", "convert"):
            with self.subTest(name=name):
                conversation = Conversation.objects.create(owner=self.user, preferred_model="test/free-model")
                source = ChatInput.objects.create(
                    owner=self.user, conversation=conversation, name="source.pdf",
                    media_type="application/pdf", payload=b"%PDF- synthetic document",
                )
                event = {"choices": [{"delta": {"tool_calls": [{
                    "index": 0, "id": "explicit-skill",
                    "function": {"name": "invoke_skill", "arguments": json.dumps({
                        "name": name,
                        "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"filename": "source.docx"}}),
                        "input_ids": [source.pk],
                    })},
                }]}}]}
                self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
                request_index = len(self.requests)
                with TemporaryDirectory() as directory, self.settings(
                    SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0,
                ):
                    response = self.client.post(f"/chat/{conversation.pk}/send/", {
                        "message": "/convert Convierte el PDF a Word", "auto_tool_discovery": "off",
                    })
                    events = [json.loads(chunk) for chunk in response.streaming_content]

                tools = self.requests[request_index][2]["tools"]
                self.assertEqual([tool["function"]["name"] for tool in tools], ["invoke_skill"])
                self.assertEqual(tools[0]["function"]["parameters"]["properties"]["name"]["enum"], ["convert"])
                if name == "convert":
                    self.assertEqual(SkillOutbox.objects.get().payload["runtime"], "office-converter")
                else:
                    self.assertFalse(SkillOutbox.objects.exists())
                    self.assertIn("The user did not explicitly select this skill.", str(events))

    def test_comparison_reads_only_match_the_requested_document_family(self):
        from superharry.chat_turns import COMPARISON_REQUEST, comparison_read_ids

        self.assertRegex("can you tell me the diferences between those documents?", COMPARISON_REQUEST)
        self.assertNotRegex("Read my file", COMPARISON_REQUEST)
        documents = [("pdf", 1), ("docx", 2)]
        read = '{"operation":"read"}'
        self.assertEqual(comparison_read_ids(documents, "docx", read), {2})
        self.assertFalse(comparison_read_ids(documents, "pdf", '{"operation":"create"}'))
        self.assertFalse(comparison_read_ids(documents + [("pdf", 3)], "pdf", read))

    def test_qwen_recovers_discovery_and_reads_both_current_documents(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from superharry.models import ChatInput, SkillRun, Message

        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory, SKILL_LIVE_WAIT_SECONDS=2), patch(
            "superharry.chat.available_route_catalog", return_value={route: {"id": route}}
        ), patch("superharry.skill_lifecycle.execution_outcome", side_effect=lambda job, directory=None: {
            "status": "complete", "output": f"Terms from {job.skill_name}",
        }):
            response = self.client.post("/chat/send/", {
                "model": route, "message": "dame la diferencia entre estos 2 documentos", "live_skills": "1",
                "attachment": [SimpleUploadedFile("before.docx", b"docx"), SimpleUploadedFile("after.pdf", b"pdf")],
            })
            files = {row.name: row.pk for row in ChatInput.objects.filter(owner=self.user)}
            calls = [
                ("request_tools", {"names": ["invalid_tool", "secret_token", "private content"]}),
                ("request_tools", {"names": ["invoke_skill"]}),
                ("invoke_skill", {"name": "docx", "input_ids": [files["before.docx"]], "input": '{"operation":"read"}'}),
                ("invoke_skill", {"name": "pdf", "input_ids": [files["after.pdf"]], "input": '{"operation":"read"}'}),
            ]
            for index, (name, args) in enumerate(calls):
                call = {"index": 0, "id": f"call-{index}", "function": {"name": name, "arguments": json.dumps(args)}}
                event = {"choices": [{"delta": {"tool_calls": [call]}}]}
                self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
            self.gateway_responses.append((200, b'data: {"choices":[{"delta":{"content":"Comparison ready."}}]}\n\ndata: [DONE]\n\n'))
            events = [json.loads(chunk) for chunk in response.streaming_content]
        self.assertEqual(events[-1], {"done": True})
        self.assertEqual(len(self.requests), 5)
        initial = self.requests[0][2]
        self.assertIn('"added_this_turn": true', str(initial["messages"]))
        self.assertIn("invoke_skill", [tool["function"]["name"] for tool in initial["tools"]])
        for filename, file_id in files.items():
            self.assertIn(json.dumps({"name": filename.split(".")[-1], "input_ids": [file_id],
                                      "input": '{"operation":"read"}'}), str(initial["messages"][0]["content"]))
        failure = json.loads(self.requests[1][2]["messages"][-1]["content"])
        self.assertTrue(failure["retryable"])
        self.assertIn("invoke_skill", failure["available"])
        reuse = json.loads(self.requests[2][2]["messages"][-1]["content"])
        self.assertIn("invoke_skill", reuse["already_loaded"])
        self.assertEqual(set(SkillRun.objects.values_list("skill_name", "operation")), {("docx", "read"), ("pdf", "read")}, [request[2]["messages"][-1]["content"] for request in self.requests[3:]])
        final_context = json.dumps(self.requests[-1][2]["messages"])
        for family in ("pdf", "docx"):
            self.assertIn(f"Terms from {family}", final_context)
        reply = Message.objects.get(role="assistant")
        self.assertEqual(reply.content, "Comparison ready.")
        discovery = [row for row in reply.activity if row.get("name") == "request_tools"]
        self.assertEqual([row["state"] for row in discovery], ["failed", "complete"])
        self.assertIn("invalid_tool", discovery[0]["parameters"]["names"])
        self.assertNotIn("secret_token", str(discovery))
        self.assertNotIn("private content", str(discovery))

    def test_qwen_invalid_discovery_is_bounded_and_does_not_claim_success(self):
        from superharry.models import ChatProcessingAudit, Message
        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        for index in range(9):
            call = {"index": 0, "id": f"bad-{index}", "function": {"name": "request_tools", "arguments": '{"names":"pdf"}'}}
            event = {"choices": [{"delta": {"tool_calls": [call]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        with patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            response = self.client.post("/chat/send/", {"message": "Read documents", "model": route})
            events = [json.loads(chunk) for chunk in response.streaming_content]
        self.assertIn("error", events[-1])
        self.assertEqual(ChatProcessingAudit.objects.latest("pk").error_code, "tool_budget_exhausted")
        self.assertFalse(Message.objects.get(role="assistant").complete)

    def test_local_qwen_starts_plain_chat_with_only_tool_discovery(self):
        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        with patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            response = self.client.post("/chat/send/", {"message": "3+4", "model": route})
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        self.assertEqual(len(self.requests), 1)
        payload = self.requests[0][2]
        self.assertEqual([tool["function"]["name"] for tool in payload["tools"]], ["request_tools"])

    def test_local_qwen_exposes_a_selected_skill_on_the_first_model_request(self):
        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        with patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            response = self.client.post("/chat/send/", {
                "message": "Convert my document", "model": route, "selected_skill": "convert",
            })
            list(response.streaming_content)

        tools = self.requests[0][2]["tools"]
        self.assertEqual([tool["function"]["name"] for tool in tools], ["request_tools", "invoke_skill"])

    def test_local_qwen_can_discover_and_use_conversion_tools_across_rounds(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox

        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        conversation = Conversation.objects.create(owner=self.user, preferred_model=route)
        source = ChatInput.objects.create(
            owner=self.user, conversation=conversation, name="source.pdf",
            media_type="application/pdf", payload=b"%PDF- synthetic document",
        )
        calls = [
            ("request_tools", {"names": ["discover_skills"]}),
            ("discover_skills", {}),
            ("load_skill_guidance", {"name": "convert", "operation": "pdf-to-docx"}),
            ("invoke_skill", {
                "name": "convert",
                "input": json.dumps({"operation": "pdf-to-docx", "parameters": {"filename": "source.docx"}}),
                "input_ids": [source.pk],
            }),
        ]
        self.run_qwen_skill_calls(conversation, calls, "Convierte el PDF a Word")
        payload = SkillOutbox.objects.get().payload
        self.assertEqual(payload["runtime"], "office-converter")
        self.assertEqual(payload["input_files"][0]["id"], source.pk)

    def test_local_qwen_can_create_pdf_from_text_without_attachments(self):
        from superharry.models import Conversation, SkillOutbox, SkillRun

        route = "superharry-llama/qwen4:35b-a3b-ud-iq1_s"
        conversation = Conversation.objects.create(owner=self.user, preferred_model=route)
        calls = [
            ("request_tools", {"names": ["discover_skills"]}),
            ("discover_skills", {"query": "pdf"}),
            ("load_skill_guidance", {"name": "pdf", "operation": "create"}),
            ("invoke_skill", {"name": "pdf", "input": json.dumps({"operation": "create", "text": "hola mundo"})}),
        ]
        self.run_qwen_skill_calls(conversation, calls, "Create a PDF saying hola mundo")
        self.assertIn("report.pdf", self.requests[3][2]["messages"][-1]["content"])
        run = SkillRun.objects.get()
        self.assertEqual((run.skill_name, run.operation), ("pdf", "create"))
        self.assertFalse(run.selected_input_ids)
        self.assertIn("hola mundo", json.dumps(SkillOutbox.objects.get().payload))

    def test_guidance_lookup_sends_only_selected_reference_and_creates_no_run(self):
        from pathlib import Path
        from superharry.models import SkillRun

        skill_root = Path('superharry/skills/pdf/references')
        selected = (skill_root / 'CREATE.md').read_text(encoding='utf-8')
        unrelated = (skill_root / 'READ.md').read_text(encoding='utf-8')
        completion = {"choices": [{"delta": {"content": "Ready."}}]}
        self.gateway_responses.append((200, b'data: ' + json.dumps(completion).encode() + b'\n\ndata: [DONE]\n\n'))
        response = self.client.post('/chat/send/', {'message': 'Create a simple PDF'})
        list(response.streaming_content)
        direct = json.dumps(self.requests[-1][2])
        self.assertNotIn(selected, direct)
        self.assertNotIn(unrelated, direct)

        self.requests.clear()
        call = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "guidance", "function": {"name": "load_skill_guidance", "arguments": json.dumps({"name": "pdf", "operation": "create"})}}]}}]}
        self.gateway_responses.extend(((200, b'data: ' + json.dumps(call).encode() + b'\n\ndata: [DONE]\n\n'), (200, b'data: ' + json.dumps(completion).encode() + b'\n\ndata: [DONE]\n\n')))
        response = self.client.post('/chat/send/', {'message': 'Explain PDF creation'})
        list(response.streaming_content)
        tool_messages = [json.loads(item['content']) for item in self.requests[-1][2]['messages'] if item.get('role') == 'tool']
        guidance = next(item for item in tool_messages if item.get('status') == 'guidance')
        self.assertEqual(guidance['guidance'], selected)
        self.assertNotIn(unrelated, json.dumps(tool_messages))
        self.assertFalse(SkillRun.objects.exists())

    def run_qwen_skill_calls(self, conversation, calls, message):
        route = conversation.preferred_model
        for index, (name, arguments) in enumerate(calls):
            event = {"choices": [{"delta": {"tool_calls": [{
                "index": 0, "id": f"skill-{index}",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }]}}]}
            self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory, SKILL_INTERACTIVE_WAIT_SECONDS=0,
        ), patch("superharry.chat.available_route_catalog", return_value={route: {"id": route}}):
            response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": message})
            list(response.streaming_content)

        tool_sets = [[tool["function"]["name"] for tool in request[2]["tools"]] for request in self.requests]
        initial = ["request_tools", "invoke_skill"]
        loaded = [*initial, "discover_skills", "load_skill_guidance"]
        self.assertEqual(tool_sets[:4], [initial, loaded, loaded, loaded])

    def test_new_chat_streams_reply_from_active_model(self):
        saved = self.client.post("/memories/new/", {"content": "Private saved preference"})
        self.assertRedirects(saved, "/memories/")
        response = self.client.post("/chat/send/", {"message": "Hi"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.streaming)
        self.assertEqual(
            [json.loads(chunk) for chunk in response.streaming_content],
            [{"text": "Hello"}, {"text": " there"}, {"done": True}],
        )
        sent_tools = self.requests[0][2].pop("tools")
        self.assertEqual(sent_tools[0]["function"]["name"], "create_schedule")
        self.assertEqual(self.requests, [(
            "/v1/chat/completions",
            "Bearer test-gateway-key",
            {
                "model": "test/free-model",
                "stream": True,
                "messages": [{"role": "system", "content": guidance()}, {"role": "user", "content": "Hi"}],
            },
        )])

    def test_new_conversation_uses_and_remembers_the_selected_model(self):
        from superharry.models import Conversation

        response = self.client.post("/chat/send/", {
            "message": "Use the alternate model",
            "model": "test/alternate",
        })
        list(response.streaming_content)

        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.preferred_model, "test/alternate")
        self.assertEqual(self.requests[0][2]["model"], "test/alternate")
        reopened = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(reopened, "test/alternate")
        follow_up = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue"})
        list(follow_up.streaming_content)
        self.assertEqual(self.requests[-1][2]["model"], "test/alternate")

    def test_free_selection_uses_the_configured_free_route_after_admin_changes_default(self):
        from superharry.models import ChatRoute

        ChatRoute.select("test/alternate")
        response = self.client.post("/chat/send/", {"message": "Use Free", "model": "free"})
        list(response.streaming_content)
        self.assertEqual(self.requests[-1][2]["model"], "test/free-model")

    def test_auto_uses_the_configured_free_first_fallback_route(self):
        with self.settings(AUTO_CHAT_MODEL="superharry-auto"), patch(
            "superharry.chat.available_route_catalog",
            return_value={name: {"id": name} for name in ("test/free-model", "test/alternate", "superharry-auto")},
        ):
            response = self.client.post("/chat/send/", {"message": "Use Auto", "model": "auto"})
            list(response.streaming_content)
        self.assertEqual(self.requests[-1][2]["model"], "superharry-auto")

    def test_auto_records_the_effective_model_reported_by_omniroute(self):
        from superharry.models import ChatRoute, ConversationEvent, Message

        ChatRoute.select("superharry-auto")
        with self.settings(AUTO_CHAT_MODEL="superharry-auto"), patch(
            "superharry.chat.available_route_catalog",
            return_value={name: {"id": name} for name in ("test/free-model", "test/alternate", "superharry-auto")},
        ):
            self.gateway_headers["X-OmniRoute-Model"] = "test/alternate"
            response = self.client.post("/chat/send/", {"message": "Identify the routed model", "model": "auto"})
            list(response.streaming_content)
        self.assertTrue(ConversationEvent.objects.filter(content="Auto used test/alternate").exists())
        reply = Message.objects.filter(role=Message.Role.ASSISTANT).latest("pk")
        self.assertIn(
            {"kind": "notice", "label": "Auto used test/alternate", "state": "complete"},
            reply.activity,
        )

    def test_auto_reports_an_unknown_effective_model_without_gateway_metadata(self):
        from superharry.models import ChatRoute, ConversationEvent

        ChatRoute.select("superharry-auto")
        with self.settings(AUTO_CHAT_MODEL="superharry-auto"), patch(
            "superharry.chat.available_route_catalog",
            return_value={name: {"id": name} for name in ("test/free-model", "test/alternate", "superharry-auto")},
        ):
            response = self.client.post("/chat/send/", {"message": "Use Auto without metadata", "model": "auto"})
            events = [json.loads(chunk) for chunk in response.streaming_content]
        self.assertTrue(ConversationEvent.objects.filter(content="Auto model is unknown").exists())
        self.assertNotIn({"model_event": "Auto model is unknown"}, events)

    def test_disabled_alias_routes_cannot_be_selected_for_a_new_chat(self):
        from superharry.models import ModelVisibility

        ModelVisibility.objects.create(model_id="test/free-model", enabled=False)

        for selection in ("auto", "free"):
            with self.subTest(selection=selection):
                response = self.client.post("/chat/send/", {
                    "message": f"Use disabled {selection}",
                    "model": selection,
                })
                self.assertEqual(response.status_code, 400)

    def test_existing_conversation_can_keep_a_disabled_alias_until_switching_away(self):
        from superharry.models import Conversation, ModelVisibility

        ModelVisibility.objects.create(model_id="test/free-model", enabled=False)
        conversation = Conversation.objects.create(owner=self.user, title="Keep Auto", preferred_model="auto")

        continued = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue"})
        list(continued.streaming_content)
        self.assertEqual(continued.status_code, 200)
        conversation.refresh_from_db()
        self.assertEqual(conversation.preferred_model, "auto")

        switched = self.client.post(f"/chat/{conversation.pk}/model/", {
            "model": "test/alternate",
            "confirmed": "1",
        })
        self.assertEqual(switched.status_code, 200)
        self.assertEqual(
            self.client.post(f"/chat/{conversation.pk}/model/", {
                "model": "auto",
                "confirmed": "1",
            }).status_code,
            400,
        )

    def test_catalog_visibility_does_not_change_gateway_routing_or_credentials(self):
        from superharry.models import ModelVisibility

        ModelVisibility.objects.create(model_id="test/alternate", enabled=False)
        response = self.client.post("/chat/send/", {"message": "Use auto"})
        list(response.streaming_content)

        self.assertEqual(self.requests[-1][0], "/v1/chat/completions")
        self.assertEqual(self.requests[-1][1], "Bearer test-gateway-key")
        self.assertEqual(self.requests[-1][2]["model"], "test/free-model")

    def test_loop_presets_are_one_choice_and_persist_per_conversation(self):
        from superharry.models import Conversation

        route = "superharry-dory/dory2-4b-English-only"
        self.extra_routes.extend({"id": route + suffix} for suffix in ("", "-loops-1", "-loops-3"))
        self.assertNotContains(self.client.get("/"), "loop1,loop2")
        self.extra_routes.append({"id": route + "-loops-4"})
        response = self.client.post("/chat/send/", {
            "message": "What is 2+2?", "model": route, "reasoning_effort": "loop4",
        })
        list(response.streaming_content)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.reasoning_effort, "loop4")
        self.assertEqual(self.requests[-1][2]["model"], route + "-loops-4")
        self.assertNotIn("reasoning_effort", self.requests[-1][2])
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, 'id="reasoning-label">4</output>')
        self.assertNotContains(page, route + "-loops-4")
        url = f"/chat/{conversation.pk}/reasoning/"
        self.assertEqual(self.client.post(url, {"reasoning_effort": "loop5"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"reasoning_effort": "loop1"}).status_code, 204)
        conversation.refresh_from_db()
        self.assertEqual(conversation.reasoning_effort, "loop1")
        self.assertEqual(self.client.post("/chat/send/", {
            "message": "Invalid", "model": "test/alternate", "reasoning_effort": "loop1",
        }).status_code, 400)

    def test_verified_reasoning_effort_is_persisted_and_sent_to_the_selected_route(self):
        from superharry.models import Conversation

        response = self.client.post("/chat/send/", {
            "message": "Use supported reasoning", "model": "test/alternate", "reasoning_effort": "medium",
        })
        list(response.streaming_content)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(conversation.reasoning_effort, "medium")
        self.assertEqual(self.requests[-1][2]["model"], "test/alternate")
        self.assertEqual(self.requests[-1][2]["reasoning_effort"], "medium")

    def test_unsupported_reasoning_effort_is_rejected(self):
        response = self.client.post("/chat/send/", {
            "message": "Use unsupported reasoning", "model": "test/free-model", "reasoning_effort": "high",
        })
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"], "This model does not support that reasoning level.")
        self.assertTrue(response.json()["diagnostic_id"])

    def test_existing_conversation_reasoning_preference_is_owned_and_persisted(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(
            owner=self.user, title="Reasoning preference", preferred_model="test/alternate",
        )
        saved = self.client.post(f"/chat/{conversation.pk}/reasoning/", {"reasoning_effort": "medium"})
        self.assertEqual(saved.status_code, 204)
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="reasoning-other"))
        self.assertEqual(other.post(f"/chat/{conversation.pk}/reasoning/", {"reasoning_effort": "none"}).status_code, 404)
        reply = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue with reasoning"})
        list(reply.streaming_content)
        self.assertEqual(self.requests[-1][2]["reasoning_effort"], "medium")

    def test_auto_records_reasoning_disabled_when_fallback_capability_is_false(self):
        from superharry.models import ChatRoute, ConversationEvent

        ChatRoute.select("superharry-auto")
        self.gateway_headers["X-OmniRoute-Model"] = "test/free-model"
        with self.settings(AUTO_CHAT_MODEL="superharry-auto"), patch(
            "superharry.chat.available_route_catalog",
            return_value={
                "superharry-auto": {"id": "superharry-auto", "capabilities": {
                    "supportsThinking": True, "thinking": True, "effort_tiers": ["medium"],
                }},
                "test/free-model": {"id": "test/free-model", "capabilities": {
                    "supportsThinking": False, "thinking": False,
                }},
            },
        ):
            response = self.client.post("/chat/send/", {
                "message": "Auto with reasoning", "model": "auto", "reasoning_effort": "medium",
            })
            list(response.streaming_content)
        self.assertTrue(ConversationEvent.objects.filter(
            content="Auto used test/free-model; reasoning turned off for this fallback",
        ).exists())
        self.assertEqual(self.requests[-1][2]["reasoning_effort"], "medium")

    def test_manual_compaction_persists_summary_without_deleting_history_or_spending_quota(self):
        from superharry.models import ChatLimits, ChatSubmission, Conversation, Message

        limits = ChatLimits.objects.get(pk=1)
        limits.daily_messages = 2
        limits.save()
        conversation = Conversation.objects.create(owner=self.user, title="Compact this conversation")
        messages = []
        for role, content in (
            ("user", "The first request"), ("assistant", "The first answer"),
            ("user", "Older context that should be summarized"), ("assistant", "Older answer to summarize"),
            ("user", "Middle recent request"), ("assistant", "Middle recent answer"),
            ("user", "The recent request"), ("assistant", "The recent answer"),
        ):
            messages.append(Message.objects.create(
                conversation=conversation, role=role, content=content, complete=True,
                prompt=messages[-1] if role == "assistant" else None,
            ))
        before = ChatSubmission.objects.filter(owner=self.user).count()

        response = self.client.post(f"/chat/{conversation.pk}/compact/")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["compacted"])
        self.assertEqual(conversation.messages.count(), len(messages))
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "Older context that should be summarized")
        follow_up = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue"})
        list(follow_up.streaming_content)
        summarized_context = json.dumps(self.requests[-1][2]["messages"])
        self.assertIn("Summary of earlier conversation messages", summarized_context)
        self.assertNotIn("Older context that should be summarized", summarized_context)
        messages[2].content = "Edited context invalidates the previous summary"
        messages[2].save(update_fields=("content",))
        messages[3].delete()
        next_follow_up = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue again"})
        list(next_follow_up.streaming_content)
        outbound = json.dumps(self.requests[-1][2]["messages"])
        self.assertNotIn("Summary of earlier conversation messages", outbound)
        self.assertIn("Edited context invalidates the previous summary", outbound)
        self.assertEqual(ChatSubmission.objects.filter(owner=self.user).count(), before + 2)

    def test_manual_compaction_reports_noop_when_no_older_messages_can_be_removed(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Short conversation")
        Message.objects.create(conversation=conversation, role="user", content="First", complete=True)
        Message.objects.create(conversation=conversation, role="assistant", content="Answer", complete=True)
        response = self.client.post(f"/chat/{conversation.pk}/compact/")
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["compacted"])
        self.assertIn("enough older messages", response.json()["message"])

    def test_repeated_compaction_extends_the_persisted_summary_as_history_grows(self):
        from unittest.mock import patch
        from superharry.compaction import compact_conversation
        from superharry.models import Conversation, ConversationSummary, Message

        conversation = Conversation.objects.create(owner=self.user, title="Growing summary")
        turns = []
        for index in range(1, 5):
            prompt = Message.objects.create(
                conversation=conversation, role="user", content=f"Turn {index} question", complete=True,
            )
            reply = Message.objects.create(
                conversation=conversation, role="assistant", content=f"Turn {index} answer",
                prompt=prompt, complete=True,
            )
            turns.append((prompt, reply))

        with patch("superharry.compaction._summarize", side_effect=["first pass", "first summary"]):
            self.assertTrue(compact_conversation(conversation, "test/alternate"))
        first = ConversationSummary.objects.get(conversation=conversation)
        initially_covered = set(first.covered_message_ids)
        self.assertIn(turns[1][0].pk, initially_covered)

        prompt = Message.objects.create(
            conversation=conversation, role="user", content="Turn 5 question", complete=True,
        )
        Message.objects.create(
            conversation=conversation, role="assistant", content="Turn 5 answer", prompt=prompt, complete=True,
        )
        with patch("superharry.compaction._summarize", side_effect=["extended pass", "extended summary"]) as summarize:
            self.assertTrue(compact_conversation(conversation, "test/alternate"))

        updated = ConversationSummary.objects.get(conversation=conversation)
        self.assertIn("Existing summary:\nfirst summary", summarize.call_args_list[0].args[1])
        self.assertTrue(initially_covered.issubset(set(updated.covered_message_ids)))
        self.assertIn(turns[2][0].pk, updated.covered_message_ids)
        self.assertEqual(updated.content, "extended summary")

    def test_manual_compaction_requires_conversation_ownership(self):
        from superharry.models import Conversation

        other = get_user_model().objects.create_user(username="compact-owner")
        conversation = Conversation.objects.create(owner=other, title="Private compaction")
        response = self.client.post(f"/chat/{conversation.pk}/compact/")
        self.assertEqual(response.status_code, 404)

    def test_unknown_model_context_capacity_is_labeled_unknown(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(
            owner=self.user, title="Unknown context", preferred_model="test/free-model",
        )
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, "Context unknown")

    def test_context_state_endpoint_reports_django_compaction_eligibility(self):
        from superharry.models import Conversation, Message

        conversation = Conversation.objects.create(
            owner=self.user, title="Context state", preferred_model="test/alternate",
        )
        short = self.client.get(f"/chat/{conversation.pk}/context/")
        self.assertEqual(short.status_code, 200)
        self.assertFalse(short.json()["compact_eligible"])
        for index in range(5):
            prompt = Message.objects.create(
                conversation=conversation, role="user", content=f"Turn {index}", complete=True,
            )
            Message.objects.create(
                conversation=conversation, role="assistant", content=f"Answer {index}",
                prompt=prompt, complete=True,
            )

        state = self.client.get(f"/chat/{conversation.pk}/context/")

        self.assertEqual(state.status_code, 200)
        self.assertTrue(state.json()["compact_eligible"])
        self.assertGreater(state.json()["context_estimate"], 0)

    def test_existing_model_change_returns_refreshed_context_state(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(
            owner=self.user, title="Model capacity", preferred_model="test/free-model",
        )
        with patch(
            "superharry.chat.available_route_catalog",
            return_value={
                "test/free-model": {"id": "test/free-model", "context_length": 4096},
                "test/alternate": {"id": "test/alternate", "context_length": 8192},
            },
        ):
            changed = self.client.post(f"/chat/{conversation.pk}/model/", {
                "model": "test/alternate",
                "confirmed": "1",
            })

        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json()["context"]["context_limit"], 8192)

    def test_new_chat_shows_context_controls_with_selected_capacity_and_disabled_compaction(self):
        with patch(
            "superharry.chat.available_route_catalog",
            return_value={
                "test/free-model": {"id": "test/free-model", "context_length": 8192},
                "test/alternate": {"id": "test/alternate", "context_length": 4096},
            },
        ):
            page = self.client.get("/")

        self.assertContains(page, 'id="context-capacity"')
        self.assertContains(page, 'id="compact-context"')
        self.assertContains(page, 'aria-disabled="true"')
        self.assertContains(page, "8192")
        self.assertContains(page, 'style="--context-used: 0%"')

    def test_automatic_compaction_reports_failure_when_no_messages_can_be_summarized(self):
        from superharry.models import ChatLimits, ChatSubmission, Conversation, Message

        limits = ChatLimits.objects.get(pk=1)
        limits.auto_context_window_tokens = 1
        limits.response_reservation_tokens = 1
        limits.save()
        conversation = Conversation.objects.create(owner=self.user, title="Short context")
        first = Message.objects.create(conversation=conversation, role="user", content="First")
        Message.objects.create(conversation=conversation, role="assistant", content="Answer", prompt=first)

        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue"})
        events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1]["error"], "This request exceeds the context limit and there are no older messages to compact.")
        self.assertTrue(events[-1]["diagnostic_id"])
        self.assertEqual(self.requests, [])
        self.assertIsNone(ChatSubmission.objects.get(owner=self.user).submitted_day)
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "First")

    def test_successful_chat_submission_has_a_distinct_audit_record_and_diagnostic_id(self):
        from superharry.models import ChatProcessingAudit

        response = self.client.post("/chat/send/", {"message": "Synthetic audit request"})
        list(response.streaming_content)

        audit = ChatProcessingAudit.objects.get()
        self.assertEqual(audit.owner, self.user)
        self.assertEqual(audit.outcome, ChatProcessingAudit.Outcome.SUCCESS)
        self.assertEqual(audit.stage, ChatProcessingAudit.Stage.FINALIZATION)
        self.assertIsNotNone(audit.submission_id)
        self.assertIsNotNone(audit.prompt_message_id)
        self.assertIsNotNone(audit.assistant_attempt_id)
        self.assertNotIn("Synthetic audit request", str(audit.selected_inputs))

    def test_rejected_chat_submission_has_diagnostic_id(self):
        from superharry.models import ChatProcessingAudit

        response = self.client.post("/chat/send/", {"message": ""})

        self.assertEqual(response.status_code, 400)
        audit = ChatProcessingAudit.objects.get()
        self.assertEqual(audit.outcome, ChatProcessingAudit.Outcome.VALIDATION_REJECTED)
        self.assertEqual(audit.error_code, "malformed_request")
        self.assertEqual(response.json()["diagnostic_id"], str(audit.diagnostic_id))

    def test_repeated_submission_delivery_creates_a_separate_audit_record(self):
        from uuid import uuid4

        from superharry.models import ChatProcessingAudit, Conversation

        submission_id = str(uuid4())
        first = self.client.post("/chat/send/", {
            "message": "Repeated delivery fixture",
            "submission_id": submission_id,
        })
        list(first.streaming_content)
        repeated = self.client.post("/chat/send/", {
            "message": "Repeated delivery fixture",
            "submission_id": submission_id,
        })

        self.assertEqual(repeated.status_code, 204)
        audits = list(ChatProcessingAudit.objects.order_by("pk"))
        self.assertEqual(len(audits), 2)
        self.assertNotEqual(audits[0].diagnostic_id, audits[1].diagnostic_id)
        self.assertEqual(audits[1].outcome, ChatProcessingAudit.Outcome.SUCCESS)
        self.assertEqual(audits[1].error_code, "")
        self.assertEqual(audits[1].submission_id, audits[0].submission_id)
        conversation = Conversation.objects.get(owner=self.user)
        self.assertEqual(first["X-Conversation-Title"], "Repeated delivery fixture")
        self.assertEqual(repeated["X-Conversation-Title"], "Repeated delivery fixture")
        status = self.client.get("/chat/status/")
        own_row = next(item for item in status.json()["conversations"] if item["id"] == conversation.pk)
        self.assertEqual(own_row["title"], "Repeated delivery fixture")
        self.assertEqual(own_row["url"], f"/chat/{conversation.pk}/")
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="sidebar-other"))
        foreign_status = other.get("/chat/status/")
        self.assertFalse(any(item["id"] == conversation.pk for item in foreign_status.json()["conversations"]))
        self.assertEqual(other.get(f"/chat/{conversation.pk}/").status_code, 404)

    def test_attachment_replay_is_identical_but_changed_attachment_conflicts(self):
        from uuid import uuid4
        from superharry.models import ChatInput, ChatSubmission

        submission_id = str(uuid4())
        first_attachment = SimpleUploadedFile(
            "same.txt",
            b"identical attachment",
            content_type="text/plain",
        )
        first = self.client.post("/chat/send/", {
            "message": "Attachment replay",
            "submission_id": submission_id,
            "attachment": first_attachment,
        })
        list(first.streaming_content)
        self.assertEqual(ChatInput.objects.filter(name="same.txt").count(), 1)

        repeated_attachment = SimpleUploadedFile(
            "same.txt",
            b"identical attachment",
            content_type="text/plain",
        )
        repeated = self.client.post("/chat/send/", {
            "message": "Attachment replay",
            "submission_id": submission_id,
            "attachment": repeated_attachment,
        })
        self.assertEqual(repeated.status_code, 204)
        self.assertEqual(ChatInput.objects.filter(name="same.txt").count(), 1)

        changed_attachment = SimpleUploadedFile(
            "same.txt",
            b"different attachment",
            content_type="text/plain",
        )
        changed = self.client.post("/chat/send/", {
            "message": "Attachment replay",
            "submission_id": submission_id,
            "attachment": changed_attachment,
        })
        self.assertEqual(changed.status_code, 409)
        self.assertEqual(ChatInput.objects.filter(name="same.txt").count(), 1)
        self.assertEqual(ChatSubmission.objects.filter(owner=self.user).count(), 1)

    def test_attachment_survives_model_failure_and_text_only_send_does_not_attach_it(self):
        from superharry.models import ChatInput

        self.gateway_responses.append((500, b'{"error":"model unavailable"}'))
        first = self.client.post("/chat/send/", {
            "message": "Persist this PDF",
            "attachment": SimpleUploadedFile(
                "report.pdf",
                b"%PDF synthetic",
                content_type="application/pdf",
            ),
        })
        list(first.streaming_content)

        saved = ChatInput.objects.get(owner=self.user, name="report.pdf")
        self.assertEqual(saved.payload, b"%PDF synthetic")

        text_only = self.client.post("/chat/send/", {"message": "Text only"})
        list(text_only.streaming_content)
        self.assertEqual(ChatInput.objects.filter(owner=self.user).count(), 1)

    def test_intentional_same_file_reselection_creates_a_later_attachment(self):
        from superharry.models import ChatInput

        pdf = SimpleUploadedFile("report.pdf", b"%PDF synthetic", content_type="application/pdf")
        first = self.client.post("/chat/send/", {"message": "First send", "attachment": pdf})
        list(first.streaming_content)

        later = self.client.post("/chat/send/", {
            "message": "Later send",
            "attachment": SimpleUploadedFile("report.pdf", b"%PDF synthetic", content_type="application/pdf"),
        })
        list(later.streaming_content)

        items = list(ChatInput.objects.filter(owner=self.user, name="report.pdf").order_by("pk"))
        self.assertEqual(len(items), 2)
        self.assertNotEqual(items[0].message_id, items[1].message_id)

    def test_auto_compaction_summarizes_older_turns_before_context_overflow(self):
        from superharry.models import ChatLimits, Conversation, ConversationEvent, ConversationSummary, Message

        limits = ChatLimits.objects.get(pk=1)
        limits.auto_context_window_tokens = 8192
        limits.response_reservation_tokens = 256
        limits.save()
        conversation = Conversation.objects.create(owner=self.user, title="Long conversation")
        first = Message.objects.create(conversation=conversation, role="user", content="Keep this first request")
        Message.objects.create(conversation=conversation, role="assistant", content="First answer", prompt=first)
        older = Message.objects.create(conversation=conversation, role="user", content="Older detail " * 5000)
        Message.objects.create(conversation=conversation, role="assistant", content="Old response " * 5000, prompt=older)
        recent = Message.objects.create(conversation=conversation, role="user", content="Recent question")
        Message.objects.create(conversation=conversation, role="assistant", content="Recent answer", prompt=recent)

        response = self.client.post(f"/chat/{conversation.pk}/send/", {"message": "Continue the conversation"})
        events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertIn({"model_event": "Conversation context compacted automatically."}, events)
        self.assertTrue(ConversationSummary.objects.filter(conversation=conversation).exists())
        self.assertTrue(ConversationEvent.objects.filter(
            conversation=conversation, content="Conversation context compacted automatically.",
        ).exists())
        reply = Message.objects.filter(conversation=conversation, role=Message.Role.ASSISTANT).latest("pk")
        self.assertIn(
            {"kind": "notice", "label": "Conversation context compacted automatically."},
            reply.activity,
        )
        outbound = json.dumps(self.requests[-1][2]["messages"])
        self.assertIn("Keep this first request", outbound)
        self.assertIn("Summary of earlier conversation messages", outbound)
        self.assertNotIn("Older detail", outbound)
        self.assertIn("Recent question", outbound)

    def test_existing_conversation_requires_confirmation_and_records_model_change(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(owner=self.user, title="Model choice")
        denied = self.client.post(f"/chat/{conversation.pk}/model/", {"model": "test/alternate"})
        self.assertEqual(denied.status_code, 400)
        conversation.refresh_from_db()
        self.assertEqual(conversation.preferred_model, "auto")

        changed = self.client.post(f"/chat/{conversation.pk}/model/", {
            "model": "test/alternate", "confirmed": "1",
        })
        self.assertEqual(changed.status_code, 200)
        self.assertEqual(changed.json(), {"efforts": ["low", "medium"], "reasoning_effort": "none"})
        self.assertContains(self.client.get(f"/chat/{conversation.pk}/"), "Model changed to test/alternate")

    def test_free_selection_fails_clearly_when_the_configured_free_route_is_missing(self):
        from superharry.models import Conversation

        with patch("superharry.chat.available_route_catalog", return_value={"test/alternate": {"id": "test/alternate"}}):
            response = self.client.post("/chat/send/", {"message": "Use Free", "model": "free"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"], "The Free model is unavailable.")
        self.assertTrue(response.json()["diagnostic_id"])
        self.assertFalse(Conversation.objects.filter(owner=self.user).exists())

    def test_reopened_chat_shows_history_and_sends_it_with_the_next_message(self):
        first = self.client.post("/chat/send/", {"message": "First question"})
        list(first.streaming_content)
        conversation_id = first["X-Conversation-Id"]
        page = self.client.get(f"/chat/{conversation_id}/")
        self.assertContains(page, "test/free-model")
        self.assertContains(page, "First question")
        self.assertContains(page, "Hello there")
        self.assertContains(page, 'name="message"')
        self.assertContains(self.client.get("/"), f'href="/chat/{conversation_id}/"')

        second = self.client.post(
            f"/chat/{conversation_id}/send/", {"message": "Follow-up"}
        )
        list(second.streaming_content)
        self.assertEqual(self.requests[-1][2]["messages"][1:], [
            {"role": "user", "content": "First question"},
            {"role": "assistant", "content": "Hello there"},
            {"role": "user", "content": "Follow-up"},
        ])

    def test_other_accounts_cannot_read_or_extend_a_private_conversation(self):
        response = self.client.post("/chat/send/", {"message": "Private question"})
        list(response.streaming_content)
        conversation_id = response["X-Conversation-Id"]
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other-user"))

        self.assertNotContains(other.get("/"), "Private question")
        self.assertEqual(other.get(f"/chat/{conversation_id}/").status_code, 404)
        self.assertEqual(
            other.post(f"/chat/{conversation_id}/send/", {"message": "Intrusion"}).status_code,
            404,
        )
        self.assertEqual(other.post(f"/chat/{conversation_id}/model/", {
            "model": "test/alternate", "confirmed": "1",
        }).status_code, 404)
        self.assertEqual(len(self.requests), 1)

    def test_removed_conversation_model_is_shown_as_disabled(self):
        from superharry.models import Conversation

        conversation = Conversation.objects.create(owner=self.user, title="Unavailable model", preferred_model="test/removed")
        page = self.client.get(f"/chat/{conversation.pk}/")
        self.assertContains(page, 'value="test/removed" data-efforts="" checked disabled')
        self.assertContains(page, "test/removed (unavailable)")

    def test_chat_requires_sign_in(self):
        anonymous = Client()
        self.assertRedirects(anonymous.get("/"), "/login/?next=/")
        self.assertRedirects(
            anonymous.post("/chat/send/", {"message": "Hi"}),
            "/login/?next=/chat/send/",
        )
        self.assertEqual(self.requests, [])

    def test_saved_memory_defaults_on_for_new_conversations_and_is_read_only_afterward(self):
        self.client.post("/memories/new/", {"content": "Coffee should be served black."})
        self.client.post("/memories/new/", {"content": "Prefer window seats."})
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="another-memory-owner"))
        other.post("/memories/new/", {"content": "Coffee with another account's secret."})

        first = self.client.post("/chat/send/", {"message": "What coffee do I prefer?"})
        list(first.streaming_content)
        history = first["Location"]
        outbound = json.dumps(self.requests[-1][2])
        self.assertIn("Coffee should be served black.", outbound)
        self.assertIn("Prefer window seats.", outbound)
        self.assertNotIn("another account", outbound)

        self.assertEqual(other.post(f"{history}memory/", {"memory_enabled": "off"}).status_code, 404)
        self.assertEqual(self.client.post(f"{history}memory/", {"memory_enabled": "off"}).status_code, 404)
        page = self.client.get(history)
        self.assertContains(page, 'aria-label="Saved memory is on"')
        self.assertContains(page, 'title="Saved memory is on"')
        self.assertNotContains(page, "Save memory setting")
        self.assertNotContains(page, 'name="memory_enabled"')
        followup = self.client.post(f"{history}send/", {"message": "Coffee again?"})
        list(followup.streaming_content)
        outbound = json.dumps(self.requests[-1][2])
        self.assertIn("Coffee should be served black.", outbound)
        self.assertNotIn("window seats", outbound)
        self.assertNotIn("another account", outbound)

        separate = self.client.post("/chat/send/", {"message": "Coffee in a separate chat", "memory_enabled": "on"})
        list(separate.streaming_content)
        self.assertIn("Coffee should be served black", json.dumps(self.requests[-1][2]))
        separate_page = self.client.get(separate["Location"])
        self.assertContains(separate_page, 'aria-label="Saved memory is on"')
        self.assertNotContains(separate_page, 'name="memory_enabled"')

    def test_new_conversation_memory_choice_is_checked_by_default(self):
        page = self.client.get("/")
        self.assertContains(page, 'aria-label="Use saved memories in this conversation"')
        self.assertContains(page, 'name="memory_enabled" value="on" aria-label="Use saved memories in this conversation" aria-describedby="memory-toggle-tooltip" checked')

    def test_user_can_disable_memory_before_first_message(self):
        self.client.post("/memories/new/", {"content": "Coffee should be served black."})
        response = self.client.post("/chat/send/", {
            "message": "What coffee do I prefer?", "memory_enabled": "off"
        })
        list(response.streaming_content)
        self.assertNotIn("Coffee should be served black", json.dumps(self.requests[-1][2]))
        history = response["Location"]
        self.assertContains(self.client.get(history), 'aria-label="Saved memory is off"')
        followup = self.client.post(f"{history}send/", {"message": "Coffee again?"})
        list(followup.streaming_content)
        self.assertNotIn("Coffee should be served black", json.dumps(self.requests[-1][2]))

    def test_text_skill_is_invoked_without_tools(self):
        self.assertContains(self.client.get("/"), 'option value="summarize"')
        response = self.client.post("/chat/send/", {"message": "/summarize First draft notes"})
        self.assertEqual(
            [json.loads(chunk) for chunk in response.streaming_content][-1], {"done": True}
        )
        outbound = self.requests[-1][2]
        self.assertNotIn("tools", outbound)
        self.assertEqual(outbound["messages"][-1], {"role": "user", "content": "First draft notes"})
        self.assertIn("Summarize the user", outbound["messages"][1]["content"])
        history = self.client.get(response["Location"])
        self.assertContains(history, "/summarize First draft notes")
        self.assertContains(history, "Hello there")

    def test_leading_and_in_sentence_converter_mentions_use_chat_tools(self):
        for prompt_text in (
            "/convert Convert this DOCX to PDF",
            "Please /convert this DOCX to PDF",
        ):
            with self.subTest(prompt_text=prompt_text):
                response = self.client.post("/chat/send/", {"message": prompt_text})
                self.assertEqual(response.status_code, 200)
                list(response.streaming_content)
                outbound = self.requests[-1][2]
                self.assertIn("tools", outbound)
                mention_context = next(
                    message["content"]
                    for message in outbound["messages"]
                    if "prompt mentions these skills" in message["content"]
                )
                mentions = json.loads(mention_context.split("Mentions: ", 1)[1])
                self.assertIn("convert", [item["name"] for item in mentions])

    def test_explicit_convert_resolves_single_compatible_current_attachment(self):
        from superharry.models import ChatInput, Conversation, SkillOutbox

        conversation = Conversation.objects.create(owner=self.user, title="Conversion")
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "office-to-pdf"}),
            }),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "The document was converted."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Created report.pdf."}):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {
                    "message": "/convert Convert this DOCX to PDF",
                    "attachment": SimpleUploadedFile("report.docx", b"%DOCX synthetic", content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
                },
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        source = ChatInput.objects.get(owner=self.user, name="report.docx")
        payload = SkillOutbox.objects.get().payload
        self.assertEqual(payload["operation"], "run")
        self.assertEqual(json.loads(payload["input"])["operation"], "office-to-pdf")
        self.assertEqual(payload["input_files"][0]["id"], source.pk)

    def test_explicit_convert_resolves_single_compatible_earlier_attachment(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        conversation = Conversation.objects.create(owner=self.user, title="Conversion")
        earlier_prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier document")
        earlier = ChatInput.objects.create(
            owner=self.user,
            message=earlier_prompt,
            name="earlier.docx",
            media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            payload=b"%DOCX earlier",
        )
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({
                "name": "convert",
                "input": json.dumps({"operation": "office-to-pdf"}),
            }),
        }}]}}]}
        completion = {"choices": [{"delta": {"content": "The earlier document was converted."}}]}
        self.gateway_responses.extend((
            (200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"),
            (200, b"data: " + json.dumps(completion).encode() + b"\n\ndata: [DONE]\n\n"),
        ))

        with TemporaryDirectory() as directory, self.settings(
            SKILL_SPOOL=directory,
            SKILL_INTERACTIVE_WAIT_SECONDS=1,
        ), patch("superharry.skill_lifecycle.execution_outcome", return_value={"status": "complete", "output": "Created earlier.pdf."}):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "/convert Convert the earlier DOCX to PDF"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertEqual(events[-1], {"done": True})
        payload = SkillOutbox.objects.get().payload
        self.assertEqual(payload["input_files"][0]["id"], earlier.pk)

    def test_explicit_convert_asks_choice_for_multiple_compatible_earlier_attachments(self):
        from superharry.models import ChatInput, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Conversion")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier uploads")
        first = ChatInput.objects.create(owner=self.user, message=prompt, name="first.docx", media_type="application/octet-stream", payload=b"%DOCX first")
        second = ChatInput.objects.create(owner=self.user, message=prompt, name="second.docx", media_type="application/octet-stream", payload=b"%DOCX second")
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({"name": "convert", "input": json.dumps({"operation": "office-to-pdf"})}),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "/convert Convert a DOCX to PDF"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        output = "".join(event.get("text", "") for event in events)
        self.assertIn("Choose one compatible file", output)
        self.assertIn(f"input#{first.pk}", output)
        self.assertIn(f"input#{second.pk}", output)

    def test_explicit_convert_without_eligible_file_asks_for_attachment_or_search(self):
        from superharry.models import ChatInput, Conversation, Message

        conversation = Conversation.objects.create(owner=self.user, title="Conversion")
        prompt = Message.objects.create(conversation=conversation, role="user", content="Earlier upload")
        ChatInput.objects.create(owner=self.user, message=prompt, name="notes.txt", media_type="text/plain", payload=b"notes")
        invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
            "name": "invoke_skill",
            "arguments": json.dumps({"name": "convert", "input": json.dumps({"operation": "office-to-pdf"})}),
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {"message": "/convert Convert this file to PDF"},
            )
            events = [json.loads(chunk) for chunk in response.streaming_content]

        output = "".join(event.get("text", "") for event in events)
        self.assertIn("Attach a compatible file", output)
        self.assertIn("explicitly search", output)

    def test_explicit_convert_rejects_stale_and_foreign_selected_ids(self):
        from superharry.models import ChatInput, Conversation, Message, SkillOutbox

        foreign_owner = get_user_model().objects.create_user(username="convert-foreign")
        foreign_conversation = Conversation.objects.create(owner=foreign_owner, title="Foreign")
        foreign_prompt = Message.objects.create(conversation=foreign_conversation, role="user", content="Foreign upload")
        foreign = ChatInput.objects.create(
            owner=foreign_owner,
            message=foreign_prompt,
            name="foreign.docx",
            media_type="application/octet-stream",
            payload=b"%DOCX foreign",
        )

        for selected_id in (foreign.pk, 999999999):
            with self.subTest(selected_id=selected_id):
                conversation = Conversation.objects.create(owner=self.user, title="Own conversion")
                invoke = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "convert", "function": {
                    "name": "invoke_skill",
                    "arguments": json.dumps({
                        "name": "convert",
                        "input": json.dumps({"operation": "office-to-pdf"}),
                        "input_ids": [selected_id],
                    }),
                }}]}}]}
                self.gateway_responses.append((200, b"data: " + json.dumps(invoke).encode() + b"\n\ndata: [DONE]\n\n"))

                with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
                    response = self.client.post(
                        f"/chat/{conversation.pk}/send/",
                        {"message": "/convert Convert this DOCX to PDF"},
                    )
                    list(response.streaming_content)

                self.assertFalse(SkillOutbox.objects.exists())

    def test_daily_limit_counts_gateway_submissions_and_skips_local_rejections(self):
        self.configure_limits(daily_messages=1, max_response_characters=100)
        self.assertEqual(self.client.post("/chat/send/", {"message": " "}).status_code, 400)
        first = self.client.post("/chat/send/", {"message": "Allowed"})
        self.assertEqual([json.loads(chunk) for chunk in first.streaming_content][-1], {"done": True})
        denied = self.client.post("/chat/send/", {"message": "Over limit"})
        self.assertEqual(denied.status_code, 429)
        self.assertContains(denied, "daily message limit", status_code=429)
        self.assertEqual(len(self.requests), 1)

    def test_response_limit_caps_streamed_and_saved_characters(self):
        self.configure_limits(daily_messages=3, max_response_characters=7)
        reply = self.client.post("/chat/send/", {"message": "Keep it short"})
        self.assertEqual(
            [json.loads(chunk) for chunk in reply.streaming_content],
            [{"text": "Hello"}, {"text": " t"}, {"done": True}],
        )
        history = self.client.get(reply["Location"])
        self.assertContains(history, "<p>Hello t</p>", html=True)
        self.assertNotContains(history, "Hello there")
        self.assertNotContains(history, "Incomplete reply")

    def test_administrator_can_override_limits_for_one_user(self):
        self.configure_limits(daily_messages=0, max_response_characters=100)
        account = get_user_model().objects.create_user(username="limits-admin", is_staff=True)
        account.groups.add(Group.objects.get(name="Administrators"))
        administrator = Client()
        administrator.force_login(account)
        response = administrator.post("/admin/superharry/userchatlimits/add/", {
            "user": self.user.pk,
            "daily_messages": 1,
            "max_response_characters": 4,
        })
        self.assertRedirects(response, "/admin/superharry/userchatlimits/")
        reply = self.client.post("/chat/send/", {"message": "My override"})
        self.assertEqual(
            [json.loads(chunk) for chunk in reply.streaming_content],
            [{"text": "Hell"}, {"done": True}],
        )
        other = Client()
        other.force_login(get_user_model().objects.create_user(username="ordinary-limit"))
        self.assertEqual(other.post("/chat/send/", {"message": "Default"}).status_code, 429)
        self.assertEqual(self.client.post("/chat/send/", {"message": "Over"}).status_code, 429)
        self.assertEqual(len(self.requests), 1)

    def test_repeated_delivery_reopens_one_submission_without_charging_twice(self):
        self.configure_limits(daily_messages=2, max_response_characters=100)
        page = self.client.get("/")
        key = re.search(r'name="submission_id" value="([^"]+)"', page.content.decode())
        self.assertIsNotNone(key)
        form = {"message": "One submission", "submission_id": key.group(1)}
        first = self.client.post("/chat/send/", form)
        list(first.streaming_content)
        repeated = self.client.post("/chat/send/", form)
        self.assertEqual(repeated.status_code, 204)
        self.assertEqual(repeated["Location"], first["Location"])
        changed = self.client.post("/chat/send/", {**form, "message": "Different text"})
        self.assertEqual(changed.status_code, 409)
        second = self.client.post("/chat/send/", {"message": "New submission"})
        list(second.streaming_content)
        self.assertEqual(self.client.post("/chat/send/", {"message": "Third"}).status_code, 429)
        self.assertEqual(len(self.requests), 2)

    def test_daily_quota_resets_at_midnight_in_the_deployment_timezone(self):
        self.configure_limits(daily_messages=1, max_response_characters=100)
        with self.settings(TIME_ZONE="America/Guayaquil"):
            with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 24, 4, 59, tzinfo=timezone.utc)):
                before = self.client.post("/chat/send/", {"message": "Before midnight"})
                list(before.streaming_content)
                self.assertEqual(self.client.post("/chat/send/", {"message": "Too early"}).status_code, 429)
            with patch("django.utils.timezone.now", return_value=datetime(2026, 11, 24, 5, tzinfo=timezone.utc)):
                after = self.client.post("/chat/send/", {"message": "New quota day"})
                self.assertEqual(after.status_code, 200)
                list(after.streaming_content)
        self.assertEqual(len(self.requests), 2)

    def test_concurrent_chats_keep_reservations_and_attachments_independent(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from superharry.models import ChatSubmission

        first = self.client.post("/chat/send/", {"message": "Research"})
        self.addCleanup(first.close)
        second = self.client.post("/chat/send/", {
            "message": "Compare documents",
            "attachment": [SimpleUploadedFile("one.txt", b"One"), SimpleUploadedFile("two.txt", b"Two")],
        })
        self.addCleanup(second.close)
        self.assertTrue(second.streaming)
        self.assertNotEqual(first["Location"], second["Location"])
        active = ChatSubmission.objects.filter(owner=self.user, active=True)
        self.assertEqual(active.count(), 2)
        self.assertEqual(active.latest("pk").reply.prompt.attachments.count(), 2)
        list(second.streaming_content)
        self.assertEqual(active.count(), 1)
        self.assertEqual(first["Location"], f"/chat/{active.get().conversation_id}/")
        self.assertEqual(self.client.post(first["Location"] + "send/", {"message": "Duplicate"}).status_code, 409)
        first.close()
        self.assertFalse(active.exists())

    def test_active_response_blocks_another_send_until_it_closes(self):
        self.configure_limits(daily_messages=1, max_response_characters=100)
        pending = self.client.post("/chat/send/", {"message": "Reserved but not streamed"})
        self.addCleanup(pending.close)
        self.assertTrue(pending.streaming)
        denied = self.client.post(pending["Location"] + "send/", {"message": "Overlapping submission"})
        self.assertEqual(denied.status_code, 409)
        self.assertContains(denied, "already in progress", status_code=409)
        active = denied.json()["active_reply"]
        self.assertEqual(active["url"], pending["Location"])
        self.assertFalse(active["awaiting_approval"])
        self.assertEqual(self.client.post("/chat/send/", {"message": "No quota left"}).status_code, 429)
        self.assertEqual(self.requests, [])
        pending.close()

        allowed = self.client.post("/chat/send/", {"message": "After cancellation"})
        self.assertEqual(allowed.status_code, 200)
        list(allowed.streaming_content)
        self.assertEqual(len(self.requests), 1)

    def test_closing_stream_after_partial_reply_releases_submission(self):
        from superharry.models import ChatSubmission, Message

        self.gateway_responses.append(
            (200, b'data: {"choices":[{"delta":{"content":"Partial reply"}}]}\n\n'
             b'data: {"choices":[{"delta":{"content":"Later"}}]}\n\n'
             b'data: [DONE]\n\n')
        )
        response = self.client.post("/chat/send/", {"message": "Question"})
        self.assertEqual(json.loads(next(response.streaming_content)), {"text": "Partial reply"})
        response.close()
        reply = Message.objects.get(role="assistant")
        self.assertTrue(reply.content.startswith("Partial reply"))
        self.assertIn("Diagnostic ID:", reply.content)
        self.assertFalse(reply.complete)
        self.assertFalse(reply.in_progress)
        self.assertFalse(ChatSubmission.objects.get(reply=reply).active)

    def test_controlled_http_stream_marks_running_tool_activity_interrupted_on_close(self):
        from superharry.models import Message

        event = {
            "choices": [{
                "delta": {
                    "tool_calls": [{
                        "index": 0,
                        "id": "discover",
                        "function": {
                            "name": "discover_skills",
                            "arguments": "{}",
                        },
                    }],
                },
            }],
        }
        self.gateway_responses.append((
            200,
            b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n",
        ))

        response = self.client.post("/chat/send/", {"message": "Discover tools"})
        chunks = iter(response.streaming_content)
        while True:
            chunk = next(chunks)
            payload = json.loads(chunk)
            if payload.get("activity", {}).get("state") == "running":
                break
        response.close()

        reply = Message.objects.get(role=Message.Role.ASSISTANT)
        self.assertEqual(
            reply.activity,
            [{"kind": "tool", "label": "Discover skills", "state": "interrupted", "name": "discover_skills"}],
        )
        history = self.client.get(f"/chat/{reply.conversation_id}/")
        self.assertContains(history, "Interrupted")
        self.assertContains(history, "Discover skills")

    def test_interrupted_reply_can_be_retried_explicitly(self):
        from superharry.models import ChatSubmission

        self.gateway_responses.append(
            (200, b'data: {"choices":[{"delta":{"content":"Partial reply"}}]}\n\n')
        )
        interrupted = self.client.post("/chat/send/", {"message": "Original question"})
        events = [json.loads(chunk) for chunk in interrupted.streaming_content]
        self.assertEqual(events[0], {"text": "Partial reply"})
        self.assertEqual(events[1]["error"], "The chat attempt was interrupted. Retry when ready.")
        self.assertTrue(events[1]["diagnostic_id"])
        history = interrupted["Location"]
        page = self.client.get(history)
        self.assertContains(page, "Partial reply")
        self.assertContains(page, "Incomplete reply")
        form = re.search(r'<form class="chat-retry" method="post" action="([^"]+)"', page.content.decode())
        self.assertIsNotNone(form)
        retry_url = form.group(1)
        retry_key = re.search(r'name="submission_id" value="([^"]+)"', page.content.decode())
        self.assertIsNotNone(retry_key)
        original_submission = ChatSubmission.objects.get(owner=self.user)
        self.assertNotEqual(str(original_submission.key), retry_key.group(1))
        self.assertEqual(len(self.requests), 1)

        other = Client()
        other.force_login(get_user_model().objects.create_user(username="other-user"))
        self.assertEqual(other.post(retry_url).status_code, 404)
        self.assertEqual(len(self.requests), 1)

        retry = self.client.post(retry_url)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual([json.loads(chunk) for chunk in retry.streaming_content][-1], {"done": True})
        first_request = json.loads(json.dumps(self.requests[0]))
        retried_request = json.loads(json.dumps(self.requests[1]))
        for request in (first_request, retried_request):
            request[2]["tools"][0]["function"].pop("description")
        self.assertEqual(first_request, retried_request)
        page = self.client.get(history)
        self.assertContains(page, "<p>Original question</p>", count=1, html=True)
        self.assertContains(page, "Partial reply")
        self.assertContains(page, "Hello there")
        self.assertNotContains(page, "Retry reply")
        self.assertEqual(self.client.post(retry_url).status_code, 409)
        self.assertEqual(len(self.requests), 2)

    def test_free_route_failures_are_reported_without_fallback(self):
        http_error = b'{"error":"private upstream details"}'
        for status, body, expected in (
            (429, http_error, "The free route has exhausted its quota or rate limit."),
            (503, http_error, "The free route is currently unavailable."),
            (
                200,
                b'data: {"error":{"code":"model_cooldown","type":"rate_limit_error"}}\n\n',
                "The free route has exhausted its quota or rate limit.",
            ),
        ):
            with self.subTest(status=status):
                self.gateway_responses.append((status, body))
                previous = len(self.requests)
                response = self.client.post("/chat/send/", {"message": "Hello"})
                events = [json.loads(chunk) for chunk in response.streaming_content]
                self.assertEqual(events[-1]["error"], expected)
                self.assertTrue(events[-1]["diagnostic_id"])
                self.assertContains(self.client.get(response["Location"]), "Incomplete reply")
                self.assertEqual(len(self.requests), previous + 1)
                self.assertEqual(self.requests[-1][2]["model"], "test/free-model")


class PlaywrightDockerIntegrationTests(TransactionTestCase):
    setUp = ChatTests.setUp

    @unittest.skipUnless(os.environ.get("SKILL_BROWSER_DOCKER_TEST") == "1", "requires Docker Desktop browser image")
    def test_approved_chat_task_runs_in_docker_and_publishes_citations(self):
        from scripts.run_skill_jobs import process_queue
        from superharry.models import ChatLimits, SkillOutbox, SkillRun
        from tests.playwright_browser_smoke import FixtureMediator

        ChatLimits.objects.get_or_create(pk=1)
        args = json.dumps({"name": "playwright", "input": "https://fixture.example/start"})
        event = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "browser", "function": {
            "name": "invoke_skill", "arguments": args,
        }}]}}]}
        self.gateway_responses.append((200, b"data: " + json.dumps(event).encode() + b"\n\ndata: [DONE]\n\n"))
        image = os.environ.get("SKILL_BROWSER_TEST_IMAGE", "superharry-skill-browser-worker:local")

        with TemporaryDirectory() as directory, self.settings(SKILL_SPOOL=directory):
            response = self.client.post("/chat/send/", {
                "message": "Open https://fixture.example/start", "selected_skill": "playwright",
            })
            list(response.streaming_content)
            run = SkillRun.objects.get(owner=self.user, skill_name="playwright")
            self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                "decision": "approve",
            }).status_code, 302)
            self.assertFalse(SkillOutbox.objects.filter(job_id=run.job_id).exists())
            self.assertTrue((Path(directory) / f"{run.job_id}.skill-input").exists())
            spool = Path(directory)
            result_file = spool / f"{run.job_id}.skill-result"
            worker_errors = []

            def execute_worker():
                from django.db import close_old_connections

                close_old_connections()
                try:
                    process_queue(spool, browser_image=image, mediator=FixtureMediator())
                except Exception as error:
                    worker_errors.append(error)
                finally:
                    close_old_connections()

            worker = Thread(target=execute_worker, daemon=True)
            worker.start()
            try:
                deadline = monotonic() + 60
                while monotonic() < deadline and not result_file.exists() and not worker_errors:
                    sleep(0.1)
                self.assertTrue(result_file.exists(), f"Early browser result was not published; worker errors={worker_errors}")
                outcome = json.loads(result_file.read_text(encoding="utf-8"))
                self.assertEqual(outcome["status"], "complete")
                self.assertEqual(outcome["citations"], [
                    "https://fixture.example/content/article/index.html",
                    "https://fixture.example/content/related.html",
                ])
                self.assertTrue((spool / f"{run.job_id}.skill-running").exists())
                self.assertFalse((spool / f"{run.job_id}.browser-command").exists(),
                                 "The #66 citation flow must not need a screenshot command")

                self.assertContains(self.client.get(f"/skill-runs/{run.job_id}/"),
                                    "https://fixture.example/content/article/index.html")
                run.reply.refresh_from_db()
                self.assertIn("https://fixture.example/content/article/index.html", run.reply.content)
                self.assertContains(self.client.get(f"/chat/{run.reply.conversation_id}/"),
                                    "https://fixture.example/content/article/index.html")
                self.assertTrue((spool / f"{run.job_id}.skill-running").exists(),
                                "Reading the result and chat must leave the same page session active")

                self.assertEqual(self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {
                    "decision": "cancel",
                }).status_code, 302)
                worker.join(timeout=25)
                self.assertFalse(worker.is_alive(), "Owner cancellation did not end the persistent session")
                self.assertFalse(worker_errors, f"Browser worker failed: {worker_errors}")
                self.assertFalse((spool / f"{run.job_id}.browser-consent").exists())
                self.assertFalse((spool / f"{run.job_id}.skill-running").exists())
                self.assertFalse((spool / f"{run.job_id}.skill-input").exists())
                final = json.loads(result_file.read_text(encoding="utf-8"))
                self.assertEqual(final["status"], "complete")
                self.assertEqual(final["citations"], outcome["citations"])
            finally:
                if worker.is_alive():
                    try:
                        self.client.post(f"/skill-runs/{run.job_id}/browser-decision/", {"decision": "cancel"})
                    except Exception:
                        pass
                    worker.join(timeout=20)
                if worker.is_alive():
                    from scripts.skill_sandbox import remove_container

                    remove_container(run.job_id)
                    worker.join(timeout=10)
                self.assertFalse(worker.is_alive(), "Browser worker was not cleaned up after the test")
