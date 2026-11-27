from __future__ import annotations

from typing import Any

from okn_core.extraction import ExtractionService
from okn_core.rag import RAGService, RetrievedChunk
from okn_core.schemas import Citation, ExtractionResult, RAGAnswer


class FakeLLM:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def chat_json(self, messages, schema, **kwargs):
        self.calls.append({"messages": messages, "schema": schema, **kwargs})
        return self.response


def test_rag_formats_context_and_filters_invalid_citations() -> None:
    llm = FakeLLM(
        RAGAnswer(
            found=True,
            answer="Нужно отреставрировать фасад.",
            citations=[
                Citation(doc_id="doc-1", page=3, quote="реставрация фасада"),
                Citation(doc_id="unknown", page=1, quote="выдумка"),
                Citation(doc_id="doc-1", page=99, quote="неверная страница"),
            ],
        )
    )
    service = RAGService(llm)  # type: ignore[arg-type]

    answer = service.answer(
        "Что нужно сделать с фасадом?",
        [
            RetrievedChunk(
                doc_id="doc-1",
                page=3,
                section="Требования",
                text="Провести реставрацию фасада до 31.12.2026.",
            )
        ],
    )

    assert answer.found is True
    assert [c.doc_id for c in answer.citations] == ["doc-1", "doc-1"]
    assert answer.citations[1].page is None
    prompt = llm.calls[0]["messages"][1]["content"]
    assert "doc_id=doc-1" in prompt
    assert "page=3" in prompt
    assert "реставрацию фасада" in prompt


def test_rag_empty_context_skips_llm() -> None:
    llm = FakeLLM(RAGAnswer(found=True, answer="не должно использоваться"))
    service = RAGService(llm)  # type: ignore[arg-type]

    answer = service.answer("Что там?", [])

    assert answer.found is False
    assert answer.citations == []
    assert llm.calls == []


def test_rag_flags_answer_without_citations() -> None:
    llm = FakeLLM(RAGAnswer(found=True, answer="Ответ без ссылок", citations=[]))
    service = RAGService(llm)  # type: ignore[arg-type]

    answer = service.answer(
        "Вопрос",
        [RetrievedChunk(doc_id="doc-1", text="Текст")],
    )

    assert answer.warnings
    assert "ручной проверки" in answer.warnings[0]


def test_extraction_warns_about_truncation() -> None:
    llm = FakeLLM(ExtractionResult(document_type="охранное_обязательство", objects=[]))
    service = ExtractionService(llm, max_document_chars=2000)  # type: ignore[arg-type]

    result = service.extract("а" * 5000, document_id="doc-42")

    assert result.warnings
    prompt = llm.calls[0]["messages"][1]["content"]
    assert "doc-42" in prompt
    assert "фрагмент документа пропущен" in prompt
