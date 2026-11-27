"""Посчитать векторы объектов локальной моделью и сложить их в кэш."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.object_search import build_index
from heritage.services.runtime import get_embedder


class Command(BaseCommand):
    help = "Индекс названий и адресов для локального поиска по смыслу"

    def handle(self, *args, **options):
        count = build_index(get_embedder())
        self.stdout.write(f"Локальный индекс: {count} объектов.")
