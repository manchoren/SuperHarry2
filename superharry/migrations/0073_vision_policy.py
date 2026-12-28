from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import migrations, models


def create_default_policy(apps, schema_editor):
    VisionPolicy = apps.get_model("superharry", "VisionPolicy")
    VisionPolicy.objects.get_or_create(pk=1)


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0072_message_auto_accept_browsing"),
    ]

    operations = [
        migrations.CreateModel(
            name="VisionPolicy",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("auxiliary_model", models.CharField(default="qwen3.5:4b", help_text="Local auxiliary model used for image inspection.", max_length=255)),
                ("ocr_engine", models.CharField(choices=[("paddleocr", "CPU PaddleOCR")], default="paddleocr", max_length=32)),
                ("ocr_device", models.CharField(choices=[("cpu", "CPU")], default="cpu", max_length=16)),
                ("placement", models.CharField(choices=[("adaptive", "Adaptive")], default="adaptive", max_length=16)),
                ("automatic_preparation", models.BooleanField(default=True)),
                ("max_active_inspections", models.PositiveSmallIntegerField(default=1, validators=[MinValueValidator(1), MaxValueValidator(16)])),
                ("idle_seconds", models.PositiveIntegerField(default=300, validators=[MinValueValidator(1), MaxValueValidator(86400)])),
                ("remote_opt_in", models.BooleanField(default=False)),
                ("remote_destination", models.CharField(blank=True, default="", help_text="Concrete OmniRoute model ID. Routing aliases are not allowed.", max_length=255)),
            ],
            options={
                "verbose_name": "vision and auxiliary model policy",
                "verbose_name_plural": "vision and auxiliary model policy",
            },
        ),
        migrations.RunPython(create_default_policy, migrations.RunPython.noop),
    ]
