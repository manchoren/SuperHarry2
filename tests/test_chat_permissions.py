import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.test import Client, TransactionTestCase

from scripts.run_skill_jobs import process_queue
from scripts.skill_network import NetworkMediator
from superharry.models import Conversation, Message, SkillOutbox, SkillRun, VmSkill
from superharry.skill_jobs import dispatch_one


class ChatPermissionTests(TransactionTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(username="owner")
        self.client.force_login(self.owner)
        self.chat = Conversation.objects.create(owner=self.owner, title="Permissions")
        self.endpoint = f"/chat/{self.chat.pk}/permissions/"
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.spool = Path(self.directory.name)
        self.enterContext(self.settings(SKILL_SPOOL=self.directory.name))

    def set_mode(self, mode):
        response = self.client.post(self.endpoint, {"permission_mode": mode})
        self.assertEqual(response.json(), {"permission_mode": mode})
        self.chat.refresh_from_db()

    def test_mode_is_persistent_owner_only_csrf_protected_and_conversation_scoped(self):
        other = Conversation.objects.create(owner=self.owner, title="Other")
        self.assertFalse(self.chat.full_access)
        self.assertEqual(self.client.get(self.endpoint).json()["permission_mode"], "interactive")
        self.assertEqual(self.client.post(self.endpoint, {"permission_mode": "unknown"}).status_code, 400)
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.owner)
        self.assertEqual(csrf.post(self.endpoint, {"permission_mode": "full"}).status_code, 403)
        stranger = Client()
        stranger.force_login(get_user_model().objects.create_user(username="stranger"))
        self.assertEqual(stranger.get(self.endpoint).status_code, 404)
        self.assertEqual(stranger.post(self.endpoint, {"permission_mode": "full"}).status_code, 404)
        self.set_mode("full")
        self.assertTrue(self.chat.full_access)
        other.refresh_from_db()
        self.assertFalse(other.full_access)
        self.set_mode("interactive")
        self.assertFalse(self.chat.full_access)

    def queue(self, *, download=False, full=True):
        prompt = Message.objects.create(conversation=self.chat, role="user", full_access=full)
        reply = Message.objects.create(conversation=self.chat, role="assistant", prompt=prompt)
        skill = None if download else VmSkill.objects.get_or_create(owner=self.owner, name="demo")[0]
        job = SkillRun.objects.create(owner=self.owner, reply=reply, skill=skill,
                                      repository_skill=download, skill_name="download" if download else "demo")
        payload = {"operation": "run", "input": "sample", "_chat_full_access": True}
        if download:
            payload["runtime"] = "public-download"
        SkillOutbox.objects.create(job_id=job.job_id, requested_by=self.owner, execution=job, payload=payload)
        return job

    def test_full_access_dispatches_mediated_downloads_and_writes_without_approval(self):
        self.set_mode("full")
        for method in ("GET", "POST", "PATCH", "DELETE"):
            job = self.queue(download=method == "GET")
            self.assertTrue(dispatch_one(job.job_id))
            action = {"method": method, "url": "https://example.org/data",
                      "body": "" if method == "GET" else "sample", "headers": {}}
            mediator = NetworkMediator(set())
            mediator._send = Mock(return_value=b"ok")

            def execute(request, **kwargs):
                self.assertNotIn("_chat_full_access", request)
                self.assertEqual(kwargs["network_handler"](action), b"ok")
                return {"status": "complete", "output": "ok"}

            with patch("scripts.run_skill_jobs.run_skill", side_effect=execute) as runner, patch(
                "scripts.skill_network.publish", side_effect=AssertionError("unexpected approval request")
            ):
                process_queue(self.spool, mediator=mediator)
            runner.assert_called_once()
            mediator._send.assert_called_once()
            self.assertEqual(mediator._send.call_args.args[:3], (method, action["url"], action["body"].encode()))
            self.assertTrue((self.spool / f"{job.job_id}.skill-external").exists())

    def test_queued_jobs_cannot_self_authorize_or_keep_revoked_access(self):
        self.set_mode("full")
        interactive = self.queue(full=False)
        revoked = self.queue()
        self.assertTrue(dispatch_one(interactive.job_id))
        self.set_mode("interactive")
        self.assertTrue(dispatch_one(revoked.job_id))
        for job in (interactive, revoked):
            payload = json.loads((self.spool / f"{job.job_id}.skill-input").read_bytes())
            self.assertNotIn("_chat_full_access", payload)
