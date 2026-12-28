from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0074_ocr_result_claim_and_storage"),
    ]

    operations = [
        migrations.RemoveConstraint(
            model_name="ocrresult",
            name="unique_ocr_source_revision_operation",
        ),
        migrations.AddConstraint(
            model_name="ocrresult",
            constraint=models.UniqueConstraint(
                fields=("owner", "conversation", "source", "source_revision", "operation", "engine_version", "parameters"),
                name="unique_owner_conversation_ocr_source",
            ),
        ),
    ]
