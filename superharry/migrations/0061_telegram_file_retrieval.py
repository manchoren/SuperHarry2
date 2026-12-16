from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0060_telegramchatlink_telegramlinkchallenge"),
    ]

    operations = [
        migrations.CreateModel(
            name="TelegramFileRetrievalRequest",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("inbound_update_id", models.BigIntegerField(unique=True)),
                ("original_intent", models.TextField()),
                ("state", models.CharField(default="pending", max_length=32)),
                ("matches", models.JSONField(default=list)),
                ("selected_kind", models.CharField(blank=True, default="", max_length=16)),
                ("selected_id", models.BigIntegerField(blank=True, null=True)),
                ("conversation_id", models.BigIntegerField(blank=True, null=True)),
                ("proposed_name", models.CharField(blank=True, default="", max_length=255)),
                ("acknowledgement_sent_at", models.DateTimeField(blank=True, null=True)),
                ("dispatch_started_at", models.DateTimeField(blank=True, null=True)),
                ("delivered_at", models.DateTimeField(blank=True, null=True)),
                ("cancelled_at", models.DateTimeField(blank=True, null=True)),
                ("delivery_outcome", models.CharField(blank=True, default="", max_length=32)),
                ("retry_count", models.PositiveSmallIntegerField(default=0)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("account", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="telegram_file_retrieval_requests", to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="TelegramInboundUpdate",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False)),
                ("update_id", models.BigIntegerField(unique=True)),
                ("update_type", models.CharField(max_length=32)),
                ("payload", models.JSONField(default=dict)),
                ("processed_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("request", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="inbound_updates", to="superharry.telegramfileretrievalrequest")),
            ],
        ),
    ]
