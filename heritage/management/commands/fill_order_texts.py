"""Заполнить пустые номер реестра и сроки работ из текстового слоя PDF."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.order_text import fill_order_texts


class Command(BaseCommand):
    help = "Прочитать текстовый слой приказов и записать явные сроки и регистрационный номер"

    def handle(self, *args, **options):
        stats = fill_order_texts()
        self.stdout.write(
            "Текстовый слой: "
            f"просмотрено {stats['seen']}, заполнено {stats['filled']}, "
            f"без изменений {stats['unchanged']}."
        )
