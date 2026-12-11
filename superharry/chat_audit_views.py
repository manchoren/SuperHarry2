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
    if user.is_superuser:
        return queryset
    queryset = queryset.filter(
        Q(owner_is_privileged=False) | Q(owner_id_snapshot=user.pk)
    )
    return queryset


def _filtered(request):
    rows = _visible_audits(request.user).order_by("-created_at", "-pk")
    params = {}
    filter_keys_present = any(key in request.GET for key in FILTERS)

    if not filter_keys_present:
        today = timezone.localdate()
        params["owner"] = "self" if request.user.is_superuser else "authorized"
        params["from"] = today.isoformat()
        params["to"] = today.isoformat()
    else:
        for key in FILTERS:
            if key in request.GET:
                params[key] = request.GET.get(key, "").strip()

    owner = params.get("owner", "")
    if owner == "authorized" and not request.user.is_superuser:
        rows = rows.filter(
            Q(owner_is_privileged=False) | Q(owner_id_snapshot=request.user.pk)
        )
    elif owner == "self":
        rows = rows.filter(owner_id_snapshot=request.user.pk)
    elif owner == "regular":
        rows = rows.filter(owner_is_privileged=False)
    elif owner.startswith("id:"):
        try:
            owner_id = int(owner.split(":", 1)[1])
        except ValueError:
            rows = rows.none()
        else:
            if request.user.is_superuser:
                rows = rows.filter(owner_id_snapshot=owner_id)
            else:
                rows = rows.filter(
                    Q(owner_is_privileged=False) | Q(owner_id_snapshot=request.user.pk),
                    owner_id_snapshot=owner_id,
                )
    elif owner:
        if owner.isdigit():
            rows = rows.filter(owner_id_snapshot=owner)
        else:
            rows = rows.filter(owner_username__icontains=owner)

    if "from" in params:
        parsed = parse_date(params["from"])
        rows = rows.filter(created_at__date__gte=parsed) if parsed else rows
    if "to" in params:
        parsed = parse_date(params["to"])
        rows = rows.filter(created_at__date__lte=parsed) if parsed else rows

    # Explicit blank date fields do not restrict the retention-period search.
    if not filter_keys_present:
        today = timezone.localdate()
        rows = rows.filter(created_at__date=today)

    for key in FILTERS:
        value = params.get(key, "")
        if key in {"owner", "from", "to"} or not value:
            continue
        if key == "outcome":
            rows = rows.filter(outcome=value)
        elif key == "model":
            rows = rows.filter(selected_model__icontains=value)
        elif key == "skill":
            rows = rows.filter(selected_skill__icontains=value)
        elif key == "diagnostic_id":
            try:
                diagnostic_id = UUID(value)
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
    owner_choices = []
    if request.user.is_superuser:
        owner_choices = [
            ("", "All owners"),
            ("self", "My own records"),
        ]
        for owner_id, owner_username in (
            _visible_audits(request.user)
            .exclude(owner_id_snapshot=None)
            .values_list("owner_id_snapshot", "owner_username")
            .distinct()
        ):
            owner_choices.append(
                (f"id:{owner_id}", owner_username or f"Account {owner_id}")
            )
    else:
        owner_choices = [
            ("authorized", "My own and regular records"),
            ("", "All authorized records"),
            ("self", "My own records"),
            ("regular", "Regular records"),
        ]
    active_filters = [
        f"{key}={value}"
        for key, value in params.items()
        if value and key not in {"owner", "from", "to"}
    ]
    if params.get("owner") in {"self", "authorized", "regular"}:
        owner_label = dict(owner_choices).get(params["owner"], params["owner"])
        active_filters.insert(0, f"Owner: {owner_label}")
    if params.get("from") or params.get("to"):
        active_filters.insert(
            0,
            f"Dates: {params.get('from', '') or 'start'} to {params.get('to', '') or 'retention end'}",
        )
    filter_summary = "; ".join(active_filters) or "All authorized values"
    all_owner_label = "All owners" if request.user.is_superuser else "All authorized records"
    return render(request, "chat_audit/list.html", {
        "page": page,
        "records": page.object_list,
        "filters": params,
        "filter_query": query,
        "outcomes": ChatProcessingAudit.Outcome.choices,
        "owner_choices": owner_choices,
        "filter_summary": filter_summary,
        "all_owner_label": all_owner_label,
    })


@account_manager_required
@require_GET
def detail(request, diagnostic_id):
    try:
        audit = _visible_audits(request.user).get(diagnostic_id=diagnostic_id)
    except ChatProcessingAudit.DoesNotExist as error:
        raise Http404 from error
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
