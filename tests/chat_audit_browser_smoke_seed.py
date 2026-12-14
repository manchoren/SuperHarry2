"""Seed a disposable Django database for ``ui_chat_audit_smoke.py``."""

import os
from datetime import datetime, time, timedelta

import django
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

django.setup()

# Model imports require the Django app registry to be initialized.
from django.contrib.auth.models import Group  # noqa: E402

from superharry.accounts import ADMIN_GROUP  # noqa: E402
from superharry.chat_audit import record  # noqa: E402
from superharry.models import ChatProcessingAudit  # noqa: E402


def smoke_account(username, *, staff=False, superuser=False):
    user, _ = get_user_model().objects.get_or_create(username=username)
    user.is_active = True
    user.is_staff = staff
    user.is_superuser = superuser
    user.set_password(os.environ["CHAT_AUDIT_PASSWORD"])
    user.save()
    return user


def seed_records(owner, model, timestamps):
    records = ChatProcessingAudit.objects.filter(owner=owner, selected_model=model)
    existing = list(records.order_by("pk"))
    for index, created_at in enumerate(timestamps):
        audit = existing[index] if index < len(existing) else record(
            owner=owner,
            stage=ChatProcessingAudit.Stage.FINALIZATION,
            outcome=ChatProcessingAudit.Outcome.SUCCESS,
            selected_model=model,
        )
        records.filter(pk=audit.pk).update(created_at=created_at, terminal_at=created_at)


with transaction.atomic():
    username = os.environ["CHAT_AUDIT_USERNAME"]
    root = smoke_account(username, staff=True, superuser=True)
    delegate = smoke_account(f"{username}-delegate", staff=True)
    regular = smoke_account(f"{username}-regular")
    administrators, _ = Group.objects.get_or_create(name=ADMIN_GROUP)
    delegate.groups.add(administrators)

    now = timezone.localtime()
    midnight = datetime.combine(now.date(), time.min, tzinfo=now.tzinfo)
    # Space today's rows apart even when the seed runs just after midnight.
    step = (now - midnight) / 32
    seed_records(regular, "smoke/regular", [midnight + step * n for n in range(1, 28)])
    seed_records(delegate, "smoke/delegate", [midnight + step * 28])
    seed_records(root, "smoke/superuser", [midnight + step * 29])
    seed_records(regular, "smoke/older", [midnight - timedelta(seconds=1)])

print("Seeded disposable Chat audit records for superuser, delegated Administrator, and regular roles.")
