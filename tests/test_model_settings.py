from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import TestCase
from django.urls import reverse

from superharry.models import ModelFavorite, ModelVisibility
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
