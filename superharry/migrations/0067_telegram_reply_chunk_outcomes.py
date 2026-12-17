from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0066_telegram_reply_delivery_outcomes"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegramreplydelivery",
            name="text_chunk_outcomes",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
