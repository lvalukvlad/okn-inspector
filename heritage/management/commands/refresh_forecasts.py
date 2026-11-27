"""python manage.py refresh_forecasts"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.forecast import refresh_all_forecasts


class Command(BaseCommand):
    help = "Пересчитать прогноз по правилам для всех обязательств"

    def handle(self, *args, **options):
        count = refresh_all_forecasts()
        self.stdout.write(self.style.SUCCESS(f"Пересчитано: {count}"))
