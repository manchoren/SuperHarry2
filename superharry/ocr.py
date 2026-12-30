import io
import os
import multiprocessing
import re
import json
import hashlib
import base64
import math
import time

try:
    from PIL import Image, UnidentifiedImageError
except ImportError:
    Image = None
    UnidentifiedImageError = ValueError

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import ChatInput, OcrResult
from .ocr_config import (
    OCR_ENGINE_VERSION,
    OCR_LANGUAGE_MODELS,
    OCR_PARAMETERS,
    OCR_PADDLE_LANGUAGE_CODES,
    ocr_weight_manifest_matches_profile,
)


OCR_OPERATION = "extract-text"
OCR_MAX_INPUT_BYTES = 2 * 1024 * 1024
OCR_MAX_TEXT_CHARS = 100 * 1024
OCR_MAX_BLOCKS = 500
OCR_MAX_STORAGE_BYTES = 5 * 1024 * 1024
OCR_MAX_RESULTS_PER_CONVERSATION = 50
OCR_RETENTION_DAYS = 30
OCR_CLAIM_SECONDS = 90
INSPECT_OPERATION = "inspect-image"
INSPECT_ENGINE_VERSION = "image-inspection-v1"
INSPECT_MAX_QUESTION_CHARS = 1000
INSPECT_MAX_TEXT_CHARS = 100 * 1024
CHAT_OCR_TEXT_CHARS = 4096
CHAT_OCR_BLOCK_LIMIT = 50


def source_payload_digest(source):
    if source is None:
        return ""
    payload = bytes(source.payload or b"")
    return hashlib.sha256(payload).hexdigest()


