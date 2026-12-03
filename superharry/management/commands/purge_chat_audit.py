from django.core.management.base import BaseCommand, CommandError

from superharry.chat_audit import purge_expired


class Command(BaseCommand):
    help = "Delete expired Chat audit metadata and administrator detail-view records."

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=500)

    def handle(self, *args, **options):
        try:
            removed = purge_expired(batch_size=options["batch_size"])
        except Exception as error:
            raise CommandError(f"Chat audit cleanup failed: {error}") from error
        self.stdout.write(self.style.SUCCESS(f"Removed {removed} expired Chat audit records."))
