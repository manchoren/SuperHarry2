import io
import os
import time
import uuid

try:
    from PIL import Image, UnidentifiedImageError
except ImportError:
    Image = None
    UnidentifiedImageError = ValueError

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction

from .models import ChatInput, OcrResult


OCR_OPERATION = "extract-text"
OCR_ENGINE_VERSION = "paddleocr-cpu-pinned"
OCR_PARAMETERS = {
    "language": "auto",
    "max_pixels": 4000000,
    "max_side": 8192,
    "timeout_seconds": 30,
}
OCR_MAX_INPUT_BYTES = 2 * 1024 * 1024
OCR_MAX_TEXT_CHARS = 100 * 1024
OCR_MAX_BLOCKS = 500


def run_paddle_ocr(payload, *, weights_dir=None, timeout_seconds=30, fixture_result=None):
    if not isinstance(payload, bytes) or len(payload) > OCR_MAX_INPUT_BYTES:
        return {"status": "failed", "reason": "malformed_input", "text": "", "blocks": []}
    if Image is None:
        return {"status": "failed", "reason": "worker_unavailable", "text": "", "blocks": []}
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
        with Image.open(io.BytesIO(payload)) as image:
            width, height = image.size
            if max(width, height) > OCR_PARAMETERS["max_side"]:
                return {"status": "failed", "reason": "pixel_limit", "text": "", "blocks": []}
            if width * height > OCR_PARAMETERS["max_pixels"]:
                return {"status": "failed", "reason": "pixel_limit", "text": "", "blocks": []}
    except (UnidentifiedImageError, OSError, ValueError):
        return {"status": "failed", "reason": "malformed_input", "text": "", "blocks": []}

    if fixture_result is not None:
        return normalize_worker_result(fixture_result)

    weights_dir = weights_dir or os.environ.get("PADDLEOCR_WEIGHTS_DIR", "")
    if not weights_dir or not os.path.isfile(os.path.join(weights_dir, "provisioned-v1")):
        return {"status": "failed", "reason": "unavailable_weights", "text": "", "blocks": []}
    os.environ.setdefault("PADDLEX_HOME", weights_dir)
    os.environ.setdefault("PADDLEOCR_HOME", weights_dir)
    try:
        from paddleocr import PaddleOCR
    except (ImportError, OSError):
        return {"status": "failed", "reason": "worker_unavailable", "text": "", "blocks": []}
    started = time.monotonic()
    try:
        engine = PaddleOCR(
            use_textline_orientation=True,
            lang="en",
            device="cpu",
        )
        if time.monotonic() - started > timeout_seconds:
            return {"status": "failed", "reason": "timeout", "text": "", "blocks": []}
        raw = engine.predict(payload)
        if time.monotonic() - started > timeout_seconds:
            return {"status": "failed", "reason": "timeout", "text": "", "blocks": []}
        return normalize_paddle_output(raw)
    except Exception:
        return {"status": "failed", "reason": "worker_failed", "text": "", "blocks": []}


def normalize_worker_result(result):
    if not isinstance(result, dict):
        return {"status": "failed", "reason": "worker_failed", "text": "", "blocks": []}
    status = result.get("status")
    if status not in {"complete", "blank", "failed"}:
        status = "failed"
    text = str(result.get("text", ""))[:OCR_MAX_TEXT_CHARS]
    blocks = result.get("blocks", [])
    if not isinstance(blocks, list):
        blocks = []
    safe_blocks = []
    for block in blocks[:OCR_MAX_BLOCKS]:
        if not isinstance(block, dict):
            continue
        safe_blocks.append({
            "text": str(block.get("text", ""))[:4096],
            "coordinates": block.get("coordinates", [])[:8] if isinstance(block.get("coordinates"), list) else [],
            "confidence": block.get("confidence") if isinstance(block.get("confidence"), (int, float)) else None,
        })
    output = {"status": status, "text": text, "blocks": safe_blocks}
    if status == "failed":
        output["reason"] = str(result.get("reason", "worker_failed"))[:100]
    return output