def validate_weight_manifest(weights_dir):
    if not weights_dir:
        return False
    marker = os.path.join(weights_dir, "provisioned-v1")
    manifest_path = os.path.join(weights_dir, "weights.json")
    if not os.path.isfile(marker) or not os.path.isfile(manifest_path):
        return False
    try:
        with open(manifest_path, "r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        if not ocr_weight_manifest_matches_profile(manifest):
            return False
        cache_files = manifest.get("cache_files")
        if not isinstance(cache_files, dict) or not cache_files:
            return False
        cache_root = os.path.join(weights_dir, ".paddlex", "official_models")
        for relative, expected in cache_files.items():
            if not isinstance(relative, str) or not isinstance(expected, str):
                return False
            path = os.path.normpath(os.path.join(cache_root, *relative.split("/")))
            if os.path.commonpath((os.path.abspath(cache_root), os.path.abspath(path))) != os.path.abspath(cache_root):
                return False
            if not os.path.isfile(path):
                return False
            digest = hashlib.sha256()
            with open(path, "rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                return False
        return True
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def resolved_source_conversation(source):
    if source is None:
        return None
    if getattr(source, "message_id", None):
        message = getattr(source, "message", None)
        if message is not None:
            return message.conversation
        return None
    return getattr(source, "conversation", None)


def validate_image_payload(payload, media_type):
    if not isinstance(payload, bytes) or len(payload) > OCR_MAX_INPUT_BYTES:
        return None
    if Image is None:
        return None
    try:
        with Image.open(io.BytesIO(payload)) as image:
            image.verify()
        with Image.open(io.BytesIO(payload)) as image:
            detected = image.format
            width, height = image.size
            if media_type == "image/png" and detected != "PNG":
                return None
            if media_type == "image/jpeg" and detected != "JPEG":
                return None
            if detected not in {"PNG", "JPEG"}:
                return None
            if max(width, height) > OCR_PARAMETERS["max_side"]:
                return "pixel_limit"
            if width * height > OCR_PARAMETERS["max_pixels"]:
                return "pixel_limit"
    except (UnidentifiedImageError, OSError, ValueError):
        return None
    return "valid"


def _execute_paddle_process(sender, payload, weights_dir):
    try:
        os.environ.setdefault("PADDLEX_HOME", weights_dir)
        os.environ.setdefault("PADDLEOCR_HOME", weights_dir)
        from paddleocr import PaddleOCR
        import numpy as np
        with Image.open(io.BytesIO(payload)) as image:
            image_array = np.asarray(image.convert("RGB"), dtype=np.uint8)
        outputs = []
        for language in OCR_PADDLE_LANGUAGE_CODES.values():
            engine = PaddleOCR(
                use_textline_orientation=True,
                lang=language,
                device="cpu",
                ocr_version="PP-OCRv5",
            )
            outputs.append(normalize_paddle_output(engine.predict(image_array)))
        sender.send(("result", merge_bilingual_results(outputs)))
    except Exception:
        sender.send(("result", {"status": "failed", "reason": "worker_failed", "text": "", "blocks": []}))
    finally:
        sender.close()


def run_paddle_ocr(payload, *, weights_dir=None, timeout_seconds=30, fixture_result=None):
    validation = validate_image_payload(payload, "image/png" if payload.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg")
    if validation is None:
        return {"status": "failed", "reason": "malformed_input", "text": "", "blocks": []}
    if validation == "pixel_limit":
        return {"status": "failed", "reason": "pixel_limit", "text": "", "blocks": []}

    if fixture_result is not None:
        return normalize_worker_result(fixture_result)

    weights_dir = weights_dir or os.environ.get("PADDLEOCR_WEIGHTS_DIR", "")
    if not validate_weight_manifest(weights_dir):
        return {"status": "failed", "reason": "unavailable_weights", "text": "", "blocks": []}
    os.environ.setdefault("PADDLEX_HOME", weights_dir)
    os.environ.setdefault("PADDLEOCR_HOME", weights_dir)

    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(
        target=_execute_paddle_process,
        args=(sender, payload, weights_dir),
        daemon=True,
    )
    try:
        process.start()
        sender.close()
        if not receiver.poll(timeout_seconds):
            process.terminate()
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
            return {"status": "failed", "reason": "timeout", "text": "", "blocks": []}
        try:
            kind, payload = receiver.recv()
        except EOFError:
            return {"status": "failed", "reason": "worker_failed", "text": "", "blocks": []}
        if kind == "result" and isinstance(payload, dict):
            return payload
        return {"status": "failed", "reason": "worker_failed", "text": "", "blocks": []}
    except (OSError, RuntimeError):
        return {"status": "failed", "reason": "worker_unavailable", "text": "", "blocks": []}
    finally:
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
        sender.close()
        receiver.close()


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
        if isinstance(raw, dict):
            raw = [raw]
        else:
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


def merge_bilingual_results(outputs):
    blocks_seen = {}
    blocks = []
    for output in outputs:
        if not isinstance(output, dict):
            continue
        for block in output.get("blocks", []):
            if not isinstance(block, dict):
                continue
            block_text = re.sub(r"\s+", " ", str(block.get("text", "")).strip())
            coordinates = block.get("coordinates", [])
            if not block_text:
                continue
            safe_coordinates = coordinates[:8] if isinstance(coordinates, list) else []
            coordinate_key = json.dumps(safe_coordinates, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            key = (block_text, coordinate_key)
            confidence = block.get("confidence") if isinstance(block.get("confidence"), (int, float)) else None
            if key in blocks_seen:
                existing = blocks_seen[key]
                if (
                    confidence is not None
                    and (existing["confidence"] is None or confidence > existing["confidence"])
                ):
                    existing["confidence"] = confidence
                continue
            merged_block = {
                "text": block_text[:4096],
                "coordinates": safe_coordinates,
                "confidence": confidence,
            }
            blocks_seen[key] = merged_block
            blocks.append(merged_block)
    if blocks:
        text = " ".join(
            str(block.get("text", "")).strip()
            for block in blocks
            if str(block.get("text", "")).strip()
        )[:OCR_MAX_TEXT_CHARS]
    else:
        text_parts = []
        seen_text_coordinates = set()
        for output in outputs:
            if not isinstance(output, dict):
                continue
            normalized_text = re.sub(r"\s+", " ", str(output.get("text", "")).strip())
            key = (normalized_text, json.dumps([], ensure_ascii=False, separators=(",", ":")))
            if normalized_text and key not in seen_text_coordinates:
                seen_text_coordinates.add(key)
                text_parts.append(normalized_text)
        text = " ".join(text_parts)[:OCR_MAX_TEXT_CHARS]
    return {"status": "blank" if not text else "complete", "text": text, "blocks": blocks[:OCR_MAX_BLOCKS]}


def normalize_image_region(region):
    if region is None:
        return None
    if not isinstance(region, dict) or set(region) != {"x", "y", "width", "height"}:
        raise ValueError("region must contain x, y, width and height.")
    normalized = {}
    for name in ("x", "y", "width", "height"):
        value = region[name]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("region coordinates must be numbers.")
        value = float(value)
        if not math.isfinite(value):
            raise ValueError("region coordinates must be finite.")
        normalized[name] = value
    if not 0 <= normalized["x"] <= 1 or not 0 <= normalized["y"] <= 1:
        raise ValueError("region origin must be within normalized image bounds.")
    if not 0 < normalized["width"] <= 1 or not 0 < normalized["height"] <= 1:
        raise ValueError("region size must be within normalized image bounds.")
    if normalized["x"] + normalized["width"] > 1 or normalized["y"] + normalized["height"] > 1:
        raise ValueError("region must remain within normalized image bounds.")
    return normalized


def _authorized_image_source(owner, conversation, source_id):
    if isinstance(source_id, bool) or not isinstance(source_id, int) or source_id <= 0:
        raise PermissionDenied("The image source is not available.")
    source = ChatInput.objects.filter(pk=source_id).first()
    source_conversation = resolved_source_conversation(source)
    if (
        owner is None
        or conversation is None
        or source is None
        or source.owner_id != getattr(owner, "pk", None)
        or conversation.owner_id != getattr(owner, "pk", None)
        or source_conversation is None
        or source_conversation.pk != getattr(conversation, "pk", None)
        or source.media_type not in {"image/png", "image/jpeg"}
    ):
        raise PermissionDenied("The image source is not available.")
    return source


def bounded_ocr_context(owner, conversation, sources, *, wait_seconds=0.25):
    evidence = []
    deadline = time.monotonic() + max(0.0, min(float(wait_seconds), 1.0))
    source_list = [
        source for source in sources
        if source.owner_id == getattr(owner, "pk", None)
        and source.media_type in {"image/png", "image/jpeg"}
    ]
    for source in source_list:
        source_conversation = resolved_source_conversation(source)
        if source_conversation is None or source_conversation.pk != getattr(conversation, "pk", None):
            continue
        result = None
        while True:
            try:
                result = inspect_ocr_result(owner, conversation, source)
            except (PermissionDenied, OcrResultNotFound):
                result = None
            if result is not None and result.status not in {"pending", "running"}:
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.05)
        if result is None:
            evidence.append({
                "source_id": source.pk,
                "status": "empty",
                "text": "",
                "blocks": [],
                "truncated": False,
            })
            continue
        if result.status in {"pending", "running"}:
            evidence.append({
                "source_id": source.pk,
                "status": "pending",
                "text": "",
                "blocks": [],
                "truncated": False,
            })
            continue
        if result.status == "failed":
            evidence.append({
                "source_id": source.pk,
                "status": "failed",
                "text": "",
                "blocks": [],
                "truncated": False,
            })
            continue
        text = str(result.text or "")
        text_truncated = len(text) > CHAT_OCR_TEXT_CHARS
        blocks = result.blocks if isinstance(result.blocks, list) else []
        block_truncated = len(blocks) > CHAT_OCR_BLOCK_LIMIT
        bounded_blocks = []
        for block in blocks[:CHAT_OCR_BLOCK_LIMIT]:
            if not isinstance(block, dict):
                continue
            bounded = dict(block)
            bounded["text"] = str(block.get("text") or "")[:4096]
            bounded["coordinates"] = block.get("coordinates", [])[:8] if isinstance(block.get("coordinates"), list) else []
            bounded_blocks.append(bounded)
        evidence.append({
            "source_id": source.pk,
            "status": "complete" if result.status == "complete" else "empty",
            "text": text[:CHAT_OCR_TEXT_CHARS],
            "blocks": bounded_blocks,
            "truncated": text_truncated or block_truncated,
        })
    return evidence


def read_image_text(owner, conversation, source_id, region=None):
    normalized_region = normalize_image_region(region)
    source = _authorized_image_source(owner, conversation, source_id)
    try:
        result = inspect_ocr_result(owner, conversation, source)
    except OcrResultNotFound:
        raise
    if result.status not in {"complete", "blank"}:
        return {
            "status": result.status,
            "source_id": source.pk,
            "region": normalized_region,
            "text": "",
            "blocks": [],
        }
    blocks = result.blocks if isinstance(result.blocks, list) else []
    bounded_text = str(result.text or "")[:OCR_MAX_TEXT_CHARS]
    bounded_blocks = []
    region_pixels = None
    if normalized_region is not None:
        try:
            image = Image.open(io.BytesIO(bytes(source.payload or b"")))
            image.load()
            width, height = image.size
            region_pixels = (
                int(normalized_region["x"] * width),
                int(normalized_region["y"] * height),
                max(1, int((normalized_region["x"] + normalized_region["width"]) * width)),
                max(1, int((normalized_region["y"] + normalized_region["height"]) * height)),
            )
        except (OSError, ValueError, UnidentifiedImageError):
            region_pixels = None
    for block in blocks[:OCR_MAX_BLOCKS]:
        if not isinstance(block, dict):
            continue
        bounded = dict(block)
        bounded["text"] = str(block.get("text") or "")[:4096]
        bounded["coordinates"] = block.get("coordinates", [])[:8] if isinstance(block.get("coordinates"), list) else []
        if region_pixels is not None:
            coordinates = bounded["coordinates"]
            values = []
            for item in coordinates:
                if isinstance(item, (int, float)) and not isinstance(item, bool):
                    values.append(float(item))
                elif isinstance(item, list):
                    values.extend(
                        float(value)
                        for value in item
                        if isinstance(value, (int, float)) and not isinstance(value, bool)
                    )
            if len(values) >= 4:
                xs = values[0::2]
                ys = values[1::2]
                block_box = (min(xs), min(ys), max(xs), max(ys))
                if block_box[2] < region_pixels[0] or block_box[0] > region_pixels[2]:
                    continue
                if block_box[3] < region_pixels[1] or block_box[1] > region_pixels[3]:
                    continue
        bounded_blocks.append(bounded)
    return {
        "status": result.status,
        "source_id": source.pk,
        "region": normalized_region,
        "text": bounded_text,
        "blocks": bounded_blocks,
    }


def _inspection_route(owner):
    from .gateway import GatewayFailure
    from .gateway import available_route_catalog
    from .models import VisionPolicy
    from .vision import (
        is_vision_staff_authorized,
        recheck_remote_vision_dispatch,
        resolve_local_vision_route,
    )

    policy = VisionPolicy.objects.get_or_create(pk=1)[0]
    try:
        catalog = available_route_catalog()
    except GatewayFailure:
        catalog = {}
    remote_route = recheck_remote_vision_dispatch(owner, policy, catalog)
    if remote_route is not None:
        return remote_route, policy, "remote"
    local_route = resolve_local_vision_route(catalog)
    if local_route is not None:
        return local_route, policy, "local"
    return "", policy, "none"


def dispatch_image_inspection(owner, conversation, source, payload, region, question):
    from .gateway import GatewayFailure
    from .vision import dispatch_local_vision_request

    route, policy, route_kind = _inspection_route(owner)
    if not route:
        raise GatewayFailure("The image inspection destination is unavailable.")

    if Image is None:
        raise GatewayFailure("The image inspection runtime is unavailable.")
    try:
        image = Image.open(io.BytesIO(payload))
        image.load()
        if region is not None:
            width, height = image.size
            left = max(0, min(width, int(region["x"] * width)))
            top = max(0, min(height, int(region["y"] * height)))
            right = max(left + 1, min(width, int((region["x"] + region["width"]) * width)))
            bottom = max(top + 1, min(height, int((region["y"] + region["height"]) * height)))
            image = image.crop((left, top, right, bottom))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, "JPEG", quality=90)
    except (OSError, ValueError, UnidentifiedImageError):
        raise GatewayFailure("The image payload could not be prepared.") from None

    data_url = "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    messages = [{
        "role": "user",
        "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": data_url}},
        ],
    }]

    if route_kind == "remote":
        from .gateway import stream_reply
        text = []
        for event in stream_reply(
            messages,
            route_id=route,
            max_tokens=512,
            reasoning_effort="none",
            total_timeout=600,
        ):
            if isinstance(event, str):
                text.append(event)
            elif isinstance(event, dict) and isinstance(event.get("text"), str):
                text.append(event["text"])
        return {"route": route, "text": "".join(text).strip()[:INSPECT_MAX_TEXT_CHARS]}
    return dispatch_local_vision_request(messages, request_id=f"inspect-image-{source.pk}")


