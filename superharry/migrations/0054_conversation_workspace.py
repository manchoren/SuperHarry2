from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("superharry", "0053_skillrun_retry_selection"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="chatlimits",
            name="workspace_account_bytes",
            field=models.PositiveBigIntegerField(default=536870912),
        ),
        migrations.AddField(
            model_name="chatlimits",
            name="workspace_account_files",
            field=models.PositiveIntegerField(default=8000),
        ),
        migrations.AddField(
            model_name="chatlimits",
            name="workspace_conversation_bytes",
            field=models.PositiveBigIntegerField(default=67108864),
        ),
        migrations.AddField(
            model_name="chatlimits",
            name="workspace_conversation_files",
            field=models.PositiveIntegerField(default=1000),
        ),
        migrations.CreateModel(
            name="ConversationWorkspace",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("revision", models.PositiveBigIntegerField(default=0)),
                ("byte_count", models.PositiveBigIntegerField(default=0)),
                ("file_count", models.PositiveIntegerField(default=0)),
                ("active_operation", models.CharField(blank=True, default="", max_length=64)),
                ("admission_open", models.BooleanField(default=True)),
                ("cleanup_pending", models.BooleanField(default=False)),
                ("storage_key", models.CharField(max_length=255, unique=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("conversation", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="workspace", to="superharry.conversation")),
                ("owner", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, to=settings.AUTH_USER_MODEL)),
            ],
        ),
        migrations.CreateModel(
            name="ConversationWorkspaceInput",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("name", models.CharField(max_length=255)),
                ("chat_input", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.CASCADE, related_name="workspace_links", to="superharry.chatinput")),
                ("workspace", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="input_links", to="superharry.conversationworkspace")),
            ],
        ),
        migrations.AddConstraint(
            model_name="conversationworkspaceinput",
            constraint=models.UniqueConstraint(fields=("workspace", "name"), name="unique_workspace_input_name"),
        ),
    ]
