from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("superharry", "0072_message_auto_accept_browsing")]
    operations = [
        migrations.AddField(
            model_name="conversation",
            name="full_access",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="message",
            name="full_access",
            field=models.BooleanField(default=False),
        ),
    ]
