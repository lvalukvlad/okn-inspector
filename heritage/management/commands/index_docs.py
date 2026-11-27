"""python manage.py index_docs data/ [--rebuild]"""

from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from heritage.models import Document, DocumentStatus
from heritage.services.ingestion import ingest_document
from heritage.services.runtime import get_vector_store
from okn_core.errors import DocumentReadError

from .ingest_document import make_doc_id

SUPPORTED = {".pdf", ".txt", ".md", ".docx"}


class Command(BaseCommand):
    help = "Индексация файла/директории в Chroma без extraction"

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--rebuild", action="store_true")
        parser.add_argument("--doc-id", default=None)

    def handle(self, *args, **options):
        root = Path(options["path"]).resolve()
        if not root.exists():
            raise CommandError(f"Путь не найден: {root}")
        if root.is_file():
            files = [root]
        else:
            files = sorted(
                path
                for path in root.rglob("*")
                if path.is_file() and path.suffix.lower() in SUPPORTED
            )

        if not files:
            raise CommandError("Не найдено поддерживаемых файлов")
        if options["doc_id"] and len(files) > 1:
            raise CommandError("--doc-id можно использовать только для одного файла")

        if options["rebuild"]:
            get_vector_store().reset()
            self.stdout.write("Коллекция Chroma очищена.")

        errors = 0
        base_root = root if root.is_dir() else root.parent
        for path in files:
            doc_id = options["doc_id"] or make_doc_id(path, root=base_root)
            document, _ = Document.objects.update_or_create(
                doc_id=doc_id,
                defaults={
                    "filename": path.name,
                    "source_path": str(path),
                    "status": DocumentStatus.UPLOADED,
                },
            )
            try:
                result = ingest_document(document, extract=False)
            except (DocumentReadError, RuntimeError, ValueError) as exc:
                errors += 1
                self.stderr.write(self.style.ERROR(f"{path}: {exc}"))
                continue
            self.stdout.write(f"{doc_id}: {result.chunks} чанков")

        if errors:
            raise CommandError(f"Ошибок: {errors}")
