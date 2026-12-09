from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0055_alter_chatlimits_workspace_account_bytes_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="conversationworkspace",
            name="published_output_versions",
            field=models.JSONField(default=dict),
        ),
        migrations.CreateModel(
            name="WorkspaceArtifactDelivery",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("relative_path", models.CharField(max_length=255)),
                ("md5", models.CharField(max_length=32)),
                ("revision", models.PositiveBigIntegerField()),
                ("payload", models.BinaryField()),
                ("state", models.CharField(default="pending", max_length=16)),
                ("artifact", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="workspace_delivery", to="superharry.skillartifact")),
                ("reply", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="workspace_artifact_deliveries", to="superharry.message")),
                ("run", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="workspace_artifact_deliveries", to="superharry.skillrun")),
                ("workspace", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="artifact_deliveries", to="superharry.conversationworkspace")),
            ],
            options={},
        ),
        migrations.AddConstraint(
            model_name="workspaceartifactdelivery",
            constraint=models.UniqueConstraint(fields=("workspace", "relative_path", "md5", "revision"), name="unique_workspace_output_delivery"),
        ),
    ]
