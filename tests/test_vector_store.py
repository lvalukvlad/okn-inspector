from __future__ import annotations

import pytest

pytest.importorskip("chromadb")

from okn_core.chunking import Chunk  # noqa: E402
from okn_core.vector_store import ChromaVectorStore  # noqa: E402


class FakeEmbedder:
    """Трёхмерные векторы по ключевым словам, без скачивания модели."""

    def embed_documents(self, texts):
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        return self._vector(text)

    @staticmethod
    def _vector(text: str) -> list[float]:
        text = text.lower()
        return [
            1.0 if "фасад" in text else 0.0,
            1.0 if "кровл" in text else 0.0,
            0.1,
        ]


def make_chunk(text: str, index: int = 0, page: int | None = 1) -> Chunk:
    return Chunk(
        doc_id="doc-1",
        text=text,
        page=page,
        section="Требования",
        chunk_index=index,
        source_path="data/doc-1.pdf",
    )


def test_upsert_search_and_reindex(tmp_path) -> None:
    store = ChromaVectorStore(tmp_path / "chroma", "test", FakeEmbedder())
    chunks = [
        make_chunk("Провести реставрацию фасада до 31.12.2026.", 0),
        make_chunk("Отремонтировать кровлю до 30.06.2027.", 1),
    ]

    assert store.upsert_chunks(chunks) == 2
    assert store.count() == 2
    assert store.list_documents() == {"doc-1": 2}

    results = store.search("Что с фасадом?", k=1)
    assert len(results) == 1
    assert results[0].doc_id == "doc-1"
    assert results[0].page == 1
    assert results[0].section == "Требования"
    assert "фасада" in results[0].text

    # Переиндексация того же doc_id не должна плодить дубли.
    replacement = [make_chunk("Провести реставрацию кровли.", 0, page=2)]
    assert store.upsert_chunks(replacement) == 1
    assert store.count() == 1
    assert store.list_documents() == {"doc-1": 1}
    assert "кровли" in store.search("кровля", k=1)[0].text


def test_search_empty_collection(tmp_path) -> None:
    store = ChromaVectorStore(tmp_path / "chroma", "test", FakeEmbedder())
    assert store.search("фасад", k=5) == []


def test_delete_document(tmp_path) -> None:
    store = ChromaVectorStore(tmp_path / "chroma", "test", FakeEmbedder())
    store.upsert_chunks([make_chunk("фасад", 0)])
    assert store.count() == 1
    store.delete_document("doc-1")
    assert store.count() == 0


def test_search_with_doc_filter(tmp_path) -> None:
    store = ChromaVectorStore(tmp_path / "chroma", "test", FakeEmbedder())
    store.upsert_chunks(
        [
            Chunk(doc_id="doc-1", text="фасад", chunk_index=0),
            Chunk(doc_id="doc-2", text="фасад", chunk_index=0),
        ]
    )
    results = store.search("фасад", k=5, where={"doc_id": "doc-2"})
    assert [chunk.doc_id for chunk in results] == ["doc-2"]
