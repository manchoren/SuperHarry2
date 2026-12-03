from datetime import timedelta
from urllib.parse import urlencode
from uuid import UUID

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET

from .accounts import account_manager_required
from .models import ChatAuditAccess, ChatProcessingAudit


RETENTION = timedelta(days=30)
FILTERS = ("owner", "from", "to", "outcome", "model", "skill", "diagnostic_id")


def _visible_audits(user):
    queryset = ChatProcessingAudit.objects.filter(created_at__gte=timezone.now() - RETENTION)
    if not user.is_superuser:
        queryset = queryset.filter(owner_is_privileged=False)
    return queryset


def _filtered(request):
    rows = _visible_audits(request.user).order_by("-created_at", "-pk")
    params = {}
    for key in FILTERS:
        value = request.GET.get(key, "").strip()
        if value:
            params[key] = value
    if "owner" in params:
        rows = rows.filter(Q(owner_username__icontains=params["owner"]) | Q(owner_id_snapshot=params["owner"]) if params["owner"].isdigit() else Q(owner_username__icontains=params["owner"]))
    if "from" in params:
        parsed = parse_date(params["from"])
        rows = rows.filter(created_at__date__gte=parsed) if parsed else rows.none()
    if "to" in params:
        parsed = parse_date(params["to"])
        rows = rows.filter(created_at__date__lte=parsed) if parsed else rows.none()
    if "outcome" in params:
        rows = rows.filter(outcome=params["outcome"])
    if "model" in params:
        rows = rows.filter(selected_model__icontains=params["model"])
    if "skill" in params:
        rows = rows.filter(selected_skill__icontains=params["skill"])
    if "diagnostic_id" in params:
        try:
            diagnostic_id = UUID(params["diagnostic_id"])
        except ValueError:
            rows = rows.none()
        else:
            rows = rows.filter(diagnostic_id=diagnostic_id)
    return rows, params


@account_manager_required
@require_GET
def index(request):
    rows, params = _filtered(request)
    page = Paginator(rows, 25).get_page(request.GET.get("page"))
    query = urlencode(params)
    return render(request, "chat_audit/list.html", {
        "page": page,
        "records": page.object_list,
        "filters": params,
        "filter_query": query,
        "outcomes": ChatProcessingAudit.Outcome.choices,
    })


@account_manager_required
@require_GET
def detail(request, diagnostic_id):
    try:
        audit = _visible_audits(request.user).get(diagnostic_id=diagnostic_id)
    except ChatProcessingAudit.DoesNotExist as error:
        raise Http404 from error
    if not request.user.is_superuser and audit.owner_is_privileged:
        raise Http404
    access_events = ChatAuditAccess.objects.filter(
        audit_record_id=audit.pk,
        occurred_at__gte=timezone.now() - RETENTION,
    ).order_by("-occurred_at", "-pk") if request.user.is_superuser else ()
    response = render(request, "chat_audit/detail.html", {
        "audit": audit,
        "access_events": access_events,
        "breadcrumbs": [
            {"label": "Chat audit", "url": reverse("chat-audit")},
            {"label": str(audit.diagnostic_id), "url": ""},
        ],
    })
    ChatAuditAccess.objects.create(
        viewer=request.user,
        viewer_id_snapshot=request.user.pk,
        viewer_username=request.user.get_username(),
        viewer_is_superuser=request.user.is_superuser,
        target_owner_id_snapshot=audit.owner_id_snapshot,
        target_owner_username=audit.owner_username,
        audit_record_id=audit.pk,
    )
    return response
