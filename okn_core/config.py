"""Настройки приложения, читаются из переменных окружения / .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent

load_dotenv(PROJECT_ROOT / ".env")


def _env(name: str, default: str | None = None) -> str | None:
    value = os.getenv(name, default)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _env_text(name: str, default: str) -> str:
    """Как _env, но сохраняет пробелы: префиксы e5 — 'query: ' и 'passage: '."""
    value = os.getenv(name)
    return default if value is None else value


def _env_bool(name: str, default: bool) -> bool:
    value = _env(name)
    if value is None:
        return default
    return value.lower() in {"1", "true", "yes", "y", "on"}


def _env_int(name: str, default: int) -> int:
    value = _env(name)
    if value is None:
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть целым числом, получено: {value!r}") from exc


def _env_float(name: str, default: float) -> float:
    value = _env(name)
    if value is None:
        return default
    try:
        return float(value)
    except ValueError as exc:
        raise ValueError(f"{name} должен быть числом, получено: {value!r}") from exc


def _env_path(name: str, default: str) -> Path:
    raw = _env(name, default) or default
    path = Path(raw)
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path


@dataclass(frozen=True)
class Settings:
    """Настройки LLM-клиента, кэша, RAG-контура и PostgreSQL."""

    provider: str = "openrouter"
    api_key: str = ""
    base_url: str = "https://openrouter.ai/api/v1"
    primary_model: str = "google/gemini-2.5-flash"
    fallback_model: str | None = "openai/gpt-4o-mini"
    llm_thinking: bool = False
    app_name: str = "OKN Inspector"
    app_url: str = "http://localhost:8000"
    request_timeout: float = 60.0
    max_retries: int = 3
    cache_enabled: bool = True
    cache_dir: Path = PROJECT_ROOT / ".cache" / "llm"
    cache_ttl_s: int = 7 * 24 * 60 * 60
    log_level: str = "INFO"

    chroma_dir: Path = PROJECT_ROOT / ".chroma"
    chroma_collection: str = "okn_chunks"
    embedding_model: str = "intfloat/multilingual-e5-large"
    embedding_cache_dir: Path = PROJECT_ROOT / ".cache" / "fastembed"
    embedding_batch_size: int = 32
    embedding_query_prefix: str = "query: "
    embedding_passage_prefix: str = "passage: "
    chunk_size: int = 1000
    chunk_overlap: int = 150
    rag_top_k: int = 8

    def __post_init__(self) -> None:
        if self.provider not in {"deepseek", "openrouter"}:
            raise ValueError(
                f"Неизвестный LLM_PROVIDER={self.provider!r}. "
                "Допустимо: deepseek, openrouter."
            )
        if self.max_retries < 0:
            raise ValueError("MAX_RETRIES не может быть отрицательным")
        if self.cache_ttl_s < 0:
            raise ValueError("CACHE_TTL_S не может быть отрицательным")
        if self.chunk_size < 200:
            raise ValueError("CHUNK_SIZE должен быть не меньше 200")
        if self.chunk_overlap < 0 or self.chunk_overlap >= self.chunk_size // 2:
            raise ValueError("CHUNK_OVERLAP должен быть в диапазоне [0, CHUNK_SIZE/2)")
        if self.embedding_batch_size < 1:
            raise ValueError("EMBEDDING_BATCH_SIZE должен быть положительным")
        if self.rag_top_k < 1:
            raise ValueError("RAG_TOP_K должен быть положительным")

    @property
    def models(self) -> list[str]:
        models: list[str] = [self.primary_model]
        if self.fallback_model and self.fallback_model != self.primary_model:
            models.append(self.fallback_model)
        return models

    @property
    def provider_label(self) -> str:
        return "DeepSeek" if self.provider == "deepseek" else "OpenRouter"

    @property
    def api_key_env(self) -> str:
        return "DEEPSEEK_API_KEY" if self.provider == "deepseek" else "OPENROUTER_API_KEY"

    @property
    def is_deepseek(self) -> bool:
        return self.provider == "deepseek"

    @classmethod
    def from_env(cls) -> Settings:
        provider = (_env("LLM_PROVIDER") or "").lower()
        deepseek_key = _env("DEEPSEEK_API_KEY") or ""
        openrouter_key = _env("OPENROUTER_API_KEY") or ""

        if provider in {"", "auto"}:
            provider = "deepseek" if deepseek_key else "openrouter"

        if provider == "deepseek":
            api_key = deepseek_key
            base_url = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
            primary_model = _env("DEEPSEEK_MODEL", "deepseek-flash") or "deepseek-flash"
            fallback_model = _env("DEEPSEEK_FALLBACK_MODEL")
            llm_thinking = _env_bool("DEEPSEEK_THINKING", False)
        elif provider == "openrouter":
            api_key = openrouter_key
            base_url = _env("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
            primary_model = (
                _env("OPENROUTER_MODEL")
                or _env("PRIMARY_MODEL", "google/gemini-2.5-flash")
                or "google/gemini-2.5-flash"
            )
            fallback_model = _env("OPENROUTER_FALLBACK_MODEL") or _env(
                "FALLBACK_MODEL", "openai/gpt-4o-mini"
            )
            llm_thinking = False
        else:
            raise ValueError(
                f"Неизвестный LLM_PROVIDER={provider!r}. Допустимо: deepseek, openrouter."
            )

        return cls(
            provider=provider,
            api_key=api_key or "",
            base_url=base_url
            or (
                "https://api.deepseek.com"
                if provider == "deepseek"
                else "https://openrouter.ai/api/v1"
            ),
            primary_model=primary_model or "deepseek-flash",
            fallback_model=fallback_model,
            llm_thinking=llm_thinking,
            app_name=_env("APP_NAME", "OKN Inspector") or "OKN Inspector",
            app_url=_env("APP_URL", "http://localhost:8000") or "http://localhost:8000",
            request_timeout=_env_float("REQUEST_TIMEOUT", 60.0),
            max_retries=_env_int("MAX_RETRIES", 3),
            cache_enabled=_env_bool("CACHE_ENABLED", True),
            cache_dir=_env_path("CACHE_DIR", ".cache/llm"),
            cache_ttl_s=_env_int("CACHE_TTL_S", 7 * 24 * 60 * 60),
            log_level=(_env("LOG_LEVEL", "INFO") or "INFO").upper(),
            chroma_dir=_env_path("CHROMA_DIR", ".chroma"),
            chroma_collection=_env("CHROMA_COLLECTION", "okn_chunks") or "okn_chunks",
            embedding_model=_env("EMBEDDING_MODEL", "intfloat/multilingual-e5-large")
            or "intfloat/multilingual-e5-large",
            embedding_cache_dir=_env_path("EMBEDDING_CACHE_DIR", ".cache/fastembed"),
            embedding_batch_size=_env_int("EMBEDDING_BATCH_SIZE", 32),
            embedding_query_prefix=_env_text("EMBEDDING_QUERY_PREFIX", "query: "),
            embedding_passage_prefix=_env_text("EMBEDDING_PASSAGE_PREFIX", "passage: "),
            chunk_size=_env_int("CHUNK_SIZE", 1000),
            chunk_overlap=_env_int("CHUNK_OVERLAP", 150),
            rag_top_k=_env_int("RAG_TOP_K", 8),
        )
