from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("superharry", "0069_conversation_and_message_created_at")]
    operations = [
        migrations.AddField(
            model_name="chatlimits", name="local_startup_model",
            field=models.CharField(
                max_length=8, default="large",
                choices=[("large", "Qwen4"), ("small", "Qwen 3.5"), ("none", "No preload")],
                help_text="Load this model at startup if the local router is empty. Only one model stays loaded.",
            ),
        ),
        migrations.AddField(
            model_name="chatlimits", name="local_idle_minutes",
            field=models.PositiveSmallIntegerField(
                default=15, choices=[(0, "Never")] + [(n, f"{n} minutes") for n in (5, 10, 15, 30, 60)],
                verbose_name="Unload local model after inactivity",
                help_text="Shared across all users. Changes take effect at the next local router start.",
            ),
        ),
    ]
