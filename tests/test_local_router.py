import json
import os
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from superharry.local_router import export_policy, preload_if_empty
from superharry.models import ChatLimits


class RouterAdminTests(TestCase):
    def test_save_preferences_from_chat_limits(self):
        self.client.force_login(get_user_model().objects.create_superuser(username="router-admin"))
        path = reverse("admin:superharry_chatlimits_change", args=[1])
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        fields = page.context["adminform"].form.initial
        data = {k: v for k, v in fields.items() if v is not None}
        data.update(local_startup_model="small", local_idle_minutes="0")
        with TemporaryDirectory() as directory, patch.dict(os.environ, LOCAL_ROUTER_DIRECTORY=directory):
            with self.captureOnCommitCallbacks(execute=True):
                response = self.client.post(path, data)
            self.assertEqual(response.status_code, 302)
            self.assertEqual(json.loads((Path(directory) / "policy.json").read_text()), {
                "startup": "small", "minutes": 0,
            })


class LocalRouterTests(SimpleTestCase):
    def test_admin_defaults_and_choices(self):
        form = admin.site._registry[ChatLimits].get_form(None)()
        self.assertEqual(form["local_startup_model"].value(), "large")
        self.assertEqual(form["local_idle_minutes"].value(), 15)
        self.assertEqual([n for n, _ in form.fields["local_idle_minutes"].choices], [0, 5, 10, 15, 30, 60])

    def test_policy_contains_only_host_preferences(self):
        with TemporaryDirectory() as directory, patch.dict(os.environ, LOCAL_ROUTER_DIRECTORY=directory):
            export_policy(ChatLimits(local_startup_model="none", local_idle_minutes=0))
            self.assertEqual(json.loads((Path(directory) / "policy.json").read_text()), {
                "startup": "none", "minutes": 0,
            })

    @patch("superharry.local_router.build_opener")
    def test_no_preload(self, opener):
        preload_if_empty("none")
        opener.assert_not_called()

    @patch("superharry.local_router.build_opener")
    def test_preload_only_when_empty(self, opener):
        client = opener.return_value
        for state in ("loading", "loaded", "sleeping", "unloaded"):
            with self.subTest(state=state):
                client.reset_mock()
                catalog = {"data": [
                    {"id": "large", "aliases": ["qwen4:35b-a3b-ud-iq1_s"], "status": {"value": "unloaded"}},
                    {"id": "small", "status": {"value": state}},
                ]}
                client.open.side_effect = [BytesIO(json.dumps(catalog).encode()), BytesIO()]
                preload_if_empty("large")
                self.assertEqual(client.open.call_count, 2 if state == "unloaded" else 1)
                if state == "unloaded":
                    self.assertEqual(json.loads(client.open.call_args.args[0].data), {"model": "large"})
