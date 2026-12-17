from django.db import migrations, models


def backfill_saved_telegram_settings(apps, schema_editor):
    TelegramChatLink = apps.get_model("superharry", "TelegramChatLink")
    UserProfile = apps.get_model("superharry", "UserProfile")
    for link in TelegramChatLink.objects.select_related("active_conversation", "account").all():
        active = link.active_conversation
        if active is not None:
            model = active.preferred_model
            memory_enabled = active.memory_enabled
        else:
            profile = UserProfile.objects.filter(user_id=link.account_id).first()
            model = profile.preferred_model if profile is not None else "auto"
            memory_enabled = True
        link.saved_model = model
        link.saved_memory_enabled = memory_enabled
        link.save(update_fields=("saved_model", "saved_memory_enabled"))


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0065_conversation_telegram_managed"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegramchatlink",
            name="saved_model",
            field=models.CharField(default="auto", max_length=255),
        ),
        migrations.AddField(
            model_name="telegramchatlink",
            name="saved_memory_enabled",
            field=models.BooleanField(default=True),
        ),
        migrations.RunPython(backfill_saved_telegram_settings, migrations.RunPython.noop),
    ]
