from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("heritage", "0003_obligation_condition_details_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="subscription",
            name="telegram_chat_id",
            field=models.CharField(
                blank=True,
                max_length=64,
                verbose_name="Telegram chat id",
            ),
        ),
    ]
