"""Эмбеддинги для RAG.

FastEmbed (ONNX) выбран вместо sentence-transformers/torch: на машине без GPU
это заметно легче по диску и памяти. Модель и префиксы настраиваются через .env.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol


class Embedder(Protocol):
    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        ...

    def embed_query(self, text: str) -> list[float]:
        ...


class FastEmbedder:
    """Обёртка над fastembed.TextEmbedding с query/passage префиксами."""

    def __init__(
        self,
        model_name: str = "intfloat/multilingual-e5-large",
        *,
        cache_dir: str | Path | None = None,
        query_prefix: str = "query: ",
        passage_prefix: str = "passage: ",
        batch_size: int = 32,
        threads: int | None = None,
    ) -> None:
        try:
            from fastembed import TextEmbedding
        except ImportError as exc:
            raise RuntimeError(
                "FastEmbed не установлен. Установите RAG-зависимости: "
                'pip install -e ".[rag]"'
            ) from exc

        if cache_dir is not None:
            Path(cache_dir).mkdir(parents=True, exist_ok=True)

        kwargs: dict[str, object] = {}
        if cache_dir is not None:
            kwargs["cache_dir"] = str(cache_dir)
        if threads is not None:
            kwargs["threads"] = threads

        self.model_name = model_name
        self.query_prefix = query_prefix
        self.passage_prefix = passage_prefix
        self.batch_size = batch_size
        self._model = TextEmbedding(model_name=model_name, **kwargs)

    def embed_documents(self, texts: Sequence[str]) -> list[list[float]]:
        if not texts:
            return []
        prepared = [f"{self.passage_prefix}{text}" for text in texts]
        vectors = self._model.embed(prepared, batch_size=self.batch_size)
        return [vector.tolist() for vector in vectors]

    def embed_query(self, text: str) -> list[float]:
        prepared = f"{self.query_prefix}{text}"
        vectors = self._model.embed([prepared], batch_size=1)
        try:
            return next(iter(vectors)).tolist()
        except StopIteration as exc:  # pragma: no cover - защита от пустого вывода
            raise RuntimeError("FastEmbed не вернул вектор запроса") from exc
