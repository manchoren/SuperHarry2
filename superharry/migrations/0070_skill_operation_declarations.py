from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0069_conversation_and_message_created_at"),
    ]

    operations = [
        migrations.AddField(
            model_name="vmskill",
            name="operations",
            field=models.JSONField(blank=True, default=list),
        ),
        migrations.AddField(
            model_name="vmskill",
            name="references",
            field=models.JSONField(blank=True, default=dict),
        ),
        migrations.AddField(
            model_name="skillrun",
            name="operation",
            field=models.CharField(blank=True, default="", max_length=64),
        ),
    ]
