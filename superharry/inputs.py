from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Q
from django.http import HttpResponse, JsonResponse
from django.core.exceptions import PermissionDenied
from django.utils.http import content_disposition_header
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.utils.translation import gettext as _

from .models import ChatInput
from .file_history import audit_entries, delete_inputs


@never_cache
@login_required
@require_GET
def download(request, pk):
    item = get_object_or_404(
        ChatInput.objects.filter(owner=request.user).filter(
            Q(message__isnull=True) | Q(message__conversation__owner=request.user)
        ),
        pk=pk,
    )
    audit_entries(request.user, "download", [item])
    return HttpResponse(bytes(item.payload), content_type="application/octet-stream", headers={
        "Content-Disposition": content_disposition_header(True, item.name),
        "X-Content-Type-Options": "nosniff",
    })


@never_cache
@login_required
@require_http_methods(("GET", "POST"))
def manage(request):
    error = None
    if request.method == "POST":
        incoming = request.FILES.get("file")
        if incoming and incoming.size <= 2 * 1024 * 1024:
            payload = incoming.read(2 * 1024 * 1024 + 1)
            name = incoming.name[:255]
            media = None
            if name.lower().endswith((".txt", ".csv")) and len(payload) <= 256 * 1024:
                try:
                    payload.decode("utf-8")
                    media = "text/plain"
                except UnicodeDecodeError:
                    pass
            elif payload.startswith(b"\x89PNG\r\n\x1a\n"):
                media = "image/png"
            elif payload.startswith(b"\xff\xd8\xff"):
                media = "image/jpeg"
            if media:
                ChatInput.objects.create(owner=request.user, name=name, media_type=media, payload=payload)
                return redirect("inputs")
        error = _("Choose a UTF-8 text or CSV file (up to 256 KiB), or a PNG or JPEG image (up to 2 MiB).")
    items = ChatInput.objects.filter(owner=request.user).select_related("message__conversation").defer("payload").order_by("-pk")
    return render(request, "inputs.html", {"inputs": items, "error": error,
                   "context_breadcrumbs": [{"label": _("Folders"), "url": ""}, {"label": _("Inputs"), "url": ""}]}, status=400 if error else 200)


@never_cache
@login_required
@require_GET
def detail(request, pk):
    item = get_object_or_404(
        ChatInput.objects.select_related("message__conversation").defer("payload"),
        pk=pk,
        owner=request.user,
    )
    origin = request.GET.get("origin", "")
    origin = "inputs" if origin == "inputs" else ""
    back_url = reverse("inputs") + ("?origin=inputs" if origin else "")
    return render(request, "input_detail.html", {
        "item": item,
        "back_url": back_url,
        "breadcrumbs": [{"label": _("Inputs"), "url": reverse("inputs")}, {"label": item.name, "url": ""}],
    })


@never_cache
@login_required
@require_GET
def ocr_detail(request, pk):
    item = get_object_or_404(ChatInput, pk=pk, owner=request.user)
    conversation = item.conversation
    if conversation is None and item.message_id:
        conversation = item.message.conversation
    if conversation is None:
        return JsonResponse({"status": "unrelated"}, status=404)
    from .ocr import inspect_ocr_result, OcrResultNotFound
    try:
        result = inspect_ocr_result(request.user, conversation, item)
    except (PermissionDenied, OcrResultNotFound):
        return JsonResponse({"status": "unavailable"}, status=404)
    return JsonResponse({
        "status": result.status,
        "reason": result.reason,
        "text": result.text,
        "blocks": result.blocks,
        "diagnostic_id": str(result.diagnostic_id),
        "source_revision": result.source_revision,
        "engine_version": result.engine_version,
        "operation": result.operation,
    })


@never_cache
@login_required
@require_POST
def delete(request, pk):
    item = get_object_or_404(ChatInput, pk=pk, owner=request.user)
    with transaction.atomic():
        audit_entries(request.user, "delete", [item])
        delete_inputs([item])
    if request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return HttpResponse(status=204)
    return redirect("inputs")