def inspect_image(owner, conversation, source_id, question, region=None):
    from .gateway import GatewayFailure

    normalized_region = normalize_image_region(region)
    source = _authorized_image_source(owner, conversation, source_id)
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question must be a nonempty string.")
    question = question.strip()
    if len(question) > INSPECT_MAX_QUESTION_CHARS:
        raise ValueError("question exceeds 1000 characters.")

    route, policy, route_kind = _inspection_route(owner)
    policy_signature = {
        "automatic_preparation": policy.automatic_preparation,
        "auxiliary_model": policy.auxiliary_model,
        "ocr_engine": policy.ocr_engine,
        "ocr_device": policy.ocr_device,
        "placement": policy.placement,
        "max_active_inspections": policy.max_active_inspections,
        "idle_seconds": policy.idle_seconds,
        "remote_opt_in": policy.remote_opt_in,
        "remote_destination": policy.remote_destination if policy.remote_opt_in else "",
        "route": route,
        "route_kind": route_kind,
    }
    parameters = {
        "region": normalized_region,
        "question": question,
        "processing_policy": policy_signature,
    }
    with transaction.atomic():
        result, created = OcrResult.objects.get_or_create(
            owner=owner,
            conversation=conversation,
            source=source,
            source_revision=source.revision,
            source_payload_digest=source_payload_digest(source),
            operation=INSPECT_OPERATION,
            engine_version=INSPECT_ENGINE_VERSION,
            parameters=parameters,
            defaults={"status": OcrResult.Status.PENDING},
        )
        if not created and result.status == OcrResult.Status.COMPLETE:
            return {
                "status": "complete",
                "source_id": source.pk,
                "region": normalized_region,
                "route": route,
                "text": str(result.text or "")[:INSPECT_MAX_TEXT_CHARS],
                "cached": True,
            }
        if not created:
            result.status = OcrResult.Status.PENDING
            result.text = ""
            result.reason = ""
            result.save(update_fields=("status", "text", "reason", "updated_at"))

    try:
        dispatched = dispatch_image_inspection(
            owner,
            conversation,
            source,
            bytes(source.payload or b""),
            normalized_region,
            question,
        )
    except (GatewayFailure, TimeoutError, OSError, ValueError):
        OcrResult.objects.filter(pk=result.pk).update(status=OcrResult.Status.FAILED, reason="image_inspection_failed")
        return {
            "status": "failed",
            "error_code": "image_inspection_failed",
            "source_id": source.pk,
            "region": normalized_region,
            "text": "",
            "cached": False,
        }

    text = str(dispatched.get("text") or "")[:INSPECT_MAX_TEXT_CHARS]
    result.status = OcrResult.Status.COMPLETE if text else OcrResult.Status.BLANK
    result.text = text
    result.reason = ""
    result.storage_bytes = len(text.encode("utf-8"))
    result.save(update_fields=("status", "text", "reason", "storage_bytes", "updated_at"))
    apply_ocr_caps(owner, conversation)
    return {
        "status": result.status,
        "source_id": source.pk,
        "region": normalized_region,
        "route": dispatched.get("route") or route,
        "text": text,
        "cached": False,
    }


