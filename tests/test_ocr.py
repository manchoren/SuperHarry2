from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase


class OcrPublicSeamTests(TestCase):
    def test_conversation_source_upload_schedules_one_ocr_without_creating_a_reply(self):
        from superharry.models import ChatSubmission, Conversation, OcrResult

        owner = get_user_model().objects.create_user(username="ocr-owner")
        self.client.force_login(owner)
        png = (
            b"\x89PNG\r\n\x1a\n"
            b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
            b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
        )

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
            payload=b"\x89PNG\r\n\x1a\n",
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
        from superharry.models import ChatInput, Conversation, OcrResult
        from superharry.ocr import schedule_ocr_for_saved_input

        owner = get_user_model().objects.create_user(username="ocr-delete-owner")
        conversation = Conversation.objects.create(owner=owner, title="Delete OCR")
        source = ChatInput.objects.create(
            owner=owner,
            conversation=conversation,
            name="scan.jpg",
            media_type="image/jpeg",
            payload=b"\xff\xd8\xff",
        )
        schedule_ocr_for_saved_input(source)
        self.assertTrue(OcrResult.objects.filter(source=source).exists())

        source.delete()
        self.assertFalse(OcrResult.objects.filter(source_id=source.pk).exists())
