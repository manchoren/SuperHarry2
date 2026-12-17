from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0065_telegram_reply_delivery"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegramreplydelivery",
            name="delivery_outcome",
            field=models.CharField(blank=True, default="", max_length=32),
        ),
        migrations.AddField(
            model_name="telegramreplydelivery",
            name="file_delivery_outcomes",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="telegramreplydelivery",
            name="last_attempt_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
