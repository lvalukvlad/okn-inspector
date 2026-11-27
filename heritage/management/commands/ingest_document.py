"""python manage.py ingest_document path/to/file.pdf"""

from __future__ import annotations

import re
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from heritage.models import Document, DocumentStatus
from heritage.services.ingestion import ingest_document
from okn_core.errors import DocumentReadError, LLMError


def make_doc_id(path: Path, *, root: Path | None = None) -> str:
    if root is not None:
        try:
            path = path.relative_to(root)
        except ValueError:
            pass
    raw = str(path.with_suffix(""))
    safe = re.sub(r"[^0-9A-Za-zА-Яа-я._-]+", "_", raw).strip("_")
    return safe or "document"


class Command(BaseCommand):
    help = "Загрузить документ в Chroma/PostgreSQL и выполнить extraction"

    def add_arguments(self, parser):
        parser.add_argument("path", help="Путь к .pdf/.docx/.txt/.md")
        parser.add_argument("--doc-id", default=None)
        parser.add_argument("--model", default=None)
        parser.add_argument(
            "--no-extract",
            action="store_true",
            help="Только индексация, без LLM",
        )

    def handle(self, *args, **options):
        path = Path(options["path"]).resolve()
        if not path.exists():
            raise CommandError(f"Файл не найден: {path}")

        doc_id = options["doc_id"] or make_doc_id(path)
        document, created = Document.objects.update_or_create(
            doc_id=doc_id,
            defaults={
                "filename": path.name,
                "source_path": str(path),
                "status": DocumentStatus.UPLOADED,
            },
        )
        self.stdout.write(f"Документ: {doc_id} ({'создан' if created else 'обновлён'})")

        try:
            result = ingest_document(
                document,
                extract=not options["no_extract"],
                model=options["model"],
            )
        except (DocumentReadError, LLMError, RuntimeError, ValueError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write(
            self.style.SUCCESS(
                f"Готово: {result.chunks} чанков, "
                f"{result.obligations} обязательств draft"
            )
        )
