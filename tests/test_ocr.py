from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.exceptions import PermissionDenied
from django.test import TestCase


class OcrPublicSeamTests(TestCase):
    def image_png(self, size=(24, 16)):
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", size, "white").save(buffer, "PNG")
        return buffer.getvalue()

    def test_image_tools_are_public_chat_functions_with_bounded_parameters(self):
        from superharry.chat import IMAGE_INSPECTION_TOOLS

        names = {tool["function"]["name"] for tool in IMAGE_INSPECTION_TOOLS}
        self.assertEqual(names, {"read_image_text", "inspect_image"})
        read = next(tool for tool in IMAGE_INSPECTION_TOOLS if tool["function"]["name"] == "read_image_text")
        inspect = next(tool for tool in IMAGE_INSPECTION_TOOLS if tool["function"]["name"] == "inspect_image")
        self.assertEqual(read["function"]["parameters"]["required"], ["source_id"])
        self.assertEqual(inspect["function"]["parameters"]["required"], ["source_id", "question"])
        self.assertEqual(
            set(inspect["function"]["parameters"]["properties"]["region"]["properties"]),
            {"x", "y", "width", "height"},
        )

    def test_read_image_text_rechecks_owner_and_rejects_invalid_region(self):
        from django.contrib.auth import get_user_model
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import read_image_text

        owner = get_user_model().objects.create_user(username="image-reader")
        other = get_user_model().objects.create_user(username="image-reader-other")
        conversation = Conversation.objects.create(owner=owner, title="Reader")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        from superharry.ocr import schedule_ocr_for_saved_input

        result = schedule_ocr_for_saved_input(source)
        result.status = "complete"
        result.text = "Hello from OCR"
        result.blocks = [{"text": "Hello", "coordinates": [[0, 0, 8, 8]], "confidence": 0.91}]
        result.save(update_fields=("status", "text", "blocks", "updated_at"))

        observed = read_image_text(owner, conversation, source.pk)
        self.assertEqual(observed["status"], "complete")
        self.assertEqual(observed["text"], "Hello from OCR")
        self.assertEqual(observed["source_id"], source.pk)
        self.assertIsNone(observed["region"])

        with self.assertRaises(PermissionDenied):
            read_image_text(other, conversation, source.pk)
        with self.assertRaises(ValueError):
            read_image_text(owner, conversation, source.pk, {"x": 0.0, "y": 0.0, "width": 1.1, "height": 1.0})

    def test_inspect_image_cache_is_keyed_by_question_region_and_policy(self):
        from unittest.mock import patch
        from django.contrib.auth import get_user_model
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import inspect_image

        owner = get_user_model().objects.create_user(username="image-inspector")
        conversation = Conversation.objects.create(owner=owner, title="Inspector")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scene.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        region = {"x": 0.0, "y": 0.0, "width": 0.5, "height": 0.5}

        with patch("superharry.ocr.dispatch_image_inspection", return_value={"route": "superharry-vision/qwen3.5:4b", "text": "A red box"}) as dispatch:
            first = inspect_image(owner, conversation, source.pk, "What is here?", region)
            cached = inspect_image(owner, conversation, source.pk, "What is here?", region)
            distinct = inspect_image(owner, conversation, source.pk, "What color is here?", region)

        self.assertEqual(first["text"], "A red box")
        self.assertTrue(cached["cached"])
        self.assertFalse(first["cached"])
        self.assertFalse(distinct["cached"])
        self.assertEqual(dispatch.call_count, 2)

    def test_cache_manifest_rejects_changed_weight_file_digest(self):
        import json
        import tempfile
        from pathlib import Path
        from superharry.ocr import validate_weight_manifest

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / ".paddlex" / "official_models" / "model"
            cache.mkdir(parents=True)
            weight = cache / "model.params"
            weight.write_bytes(b"original-weight")
            import hashlib
            manifest = {
                "paddleocr": "3.3.2",
                "paddlepaddle": "3.1.1",
                "ocr_version": "PP-OCRv5",
                "languages": {
                    "en": "en_PP-OCRv5_mobile_rec",
                    "es-419": "latin_PP-OCRv5_mobile_rec",
                },
                "runtime_languages": {
                    "en": "en",
                    "es-419": "es",
                },
                "cache_files": {
                    "model/model.params": hashlib.sha256(b"original-weight").hexdigest()
                },
            }
            (root / "weights.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / "provisioned-v1").write_text("provisioned", encoding="ascii")
            self.assertTrue(validate_weight_manifest(directory))
            weight.write_bytes(b"changed-weight")
            self.assertFalse(validate_weight_manifest(directory))

    def test_ocr_status_values_are_explicit(self):
        from superharry.models import OcrResult

        self.assertEqual(
            {status.value for status in OcrResult.Status},
            {"pending", "running", "complete", "blank", "failed"},
        )

    def test_composer_png_and_jpeg_uploads_are_persisted_as_image_media_and_scheduled(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation, OcrResult

        owner = get_user_model().objects.create_user(username="ocr-composer-upload")
        self.client.force_login(owner)
        conversation = Conversation.objects.create(
            owner=owner,
            title="Composer upload",
            preferred_model="test/model",
        )
        from io import BytesIO
        from PIL import Image
        jpeg = BytesIO()
        Image.new("RGB", (24, 16), "white").save(jpeg, "JPEG")

        def fake_stream(*args, **kwargs):
            return iter(("OK",))

        def persist_only(request, identity, create_reply, *args, **kwargs):
            create_reply()
            from django.http import JsonResponse
            return JsonResponse({"persisted": True})

        with (
            patch("superharry.chat.available_route_catalog", return_value={"test/model": {}}),
            patch("superharry.chat.stream_reply", side_effect=fake_stream),
            patch("superharry.chat.start_submission", side_effect=persist_only),
        ):
            response = self.client.post(
                f"/chat/{conversation.pk}/send/",
                {
                    "message": "Inspect these",
                    "attachment": [
                        SimpleUploadedFile("scan.png", self.image_png(), content_type="application/octet-stream"),
                        SimpleUploadedFile("scan.jpg", jpeg.getvalue(), content_type="application/octet-stream"),
                    ],
                },
            )
            if hasattr(response, "streaming_content"):
                list(response.streaming_content)

        inputs = ChatInput.objects.filter(owner=owner, message__conversation=conversation).order_by("pk")
        self.assertEqual(list(inputs.values_list("media_type", flat=True)), ["image/png", "image/jpeg"])
        self.assertEqual(OcrResult.objects.filter(owner=owner, conversation=conversation).count(), 2)

    def test_composer_attachment_resolves_conversation_through_message(self):
        from superharry.models import ChatInput, Conversation, Message
        from superharry.ocr import resolved_source_conversation, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-composer-owner")
        conversation = Conversation.objects.create(owner=owner, title="Composer")
        prompt = Message.objects.create(conversation=conversation, role=Message.Role.USER, content="OCR this")
        source = ChatInput.objects.create(
            owner=owner,
            message=prompt,
            conversation=None,
            name="composer.png",
            media_type="image/png",
            payload=self.image_png(),
        )

        result = schedule_ocr_for_saved_input(source)
        self.assertEqual(resolved_source_conversation(source).pk, conversation.pk)
        self.assertEqual(result.conversation_id, conversation.pk)

    def test_paddle_predict_receives_supported_numpy_image_for_english_and_spanish(self):
        from io import BytesIO
        from PIL import Image
        from superharry.ocr import run_paddle_ocr

        buffer = BytesIO()
        Image.new("RGB", (24, 16), "white").save(buffer, "PNG")
        result = run_paddle_ocr(
            buffer.getvalue(),
            fixture_result={
                "status": "complete",
                "text": "Hola, mundo",
                "blocks": [{"text": "Hola, mundo", "coordinates": [[1, 2, 3, 4]], "confidence": 0.9}],
            },
        )
        self.assertEqual(result["text"], "Hola, mundo")
        self.assertEqual(result["blocks"][0]["confidence"], 0.9)
    def test_conversation_source_upload_schedules_one_ocr_without_creating_a_reply(self):
        from superharry.models import ChatSubmission, Conversation, OcrResult

        owner = get_user_model().objects.create_user(username="ocr-owner")
        self.client.force_login(owner)
        png = self.image_png()

        response = self.client.post(
            "/chat/sources/upload/",
            {"attachment": SimpleUploadedFile("blank.png", png, content_type="image/png")},
        )

        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get(owner=owner)
        results = OcrResult.objects.filter(owner=owner, conversation=conversation)
        self.assertEqual(results.count(), 1)
        self.assertEqual(results.get().status, "pending")
        self.assertFalse(ChatSubmission.objects.exists())

    def test_ocr_result_is_reusable_and_denied_across_owner_or_conversation(self):
        from django.core.exceptions import PermissionDenied
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import inspect_ocr_result, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-owner-2")
        other = get_user_model().objects.create_user(username="ocr-other")
        conversation = Conversation.objects.create(owner=owner, title="Private")
        other_conversation = Conversation.objects.create(owner=owner, title="Other conversation")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        first = schedule_ocr_for_saved_input(source)
        second = schedule_ocr_for_saved_input(source)

        self.assertEqual(first.pk, second.pk)
        self.assertEqual(inspect_ocr_result(owner, conversation, source).pk, first.pk)
        with self.assertRaises(PermissionDenied):
            inspect_ocr_result(other, conversation, source)
        with self.assertRaises(PermissionDenied):
            inspect_ocr_result(owner, other_conversation, source)

    def test_owner_conversation_ocr_inspection_exposes_bounded_text_and_denies_other_owner(self):
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-inspection-owner")
        other = get_user_model().objects.create_user(username="ocr-inspection-other")
        conversation = Conversation.objects.create(owner=owner, title="Inspection")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        result = schedule_ocr_for_saved_input(source)
        result.status = "complete"
        result.text = "Hola desde OCR"
        result.blocks = [{"text": "Hola", "coordinates": [[1, 2, 3, 4]], "confidence": 0.91}]
        result.save(update_fields=("status", "text", "blocks", "updated_at"))

        self.client.force_login(owner)
        response = self.client.get(f"/inputs/{source.pk}/ocr/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["text"], "Hola desde OCR")
        self.assertEqual(response.json()["blocks"][0]["confidence"], 0.91)

        self.client.force_login(other)
        denied = self.client.get(f"/inputs/{source.pk}/ocr/")
        self.assertEqual(denied.status_code, 404)

    def test_worker_rejects_malformed_input_and_reports_missing_weights_sanitized(self):
        from superharry.ocr import run_paddle_ocr

        malformed = run_paddle_ocr(b"not an image", weights_dir="/definitely/missing/ocr-weights")
        self.assertEqual(malformed["status"], "failed")
        self.assertEqual(malformed["reason"], "malformed_input")
        self.assertFalse(any("not an image" in str(value) for value in malformed.values()))

        unavailable = run_paddle_ocr(self.image_png(), weights_dir="/definitely/missing/ocr-weights")
        self.assertEqual(unavailable["status"], "failed")
        self.assertEqual(unavailable["reason"], "unavailable_weights")

    def test_magic_format_and_malformed_payload_are_rejected_before_scheduling(self):
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-magic-owner")
        conversation = Conversation.objects.create(owner=owner, title="Magic")
        png_header = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="fake.png",
            media_type="image/png",
            payload=b"\x89PNG\r\n\x1a\n",
        )
        jpeg_as_png = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="wrong.png",
            media_type="image/png",
            payload=b"\xff\xd8\xff\x00\x00",
        )
        self.assertIsNone(schedule_ocr_for_saved_input(png_header))
        self.assertIsNone(schedule_ocr_for_saved_input(jpeg_as_png))

    def test_worker_fixtures_cover_blank_english_spanish_and_rotated_text(self):
        from io import BytesIO
        from PIL import Image
        from superharry.ocr import run_paddle_ocr

        buffer = BytesIO()
        Image.new("RGB", (32, 32), "white").save(buffer, "PNG")
        png = buffer.getvalue()
        blank = run_paddle_ocr(png, fixture_result={"status": "blank", "text": "", "blocks": []})
        english = run_paddle_ocr(png, fixture_result={"status": "complete", "text": "Hello", "blocks": [
            {"text": "Hello", "coordinates": [[0, 0], [20, 0], [20, 8], [0, 8]], "confidence": 0.99}
        ]})
        spanish = run_paddle_ocr(png, fixture_result={"status": "complete", "text": "Hola, mundo", "blocks": [
            {"text": "Hola, mundo", "coordinates": [[5, 5], [40, 5], [40, 15], [5, 15]], "confidence": 0.98}
        ]})
        rotated = run_paddle_ocr(png, fixture_result={"status": "complete", "text": "Rotated", "blocks": [
            {"text": "Rotated", "coordinates": [[30, 5], [30, 25], [10, 25], [10, 5]], "confidence": 0.97}
        ]})
        self.assertEqual(blank["status"], "blank")
        self.assertEqual(english["text"], "Hello")
        self.assertEqual(spanish["text"], "Hola, mundo")
        self.assertEqual(rotated["blocks"][0]["coordinates"][0], [30, 5])

    def test_deleting_a_source_removes_its_cached_ocr_result(self):
        from io import BytesIO
        from PIL import Image
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-delete-owner")
        conversation = Conversation.objects.create(owner=owner, title="Delete OCR")
        buffer = BytesIO()
        Image.new("RGB", (24, 16), "white").save(buffer, "JPEG")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.jpg",
            media_type="image/jpeg",
            payload=buffer.getvalue(),
        )
        schedule_ocr_for_saved_input(source)
        self.assertTrue(OcrResult.objects.filter(source=source).exists())

        source.delete()
        self.assertFalse(OcrResult.objects.filter(source_id=source.pk).exists())

    def test_overlapping_claim_and_removal_during_processing_are_safe(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-concurrency-owner")
        conversation = Conversation.objects.create(owner=owner, title="Concurrency")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        result = schedule_ocr_for_saved_input(source)

        def remove_source(*args, **kwargs):
            source.delete()
            return {"status": "complete", "text": "late", "blocks": []}

        with patch("superharry.ocr.run_paddle_ocr", side_effect=remove_source):
            self.assertEqual(process_pending_ocr(), 1)
        self.assertFalse(OcrResult.objects.filter(pk=result.pk).exists())
        self.assertFalse(ChatInput.objects.filter(pk=source.pk).exists())

        second = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="second.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        second_result = schedule_ocr_for_saved_input(second)
        with patch("superharry.ocr.run_paddle_ocr", return_value={"status": "blank", "text": "", "blocks": []}):
            self.assertEqual(process_pending_ocr(), 1)
            self.assertEqual(process_pending_ocr(), 0)
        second_result.refresh_from_db()
        self.assertIn(second_result.status, {"blank", "complete"})

    def test_revision_change_during_processing_prevents_result_write(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-postprocess-owner")
        conversation = Conversation.objects.create(owner=owner, title="Post-process revision")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        result = schedule_ocr_for_saved_input(source)

        def revise_during_processing(*args, **kwargs):
            source.revision += 1
            source.save(update_fields=("revision",))
            return {"status": "complete", "text": "late text", "blocks": []}

        with patch("superharry.ocr.run_paddle_ocr", side_effect=revise_during_processing):
            self.assertEqual(process_pending_ocr(), 1)
        self.assertFalse(type(result).objects.filter(pk=result.pk).exists())
        rescheduled = type(result).objects.filter(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=source.revision,
            status="pending",
        )
        self.assertEqual(rescheduled.count(), 1)

    def test_payload_mutation_during_processing_rejects_stale_result_and_reschedules_identity(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-payload-mutation-owner")
        conversation = Conversation.objects.create(owner=owner, title="Payload mutation")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)

        def mutate_payload(*args, **kwargs):
            source.payload = self.image_png((25, 16))
            source.save(update_fields=("payload",))
            return {"status": "complete", "text": "late text", "blocks": []}

        with patch("superharry.ocr.run_paddle_ocr", side_effect=mutate_payload):
            self.assertEqual(process_pending_ocr(), 1)

        self.assertFalse(OcrResult.objects.filter(pk=stale.pk).exists())
        rescheduled = OcrResult.objects.filter(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=source.revision,
            status="pending",
        )
        self.assertEqual(rescheduled.count(), 1)
        self.assertNotEqual(rescheduled.get().source_payload_digest, stale.source_payload_digest)

    def test_media_type_mutation_during_processing_rejects_result_without_rescheduling(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-media-mutation-owner")
        conversation = Conversation.objects.create(owner=owner, title="Media mutation")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)

        def mutate_media_type(*args, **kwargs):
            source.media_type = "text/plain"
            source.save(update_fields=("media_type",))
            return {"status": "complete", "text": "late text", "blocks": []}

        with patch("superharry.ocr.run_paddle_ocr", side_effect=mutate_media_type):
            self.assertEqual(process_pending_ocr(), 1)

        self.assertFalse(OcrResult.objects.filter(pk=stale.pk).exists())
        self.assertFalse(OcrResult.objects.filter(source=source).exists())

    def test_stale_source_revision_is_rejected_during_processing(self):
        from unittest.mock import patch
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-stale-owner")
        conversation = Conversation.objects.create(owner=owner, title="Stale")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        result = schedule_ocr_for_saved_input(source)
        source.revision += 1
        source.save(update_fields=("revision",))
        with patch("superharry.ocr.run_paddle_ocr") as worker:
            self.assertEqual(process_pending_ocr(), 1)
            worker.assert_not_called()
        self.assertFalse(type(result).objects.filter(pk=result.pk).exists())
        rescheduled = type(result).objects.filter(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=source.revision,
            status="pending",
        )
        self.assertEqual(rescheduled.count(), 1)

    def test_public_scheduler_replaces_stale_pending_revision(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-reschedule-owner")
        conversation = Conversation.objects.create(owner=owner, title="Public reschedule")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)
        source.revision += 1
        source.save(update_fields=("revision",))

        current = schedule_ocr_for_saved_input(source)

        self.assertNotEqual(stale.pk, current.pk)
        self.assertFalse(OcrResult.objects.filter(pk=stale.pk).exists())
        self.assertEqual(current.source_revision, source.revision)
        self.assertEqual(current.status, "pending")

    def test_public_scheduler_replaces_pending_with_stale_engine_parameters(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import OCR_ENGINE_VERSION, OCR_OPERATION, OCR_PARAMETERS, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-stale-key-owner")
        conversation = Conversation.objects.create(owner=owner, title="Public stale key")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)
        stale.operation = "old-operation"
        stale.engine_version = "old-engine"
        stale.parameters = {"language": "old"}
        stale.status = "complete"
        stale.save(update_fields=("operation", "engine_version", "parameters", "status", "updated_at"))

        current = schedule_ocr_for_saved_input(source)

        self.assertNotEqual(stale.pk, current.pk)
        self.assertFalse(OcrResult.objects.filter(pk=stale.pk).exists())
        self.assertEqual(current.operation, OCR_OPERATION)
        self.assertEqual(current.engine_version, OCR_ENGINE_VERSION)
        self.assertEqual(current.parameters, OCR_PARAMETERS)

    def test_public_scheduler_replaces_stale_terminal_revision(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-stale-terminal-owner")
        conversation = Conversation.objects.create(owner=owner, title="Public stale terminal")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)
        stale.status = "complete"
        stale.text = "old text"
        stale.save(update_fields=("status", "text", "updated_at"))
        source.revision += 1
        source.save(update_fields=("revision",))

        current = schedule_ocr_for_saved_input(source)

        self.assertFalse(OcrResult.objects.filter(pk=stale.pk).exists())
        self.assertEqual(current.status, "pending")
        self.assertEqual(current.source_revision, source.revision)

    def test_public_scheduler_applies_result_count_cap_immediately(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import OCR_MAX_RESULTS_PER_CONVERSATION, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-count-cap-owner")
        conversation = Conversation.objects.create(owner=owner, title="Public count cap")
        for index in range(OCR_MAX_RESULTS_PER_CONVERSATION + 1):
            source = ChatInput.objects.create(
                owner=owner,
                conversation=conversation,
                name=f"scan-{index}.png",
                media_type="image/png",
                payload=self.image_png(),
            )
            schedule_ocr_for_saved_input(source)

        self.assertLessEqual(
            OcrResult.objects.filter(owner=owner, conversation=conversation).count(),
            OCR_MAX_RESULTS_PER_CONVERSATION,
        )

    def test_running_rows_count_toward_result_cap(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import OCR_MAX_RESULTS_PER_CONVERSATION, apply_ocr_caps

        owner = get_user_model().objects.create_user(username="ocr-running-count-cap-owner")
        conversation = Conversation.objects.create(owner=owner, title="Running count cap")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        for index in range(OCR_MAX_RESULTS_PER_CONVERSATION + 1):
            OcrResult.objects.create(
                owner=owner,
                conversation=conversation,
                source=source,
                source_revision=index + 1,
                status="running",
                storage_bytes=0,
            )

        apply_ocr_caps(owner, conversation)

        self.assertLessEqual(
            OcrResult.objects.filter(owner=owner, conversation=conversation).count(),
            OCR_MAX_RESULTS_PER_CONVERSATION,
        )

    def test_public_scheduler_deletes_rows_for_now_mismatched_source(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-mismatched-source-owner")
        conversation = Conversation.objects.create(owner=owner, title="Mismatched source")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        stale = schedule_ocr_for_saved_input(source)
        stale.status = "failed"
        stale.reason = "source_removed"
        stale.save(update_fields=("status", "reason", "updated_at"))
        source.media_type = "text/plain"
        source.save(update_fields=("media_type",))

        current = schedule_ocr_for_saved_input(source)

        self.assertIsNone(current)
        self.assertFalse(OcrResult.objects.filter(source=source).exists())

    def test_processing_deletes_mismatched_owner_row_without_failed_status(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import process_pending_ocr, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-process-mismatch-owner")
        other = get_user_model().objects.create_user(username="ocr-process-mismatch-other")
        conversation = Conversation.objects.create(owner=owner, title="Processing mismatch")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        pending = schedule_ocr_for_saved_input(source)
        source.owner = other
        source.save(update_fields=("owner",))

        self.assertEqual(process_pending_ocr(), 1)
        self.assertFalse(OcrResult.objects.filter(pk=pending.pk).exists())
        self.assertFalse(OcrResult.objects.filter(
            owner=owner,
            conversation=conversation,
            source=source,
            status="failed",
        ).exists())

    def test_public_scheduler_applies_storage_cap_immediately(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import OCR_MAX_STORAGE_BYTES, schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-public-storage-cap-owner")
        conversation = Conversation.objects.create(owner=owner, title="Public storage cap")
        first_source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="first.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        first = schedule_ocr_for_saved_input(first_source)
        first.status = "complete"
        first.storage_bytes = OCR_MAX_STORAGE_BYTES + 1
        first.save(update_fields=("status", "storage_bytes", "updated_at"))

        second_source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="second.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        schedule_ocr_for_saved_input(second_source)

        self.assertFalse(OcrResult.objects.filter(pk=first.pk).exists())

    def test_running_rows_count_toward_storage_cap(self):
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import OCR_MAX_STORAGE_BYTES, apply_ocr_caps

        owner = get_user_model().objects.create_user(username="ocr-running-storage-cap-owner")
        conversation = Conversation.objects.create(owner=owner, title="Running storage cap")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        running = OcrResult.objects.create(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=1,
            status="running",
            storage_bytes=OCR_MAX_STORAGE_BYTES + 1,
        )

        apply_ocr_caps(owner, conversation)

        self.assertFalse(OcrResult.objects.filter(pk=running.pk).exists())

    def test_english_and_spanish_runtime_and_provision_identifiers_match(self):
        from superharry.ocr import (
            OCR_PARAMETERS,
            validate_weight_manifest,
        )
        from superharry.ocr_config import (
            OCR_LANGUAGE_MODELS,
            OCR_PADDLE_LANGUAGE_CODES,
            build_ocr_weight_manifest,
        )
        from scripts.provision_ocr_weights import (
            OCR_LANGUAGE_MODELS as PROVISION_LANGUAGE_MODELS,
            OCR_PADDLE_LANGUAGE_CODES as PROVISION_PADDLE_LANGUAGE_CODES,
        )

        self.assertEqual(
            OCR_PADDLE_LANGUAGE_CODES,
            {"en": "en", "es-419": "es"},
        )
        self.assertEqual(
            OCR_LANGUAGE_MODELS,
            {
                "en": "en_PP-OCRv5_mobile_rec",
                "es-419": "latin_PP-OCRv5_mobile_rec",
            },
        )
        self.assertEqual(PROVISION_LANGUAGE_MODELS, OCR_LANGUAGE_MODELS)
        self.assertEqual(PROVISION_PADDLE_LANGUAGE_CODES, OCR_PADDLE_LANGUAGE_CODES)
        self.assertEqual(OCR_PARAMETERS["language"], "en+es-419")
        manifest = build_ocr_weight_manifest({"model/model.params": "digest"})
        self.assertEqual(
            manifest["languages"],
            {"en": "en_PP-OCRv5_mobile_rec", "es-419": "latin_PP-OCRv5_mobile_rec"},
        )
        self.assertEqual(manifest["runtime_languages"], {"en": "en", "es-419": "es"})

        import json
        import tempfile
        from pathlib import Path
        import hashlib

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cache = root / ".paddlex" / "official_models" / "model"
            cache.mkdir(parents=True)
            weight = cache / "model.params"
            weight.write_bytes(b"weight")
            manifest = build_ocr_weight_manifest({
                "model/model.params": hashlib.sha256(b"weight").hexdigest()
            })
            (root / "weights.json").write_text(json.dumps(manifest), encoding="utf-8")
            (root / "provisioned-v1").write_text("provisioned", encoding="ascii")
            self.assertTrue(validate_weight_manifest(directory))

            manifest["languages"] = {"en": "en_PP-OCRv5_mobile_rec", "es": "latin_PP-OCRv5_mobile_rec"}
            (root / "weights.json").write_text(json.dumps(manifest), encoding="utf-8")
            self.assertFalse(validate_weight_manifest(directory))

    def test_retention_purge_removes_only_expired_terminal_results(self):
        from django.core.management import call_command
        from django.utils import timezone
        from superharry.models import ChatInput, Conversation, OcrResult

        owner = get_user_model().objects.create_user(username="ocr-retention-owner")
        conversation = Conversation.objects.create(owner=owner, title="Retention")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        expired = OcrResult.objects.create(owner=owner, conversation=conversation, source=source, status="complete")
        pending = OcrResult.objects.create(owner=owner, conversation=conversation, source=source, status="pending", source_revision=2)
        OcrResult.objects.filter(pk=expired.pk).update(updated_at=timezone.now() - timezone.timedelta(days=31))
        call_command("process_ocr", verbosity=0)
        self.assertFalse(OcrResult.objects.filter(pk=expired.pk).exists())
        self.assertFalse(OcrResult.objects.filter(pk=pending.pk).exists())
        self.assertTrue(OcrResult.objects.filter(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=source.revision,
            status="pending",
        ).exists())

    def test_bilingual_duplicate_text_is_deduplicated_deterministically(self):
        from superharry.ocr import merge_bilingual_results

        merged = merge_bilingual_results([
            {"status": "complete", "text": "Repeat", "blocks": [{"text": "Repeat", "coordinates": [1], "confidence": 0.9}]},
            {"status": "complete", "text": "Repeat", "blocks": [{"text": "Repeat", "coordinates": [2], "confidence": 0.8}]},
        ])
        self.assertEqual(merged["text"], "Repeat Repeat")
        self.assertEqual(len(merged["blocks"]), 2)

        exact_duplicate = merge_bilingual_results([
            {"status": "complete", "text": "Hello", "blocks": [{"text": "Hello", "coordinates": [1], "confidence": 0.9}]},
            {"status": "complete", "text": "Hello", "blocks": [{"text": "Hello", "coordinates": [1], "confidence": 0.8}]},
        ])
        self.assertEqual(exact_duplicate["text"], "Hello")
        self.assertEqual(len(exact_duplicate["blocks"]), 1)

    def test_ocr_output_and_result_counts_are_capped(self):
        from superharry.models import OcrResult
        from superharry.models import ChatInput, Conversation
        from superharry.ocr import apply_ocr_caps

        owner = get_user_model().objects.create_user(username="ocr-caps-owner")
        conversation = Conversation.objects.create(owner=owner, title="Caps")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="source.png",
            media_type="image/png",
            payload=self.image_png(),
        )
        for index in range(55):
            OcrResult.objects.create(
                owner=owner,
                conversation=conversation,
                source=source,
                status="complete",
                text="x" * 1000,
                blocks=[],
                storage_bytes=1000,
                source_revision=index + 1,
            )
        apply_ocr_caps(owner, conversation)
        self.assertLessEqual(OcrResult.objects.filter(owner=owner, conversation=conversation).count(), 50)
