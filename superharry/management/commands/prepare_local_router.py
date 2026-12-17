import os

from django.core.management.base import BaseCommand

from superharry.local_router import export_policy, preload_if_empty
from superharry.models import ChatLimits


class Command(BaseCommand):
    help = "Publish host router settings and preload an empty Qwen router."

    def handle(self, **options):
        if not os.environ.get("LOCAL_ROUTER_DIRECTORY"):
            return
        limits = ChatLimits.objects.get(pk=1)
        try:
            export_policy(limits)
            preload_if_empty(limits.local_startup_model)
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.stderr.write(f"Local router preparation unavailable ({type(error).__name__}).")
