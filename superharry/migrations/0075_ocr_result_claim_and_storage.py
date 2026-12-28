from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0074_ocr_result"),
    ]

    operations = [
        migrations.AddField(
            model_name="ocrresult",
            name="claimed_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="ocrresult",
            name="storage_bytes",
            field=models.PositiveBigIntegerField(default=0),
        ),
    ]
