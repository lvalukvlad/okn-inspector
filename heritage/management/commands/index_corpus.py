"""Индексация документов корпуса в Chroma. Сканы распознаются Tesseract."""

from __future__ import annotations

import time

from django.core.management.base import BaseCommand, CommandError

from heritage.models import Document, DocumentStatus
from heritage.services.ingestion import ingest_document
from heritage.services.runtime import get_vector_store


class Command(BaseCommand):
    help = (
        "Проиндексировать документы в Chroma. PDF без текстового слоя "
        "распознаются OCR. Прогресс сохраняется по каждому документу."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=0,
            help="Сколько документов обработать за запуск (0 — без ограничения)",
        )
        parser.add_argument(
            "--doc-id",
            default="",
            help="Индексировать только один документ",
        )
        parser.add_argument(
            "--rebuild",
            action="store_true",
            help="Очистить коллекцию Chroma и переиндексировать всё заново",
        )
        parser.add_argument(
            "--force",
            action="store_true",
            help="Переиндексировать даже уже проиндексированные документы",
        )
        parser.add_argument(
            "--sleep",
            type=float,
            default=0,
            help="Пауза между документами, секунд",
        )

    def handle(self, *args, **options):
        try:
            store = get_vector_store()
        except Exception as exc:
            raise CommandError(
                f"Chroma/FastEmbed недоступны: {exc}. "
                'Установите зависимости: pip install ".[rag]"'
            ) from exc

        rebuild = options["rebuild"]
        force = options["force"] or rebuild
        if rebuild:
            store.reset()
            self.stdout.write("Коллекция Chroma очищена.")

        documents = Document.objects.order_by("pk")
        if options["doc_id"]:
            documents = documents.filter(doc_id=options["doc_id"])
        if not force:
            documents = documents.exclude(
                status=DocumentStatus.INDEXED,
                chunk_count__gt=0,
            )
        total = documents.count()
        self.stdout.write(f"Документов к индексации: {total}")

        limit = options["limit"]
        sleep_for = options["sleep"]
        processed = errors = chunks = 0

        for document in documents.iterator():
            if limit and processed >= limit:
                break
            self.stdout.write(f"Обрабатываю {document.doc_id}...")
            try:
                result = ingest_document(document, extract=False)
            except KeyboardInterrupt:
                self.stdout.write("Остановлено пользователем.")
                break
            except Exception as exc:
                errors += 1
                self.stderr.write(
                    self.style.ERROR(f"{document.doc_id}: {exc}")
                )
                continue
            processed += 1
            chunks += result.chunks
            self.stdout.write(
                f"{document.doc_id}: {result.chunks} чанков "
                f"({processed}/{total})"
            )
            if sleep_for:
                time.sleep(sleep_for)

        self.stdout.write(
            self.style.SUCCESS(
                f"Готово: документов {processed}, чанков {chunks}, "
                f"ошибок {errors}, в коллекции {store.count()}."
            )
        )
