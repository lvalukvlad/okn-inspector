"""python manage.py generate_summary [--status in_progress|completed|all]"""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand

from heritage.models import ObligationStatus
from heritage.services.summaries import generate_summary


class Command(BaseCommand):
    help = "Сформировать Markdown-сводку из PostgreSQL"

    def add_arguments(self, parser):
        parser.add_argument("--status", default=ObligationStatus.IN_PROGRESS)
        parser.add_argument("--output", default=None)

    def handle(self, *args, **options):
        status = options["status"]
        if status == "all":
            status = None
        summary = generate_summary(status=status)
        if options["output"]:
            output = Path(options["output"])
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(summary.content_md, encoding="utf-8")
            self.stdout.write(self.style.SUCCESS(f"Сохранено: {output}"))
        else:
            self.stdout.write(summary.content_md)
