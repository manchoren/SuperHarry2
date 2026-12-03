from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0050_audit_request_key"),
    ]

    operations = [
        migrations.AddField(
            model_name="message",
            name="activity",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
