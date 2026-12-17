from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0064_telegram_regular_chat_routing"),
    ]

    operations = [
        migrations.CreateModel(
            name="TelegramReplyDelivery",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("original_answer", models.TextField()),
                ("state", models.CharField(default="pending", max_length=32)),
                ("retry_count", models.PositiveSmallIntegerField(default=0)),
                ("delivered_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("account", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="telegram_reply_deliveries", to=settings.AUTH_USER_MODEL)),
                ("chat_submission", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="telegram_reply_delivery", to="superharry.chatsubmission")),
            ],
        ),
    ]
