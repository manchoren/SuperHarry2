import json

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import SimpleTestCase, TestCase
from django.core.files.uploadedfile import SimpleUploadedFile
from unittest.mock import patch


class VisionSavedSourceWarmupTests(TestCase):
    def setUp(self):
        self.staff = get_user_model().objects.create_user(username="saved-source-vision", is_staff=True)

    def test_remote_approved_saved_source_does_not_warm_local_vision(self):
        from superharry.models import VisionPolicy

        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/remote"
        policy.save()
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/remote": {"id": "provider/remote", "capabilities": {"supportsVision": True}},
        }
        self.client.force_login(self.staff)
        with patch(
            "superharry.chat.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.vision.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.vision._WARMUP_EXECUTOR.submit",
        ) as submit:
            response = self.client.post("/chat/sources/upload/", {
                "memory_enabled": "on",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "saved.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })

        self.assertEqual(response.status_code, 200)
        submit.assert_not_called()


class VisionRouteResolutionTests(SimpleTestCase):
    databases = {"default"}
    def test_text_and_unknown_chat_routes_resolve_the_concrete_local_vision_destination(self):
        from superharry.vision import resolve_chat_vision_dispatch, resolve_local_vision_route

        catalog = {
            "provider/text": {
                "id": "provider/text",
                "capabilities": {"supportsVision": False},
            },
            "superharry-vision/qwen3.5:4b": {
                "id": "superharry-vision/qwen3.5:4b",
                "capabilities": {"supportsVision": True},
            },
        }

        self.assertEqual(
            resolve_local_vision_route(catalog),
            "superharry-vision/qwen3.5:4b",
        )
        catalog["superharry-vision/qwen3.5:4b"].pop("capabilities")
        self.assertEqual(
            resolve_local_vision_route(catalog),
            "superharry-vision/qwen3.5:4b",
        )
        self.assertEqual(
            resolve_chat_vision_dispatch(
                get_user_model()(username="local-vision"),
                "explicit",
                "provider/text",
                catalog,
                True,
                vision_request=True,
            ),
            "superharry-vision/qwen3.5:4b",
        )

    def test_local_auxiliary_dispatch_warms_health_and_uses_the_local_route(self):
        from superharry.vision import dispatch_local_vision_request

        catalog = {
            "provider/text": {
                "id": "provider/text",
                "capabilities": {"supportsVision": False},
            },
            "superharry-vision/qwen3.5:4b": {
                "id": "superharry-vision/qwen3.5:4b",
                "capabilities": {"supportsVision": True},
            },
        }
        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "What is in this image?"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,cGl4ZWw="}},
            ],
        }]

        with patch(
            "superharry.vision.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.vision.local_vision_health",
            return_value=True,
        ), patch(
            "superharry.vision.warm_local_vision",
            return_value=True,
        ) as warm, patch(
            "superharry.vision.stream_reply",
            return_value=iter(["A", " red", " box"]),
        ) as stream:
            result = dispatch_local_vision_request(
                messages,
                request_id="chat-local-test",
                catalog=catalog,
            )

        self.assertEqual(result["route"], "superharry-vision/qwen3.5:4b")
        self.assertEqual(result["text"], "A red box")
        warm.assert_not_called()
        self.assertEqual(stream.call_args.kwargs["route_id"], "superharry-vision/qwen3.5:4b")
        self.assertEqual(stream.call_args.kwargs["vision_request_id"], "chat-local-test")

    def test_local_auxiliary_dispatch_warms_a_unhealthy_backend_then_rechecks(self):
        from superharry.vision import dispatch_local_vision_request

        catalog = {
            "superharry-vision/qwen3.5:4b": {
                "id": "superharry-vision/qwen3.5:4b",
            },
        }
        messages = [{"role": "user", "content": "Inspect the image"}]
        with patch(
            "superharry.vision.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.vision.local_vision_health",
            return_value=False,
        ), patch(
            "superharry.vision.warm_local_vision",
            return_value=True,
        ) as warm, patch(
            "superharry.vision.stream_reply",
            return_value=iter(["Recovered"]),
        ):
            result = dispatch_local_vision_request(messages, request_id="health-recovery")

        warm.assert_called_once()
        self.assertEqual(result["text"], "Recovered")

    def test_public_chat_keeps_text_route_and_dispatches_auxiliary_image_separately(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(
            username="local-vision-chat",
            is_staff=True,
        )
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.automatic_preparation = True
        policy.save()
        catalog = {
            "provider/text": {
                "id": "provider/text",
                "capabilities": {"supportsVision": False},
            },
            "superharry-vision/qwen3.5:4b": {
                "id": "superharry-vision/qwen3.5:4b",
                "capabilities": {"supportsVision": True},
            },
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured["messages"] = messages
            captured.update(kwargs)
            yield "The chat route answered."

        self.client.force_login(staff)
        with patch(
            "superharry.chat.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.chat_turns.available_route_catalog",
            return_value=catalog,
        ), patch(
            "superharry.vision.dispatch_local_vision_request",
            return_value={"route": "superharry-vision/qwen3.5:4b", "text": "A red box"},
        ) as local_dispatch, patch(
            "superharry.chat.stream_reply",
            fake_stream_reply,
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "What is in the image?",
                "model": "provider/text",
                "vision_request": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(response.streaming_content)

        self.assertEqual(captured["route_id"], "provider/text")
        local_dispatch.assert_called_once()
        auxiliary = local_dispatch.call_args.args[0][0]["content"]
        self.assertTrue(any(part["type"] == "image_url" for part in auxiliary if isinstance(part, dict)))

    def test_local_warmup_only_applies_to_eligible_unknown_or_text_routes(self):
        from superharry.vision import should_warm_local_vision

        policy = {
            "automatic_preparation": True,
            "remote_opt_in": False,
            "remote_destination": "",
        }
        text_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
        }
        native_catalog = {
            "provider/native": {"id": "provider/native", "capabilities": {"supportsVision": True}},
        }

        self.assertTrue(
            should_warm_local_vision(
                "explicit",
                "provider/text",
                text_catalog,
                policy,
            )
        )
        self.assertTrue(
            should_warm_local_vision(
                "explicit",
                "provider/unknown",
                {},
                policy,
            )
        )
        self.assertFalse(
            should_warm_local_vision(
                "explicit",
                "provider/native",
                native_catalog,
                policy,
            )
        )
        self.assertFalse(
            should_warm_local_vision(
                "explicit",
                "provider/text",
                text_catalog,
                policy,
                remote_vision_approval=True,
            )
        )
        policy["automatic_preparation"] = False
        self.assertFalse(
            should_warm_local_vision(
                "explicit",
                "provider/text",
                text_catalog,
                policy,
            )
        )

    def test_async_warmup_deduplicates_only_eligible_text_or_unknown_sources(self):
        from superharry.vision import warm_local_vision_async

        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
        }
        policy = {"automatic_preparation": True}
        executor = __import__("unittest.mock", fromlist=["Mock"]).Mock()
        first = warm_local_vision_async(
            "explicit",
            "provider/text",
            catalog,
            policy,
            executor=executor,
            source_key="source-1",
        )
        second = warm_local_vision_async(
            "explicit",
            "provider/text",
            catalog,
            policy,
            executor=executor,
            source_key="source-1",
        )

        self.assertTrue(first)
        self.assertFalse(second)
        executor.submit.assert_called_once()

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

    def test_delegated_model_administrator_cannot_manage_vision_policy(self):
        delegated = get_user_model().objects.create_user(
            username="delegated-model-admin",
            is_staff=True,
        )
        delegated.groups.add(Group.objects.get(name="Administrators"))
        self.client.force_login(delegated)
        response = self.client.get("/settings/vision-policy/")
        self.assertEqual(response.status_code, 403)

    def test_regular_user_can_dispatch_confirmed_native_image_route(self):
        self.client.force_login(self.regular)
        png = b"\x89PNG\r\n\x1a\nsynthetic"
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            captured["messages"] = messages
            yield "inspected"

        catalog = {
            "provider/vision": {
                "id": "provider/vision",
                "capabilities": {"supportsVision": True},
            }
        }
        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), patch("superharry.chat_turns.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/vision",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "Inspect this image",
                "model": "provider/vision",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    png,
                    content_type="image/png",
                ),
            })
            list(response.streaming_content)

        self.assertEqual(captured["route_id"], "provider/vision")
        self.assertTrue(any(
            part.get("type") == "image_url"
            for message in captured["messages"]
            if isinstance(message.get("content"), list)
            for part in message["content"]
            if isinstance(part, dict)
        ))

    def test_remote_opt_in_dispatches_concretely_then_revocation_fails_closed(self):
        from superharry.models import VisionPolicy

        explicit_staff = get_user_model().objects.create_user(
            username="remote-vision-staff",
            is_staff=True,
        )
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/vision"
        policy.save()
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/vision": {"id": "provider/vision", "capabilities": {"supportsVision": True}},
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            yield "inspected"

        self.client.force_login(explicit_staff)
        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), patch("superharry.chat_turns.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "Inspect remotely",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(response.streaming_content)
            self.assertEqual(captured["route_id"], "provider/vision")

            policy.remote_opt_in = False
            policy.save()
            revoked = self.client.post("/chat/send/", {
                "message": "Inspect after revoke",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            self.assertEqual(revoked.status_code, 400)

    def test_free_and_mixed_auto_public_chat_dispatch_require_all_confirmed_routes(self):
        self.client.force_login(self.regular)
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            yield "inspected"

        cases = (
            (
                "free",
                "provider/free",
                {
                    "provider/free": {
                        "id": "provider/free",
                        "capabilities": {"supportsVision": True},
                    },
                },
                "provider/free",
            ),
            (
                "auto",
                "superharry-auto",
                {
                    "superharry-auto": {
                        "id": "superharry-auto",
                        "models": ["provider/free", "provider/local"],
                    },
                    "provider/free": {
                        "id": "provider/free",
                        "capabilities": {"supportsVision": True},
                    },
                    "provider/local": {
                        "id": "provider/local",
                        "capabilities": {"supportsVision": True},
                    },
                },
                "provider/free",
            ),
        )
        for selection, route_id, catalog, expected_route in cases:
            with self.subTest(selection=selection), patch(
                "superharry.chat.available_route_catalog",
                return_value=catalog,
            ), patch("superharry.chat.stream_reply", fake_stream_reply), patch(
                "superharry.chat_turns.available_route_catalog",
                return_value=catalog,
            ), self.settings(
                CHAT_MODEL="provider/free",
                AUTO_CHAT_MODEL=route_id,
                OMNIROUTE_URL="http://gateway.invalid",
                OMNIROUTE_API_KEY="synthetic",
            ):
                if selection == "auto":
                    from superharry.models import ChatRoute
                    ChatRoute.select(route_id)
                response = self.client.post("/chat/send/", {
                    "message": "Inspect this image",
                    "model": selection,
                    "vision_request": "1",
                    "attachment": SimpleUploadedFile(
                        "pixel.png",
                        b"\x89PNG\r\n\x1a\nsynthetic",
                        content_type="image/png",
                    ),
                })
                list(response.streaming_content)
                self.assertEqual(captured["route_id"], expected_route)

        mixed_catalog = cases[1][2].copy()
        mixed_catalog["provider/local"] = {
            "id": "provider/local",
            "capabilities": {"supportsVision": False},
        }
        with patch("superharry.chat.available_route_catalog", return_value=mixed_catalog), self.settings(
            CHAT_MODEL="provider/free",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "Inspect mixed Auto",
                "model": "auto",
                "vision_request": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            self.assertEqual(response.status_code, 400)

    def test_composer_shows_remote_pixel_consent_only_for_approved_staff_policy(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(username="composer-vision-staff", is_staff=True)
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/vision"
        policy.save()
        catalog = {
            "provider/vision": {
                "id": "provider/vision",
                "capabilities": {"supportsVision": True},
            }
        }
        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/vision",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            page = self.client.get("/")

        self.assertContains(page, 'id="remote-pixel-inspection"')
        self.assertContains(page, 'name="remote_vision_approval"')
        self.assertContains(page, 'name="vision_request"')
        self.assertContains(page, "Approve remote full-image inspection")
        self.assertContains(page, 'data-policy-available="false" disabled')

        text_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/remote": {"id": "provider/remote", "capabilities": {"supportsVision": True}},
        }
        policy.remote_destination = "provider/remote"
        policy.save()
        with patch("superharry.chat.available_route_catalog", return_value=text_catalog), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            remote_page = self.client.get("/")
        self.assertContains(remote_page, 'id="remote-pixel-inspection"')
        self.assertNotContains(remote_page, 'aria-describedby="remote-pixel-help" disabled')
        self.assertContains(remote_page, "complete attached image once")

        policy.remote_opt_in = False
        policy.save()
        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/vision",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            page = self.client.get("/")
        self.assertContains(page, 'id="remote-pixel-inspection"')
        self.assertContains(page, 'data-policy-available="false" disabled')

        self.client.force_login(self.regular)
        policy.remote_opt_in = True
        policy.remote_destination = "provider/vision"
        policy.save()
        with patch("superharry.chat.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/vision",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            regular_page = self.client.get("/")
        self.assertContains(regular_page, 'id="remote-pixel-inspection"')
        self.assertContains(regular_page, 'data-policy-available="false" disabled')

    def test_native_route_rejects_remote_approval_and_remote_route_accepts_it(self):
        staff = get_user_model().objects.create_user(
            username="native-vs-remote-staff",
            is_staff=True,
        )
        from superharry.models import VisionPolicy

        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/remote"
        policy.save()

        native_catalog = {
            "provider/native": {
                "id": "provider/native",
                "capabilities": {"supportsVision": True},
            },
            "provider/remote": {
                "id": "provider/remote",
                "capabilities": {"supportsVision": True},
            },
        }
        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=native_catalog), self.settings(
            CHAT_MODEL="provider/native",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            denied = self.client.post("/chat/send/", {
                "message": "Inspect the native image",
                "model": "provider/native",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
        self.assertEqual(denied.status_code, 400)

        remote_catalog = {
            "provider/text": {
                "id": "provider/text",
                "capabilities": {"supportsVision": False},
            },
            "provider/remote": {
                "id": "provider/remote",
                "capabilities": {"supportsVision": True},
            },
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            yield "remote inspected"

        with patch("superharry.chat.available_route_catalog", return_value=remote_catalog), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), patch("superharry.chat_turns.available_route_catalog", return_value=remote_catalog), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            approved = self.client.post("/chat/send/", {
                "message": "Inspect on the approved remote route",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(approved.streaming_content)
        self.assertEqual(captured["route_id"], "provider/remote")

    def test_remote_approval_is_invalid_when_native_route_matches_remote_destination(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(username="native-remote-same", is_staff=True)
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/native"
        policy.save()
        catalog = {
            "provider/native": {
                "id": "provider/native",
                "capabilities": {"supportsVision": True},
            }
        }
        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), self.settings(
            CHAT_MODEL="provider/native",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "Inspect without remote fallback",
                "model": "provider/native",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
        self.assertEqual(response.status_code, 400)

    def test_execute_recheck_rejects_remote_approval_when_route_turns_native(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(username="execute-route-change", is_staff=True)
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/native"
        policy.save()

        admission_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/native": {"id": "provider/native", "capabilities": {"supportsVision": True}},
        }
        execute_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": True}},
            "provider/native": {"id": "provider/native", "capabilities": {"supportsVision": True}},
        }
        calls = []

        def fake_stream_reply(messages, **kwargs):
            calls.append(kwargs)
            yield "must not dispatch"

        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=admission_catalog), patch(
            "superharry.chat_turns.available_route_catalog",
            side_effect=[admission_catalog, execute_catalog],
        ), patch("superharry.chat.stream_reply", fake_stream_reply), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "Route changes during execution",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            events = [json.loads(chunk) for chunk in response.streaming_content]

        self.assertTrue(any("error" in event for event in events))
        self.assertEqual(calls, [])

    def test_route_change_after_admission_rechecks_remote_approval_and_native_support(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(username="route-change-staff", is_staff=True)
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/remote"
        policy.save()
        self.client.force_login(staff)

        text_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/remote": {"id": "provider/remote", "capabilities": {"supportsVision": True}},
        }
        def fake_stream_reply(messages, **kwargs):
            yield "remote inspected"
        with patch("superharry.chat.available_route_catalog", return_value=text_catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=text_catalog
        ), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            first = self.client.post("/chat/send/", {
                "message": "First remote request",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(first.streaming_content)

        native_catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": True}},
            "provider/remote": {"id": "provider/remote", "capabilities": {"supportsVision": True}},
        }
        with patch("superharry.chat.available_route_catalog", return_value=native_catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=native_catalog
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            changed = self.client.post("/chat/send/", {
                "message": "Route changed to native",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
        self.assertEqual(changed.status_code, 400)

    def test_attachment_without_requested_inspection_preserves_normal_route(self):
        self.client.force_login(self.regular)
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            yield "normal reply"

        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), patch("superharry.chat_turns.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "A normal chat with an attached image",
                "model": "provider/text",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(response.streaming_content)

        self.assertEqual(captured["route_id"], "provider/text")

    def test_text_route_receives_bounded_ocr_and_source_id_without_image_bytes(self):
        self.client.force_login(self.regular)
        from superharry.ocr import schedule_ocr_for_saved_input
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (24, 16), "white").save(buffer, "PNG")
        png = buffer.getvalue()
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured["messages"] = messages
            captured.update(kwargs)
            yield "The screenshot says Revenue 2026."

        def complete_ocr(source):
            result = schedule_ocr_for_saved_input(source)
            if result is not None:
                result.status = "complete"
                result.text = "Revenue 2026"
                result.blocks = [{"text": "Revenue", "coordinates": [[1, 2, 3, 4]], "confidence": 0.91}]
                result.save(update_fields=("status", "text", "blocks", "updated_at"))
            return result

        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), patch(
            "superharry.ocr.schedule_ocr_for_saved_input",
            side_effect=complete_ocr,
        ), patch(
            "superharry.chat.stream_reply",
            fake_stream_reply,
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            response = self.client.post("/chat/send/", {
                "message": "What text is in the screenshot?",
                "model": "provider/text",
                "attachment": SimpleUploadedFile(
                    "screenshot.png",
                    png,
                    content_type="image/png",
                ),
            })
            list(response.streaming_content)

        serialized = json.dumps(captured["messages"], ensure_ascii=False)
        self.assertIn("Revenue 2026", serialized)
        self.assertIn("source_id", serialized)
        self.assertNotIn("data:image/", serialized)

    def test_follow_up_reuses_recent_source_ocr_without_new_attachment(self):
        self.client.force_login(self.regular)
        from superharry.models import Conversation
        from superharry.ocr import schedule_ocr_for_saved_input
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", (24, 16), "white").save(buffer, "PNG")
        png = buffer.getvalue()
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
        }
        captured = {}

        def complete_ocr(source):
            result = schedule_ocr_for_saved_input(source)
            if result is not None:
                result.status = "complete"
                result.text = "Earlier chart caption"
                result.blocks = []
                result.save(update_fields=("status", "text", "blocks", "updated_at"))
            return result

        def first_stream_reply(messages, **kwargs):
            yield "first answer"

        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), patch(
            "superharry.ocr.schedule_ocr_for_saved_input",
            side_effect=complete_ocr,
        ), patch(
            "superharry.chat.stream_reply",
            first_stream_reply,
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            first = self.client.post("/chat/send/", {
                "message": "Read this chart",
                "model": "provider/text",
                "attachment": SimpleUploadedFile("chart.png", png, content_type="image/png"),
            })
            list(first.streaming_content)
        conversation = Conversation.objects.filter(owner=self.regular).latest("pk")

        def capture_follow_up(messages, **kwargs):
            captured["messages"] = messages
            yield "follow-up answer"

        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), patch(
            "superharry.chat.stream_reply",
            capture_follow_up,
        ), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            follow_up = self.client.post(f"/chat/{conversation.pk}/send/", {
                "message": "Now inspect the right side",
                "model": "provider/text",
            })
            list(follow_up.streaming_content)

        serialized = json.dumps(captured["messages"], ensure_ascii=False)
        self.assertIn("Earlier chart caption", serialized)
        self.assertIn("source_id", serialized)
        self.assertNotIn("data:image/", serialized)

    def test_remote_dispatch_requires_per_request_approval_and_fail_closed_without_it(self):
        from superharry.models import VisionPolicy

        staff = get_user_model().objects.create_user(username="consented-remote-staff", is_staff=True)
        policy = VisionPolicy.objects.get_or_create(pk=1)[0]
        policy.remote_opt_in = True
        policy.remote_destination = "provider/vision"
        policy.save()
        catalog = {
            "provider/text": {"id": "provider/text", "capabilities": {"supportsVision": False}},
            "provider/vision": {"id": "provider/vision", "capabilities": {"supportsVision": True}},
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            yield "remote inspected"

        self.client.force_login(staff)
        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat.stream_reply", fake_stream_reply
        ), patch("superharry.chat_turns.available_route_catalog", return_value=catalog), self.settings(
            CHAT_MODEL="provider/text",
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            unapproved = self.client.post("/chat/send/", {
                "message": "Inspect remotely",
                "model": "provider/text",
                "vision_request": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            self.assertEqual(unapproved.status_code, 400)

            approved = self.client.post("/chat/send/", {
                "message": "Inspect remotely",
                "model": "provider/text",
                "vision_request": "1",
                "remote_vision_approval": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })
            list(approved.streaming_content)
            self.assertEqual(captured["route_id"], "provider/vision")

    def test_scheduled_dispatch_preserves_the_schedule_route_not_conversation_route(self):
        from django.utils import timezone
        from superharry.models import ChatInput, Conversation, Schedule
        from superharry.scheduler import run_due

        conversation = Conversation.objects.create(
            owner=self.regular,
            title="Scheduled",
            preferred_model="provider/conversation",
        )
        selected = ChatInput.objects.create(
            owner=self.regular,
            name="scheduled.png",
            media_type="image/png",
            payload=b"\x89PNG\r\n\x1a\nsynthetic",
        )
        schedule = Schedule.objects.create(
            owner=self.regular,
            conversation=conversation,
            prompt="Inspect the selected image",
            next_run=timezone.now() - timezone.timedelta(minutes=1),
            timezone="America/Guayaquil",
            repetition="once",
            input_ids=[selected.pk],
            preferred_model="provider/scheduled",
        )
        catalog = {
            "provider/scheduled": {"id": "provider/scheduled", "capabilities": {"supportsVision": True}},
            "provider/conversation": {"id": "provider/conversation", "capabilities": {"supportsVision": True}},
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            captured["messages"] = messages
            yield "scheduled reply"

        with patch("superharry.scheduler.available_routes", return_value=["provider/scheduled", "provider/conversation"]), patch(
            "superharry.chat.available_route_catalog", return_value=catalog
        ), patch("superharry.chat.stream_reply", fake_stream_reply), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), self.settings(
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            run_due()

        self.assertEqual(captured["route_id"], "provider/scheduled")
        self.assertTrue(any(
            part.get("type") == "image_url"
            for message in captured.get("messages", [])
            if isinstance(message.get("content"), list)
            for part in message["content"]
            if isinstance(part, dict)
        ))
        schedule.refresh_from_db()
        self.assertFalse(schedule.canceled)

    def test_scheduled_unconfirmed_route_strips_image_parts_and_preserves_route(self):
        from django.utils import timezone
        from superharry.models import ChatInput, Conversation, Schedule
        from superharry.scheduler import run_due

        conversation = Conversation.objects.create(
            owner=self.regular,
            title="Scheduled text route",
            preferred_model="provider/conversation",
        )
        selected = ChatInput.objects.create(
            owner=self.regular,
            name="scheduled.png",
            media_type="image/png",
            payload=b"\x89PNG\r\n\x1a\nsynthetic",
        )
        schedule = Schedule.objects.create(
            owner=self.regular,
            conversation=conversation,
            prompt="Use the scheduled text route",
            next_run=timezone.now() - timezone.timedelta(minutes=1),
            timezone="America/Guayaquil",
            repetition="once",
            input_ids=[selected.pk],
            preferred_model="provider/text",
        )
        catalog = {
            "provider/text": {"id": "provider/text"},
            "provider/conversation": {
                "id": "provider/conversation",
                "capabilities": {"supportsVision": True},
            },
        }
        captured = {}

        def fake_stream_reply(messages, **kwargs):
            captured.update(kwargs)
            captured["messages"] = messages
            yield "text reply"

        with patch("superharry.scheduler.available_routes", return_value=["provider/text", "provider/conversation"]), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), patch("superharry.chat.stream_reply", fake_stream_reply), self.settings(
            OMNIROUTE_URL="http://gateway.invalid",
            OMNIROUTE_API_KEY="synthetic",
        ):
            run_due()

        self.assertEqual(captured["route_id"], "provider/text")
        self.assertFalse(any(
            part.get("type") == "image_url"
            for message in captured.get("messages", [])
            if isinstance(message.get("content"), list)
            for part in message["content"]
            if isinstance(part, dict)
        ))

    def test_regular_user_image_dispatch_fails_closed_for_missing_metadata(self):
        self.client.force_login(self.regular)
        catalog = {
            "provider/text": {"id": "provider/text"},
        }
        with patch("superharry.chat.available_route_catalog", return_value=catalog), patch(
            "superharry.chat_turns.available_route_catalog", return_value=catalog
        ), self.settings(CHAT_MODEL="provider/text"):
            response = self.client.post("/chat/send/", {
                "message": "Inspect this image",
                "model": "provider/text",
                "vision_request": "1",
                "attachment": SimpleUploadedFile(
                    "pixel.png",
                    b"\x89PNG\r\n\x1a\nsynthetic",
                    content_type="image/png",
                ),
            })

        self.assertEqual(response.status_code, 400)