def schedule_ocr_for_saved_input(item):
    if item is None:
        return None
    if item.media_type not in {"image/png", "image/jpeg"}:
        OcrResult.objects.filter(source=item).delete()
        return None
    conversation = resolved_source_conversation(item)
    if conversation is None or conversation.owner_id != item.owner_id:
        OcrResult.objects.filter(source=item).delete()
        return None
    validation = validate_image_payload(bytes(item.payload or b""), item.media_type)
    if validation != "valid":
        OcrResult.objects.filter(source=item).delete()
        return None
    payload_digest = source_payload_digest(item)
    try:
        with transaction.atomic():
            OcrResult.objects.filter(source=item).exclude(
                owner=item.owner,
                conversation=conversation,
            ).delete()
            OcrResult.objects.filter(
                owner=item.owner,
                conversation=conversation,
                source=item,
            ).exclude(
                source_revision=item.revision
            ).delete()
            OcrResult.objects.filter(
                owner=item.owner,
                conversation=conversation,
                source=item,
                source_revision=item.revision,
            ).exclude(
                source_payload_digest=payload_digest,
                operation=OCR_OPERATION,
                engine_version=OCR_ENGINE_VERSION,
                parameters=OCR_PARAMETERS,
            ).delete()
            result, _ = OcrResult.objects.get_or_create(
                owner=item.owner,
                conversation=conversation,
                source=item,
                source_revision=item.revision,
                source_payload_digest=payload_digest,
                operation=OCR_OPERATION,
                engine_version=OCR_ENGINE_VERSION,
                parameters=OCR_PARAMETERS,
                defaults={
                    "owner": item.owner,
                    "conversation": conversation,
                    "source_payload_digest": payload_digest,
                    "status": "pending",
                },
            )
            apply_ocr_caps(item.owner, conversation)
        if not OcrResult.objects.filter(pk=result.pk).exists():
            return None
        return result
    except IntegrityError:
        result = OcrResult.objects.filter(
            owner=item.owner,
            conversation=conversation,
            source=item,
            source_revision=item.revision,
            source_payload_digest=payload_digest,
            operation=OCR_OPERATION,
            engine_version=OCR_ENGINE_VERSION,
            parameters=OCR_PARAMETERS,
        ).first()
        apply_ocr_caps(item.owner, conversation)
        if result is not None and not OcrResult.objects.filter(pk=result.pk).exists():
            return None
        return result


