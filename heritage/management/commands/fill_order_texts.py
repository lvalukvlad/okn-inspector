"""Заполнить пустые сроки работ из текста приказа или локального распознавания скана."""

from __future__ import annotations

from django.core.management.base import BaseCommand

from heritage.services.order_text import fill_order_texts


class Command(BaseCommand):
    help = "Прочитать сроки работ действующих приказов. По умолчанию проба на 10."

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=None,
            help="Сколько действующих приказов без срока прочитать",
        )
        parser.add_argument(
            "--all",
            action="store_true",
            help="Все действующие приказы без срока, не только проба",
        )
        parser.add_argument(
            "--workers",
            type=int,
            default=4,
            help="Сколько сканов распознавать одновременно",
        )

    def handle(self, *args, **options):
        limit = (
            None
            if options["all"]
            else (options["limit"] if options["limit"] is not None else 10)
        )
        def _progress(done: int, total: int, row: dict) -> None:
            number = row.get("order_number") or "—"
            mark = "срок записан" if row.get("filled") else "не прочитан"
            self.stdout.write(f"{done}/{total} №{number}: {mark}")
            self.stdout.flush()

        stats = fill_order_texts(
            limit=limit,
            active_only=True,
            workers=options["workers"],
            progress=_progress,
        )
        for row in stats["reports"]:
            number = row["order_number"] or "без номера"
            if row["filled"]:
                self.stdout.write(
                    f"№{number}: проектные {row['project'] or '—'}"
                    f"{_date(row['project_date'])}, "
                    f"производственные {row['production'] or '—'}"
                    f"{_date(row['production_date'])} — {row['name']}"
                )
            else:
                self.stdout.write(f"№{number}: срок в скане не прочитан — {row['name']}")
        self.stdout.write(
            "Сроки: "
            f"просмотрено {stats['seen']}, заполнено {stats['filled']}, "
            f"без изменений {stats['unchanged']}, "
            f"дат по тексту {stats['dated']}, напоминаний {stats['notices']}."
        )


def _date(value) -> str:
    if value is None:
        return ""
    return f" ({value:%d.%m.%Y})"
