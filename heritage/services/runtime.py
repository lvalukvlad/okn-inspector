"""Ленивые singleton-сервисы: не загружаем e5-large на каждый запрос."""

from __future__ import annotations

from functools import lru_cache

from okn_core.config import Settings
from okn_core.embeddings import FastEmbedder
from okn_core.llm import LLMClient
from okn_core.rag import RAGService
from okn_core.vector_store import ChromaVectorStore


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()


@lru_cache(maxsize=1)
def get_embedder() -> FastEmbedder:
    settings = get_settings()
    return FastEmbedder(
        model_name=settings.embedding_model,
        cache_dir=settings.embedding_cache_dir,
        query_prefix=settings.embedding_query_prefix,
        passage_prefix=settings.embedding_passage_prefix,
        batch_size=settings.embedding_batch_size,
    )


@lru_cache(maxsize=1)
def get_vector_store() -> ChromaVectorStore:
    settings = get_settings()
    return ChromaVectorStore(
        path=settings.chroma_dir,
        collection_name=settings.chroma_collection,
        embedder=get_embedder(),
    )


@lru_cache(maxsize=1)
def get_llm_client() -> LLMClient:
    return LLMClient(get_settings())


@lru_cache(maxsize=1)
def get_rag_service() -> RAGService:
    return RAGService(get_llm_client())


def reset_runtime_cache() -> None:
    """Сбросить singleton'ы (тесты, смена настроек)."""

    get_rag_service.cache_clear()
    get_llm_client.cache_clear()
    get_vector_store.cache_clear()
    get_embedder.cache_clear()
    get_settings.cache_clear()
