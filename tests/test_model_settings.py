from unittest.mock import patch
import tempfile

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase, override_settings
from django.urls import reverse

from superharry.conversation_workspaces import (
    WorkspaceQuotaExceeded,
    provision_workspace,
)
from superharry.models import (
    ChatLimits,
    Conversation,
    ModelFavorite,
    ModelVisibility,
)
from superharry.gateway import GatewayFailure


class ModelSettingsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="user")
        self.admin = get_user_model().objects.create_user(username="admin")
        self.admin.groups.add(
            Group.objects.get_or_create(name="Administrators")[0]
        )
        self.url = reverse("settings-model-update")

    def test_regular_user_cannot_change_global_model_availability(self):
        self.client.force_login(self.user)
        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"test/model": {}},
        ):
            response = self.client.post(
                self.url,
                {"action": "availability", "model": "test/model", "enabled": "0"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(ModelVisibility.objects.filter(model_id="test/model").exists())

    def test_mixed_bulk_action_changes_only_models_that_need_change(self):
        ModelVisibility.objects.create(model_id="enabled/model", enabled=True)
        ModelVisibility.objects.create(model_id="disabled/model", enabled=False)
        ModelFavorite.objects.create(user=self.user, model_id="enabled/model")
        self.client.force_login(self.admin)

        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"enabled/model": {}, "disabled/model": {}},
        ):
            response = self.client.post(
                self.url,
                {
                    "action": "bulk_availability",
                    "enabled": "0",
                    "models": ["enabled/model", "disabled/model"],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            response.content,
            {
                "changed": 1,
                "favorites_removed": 1,
                "enabled": False,
                "message": "Disabled 1 model. Removed 1 favorite.",
            },
        )
        self.assertFalse(ModelVisibility.objects.get(model_id="enabled/model").enabled)
        self.assertFalse(ModelVisibility.objects.get(model_id="disabled/model").enabled)
        self.assertFalse(
            ModelFavorite.objects.filter(model_id="enabled/model").exists()
        )

    def test_bulk_enable_is_immediate_and_does_not_remove_favorites(self):
        ModelVisibility.objects.create(model_id="alpha/model", enabled=False)
        ModelVisibility.objects.create(model_id="beta/model", enabled=False)
        ModelFavorite.objects.create(user=self.admin, model_id="alpha/model")
        self.client.force_login(self.admin)

        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"alpha/model": {}, "beta/model": {}},
        ):
            response = self.client.post(
                self.url,
                {
                    "action": "bulk_availability",
                    "enabled": "1",
                    "models": ["alpha/model", "beta/model"],
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["changed"], 2)
        self.assertEqual(response.json()["favorites_removed"], 0)
        self.assertTrue(
            ModelFavorite.objects.filter(
                user=self.admin,
                model_id="alpha/model",
            ).exists()
        )

    def test_stale_bulk_model_rejects_entire_batch_atomically(self):
        ModelVisibility.objects.create(model_id="alpha/model", enabled=False)
        ModelFavorite.objects.create(user=self.user, model_id="alpha/model")
        self.client.force_login(self.admin)

        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"alpha/model": {}},
        ):
            response = self.client.post(
                self.url,
                {
                    "action": "bulk_availability",
                    "enabled": "1",
                    "models": ["alpha/model", "gone/model"],
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertJSONEqual(
            response.content,
            {
                "error": "A selected model is no longer in the gateway catalog. Refresh the list and try again.",
            },
        )
        self.assertFalse(ModelVisibility.objects.get(model_id="alpha/model").enabled)
        self.assertTrue(
            ModelFavorite.objects.filter(
                user=self.user,
                model_id="alpha/model",
            ).exists()
        )

    def test_bulk_action_reports_gateway_failure_without_writing(self):
        ModelVisibility.objects.create(model_id="alpha/model", enabled=True)
        self.client.force_login(self.admin)

        with patch(
            "superharry.soul.available_route_catalog",
            side_effect=GatewayFailure("Catalog unavailable."),
        ):
            response = self.client.post(
                self.url,
                {
                    "action": "bulk_availability",
                    "enabled": "0",
                    "models": ["alpha/model"],
                },
            )

        self.assertEqual(response.status_code, 503)
        self.assertJSONEqual(
            response.content,
            {"error": "Catalog unavailable."},
        )
        self.assertTrue(ModelVisibility.objects.get(model_id="alpha/model").enabled)

    def test_disabling_model_removes_all_stored_favorites(self):
        ModelFavorite.objects.bulk_create([
            ModelFavorite(user=self.user, model_id="test/model"),
            ModelFavorite(user=self.admin, model_id="test/model"),
        ])
        self.client.force_login(self.admin)

        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"test/model": {}},
        ):
            response = self.client.post(
                self.url,
                {"action": "availability", "model": "test/model", "enabled": "0"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertJSONEqual(
            response.content,
            {
                "model": "test/model",
                "enabled": False,
                "favorites_removed": 2,
                "message": "Model disabled. Removed 2 favorites.",
            },
        )
        self.assertFalse(ModelVisibility.objects.get(model_id="test/model").enabled)
        self.assertFalse(
            ModelFavorite.objects.filter(model_id="test/model").exists()
        )

    def test_models_tab_is_limited_to_administrators(self):
        catalog = {"test/model": {"name": "Test model"}}
        with patch(
            "superharry.soul.available_route_catalog",
            return_value=catalog,
        ):
            self.client.force_login(self.user)
            self.assertNotContains(self.client.get(reverse("account-settings")), "#models")
            self.client.force_login(self.admin)
            response = self.client.get(reverse("account-settings"))

        self.assertContains(response, 'href="#models"')
        self.assertContains(response, "test/model")
        self.assertContains(response, 'aria-label="Availability for test/model"')

    def test_admin_favorite_uses_the_chat_favorite_preference(self):
        ModelVisibility.objects.create(model_id="test/model", enabled=True)
        self.client.force_login(self.admin)
        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"test/model": {}},
        ):
            response = self.client.post(
                self.url,
                {"action": "favorite", "model": "test/model", "favorite": "1"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(
            ModelFavorite.objects.filter(
                user=self.admin,
                model_id="test/model",
            ).exists()
        )
        ModelVisibility.objects.filter(model_id="test/model").update(enabled=False)
        with patch(
            "superharry.soul.available_route_catalog",
            return_value={"test/model": {}},
        ):
            response = self.client.post(
                self.url,
                {"action": "favorite", "model": "test/model", "favorite": "1"},
            )
        self.assertEqual(response.status_code, 409)

    def test_model_settings_report_gateway_failure_without_success(self):
        self.client.force_login(self.admin)
        with patch(
            "superharry.soul.available_route_catalog",
            side_effect=GatewayFailure("Catalog unavailable."),
        ):
            page = self.client.get(reverse("account-settings"))
            response = self.client.post(
                self.url,
                {"action": "availability", "model": "test/model", "enabled": "1"},
            )

        self.assertContains(page, "Catalog unavailable.")
        self.assertEqual(response.status_code, 503)
        self.assertJSONEqual(response.content, {"error": "Catalog unavailable."})

    def test_workspace_quota_tab_is_limited_to_administrators(self):
        self.client.force_login(self.user)
        self.assertNotContains(
            self.client.get(reverse("account-settings")),
            'href="#workspaces"',
        )
        self.client.force_login(self.admin)
        response = self.client.get(reverse("account-settings"))
        self.assertContains(response, 'href="#workspaces"')
        self.assertContains(response, "Conversation byte limit")
        self.assertContains(response, "Account file limit")

    def test_regular_user_cannot_change_workspace_quotas(self):
        ChatLimits.objects.update_or_create(pk=1)
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("settings-workspace-quota-update"),
            {
                "workspace_conversation_bytes": "1024",
                "workspace_conversation_files": "10",
                "workspace_account_bytes": "2048",
                "workspace_account_files": "20",
            },
        )
        self.assertEqual(response.status_code, 403)

    def test_administrator_can_update_workspace_quotas(self):
        ChatLimits.objects.update_or_create(pk=1)
        self.client.force_login(self.admin)
        response = self.client.post(
            reverse("settings-workspace-quota-update"),
            {
                "workspace_conversation_bytes": "1024",
                "workspace_conversation_files": "10",
                "workspace_account_bytes": "2048",
                "workspace_account_files": "20",
            },
        )
        self.assertEqual(response.status_code, 200)
        limits = ChatLimits.objects.get(pk=1)
        self.assertEqual(limits.workspace_conversation_bytes, 1024)
        self.assertEqual(limits.workspace_conversation_files, 10)
        self.assertEqual(limits.workspace_account_bytes, 2048)
        self.assertEqual(limits.workspace_account_files, 20)

    def test_workspace_quota_updates_reject_invalid_values(self):
        limits = ChatLimits.objects.update_or_create(
            pk=1,
            defaults={
                "workspace_conversation_bytes": 1024,
                "workspace_conversation_files": 10,
                "workspace_account_bytes": 2048,
                "workspace_account_files": 20,
            },
        )[0]
        self.client.force_login(self.admin)
        for invalid in ("0", "-1", "not-a-number", ""):
            with self.subTest(invalid=invalid):
                response = self.client.post(
                    reverse("settings-workspace-quota-update"),
                    {
                        "workspace_conversation_bytes": invalid,
                        "workspace_conversation_files": "10",
                        "workspace_account_bytes": "2048",
                        "workspace_account_files": "20",
                    },
                )
                self.assertEqual(response.status_code, 400)
                limits.refresh_from_db()
                self.assertEqual(limits.workspace_conversation_bytes, 1024)

    def test_changed_workspace_quota_is_enforced_and_reductions_remain_allowed(self):
        ChatLimits.objects.update_or_create(
            pk=1,
            defaults={
                "workspace_conversation_bytes": 100,
                "workspace_conversation_files": 10,
                "workspace_account_bytes": 100,
                "workspace_account_files": 10,
            },
        )
        conversation = Conversation.objects.create(owner=self.admin, title="Quota")
        self.client.force_login(self.admin)
        with tempfile.TemporaryDirectory() as root, override_settings(CONVERSATION_WORKSPACE_ROOT=root):
            workspace = provision_workspace(self.admin, conversation)
            workspace.write_file(self.admin, "working/kept.txt", b"x" * 20)
            response = self.client.post(
                reverse("settings-workspace-quota-update"),
                {
                    "workspace_conversation_bytes": "10",
                    "workspace_conversation_files": "2",
                    "workspace_account_bytes": "10",
                    "workspace_account_files": "2",
                },
            )
            self.assertEqual(response.status_code, 200)
            with self.assertRaises(WorkspaceQuotaExceeded):
                workspace.write_file(self.admin, "working/large.txt", b"x" * 11)
            candidate = workspace.prepare_candidate()
            (candidate / "working" / "kept.txt").unlink()
            workspace.commit_candidate(self.admin, candidate, "complete")
