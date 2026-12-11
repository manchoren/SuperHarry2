from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0056_workspace_artifact_delivery"),
    ]

    operations = [
        migrations.AddField(
            model_name="chatinput",
            name="conversation",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="direct_sources",
                to="superharry.conversation",
            ),
        ),
    ]
