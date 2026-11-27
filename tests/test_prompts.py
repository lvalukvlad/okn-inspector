from __future__ import annotations

from okn_core.prompts import load_prompt, render_prompt, schema_json
from okn_core.schemas import ExtractionResult


def test_render_prompt_replaces_placeholders() -> None:
    text = render_prompt(
        "extraction_user",
        document_id="doc-1",
        document_text="Текст с {фигурными} скобками",
    )
    assert "<<DOCUMENT_ID>>" not in text
    assert "<<DOCUMENT_TEXT>>" not in text
    assert "doc-1" in text
    assert "{фигурными}" in text


def test_schema_json_contains_objects() -> None:
    payload = schema_json(ExtractionResult)
    assert '"objects"' in payload
    assert '"requirement_type"' in payload


def test_prompts_exist() -> None:
    for name in (
        "extraction_system",
        "extraction_user",
        "rag_system",
        "rag_user",
    ):
        assert load_prompt(name).strip()
