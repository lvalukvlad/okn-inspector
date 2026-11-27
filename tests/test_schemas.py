from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from okn_core.schemas import Citation, ExtractedObligation, ExtractionResult, RAGAnswer


def test_extracted_obligation_parses_russian_date() -> None:
    item = ExtractedObligation(
        object_name="Церковь Спаса",
        requirement_type="реставрация",
        deadline="31.12.2026",
        deadline_raw="до 31 декабря 2026 г.",
        confidence=0.9,
    )
    assert item.deadline == date(2026, 12, 31)


def test_extracted_obligation_empty_values_to_none() -> None:
    item = ExtractedObligation(
        object_name="",
        requirement_type="не указано",
        deadline="",
        confidence=None,
    )
    assert item.object_name is None
    assert item.requirement_type is None
    assert item.deadline is None
    assert item.confidence == 0.5


def test_no_need_phrase_is_not_a_date() -> None:
    item = ExtractedObligation(
        project_works_raw="Отсутствует необходимость",
        project_works_date="Отсутствует необходимость",
        production_works_raw="до 01.06.2028",
        production_works_date="01.06.2028",
    )
    assert item.project_works_date is None
    assert item.project_works_raw == "Отсутствует необходимость"
    assert item.production_works_date == date(2028, 6, 1)


def test_extracted_obligation_bad_date() -> None:
    with pytest.raises(ValidationError):
        ExtractedObligation(deadline="в течение трёх лет")


def test_extraction_result_defaults() -> None:
    result = ExtractionResult.model_validate({"objects": [{"object_name": "X"}]})
    assert result.document_type == "иное"
    assert len(result.objects) == 1
    assert result.warnings == []


def test_citation_page_from_string() -> None:
    citation = Citation(doc_id="doc-1", page="стр. 12", quote="цитата")
    assert citation.page == 12


def test_rag_answer_requires_quote() -> None:
    with pytest.raises(ValidationError):
        Citation(doc_id="doc-1", page=1, quote="")
    answer = RAGAnswer(found=True, answer="Ответ")
    assert answer.citations == []
