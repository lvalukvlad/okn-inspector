"""Импорт приказов ИГОКН с 2016 года и местных сканов из манифеста корпуса."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from heritage.services.orders import DEFAULT_MANIFEST, import_manifest


class Command(BaseCommand):
    help = "Импортировать приказы сайта ИГОКН с 2016 года и местные сканы"

    def add_arguments(self, parser):
        parser.add_argument("--manifest", default=str(DEFAULT_MANIFEST))
        parser.add_argument("--from-date", default="2016-01-01")

    def handle(self, *args, **options):
        try:
            start = datetime.strptime(options["from_date"], "%Y-%m-%d").date()
        except ValueError as exc:
            raise CommandError("Дата должна быть в формате YYYY-MM-DD") from exc
        path = Path(options["manifest"])
        if not path.exists():
            raise CommandError(f"Манифест не найден: {path}")
        stats = import_manifest(path, from_date=start)
        self.stdout.write(
            "Импорт приказов: "
            f"в выборке {stats['rows']}, создано {stats['created']}, "
            f"обновлено {stats['updated']}, пропущено {stats['skipped']}, "
            f"срок истёк {stats['expired']}, заменены {stats['superseded']}."
        )
