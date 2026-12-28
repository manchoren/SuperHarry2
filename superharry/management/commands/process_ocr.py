from django.core.management.base import BaseCommand

from superharry.ocr import process_pending_ocr


class Command(BaseCommand):
    help = "Process pending local PaddleOCR work."

    def handle(self, *args, **options):
        processed = process_pending_ocr()
        self.stdout.write(f"Processed {processed} OCR results.")
