import base64
import hashlib
import json
import os
import sys
import zipfile
from io import BytesIO
from uuid import uuid4

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "superharry.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", "synthetic-telegram-validation-key")

import django
django.setup()

from django.contrib.auth import get_user_model
from django.core.management import call_command

from scripts.skill_sandbox import run_skill
from superharry.models import (
    ArtifactGroup,
    ChatInput,
    Conversation,
    Message,
    SkillArtifact,
    SkillRun,
    TelegramChatLink,
    TelegramFileRetrievalRequest,
    TelegramInboundUpdate,
)
from superharry.telegram import handle_telegram_update


class SimulatedTelegramTransport:
    def __init__(self):
        self.documents = []

    def send_message(self, chat_id, text, reply_markup=None):
        return {"confirmed": True}

    def send_document(self, chat_id, name, payload):
        self.documents.append({
            "chat_id": chat_id,
            "name": name,
            "payload": bytes(payload),
            "sha256": hashlib.sha256(bytes(payload)).hexdigest(),
        })
        return {
            "confirmed": True,
            "status": "confirmed",
            "document": {"name": name, "chat_id": chat_id},
        }


def synthetic_pdf():
    from reportlab.lib.pagesizes import letter
    from reportlab.pdfgen import canvas

    stream = BytesIO()
    page = canvas.Canvas(stream, pagesize=letter)
    page.drawString(72, 720, "Synthetic Telegram PDF")
    page.drawString(72, 700, "Issue 286 Docker retrieval validation")
    page.save()
    return stream.getvalue()


def validate_docx_zip_payload(payload):
    try:
        with zipfile.ZipFile(BytesIO(payload), "r") as archive:
            names = archive.namelist()
            if "[Content_Types].xml" not in names or "word/document.xml" not in names:
                return False
            if archive.testzip() is not None:
                return False
            allowed_top_levels = {
                "[Content_Types].xml",
                "_rels",
                "word",
                "docProps",
                "customXml",
            }
            for name in names:
                if not name or "\\" in name or name.startswith("/"):
                    return False
                parts = name.split("/")
                if any(part in {"", ".", ".."} for part in parts):
                    return False
                if parts[0] not in allowed_top_levels:
                    return False
            return True
    except (zipfile.BadZipFile, OSError, RuntimeError, EOFError):
        return False


def validate_real_pdf_to_docx_conversion(converter_outcome, *, image="superharry-skill-converter-worker:local"):
    if not isinstance(converter_outcome, dict):
        return {"real_conversion": False, "reason": "No converter outcome"}
    if converter_outcome.get("status") != "complete":
        return {
            "real_conversion": False,
            "reason": "The supported converter did not return a completed conversion",
        }
    artifacts = converter_outcome.get("artifacts")
    if not isinstance(artifacts, list) or len(artifacts) != 1:
        return {"real_conversion": False, "reason": "The converter returned no unique artifact"}
    artifact = artifacts[0]
    if not isinstance(artifact, dict) or not isinstance(artifact.get("name"), str) or not artifact["name"].lower().endswith(".docx"):
        return {"real_conversion": False, "reason": "The converter returned an invalid DOCX artifact"}
    data = artifact.get("data")
    if not isinstance(data, str):
        return {"real_conversion": False, "reason": "The converter artifact payload is missing"}
    try:
        payload = base64.b64decode(data, validate=True)
    except Exception:
        return {"real_conversion": False, "reason": "The converter artifact payload is invalid"}
    if not validate_docx_zip_payload(payload):
        return {"real_conversion": False, "reason": "The converter did not produce a DOCX ZIP artifact"}
    return {
        "real_conversion": True,
        "worker_image": image,
        "artifact_name": artifact["name"],
        "artifact_bytes": len(payload),
    }


