"""Seed an isolated Django database for ``ui_chat_audit_smoke.py``."""

import os

import django

django.setup()

from django.contrib.auth import get_user_model

from superharry.chat_audit import record
from superharry.models import ChatProcessingAudit


User = get_user_model()
root, _ = User.objects.get_or_create(
    username=os.environ["CHAT_AUDIT_USERNAME"],
    defaults={"is_staff": True, "is_superuser": True, "is_active": True},
)
root.set_password(os.environ["CHAT_AUDIT_PASSWORD"])
root.is_staff = True
root.is_superuser = True
root.save(update_fields=("password", "is_staff", "is_superuser"))
owner, _ = User.objects.get_or_create(username="chat-audit-smoke-owner")
needed = max(0, 28 - ChatProcessingAudit.objects.filter(owner=owner).count())
for _ in range(needed):
    record(
        owner=owner,
        stage="finalization",
        outcome=ChatProcessingAudit.Outcome.SUCCESS,
        selected_model="smoke/model",
    )
print(f"Seeded {needed} synthetic Chat audit records for {root.get_username()}.")
