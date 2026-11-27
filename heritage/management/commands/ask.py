"""python manage.py ask "Какие требования по фасаду?" """

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from heritage.services.rag import answer_question
from heritage.services.runtime import get_settings, get_vector_store
from okn_core.errors import LLMError


class Command(BaseCommand):
    help = "RAG-вопрос по проиндексированным документам"

    def add_arguments(self, parser):
        parser.add_argument("question")
        parser.add_argument("--k", type=int, default=None)
        parser.add_argument("--doc-id", default=None)
        parser.add_argument("--retrieval-only", action="store_true")

    def handle(self, *args, **options):
        question = options["question"].strip()
        if not question:
            raise CommandError("Пустой вопрос")

        if options["retrieval_only"]:
            settings = get_settings()
            chunks = get_vector_store().search(
                question,
                k=options["k"] or settings.rag_top_k,
                where={"doc_id": options["doc_id"]} if options["doc_id"] else None,
            )
            for index, chunk in enumerate(chunks, start=1):
                page = f" p.{chunk.page}" if chunk.page is not None else ""
                self.stdout.write(f"\n[{index}] {chunk.doc_id}{page}")
                self.stdout.write(chunk.text)
            return

        try:
            result = answer_question(
                question,
                k=options["k"],
                doc_id=options["doc_id"],
            )
        except (LLMError, RuntimeError) as exc:
            raise CommandError(str(exc)) from exc

        self.stdout.write("\n=== ОТВЕТ ===")
        self.stdout.write(result.answer.answer)
        if result.answer.citations:
            self.stdout.write("\n=== ИСТОЧНИКИ ===")
            for citation in result.answer.citations:
                page = f", стр. {citation.page}" if citation.page is not None else ""
                self.stdout.write(f"- {citation.doc_id}{page}: {citation.quote}")
        for warning in result.answer.warnings:
            self.stdout.write(self.style.WARNING(f"! {warning}"))
