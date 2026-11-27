"""RAG-сервис для Django-представлений."""

from __future__ import annotations

from dataclasses import dataclass

from heritage.services.runtime import get_rag_service, get_settings, get_vector_store
from okn_core.rag import RetrievedChunk
from okn_core.schemas import RAGAnswer


@dataclass
class RAGResult:
    answer: RAGAnswer
    chunks: list[RetrievedChunk]


def answer_question(
    question: str,
    *,
    k: int | None = None,
    doc_id: str | None = None,
) -> RAGResult:
    settings = get_settings()
    chunks = get_vector_store().search(
        question,
        k=k or settings.rag_top_k,
        where={"doc_id": doc_id} if doc_id else None,
    )
    answer = get_rag_service().answer(question, chunks)
    return RAGResult(answer=answer, chunks=chunks)
