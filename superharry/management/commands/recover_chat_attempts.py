from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from superharry.chat_audit import ERROR_MAPPINGS, attach_diagnostic_to_attempt
from superharry.models import ChatProcessingAudit, ChatSubmission, Message, ScheduleOccurrence
from superharry.scheduler import occurrence_key
from superharry.skill_lifecycle import expire_live_approvals


class Command(BaseCommand):
    help = "Mark replies left running by the previous Django process as incomplete."

    def handle(self, *args, **options):
        with transaction.atomic():
            scheduled = list(ScheduleOccurrence.objects.filter(status__in=("claimed", "running")))
            keys = [occurrence_key(occurrence) for occurrence in scheduled]
            reply_ids = [occurrence.reply_id for occurrence in scheduled if occurrence.reply_id]
            reply_ids += list(ChatSubmission.objects.filter(key__in=keys).exclude(reply_id=None).values_list("reply_id", flat=True))
            Message.objects.filter(role=Message.Role.ASSISTANT, in_progress=True).exclude(pk__in=reply_ids).update(
                in_progress=False, complete=False
            )
            ChatSubmission.objects.filter(active=True).exclude(key__in=keys).exclude(reply_id__in=reply_ids).update(active=False)
            ChatSubmission.objects.filter(
                cancel_requested_at__isnull=False,
                cancellation_confirmed_at__isnull=True,
            ).update(active=False, cancellation_confirmed_at=timezone.now())
            expire_live_approvals()
            cutoff = timezone.now()
            interrupted = ChatProcessingAudit.objects.filter(
                state=ChatProcessingAudit.State.PROCESSING,
            ).filter(Q(submission__isnull=True) | Q(submission__active=False)).exclude(
                submission__cancel_requested_at__isnull=False
            )
            interrupted_records = list(interrupted.select_related("assistant_attempt"))
            interrupted.update(
                stage=ChatProcessingAudit.Stage.FINALIZATION,
                outcome=ChatProcessingAudit.Outcome.INTERRUPTED,
                error_code="interrupted",
                explanation=ERROR_MAPPINGS["interrupted"][1],
                terminal_at=cutoff,
                state=ChatProcessingAudit.State.TERMINAL,
            )
            cancelled = ChatProcessingAudit.objects.filter(
                state=ChatProcessingAudit.State.PROCESSING,
                submission__cancel_requested_at__isnull=False,
            )
            cancelled_records = list(cancelled.select_related("assistant_attempt"))
            cancelled.update(
                stage=ChatProcessingAudit.Stage.FINALIZATION,
                outcome=ChatProcessingAudit.Outcome.CANCELLED,
                error_code="cancelled",
                explanation=ERROR_MAPPINGS["cancelled"][1],
                terminal_at=cutoff,
                state=ChatProcessingAudit.State.TERMINAL,
            )
            for audit in (*interrupted_records, *cancelled_records):
                audit.refresh_from_db(fields=("error_code", "explanation"))
                attach_diagnostic_to_attempt(audit)
