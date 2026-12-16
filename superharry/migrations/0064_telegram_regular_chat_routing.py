from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0063_telegram_retrieval_review_hold"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegramchatlink",
            name="active_conversation",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="superharry.conversation",
            ),
        ),
        migrations.AddField(
            model_name="telegraminboundupdate",
            name="chat_submission",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="telegram_inbound_update",
                to="superharry.chatsubmission",
            ),
        ),
    ]