def schedule_saved_inputs(items):
    for item in items:
        schedule_ocr_for_saved_input(item)


def process_pending_ocr(limit=25):
    processed = 0
    stale_before = timezone.now() - timezone.timedelta(seconds=OCR_CLAIM_SECONDS)
    OcrResult.objects.filter(status="running", claimed_at__lt=stale_before).update(status="pending", claimed_at=None)
    for pending in OcrResult.objects.filter(status="pending").select_related("source", "source__message", "source__conversation", "owner", "conversation").order_by("pk")[:limit]:
        claimed = OcrResult.objects.filter(pk=pending.pk, status="pending").update(
            status="running",
            claimed_at=timezone.now(),
        )
        if claimed != 1:
            continue
        source = pending.source
        if pending.source_revision != source.revision:
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            schedule_ocr_for_saved_input(source)
            processed += 1
            continue
        if pending.source_payload_digest != source_payload_digest(source):
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            schedule_ocr_for_saved_input(source)
            processed += 1
            continue
        if (
            pending.operation != OCR_OPERATION
            or pending.engine_version != OCR_ENGINE_VERSION
            or pending.parameters != OCR_PARAMETERS
        ):
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            schedule_ocr_for_saved_input(source)
            processed += 1
            continue
        conversation = resolved_source_conversation(source)
        if (
            source.owner_id != pending.owner_id
            or conversation is None
            or conversation.owner_id != pending.owner_id
            or conversation.pk != pending.conversation_id
        ):
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            processed += 1
            continue
        if not ChatInput.objects.filter(pk=source.pk, owner_id=pending.owner_id).exists():
            OcrResult.objects.filter(pk=pending.pk).delete()
            processed += 1
            continue
        if source.media_type not in {"image/png", "image/jpeg"}:
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            schedule_ocr_for_saved_input(source)
            processed += 1
            continue
        worker_source = ChatInput.objects.select_related("message", "conversation").filter(
            pk=source.pk,
            owner_id=pending.owner_id,
            revision=pending.source_revision,
            media_type__in=("image/png", "image/jpeg"),
        ).first()
        if worker_source is None:
            OcrResult.objects.filter(pk=pending.pk, status="running").delete()
            schedule_ocr_for_saved_input(source)
            processed += 1
            continue
        worker_media_type = worker_source.media_type
        worker_payload_digest = source_payload_digest(worker_source)
        worker_payload = bytes(worker_source.payload)
        outcome = run_paddle_ocr(worker_payload, weights_dir=os.environ.get("PADDLEOCR_WEIGHTS_DIR", ""))
        reauthorized_source = ChatInput.objects.select_related("message", "conversation").filter(
            pk=source.pk,
            owner_id=pending.owner_id,
            revision=pending.source_revision,
            media_type=worker_media_type,
        ).first()
        current_source = ChatInput.objects.select_related("message", "conversation").filter(
            pk=source.pk,
            owner_id=pending.owner_id,
        ).first()
        reauthorized_conversation = resolved_source_conversation(reauthorized_source) if reauthorized_source else None
        if (
            reauthorized_source is None
            or source_payload_digest(reauthorized_source) != worker_payload_digest
            or reauthorized_conversation is None
            or reauthorized_conversation.owner_id != pending.owner_id
            or reauthorized_conversation.pk != pending.conversation_id
        ):
            OcrResult.objects.filter(pk=pending.pk).delete()
            if current_source is not None:
                schedule_ocr_for_saved_input(current_source)
            processed += 1
            continue
        text = str(outcome.get("text", ""))[:OCR_MAX_TEXT_CHARS]
        blocks = outcome.get("blocks", [])[:OCR_MAX_BLOCKS]
        storage_bytes = len(text.encode("utf-8")) + len(str(blocks).encode("utf-8"))
        updated = OcrResult.objects.filter(
            pk=pending.pk,
            status="running",
            owner_id=pending.owner_id,
            conversation_id=pending.conversation_id,
            source_id=reauthorized_source.pk,
            source_revision=pending.source_revision,
            source_payload_digest=worker_payload_digest,
        ).update(
            status=outcome["status"],
            reason=outcome.get("reason", "") if outcome["status"] == "failed" else "",
            text=text,
            blocks=blocks,
            storage_bytes=min(storage_bytes, OCR_MAX_STORAGE_BYTES),
            claimed_at=None,
        )
        if updated:
            apply_ocr_caps(pending.owner, conversation)
        processed += 1
    return processed