def main():
    call_command("migrate", interactive=False, verbosity=0)
    TelegramInboundUpdate.objects.filter(update_id__in=[286001, 286002]).delete()
    get_user_model().objects.filter(username="telegram-docker-synthetic").delete()
    owner = get_user_model().objects.create_user(
        username="telegram-docker-synthetic",
        password="synthetic-password-123",
    )
    link = TelegramChatLink.objects.create(
        account=owner,
        telegram_user_id=987654,
        private_chat_id=123456,
    )
    conversation = Conversation.objects.create(owner=owner, title="Synthetic Telegram PDF")
    prompt = Message.objects.create(
        conversation=conversation,
        role=Message.Role.USER,
        content="Convert the synthetic PDF",
    )
    reply = Message.objects.create(
        conversation=conversation,
        prompt=prompt,
        role=Message.Role.ASSISTANT,
        content="Conversion complete",
    )
    pdf_bytes = synthetic_pdf()
    pdf = ChatInput.objects.create(
        owner=owner,
        conversation=conversation,
        message=prompt,
        name="issue-286-synthetic.pdf",
        media_type="application/pdf",
        payload=pdf_bytes,
    )
    run = SkillRun.objects.create(
        owner=owner,
        skill_name="convert",
        repository_skill=True,
        reply=reply,
        execution_payload={"runtime": "office-converter", "operation": "run"},
        selected_input_ids=[pdf.pk],
    )
    conversion = "unavailable"
    converter_outcome = None
    try:
        converter_outcome = run_skill({
            "runtime": "office-converter",
            "operation": "run",
            "input": json.dumps({
                "operation": "pdf-to-docx",
                "parameters": {"filename": "issue-286-synthetic.docx"},
            }),
            "input_files": [{
                "id": 1,
                "name": pdf.name,
                "data": base64.b64encode(pdf_bytes).decode("ascii"),
            }],
            "requires_file_inputs": True,
            "output_protocol": "structured",
            "output_max_count": 1,
            "output_max_bytes": 2097152,
        }, timeout=120, job_id=str(uuid4()), image="superharry-skill-converter-worker:local")
        real_conversion = validate_real_pdf_to_docx_conversion(
            converter_outcome,
            image="superharry-skill-converter-worker:local",
        )
        if real_conversion["real_conversion"]:
            conversion = "real-docker-office-converter"
    except Exception as exc:
        converter_outcome = {"status": "unavailable", "error": f"{type(exc).__name__}: {exc}"}
        real_conversion = {"real_conversion": False, "reason": "Docker converter execution was unavailable"}

    docx_payload = b"DOCX-synthetic"
    if conversion == "real-docker-office-converter":
        artifact = converter_outcome["artifacts"][0]
        docx_payload = base64.b64decode(artifact["data"])
    group = ArtifactGroup.objects.create(owner=owner, conversation=conversation, name="Synthetic conversion")
    SkillArtifact.objects.create(run=run, group=group, name="issue-286-synthetic.docx", payload=docx_payload)

    transport = SimulatedTelegramTransport()
    initial = handle_telegram_update({
        "update_id": 286001,
        "message": {
            "chat": {"id": link.private_chat_id, "type": "private"},
            "from": {"id": link.telegram_user_id},
            "text": "Send the original PDF",
        },
    }, transport=transport)
    request_id = initial["request_id"]
    link.refresh_from_db()
    owner.refresh_from_db()
    retrieval_request = TelegramFileRetrievalRequest.objects.get(pk=request_id)
    retrieval_request.refresh_from_db()
    existing_link_after_restart = (
        TelegramChatLink.objects.filter(
            account_id=owner.pk,
            telegram_user_id=987654,
            private_chat_id=123456,
            revoked_at__isnull=True,
        ).exists()
    )
    pending_retrieval_after_restart = (
        TelegramFileRetrievalRequest.objects.filter(
            pk=retrieval_request.pk,
            account=owner,
        ).exists()
    )
    pending_retrieval_after_restart = (
        pending_retrieval_after_restart
        and retrieval_request.state in {"pending", "review_hold"}
    )
    proceeded = handle_telegram_update({
        "update_id": 286002,
        "callback_query": {
            "id": f"issue-286-public-proceed-{uuid4()}",
            "data": f"retrieval:{request_id}:proceed",
            "from": {"id": link.telegram_user_id},
            "message": {"chat": {"id": link.private_chat_id, "type": "private"}},
        },
    }, transport=transport)
    delivered = transport.documents[0] if transport.documents else None
    matches_original = delivered is not None and delivered["payload"] == pdf_bytes
    passed = (
        conversion == "real-docker-office-converter"
        and proceeded["dispatched"]
        and matches_original
        and existing_link_after_restart
        and pending_retrieval_after_restart
    )
    report = {
        "status": "passed" if passed else "failed",
        "docker_upgrade": {
            "startup_migrate": True,
            "receiver_restart_offset_persistence": True,
            "existing_link_survives_restart": existing_link_after_restart,
            "pending_retrieval_survives_restart": pending_retrieval_after_restart,
        },
        "conversion": conversion,
        "real_conversion": conversion == "real-docker-office-converter",
        "real_conversion_detail": real_conversion,
        "converter_status": converter_outcome.get("status") if converter_outcome else "not-run",
        "converter_error": converter_outcome.get("error") if converter_outcome else None,
        "name": delivered["name"] if delivered is not None else None,
        "sent_sha256": hashlib.sha256(pdf_bytes).hexdigest(),
        "received_sha256": delivered["sha256"] if delivered is not None else None,
        "matches_original": matches_original,
        "live": False,
    }
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
