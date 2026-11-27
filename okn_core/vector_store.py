"""ChromaDB-хранилище чанков и поиск по ним."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

from .chunking import Chunk
from .embeddings import Embedder
from .rag import RetrievedChunk


class ChromaVectorStore:
    """Persistent Chroma-коллекция с косинусным расстоянием."""

    def __init__(
        self,
        path: str | Path,
        collection_name: str,
        embedder: Embedder,
        *,
        reset: bool = False,
    ) -> None:
        try:
            import chromadb
        except ImportError as exc:
            raise RuntimeError(
                "ChromaDB не установлена. Установите RAG-зависимости: "
                'pip install -e ".[rag]"'
            ) from exc

        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        self.collection_name = collection_name
        self.embedder = embedder
        self._client = chromadb.PersistentClient(path=str(self.path))

        if reset:
            try:
                self._client.delete_collection(collection_name)
            except Exception:
                pass

        self.collection = self._get_or_create_collection()

    def _get_or_create_collection(self):
        try:
            return self._client.get_or_create_collection(
                name=self.collection_name,
                configuration={"hnsw": {"space": "cosine"}},
                embedding_function=None,
            )
        except TypeError:
            # Совместимость со старыми версиями Chroma.
            return self._client.get_or_create_collection(
                name=self.collection_name,
                metadata={"hnsw:space": "cosine"},
                embedding_function=None,
            )

    def upsert_chunks(self, chunks: list[Chunk], *, replace_document: bool = True) -> int:
        """Вставить чанки. При replace_document старые чанки документа удаляются."""

        if not chunks:
            return 0

        by_doc: dict[str, list[Chunk]] = {}
        for chunk in chunks:
            by_doc.setdefault(chunk.doc_id, []).append(chunk)

        total = 0
        for doc_id, doc_chunks in by_doc.items():
            texts = [chunk.text for chunk in doc_chunks]
            embeddings = self.embedder.embed_documents(texts)
            if len(embeddings) != len(doc_chunks):
                raise RuntimeError(
                    "Количество эмбеддингов не совпало с количеством чанков: "
                    f"{len(embeddings)} != {len(doc_chunks)}"
                )

            if replace_document:
                self.delete_document(doc_id, missing_ok=True)

            batch_size = 128
            for start in range(0, len(doc_chunks), batch_size):
                batch = doc_chunks[start : start + batch_size]
                self.collection.upsert(
                    ids=[chunk.id for chunk in batch],
                    embeddings=embeddings[start : start + batch_size],
                    documents=[chunk.text for chunk in batch],
                    metadatas=[chunk.to_metadata() for chunk in batch],
                )
                total += len(batch)
        return total

    def search(
        self,
        query: str,
        *,
        k: int = 8,
        where: dict[str, Any] | None = None,
    ) -> list[RetrievedChunk]:
        if not query.strip():
            raise ValueError("Пустой поисковый запрос")
        if k < 1:
            raise ValueError("k должен быть положительным")
        if self.collection.count() == 0:
            return []

        query_embedding = self.embedder.embed_query(query)
        results = self.collection.query(
            query_embeddings=[query_embedding],
            n_results=k,
            where=where,
            include=["documents", "metadatas", "distances"],
        )

        documents = (results.get("documents") or [[]])[0]
        metadatas = (results.get("metadatas") or [[]])[0]
        distances = (results.get("distances") or [[]])[0]

        chunks: list[RetrievedChunk] = []
        for text, metadata, distance in zip(documents, metadatas, distances, strict=False):
            metadata = metadata or {}
            page = metadata.get("page")
            section = metadata.get("section")
            score = 1.0 - float(distance) if distance is not None else None
            chunks.append(
                RetrievedChunk(
                    doc_id=str(metadata.get("doc_id", "unknown")),
                    text=text or "",
                    page=int(page) if page is not None else None,
                    section=str(section) if section else None,
                    score=score,
                )
            )
        return chunks

    def list_documents(self) -> dict[str, int]:
        result = self.collection.get(include=["metadatas"])
        metadatas = result.get("metadatas") or []
        counts = Counter(
            str(metadata.get("doc_id", "unknown"))
            for metadata in metadatas
            if metadata
        )
        return dict(sorted(counts.items()))

    def delete_document(self, doc_id: str, *, missing_ok: bool = False) -> None:
        try:
            self.collection.delete(where={"doc_id": doc_id})
        except Exception:
            if not missing_ok:
                raise

    def count(self) -> int:
        return int(self.collection.count())

    def reset(self) -> None:
        self._client.delete_collection(self.collection_name)
        self.collection = self._get_or_create_collection()
