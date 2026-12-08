from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0052_crossconversationfilechoice"),
    ]

    operations = [
        migrations.AddField(
            model_name="skillrun",
            name="retry_of",
            field=models.OneToOneField(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="retry_run",
                to="superharry.skillrun",
            ),
        ),
        migrations.AddField(
            model_name="skillrun",
            name="selected_input_ids",
            field=models.JSONField(default=list),
        ),
    ]
