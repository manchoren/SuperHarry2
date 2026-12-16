from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0062_alter_telegraminboundupdate_id"),
    ]

    operations = [
        migrations.AddField(
            model_name="telegramfileretrievalrequest",
            name="matching_evidence",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="telegramfileretrievalrequest",
            name="proposed_file",
            field=models.JSONField(default=dict),
        ),
        migrations.AddField(
            model_name="telegramfileretrievalrequest",
            name="review_hold",
            field=models.JSONField(default=dict),
        ),
    ]
