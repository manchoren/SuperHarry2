from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import SimpleTestCase, TestCase
from unittest.mock import patch


class VisionRouteResolutionTests(SimpleTestCase):
    def test_explicit_route_resolves_native_only_when_image_support_is_confirmed(self):
        from superharry.vision import resolve_native_vision_route

        catalog = {
            "vision/model": {
                "id": "vision/model",
                "capabilities": {"supportsVision": True},
            },
            "text/model": {
                "id": "text/model",
                "capabilities": {"supportsVision": False},
            },
            "unknown/model": {"id": "unknown/model"},
        }

        self.assertEqual(
            resolve_native_vision_route(
                "explicit",
                "vision/model",
                catalog,
            ),
            "vision/model",
        )
        self.assertIsNone(
            resolve_native_vision_route(
                "explicit",
                "text/model",
                catalog,
            )
        )
        self.assertIsNone(
            resolve_native_vision_route(
                "explicit",
                "unknown/model",
                catalog,
            )
        )

    def test_free_and_mixed_auto_only_resolve_when_every_candidate_supports_vision(self):
        from superharry.vision import resolve_native_vision_route

        catalog = {
            "free/model": {"id": "free/model", "capabilities": {"supportsVision": True}},
            "local/vision": {"id": "local/vision", "capabilities": {"supportsVision": True}},
            "local/text": {"id": "local/text", "capabilities": {"supportsVision": False}},
            "superharry-auto": {
                "id": "superharry-auto",
                "models": ["free/model", "local/vision"],
            },
        }
        self.assertEqual(
            resolve_native_vision_route("free", "free/model", catalog),
            "free/model",
        )
        confirmed = dict(catalog)
        confirmed["superharry-auto"] = {
            "id": "superharry-auto",
            "models": ["free/model", "local/vision"],
        }
        self.assertEqual(
            resolve_native_vision_route("auto", "superharry-auto", confirmed),
            "free/model",
        )
        mixed = dict(catalog)
        mixed["superharry-auto"] = {
            "id": "superharry-auto",
            "models": ["free/model", "local/text"],
        }
        self.assertIsNone(
            resolve_native_vision_route("auto", "superharry-auto", mixed),
        )

    def test_missing_metadata_and_route_changes_fail_closed(self):
        from superharry.vision import resolve_native_vision_route

        catalog = {"provider/vision": {"id": "provider/vision"}}
        self.assertIsNone(resolve_native_vision_route("explicit", "provider/vision", catalog))
        catalog["provider/vision"] = {
            "id": "provider/vision",
            "capabilities": {"supportsVision": True},
        }
        self.assertEqual(
            resolve_native_vision_route("explicit", "provider/vision", catalog),
            "provider/vision",
        )
        catalog["provider/vision"]["capabilities"] = {}
        self.assertIsNone(resolve_native_vision_route("explicit", "provider/vision", catalog))


class VisionPolicyApiTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(username="vision-admin", is_staff=True)
        self.staff.groups.add(Group.objects.get(name="Administrators"))
        self.regular = get_user_model().objects.create_user(username="vision-user")

    def test_staff_can_save_and_load_vision_policy_but_regular_users_cannot(self):
        self.client.force_login(self.staff)
        with patch(
            "superharry.vision.available_route_catalog",
            return_value={"vision/model": {"id": "vision/model", "capabilities": {"supportsVision": True}}},
        ):
            saved = self.client.post("/settings/vision-policy/", {
                "auxiliary_model": "qwen3.5:4b",
                "ocr_engine": "paddleocr",
                "ocr_device": "cpu",
                "placement": "adaptive",
                "automatic_preparation": "1",
                "max_active_inspections": "1",
                "idle_seconds": "300",
                "remote_opt_in": "1",
                "remote_destination": "vision/model",
            })
        self.assertEqual(saved.status_code, 200)
        loaded = self.client.get("/settings/vision-policy/")
        self.assertEqual(loaded.status_code, 200)
        self.assertEqual(loaded.json()["policy"]["idle_seconds"], 300)
        self.assertEqual(loaded.json()["policy"]["remote_destination"], "vision/model")

        self.client.force_login(self.regular)
        self.assertEqual(self.client.get("/settings/vision-policy/").status_code, 403)

    def test_aliases_are_rejected_and_dispatch_fails_closed_after_revocation(self):
        from superharry.models import VisionPolicy
        from superharry.vision import recheck_remote_vision_dispatch, validate_concrete_remote_destination

        catalog = {
            "free": {"id": "free", "models": ["provider/one", "provider/two"]},
            "superharry-auto": {"id": "superharry-auto", "targets": ["provider/one"]},
            "provider/vision": {"id": "provider/vision", "capabilities": {"supportsVision": True}},
        }
        self.assertIsNone(validate_concrete_remote_destination("free", catalog))
        self.assertIsNone(validate_concrete_remote_destination("superharry-auto", catalog))
        self.assertEqual(validate_concrete_remote_destination("provider/vision", catalog), "provider/vision")

        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/vision"
        policy.save()
        self.assertEqual(recheck_remote_vision_dispatch(self.staff, policy, catalog), "provider/vision")
        policy.remote_opt_in = False
        policy.save()
        self.assertIsNone(recheck_remote_vision_dispatch(self.staff, policy, catalog))

    def test_positive_vision_limits_reject_zero_and_over_the_bound(self):
        self.client.force_login(self.staff)
        for field, value in (("max_active_inspections", "0"), ("idle_seconds", "86401")):
            payload = {
                "auxiliary_model": "qwen3.5:4b",
                "ocr_engine": "paddleocr",
                "ocr_device": "cpu",
                "placement": "adaptive",
                "automatic_preparation": "1",
                "max_active_inspections": "1",
                "idle_seconds": "300",
            }
            payload[field] = value
            response = self.client.post("/settings/vision-policy/", payload)
            self.assertEqual(response.status_code, 400)
