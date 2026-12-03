from django.core.management.base import BaseCommand, CommandError

from superharry.scheduler import run_due
from superharry.chat_audit import purge_expired


class Command(BaseCommand):
    help = "Run due scheduled chat work."

    def handle(self, *args, **options):
        run_due()
        try:
            removed = purge_expired()
        except Exception as error:
            raise CommandError(f"Chat audit cleanup failed: {error}") from error
        self.stdout.write(f"Removed {removed} expired Chat audit records.")
