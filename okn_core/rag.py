"""RAG-ответы по фрагментам документов с проверкой цитат."""

from __future__ import annotations

from dataclasses import dataclass

from .llm import LLMClient
from .prompts import render_prompt, schema_json
from .schemas import Citation, RAGAnswer


@dataclass(frozen=True)
class RetrievedChunk:
    """Фрагмент, который вернул retriever (Chroma/BM25/что угодно)."""

    doc_id: str
    text: str
    page: int | None = None
    section: str | None = None
    score: float | None = None


class RAGService:
    """Формирует контекст и просит LLM ответить строго по нему."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        max_context_chars: int = 14_000,
        max_chunks: int = 12,
    ) -> None:
        self.llm = llm
        self.max_context_chars = max(2_000, max_context_chars)
        self.max_chunks = max(1, max_chunks)

    def answer(
        self,
        question: str,
        chunks: list[RetrievedChunk],
        *,
        model: str | None = None,
    ) -> RAGAnswer:
        question = question.strip()
        if not question:
            raise ValueError("Пустой вопрос")

        selected = self._select_chunks(chunks)
        if not selected:
            return RAGAnswer(
                found=False,
                answer="В загруженных документах нет фрагментов для ответа.",
                citations=[],
                warnings=["Контекст пуст: retriever не вернул ни одного фрагмента."],
            )

        context = self._format_context(selected)
        messages = [
            {
                "role": "system",
                "content": render_prompt(
                    "rag_system",
                    schema=schema_json(RAGAnswer),
                ),
            },
            {
                "role": "user",
                "content": render_prompt(
                    "rag_user",
                    question=question,
                    context=context,
                ),
            },
        ]

        answer = self.llm.chat_json(
            messages,
            RAGAnswer,
            model=model,
            temperature=0.1,
            max_tokens=2_000,
            cache=True,
        )
        return self._validate_citations(answer, selected)

    def _select_chunks(self, chunks: list[RetrievedChunk]) -> list[RetrievedChunk]:
        items = [chunk for chunk in chunks if chunk.text and chunk.text.strip()]
        if not items:
            return []

        # Если retriever дал score — берём лучшие. Если нет — сохраняем порядок.
        if all(chunk.score is not None for chunk in items):
            items = sorted(items, key=lambda chunk: chunk.score or 0.0, reverse=True)

        selected: list[RetrievedChunk] = []
        total_chars = 0
        for chunk in items:
            if len(selected) >= self.max_chunks:
                break
            chunk_len = len(chunk.text)
            if selected and total_chars + chunk_len > self.max_context_chars:
                break
            selected.append(chunk)
            total_chars += chunk_len
        return selected

    @staticmethod
    def _format_context(chunks: list[RetrievedChunk]) -> str:
        parts: list[str] = []
        for index, chunk in enumerate(chunks, start=1):
            meta = f"[{index}] doc_id={chunk.doc_id}"
            if chunk.page is not None:
                meta += f"; page={chunk.page}"
            if chunk.section:
                meta += f"; section={chunk.section}"
            parts.append(f"{meta}\n{chunk.text.strip()}")
        return "\n\n---\n\n".join(parts)

    @staticmethod
    def _validate_citations(
        answer: RAGAnswer,
        chunks: list[RetrievedChunk],
    ) -> RAGAnswer:
        valid_docs = {chunk.doc_id for chunk in chunks}
        valid_pages = {(chunk.doc_id, chunk.page) for chunk in chunks}

        cleaned: list[Citation] = []
        seen: set[tuple[str, int | None, str]] = set()
        for citation in answer.citations:
            if citation.doc_id not in valid_docs:
                continue

            page = citation.page
            if page is not None and (citation.doc_id, page) not in valid_pages:
                page = None

            key = (citation.doc_id, page, citation.quote)
            if key in seen:
                continue
            seen.add(key)
            cleaned.append(citation.model_copy(update={"page": page}))

        warnings = list(answer.warnings)
        if answer.found and not cleaned:
            warnings.append("В ответе нет проверяемых цитат — ответ требует ручной проверки.")

        return answer.model_copy(update={"citations": cleaned, "warnings": warnings})
