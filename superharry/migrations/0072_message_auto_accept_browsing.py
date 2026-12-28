from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('superharry', '0071_merge_20261217_1713'),
    ]

    operations = [
        migrations.AddField(
            model_name='message',
            name='auto_accept_browsing',
            field=models.BooleanField(default=False),
        ),
    ]
