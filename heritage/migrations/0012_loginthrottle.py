from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("heritage", "0011_remove_subscription_notification"),
    ]

    operations = [
        migrations.CreateModel(
            name="LoginThrottle",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "ip",
                    models.CharField(max_length=64, unique=True, verbose_name="Адрес"),
                ),
                (
                    "failures",
                    models.PositiveSmallIntegerField(default=0, verbose_name="Ошибки подряд"),
                ),
                (
                    "locked_until",
                    models.DateTimeField(blank=True, null=True, verbose_name="Пауза до"),
                ),
            ],
            options={
                "verbose_name": "Пауза входа",
                "verbose_name_plural": "Паузы входа",
            },
        ),
    ]
