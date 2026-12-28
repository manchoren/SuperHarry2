from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone
import uuid


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0072_message_auto_accept_browsing"),
    ]

    operations = [
        migrations.AddField(
            model_name="chatinput",
            name="revision",
            field=models.PositiveBigIntegerField(default=1),
        ),
        migrations.CreateModel(
            name="OcrResult",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("source_revision", models.PositiveBigIntegerField(default=1)),
                ("operation", models.CharField(default="extract-text", max_length=32)),
                ("engine_version", models.CharField(default="paddleocr-cpu-pinned", max_length=64)),
                ("parameters", models.JSONField(blank=True, default=dict)),
                ("status", models.CharField(default="pending", max_length=32)),
                ("reason", models.CharField(blank=True, default="", max_length=100)),
                ("text", models.TextField(blank=True, default="")),
                ("blocks", models.JSONField(blank=True, default=list)),
                ("diagnostic_id", models.UUIDField(default=uuid.uuid4, editable=False)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("conversation", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="ocr_results", to="superharry.conversation")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
                ("source", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="ocr_results", to="superharry.chatinput")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(fields=("source", "source_revision", "operation", "engine_version", "parameters"), name="unique_ocr_source_revision_operation"),
                ],
            },
        ),
    ]
