from django.db import migrations, models


def link_conversations(apps, schema_editor):
    submissions = apps.get_model("superharry", "ChatSubmission")
    messages = apps.get_model("superharry", "Message")
    submissions.objects.using(schema_editor.connection.alias).filter(reply_id__isnull=False).update(
        conversation_id=models.Subquery(
            messages.objects.filter(pk=models.OuterRef("reply_id")).values("conversation_id")[:1]
        )
    )


class Migration(migrations.Migration):
    dependencies = [("superharry", "0073_conversation_full_access")]
    operations = [
        migrations.AddField(
            model_name="chatsubmission", name="conversation",
            field=models.ForeignKey(null=True, on_delete=models.CASCADE, related_name="submissions",
                                    to="superharry.conversation"),
        ),
        migrations.RunPython(link_conversations, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="chatsubmission",
            constraint=models.UniqueConstraint(
                fields=("conversation",), condition=models.Q(active=True), name="one_active_reply_per_conversation",
            ),
        ),
        migrations.RemoveConstraint(model_name="chatsubmission", name="one_active_chat_per_user"),
    ]