def apply_ocr_caps(owner, conversation):
    retention_before = timezone.now() - timezone.timedelta(days=OCR_RETENTION_DAYS)
    OcrResult.objects.filter(
        owner=owner,
        conversation=conversation,
        status__in=("complete", "blank", "failed"),
        updated_at__lt=retention_before,
    ).delete()
    results = list(OcrResult.objects.filter(owner=owner, conversation=conversation).order_by("-pk"))
    if len(results) > OCR_MAX_RESULTS_PER_CONVERSATION:
        OcrResult.objects.filter(pk__in=[item.pk for item in results[OCR_MAX_RESULTS_PER_CONVERSATION:]]).delete()
        results = results[:OCR_MAX_RESULTS_PER_CONVERSATION]
    total = sum(item.storage_bytes for item in results)
    if total > OCR_MAX_STORAGE_BYTES:
        for item in sorted(results, key=lambda row: row.pk):
            total -= item.storage_bytes
            item.delete()
            if total <= OCR_MAX_STORAGE_BYTES:
                break


def purge_expired_ocr():
    retention_before = timezone.now() - timezone.timedelta(days=OCR_RETENTION_DAYS)
    return OcrResult.objects.filter(
        status__in=("complete", "blank", "failed"),
        updated_at__lt=retention_before,
    ).delete()[0]


def inspect_ocr_result(owner, conversation, source):
    source_conversation = resolved_source_conversation(source)
    if (
        owner is None
        or conversation is None
        or source is None
        or source.owner_id != getattr(owner, "pk", None)
        or conversation.owner_id != getattr(owner, "pk", None)
        or source_conversation is None
        or source_conversation.pk != getattr(conversation, "pk", None)
    ):
        raise PermissionDenied("OCR result is not available.")
    result = OcrResult.objects.filter(
        owner=owner,
        conversation=conversation,
        source=source,
        source_revision=source.revision,
        source_payload_digest=source_payload_digest(source),
        operation=OCR_OPERATION,
        engine_version=OCR_ENGINE_VERSION,
        parameters=OCR_PARAMETERS,
    ).first()
    if result is None:
        raise OcrResultNotFound
    return result


class OcrResultNotFound(LookupError):
    pass
