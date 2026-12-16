from django.db import migrations, models


def mark_existing_telegram_conversations(apps, schema_editor):
    TelegramChatLink = apps.get_model("superharry", "TelegramChatLink")
    Conversation = apps.get_model("superharry", "Conversation")
    active_ids = TelegramChatLink.objects.exclude(active_conversation_id=None).values_list(
        "active_conversation_id",
        flat=True,
    )
    Conversation.objects.filter(pk__in=active_ids).update(telegram_managed=True)


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0064_telegram_regular_chat_routing"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversation",
            name="telegram_managed",
            field=models.BooleanField(default=False),
        ),
        migrations.RunPython(mark_existing_telegram_conversations, migrations.RunPython.noop),
    ]
