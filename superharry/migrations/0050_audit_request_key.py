import django.db.models.deletion
import django.utils.timezone
from django.conf import settings

from django.db import migrations, models


def mark_existing_audits_terminal(apps, schema_editor):
    audit_model = apps.get_model("superharry", "ChatProcessingAudit")
    audit_model.objects.all().update(state="terminal")


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0049_chat_processing_audit"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="chatprocessingaudit",
            name="request_key",
            field=models.UUIDField(blank=True, db_index=True, null=True),
        ),
        migrations.AlterField(
            model_name="chatprocessingaudit",
            name="submission",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="processing_audits", to="superharry.chatsubmission"),
        ),
        migrations.CreateModel(
            name="ChatAuditAccess",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("viewer_id_snapshot", models.PositiveBigIntegerField(blank=True, null=True)),
                ("viewer_username", models.CharField(blank=True, default="", max_length=150)),
                ("viewer_is_superuser", models.BooleanField(default=False)),
                ("target_owner_id_snapshot", models.PositiveBigIntegerField(blank=True, null=True)),
                ("target_owner_username", models.CharField(blank=True, default="", max_length=150)),
                ("audit_record_id", models.PositiveBigIntegerField()),
                ("occurred_at", models.DateTimeField(db_index=True, default=django.utils.timezone.now)),
                ("viewer", models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.AddField(
            model_name="chatprocessingaudit",
            name="state",
            field=models.CharField(choices=[("processing", "Processing"), ("terminal", "Terminal")], db_index=True, default="processing", max_length=16),
        ),
        migrations.RunPython(mark_existing_audits_terminal, migrations.RunPython.noop),
    ]
