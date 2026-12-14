from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("superharry", "0057_chatinput_conversation")]

    operations = [
        migrations.AddField(
            model_name="userprofile",
            name="interface_language",
            field=models.CharField(
                choices=(
                    ("en", "English"),
                    ("es-419", "Español (Latinoamérica)"),
                ),
                default="en",
                max_length=10,
            ),
        ),
    ]