def normalize_paddle_output(raw):
    if not isinstance(raw, (list, tuple)):
        return {"status": "blank", "text": "", "blocks": []}
    text_parts = []
    blocks = []
    for page in raw[:1]:
        if isinstance(page, list):
            for item in page[:OCR_MAX_BLOCKS]:
                if not isinstance(item, (list, tuple)) or len(item) != 2:
                    continue
                coordinates, recognized = item
                if not isinstance(recognized, (list, tuple)) or len(recognized) != 2:
                    continue
                text = str(recognized[0]).strip()
                confidence = recognized[1] if isinstance(recognized[1], (int, float)) else None
                if not text:
                    continue
                text_parts.append(text)
                safe_coordinates = coordinates.tolist() if hasattr(coordinates, "tolist") else coordinates
                blocks.append({
                    "text": text[:4096],
                    "coordinates": safe_coordinates[:8] if isinstance(safe_coordinates, list) else [],
                    "confidence": confidence,
                })
            continue
        if not isinstance(page, dict):
            continue
        rec_texts = page.get("rec_texts", [])
        rec_scores = page.get("rec_scores", [])
        rec_boxes = page.get("rec_boxes", [])
        if not isinstance(rec_texts, list):
            continue
        for index, text in enumerate(rec_texts[:OCR_MAX_BLOCKS]):
            text = str(text).strip()
            if not text:
                continue
            text_parts.append(text)
            coordinates = rec_boxes[index].tolist() if hasattr(rec_boxes[index], "tolist") else rec_boxes[index] if isinstance(rec_boxes[index], list) else []
            confidence = rec_scores[index] if index < len(rec_scores) and isinstance(rec_scores[index], (int, float)) else None
            blocks.append({"text": text[:4096], "coordinates": coordinates[:8], "confidence": confidence})
    text = " ".join(text_parts)[:OCR_MAX_TEXT_CHARS]
    return {"status": "blank" if not text else "complete", "text": text, "blocks": blocks[:OCR_MAX_BLOCKS]}


def schedule_ocr_for_saved_input(item):
    if item is None:
        return None
    if item.media_type not in {"image/png", "image/jpeg"}:
        return None
    conversation = item.conversation
    if conversation is None and item.message_id:
        conversation = item.message.conversation
    if conversation is None or conversation.owner_id != item.owner_id:
        return None
    if not bytes(item.payload or b"").startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")):
        return None
    try:
        with transaction.atomic():
            result, _ = OcrResult.objects.get_or_create(
                source=item,
                source_revision=item.revision,
                operation=OCR_OPERATION,
                engine_version=OCR_ENGINE_VERSION,
                parameters=OCR_PARAMETERS,
                defaults={
                    "owner": item.owner,
                    "conversation": conversation,
                    "status": "pending",
                },
            )
        return result
    except IntegrityError:
        return OcrResult.objects.filter(
            source=item,
            source_revision=item.revision,
            operation=OCR_OPERATION,
            engine_version=OCR_ENGINE_VERSION,
            parameters=OCR_PARAMETERS,
        ).first()


def schedule_saved_inputs(items):
    for item in items:
        schedule_ocr_for_saved_input(item)


def process_pending_ocr(limit=25):
    processed = 0
    for result in OcrResult.objects.filter(status="pending").select_related("source", "owner", "conversation").order_by("pk")[:limit]:
        if not ChatInput.objects.filter(
            pk=result.source_id,
            owner_id=result.owner_id,
            conversation_id=result.conversation_id,
        ).exists():
            result.delete()
            processed += 1
            continue
        source = result.source
        if source.owner_id != result.owner_id or (
            source.conversation_id is not None
            and result.conversation_id != source.conversation_id
        ):
            result.status = "failed"
            result.save(update_fields=("status", "updated_at"))
            processed += 1
            continue
        result.status = "running"
        result.save(update_fields=("status", "updated_at"))
        outcome = run_paddle_ocr(bytes(source.payload), weights_dir=os.environ.get("PADDLEOCR_WEIGHTS_DIR", ""))
        if not ChatInput.objects.filter(pk=source.pk).exists():
            result.delete()
            processed += 1
            continue
        result.status = outcome["status"]
        result.reason = outcome.get("reason", "") if outcome["status"] == "failed" else ""
        result.text = outcome.get("text", "")
        result.blocks = outcome.get("blocks", [])
        result.save(update_fields=("status", "reason", "text", "blocks", "updated_at"))
        processed += 1
    return processed


def inspect_ocr_result(owner, conversation, source):
    if (
        owner is None
        or conversation is None
        or source is None
        or source.owner_id != getattr(owner, "pk", None)
        or conversation.owner_id != getattr(owner, "pk", None)
        or getattr(source, "conversation_id", None) != getattr(conversation, "pk", None)
    ):
        raise PermissionDenied("OCR result is not available.")
    if source.message_id:
        source_conversation_id = source.message.conversation_id
        if source_conversation_id != conversation.pk:
            raise PermissionDenied("OCR result is not available.")
    result = OcrResult.objects.filter(
        owner=owner,
        conversation=conversation,
        source=source,
        source_revision=source.revision,
        operation=OCR_OPERATION,
        engine_version=OCR_ENGINE_VERSION,
        parameters=OCR_PARAMETERS,
    ).first()
    if result is None:
        raise OcrResultNotFound
    return result


class OcrResultNotFound(LookupError):
    pass
