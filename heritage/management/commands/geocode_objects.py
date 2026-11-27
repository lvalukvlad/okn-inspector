"""Поставить на карту объекты, у которых адрес уже есть в базе."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.geocode import geocode_objects


class Command(BaseCommand):
    help = "Найти дом или улицу по адресу из базы. Центр населённого пункта не записывается"

    def handle(self, *args, **options):
        stats = geocode_objects()
        self.stdout.write(
            "Геокодер: "
            f"просмотрено {stats['seen']}, пропущено {stats['skipped']}, "
            f"дом {stats['house']}, улица {stats['street']}, "
            f"без точки {stats['missed']}, ошибок {stats['errors']}."
        )
