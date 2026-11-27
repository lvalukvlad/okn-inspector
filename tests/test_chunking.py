from __future__ import annotations

from okn_core.chunking import chunk_document, split_pages


def test_split_pages_with_markers() -> None:
    text = """===== СТРАНИЦА 1 =====
Первый абзац.

===== СТРАНИЦА 2 =====
Второй абзац.
"""
    pages = split_pages(text)
    assert [page.number for page in pages] == [1, 2]
    assert "Первый" in pages[0].text
    assert "Второй" in pages[1].text


def test_split_pages_without_markers() -> None:
    pages = split_pages("Просто текст")
    assert len(pages) == 1
    assert pages[0].number is None
    assert pages[0].text == "Просто текст"


def test_chunk_document_keeps_page_and_clause() -> None:
    text = """===== СТРАНИЦА 3 =====
ТРЕБОВАНИЯ

1. Провести реставрацию фасада в срок до 31.12.2026.

2. Разработать проектную документацию в течение 12 месяцев.
"""
    chunks = chunk_document("doc-1", text, max_chars=1000, overlap=0)
    assert chunks
    assert all(chunk.page == 3 for chunk in chunks)
    assert all(chunk.section == "ТРЕБОВАНИЯ" for chunk in chunks)
    combined = "\n".join(chunk.text for chunk in chunks)
    assert "реставрацию фасада" in combined
    assert "проектную документацию" in combined


def test_numbered_clauses_are_separate_chunks() -> None:
    text = """1. Провести реставрацию фасада.

2. Отремонтировать кровлю.

3. Установить информационную надпись.
"""
    chunks = chunk_document("doc-clauses", text, max_chars=1000, overlap=0)
    assert len(chunks) == 3
    assert "фасада" in chunks[0].text
    assert "кровлю" in chunks[1].text
    assert "надпись" in chunks[2].text


def test_chunk_document_splits_long_text() -> None:
    text = "1. " + "Очень длинное предложение. " * 100
    chunks = chunk_document("doc-long", text, max_chars=300, overlap=50)
    assert len(chunks) > 1
    assert all(len(chunk.text) <= 350 for chunk in chunks)
    assert all(chunk.chunk_index == index for index, chunk in enumerate(chunks))


def test_chunk_document_empty() -> None:
    assert chunk_document("doc", "   ") == []


def test_chunk_document_requires_doc_id() -> None:
    try:
        chunk_document("", "текст")
    except ValueError as exc:
        assert "doc_id" in str(exc)
    else:
        raise AssertionError("Ожидался ValueError")
