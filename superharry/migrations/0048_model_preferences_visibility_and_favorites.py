from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


def seed_visibility(apps, schema_editor):
    from django.conf import settings as django_settings
    ModelVisibility = apps.get_model("superharry", "ModelVisibility")
    # Seed the configured default routes. Other discovered routes use the same enabled safe default.
    ids = {value for value in (django_settings.CHAT_MODEL, django_settings.AUTO_CHAT_MODEL) if value}
    ModelVisibility.objects.using(schema_editor.connection.alias).bulk_create(
        [ModelVisibility(model_id=value, enabled=True) for value in ids], ignore_conflicts=True
    )


class Migration(migrations.Migration):
    dependencies = [("superharry", "0047_alter_conversation_memory_enabled")]
    operations = [
        migrations.AddField(model_name="userprofile", name="preferred_model", field=models.CharField(default="auto", max_length=255)),

        migrations.CreateModel(name="ModelVisibility", fields=[("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("model_id", models.CharField(max_length=255, unique=True)), ("enabled", models.BooleanField(default=True))], options={"ordering": ("model_id",)}),
        migrations.CreateModel(name="ModelFavorite", fields=[("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")), ("model_id", models.CharField(max_length=255)), ("user", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="model_favorites", to=settings.AUTH_USER_MODEL))], options={"constraints": [models.UniqueConstraint(fields=("user", "model_id"), name="unique_user_model_favorite")]}),
        migrations.RunPython(seed_visibility, migrations.RunPython.noop),
    ]
