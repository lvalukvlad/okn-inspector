"""python manage.py send_reminders"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.notifications import send_due_reminders


class Command(BaseCommand):
    help = "Отправить напоминания по порогам 30, 7, 0 дней и просрочке"

    def handle(self, *args, **options):
        result = send_due_reminders()
        self.stdout.write(
            self.style.SUCCESS(
                "Напоминания: "
                f"создано {result.created}, "
                f"в Telegram {result.sent}, "
                f"только журнал {result.logged}, "
                f"ошибок {result.failed}."
            )
        )
