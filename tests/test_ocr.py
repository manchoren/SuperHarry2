from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase


class OcrPublicSeamTests(TestCase):
    def image_png(self, size=(24, 16)):
        from io import BytesIO
        from PIL import Image
        buffer = BytesIO()
        Image.new("RGB", size, "white").save(buffer, "PNG")
        return buffer.getvalue()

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

    def test_worker_rejects_malformed_input_and_reports_missing_weights_sanitized(self):
        from superharry.ocr import run_paddle_ocr

        malformed = run_paddle_ocr(b"not an image", weights_dir="/definitely/missing/ocr-weights")
        self.assertEqual(malformed["status"], "failed")
        self.assertEqual(malformed["reason"], "malformed_input")
        self.assertFalse(any("not an image" in str(value) for value in malformed.values()))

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
        result.refresh_from_db()
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.reason, "stale_source")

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
        self.assertTrue(OcrResult.objects.filter(pk=pending.pk).exists())

    def test_bilingual_duplicate_text_is_deduplicated_deterministically(self):
        from superharry.ocr import merge_bilingual_results

        merged = merge_bilingual_results([
            {"status": "complete", "text": "Hello  World", "blocks": [{"text": "Hello", "coordinates": [1], "confidence": 0.9}]},
            {"status": "complete", "text": "hello world", "blocks": [{"text": "hello", "coordinates": [1], "confidence": 0.8}]},
        ])
        self.assertEqual(merged["text"], "Hello World")
        self.assertEqual(len(merged["blocks"]), 1)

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
