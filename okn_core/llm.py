"""Клиент LLM (DeepSeek/OpenRouter) с retry, fallback, кэшем и JSON-валидацией.

Почему свой слой поверх OpenAI SDK:
- Провайдер отвечает 402/404/429/5xx, и это нужно переживать предсказуемо;
- ответы модели нужно валидировать Pydantic-схемой, а не парсить «на глаз»;
- повторные прогоны extraction/RAG не должны стоить денег.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any, TypeVar

import openai
from openai import OpenAI
from pydantic import BaseModel, ValidationError

from .config import Settings
from .errors import (
    LLMAuthError,
    LLMBadRequest,
    LLMConfigurationError,
    LLMCreditError,
    LLMError,
    LLMJSONError,
    LLMModelNotFound,
    LLMRequestError,
)
from .json_utils import JSONParseError, parse_json_object

logger = logging.getLogger("okn.llm")

T = TypeVar("T", bound=BaseModel)

_RETRYABLE_STATUS = {408, 409, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class LLMResult:
    text: str
    model: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_s: float = 0.0
    cached: bool = False
    finish_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> LLMResult:
        return cls(
            text=str(data.get("text", "")),
            model=str(data.get("model", "")),
            prompt_tokens=int(data.get("prompt_tokens", 0) or 0),
            completion_tokens=int(data.get("completion_tokens", 0) or 0),
            total_tokens=int(data.get("total_tokens", 0) or 0),
            latency_s=float(data.get("latency_s", 0.0) or 0.0),
            cached=bool(data.get("cached", False)),
            finish_reason=data.get("finish_reason"),
        )


class _JSONModeUnsupported(Exception):
    """Модель не поддерживает response_format={"type": "json_object"}."""


class LLMClient:
    """Единая точка вызова LLM для extraction, RAG и сводок."""

    def __init__(self, settings: Settings | None = None, client: OpenAI | None = None) -> None:
        self.settings = settings or Settings.from_env()
        logging.basicConfig(
            level=getattr(logging, self.settings.log_level, logging.INFO),
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )

        if not self.settings.api_key:
            raise LLMConfigurationError(
                f"Пустой {self.settings.api_key_env}. "
                f"Укажите ключ для провайдера {self.settings.provider_label} в .env."
            )

        headers = {}
        if self.settings.provider == "openrouter":
            headers = {
                "HTTP-Referer": self.settings.app_url,
                "X-Title": self.settings.app_name,
            }

        self._client = client or OpenAI(
            base_url=self.settings.base_url,
            api_key=self.settings.api_key,
            timeout=self.settings.request_timeout,
            max_retries=0,  # retry контролируем сами
            default_headers=headers,
        )

        if self.settings.cache_enabled:
            self.settings.cache_dir.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------
    # Публичный API
    # ------------------------------------------------------------------

    def chat(
        self,
        messages: Sequence[Mapping[str, str]],
        *,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
        json_mode: bool = False,
        cache: bool = True,
        cache_ttl_s: int | None = None,
        allow_fallback: bool = True,
        cache_validator: Callable[[LLMResult], bool] | None = None,
    ) -> LLMResult:
        """Вызвать модель с retry и fallback. Вернуть текст и метрики.

        cache_validator позволяет не кэшировать заведомо плохой ответ,
        например пустой JSON от DeepSeek.
        """

        normalized = self._normalize_messages(messages)
        models = self._model_candidates(model, allow_fallback=allow_fallback)
        last_error: Exception | None = None

        for index, candidate in enumerate(models):
            if index > 0:
                logger.warning(
                    "Переключаюсь на резервную модель %s после ошибки: %s",
                    candidate,
                    last_error,
                )
            try:
                return self._chat_with_model(
                    normalized,
                    model=candidate,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                    cache=cache,
                    cache_ttl_s=cache_ttl_s,
                    cache_validator=cache_validator,
                )
            except (LLMModelNotFound, LLMRequestError) as exc:
                last_error = exc
                if index == len(models) - 1:
                    raise
            except LLMError:
                # 400/401/402 — это не повод менять модель, это повод чинить причину.
                raise

        raise LLMRequestError(f"Все модели завершились ошибкой: {last_error}")

    def chat_json(
        self,
        messages: Sequence[Mapping[str, str]],
        schema: type[T],
        *,
        model: str | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
        cache: bool = True,
        repair_attempts: int = 1,
    ) -> T:
        """Вызвать модель и вернуть валидированный Pydantic-объект.

        Если модель вернула битый JSON или не прошла схему, делаем одну
        попытку «починить» ответ, передав модели ошибку валидации.
        """

        validator = lambda item: bool(item.text.strip())  # noqa: E731
        result = self.chat(
            messages,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
            cache=cache,
            cache_validator=validator,
        )

        if not result.text.strip():
            # DeepSeek JSON mode иногда возвращает пустую строку при finish_reason=stop.
            logger.warning(
                "%s вернул пустой JSON, повторяю запрос без кэша",
                self.settings.provider_label,
            )
            result = self.chat(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=True,
                cache=False,
            )
            if not result.text.strip():
                raise LLMJSONError(
                    f"{self.settings.provider_label} вернул пустой JSON после повтора. "
                    "Проверьте промпт и max_tokens.",
                    raw_text="",
                )

        try:
            return schema.model_validate(parse_json_object(result.text))
        except (JSONParseError, ValidationError) as exc:
            if repair_attempts <= 0:
                raise LLMJSONError(
                    f"Модель вернула невалидный JSON по схеме {schema.__name__}: {exc}",
                    raw_text=result.text,
                ) from exc

            logger.warning("Невалидный JSON от %s, пробую исправить: %s", result.model, exc)
            schema_text = json.dumps(
                schema.model_json_schema(),
                ensure_ascii=False,
                indent=2,
            )
            repair_messages = [
                {
                    "role": "system",
                    "content": (
                        "Ты исправляешь ответ модели до валидного JSON. "
                        "Верни только JSON-объект, без markdown и комментариев. "
                        "Не добавляй новые факты, только приведи ответ к схеме."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Схема:\n{schema_text}\n\n"
                        f"Ошибка валидации:\n{exc}\n\n"
                        f"Исходный ответ:\n{result.text}\n\n"
                        "Верни исправленный JSON."
                    ),
                },
            ]
            repaired = self.chat(
                repair_messages,
                model=result.model,
                temperature=0.0,
                max_tokens=max_tokens or 4000,
                json_mode=True,
                cache=False,
            )
            try:
                return schema.model_validate(parse_json_object(repaired.text))
            except (JSONParseError, ValidationError) as repair_exc:
                raise LLMJSONError(
                    f"Не удалось исправить JSON по схеме {schema.__name__}: {repair_exc}",
                    raw_text=repaired.text,
                ) from repair_exc

    def clear_cache(self) -> int:
        """Удалить все файлы кэша. Вернуть количество удалённых файлов."""

        if not self.settings.cache_dir.exists():
            return 0
        count = 0
        for path in self.settings.cache_dir.glob("*.json"):
            try:
                path.unlink()
                count += 1
            except OSError:
                logger.warning("Не удалось удалить файл кэша %s", path)
        return count

    # ------------------------------------------------------------------
    # Внутренняя кухня
    # ------------------------------------------------------------------

    def _model_candidates(self, model: str | None, *, allow_fallback: bool) -> list[str]:
        if model:
            models = [model]
            if allow_fallback and self.settings.fallback_model:
                models.append(self.settings.fallback_model)
        else:
            models = list(self.settings.models)
        return list(dict.fromkeys(m for m in models if m))

    def _normalize_messages(
        self, messages: Sequence[Mapping[str, str]]
    ) -> list[dict[str, str]]:
        if not messages:
            raise LLMConfigurationError("Пустой список messages")

        normalized: list[dict[str, str]] = []
        for message in messages:
            role = str(message.get("role", "")).strip()
            content = message.get("content")
            if role not in {"system", "user", "assistant", "tool"}:
                raise LLMConfigurationError(f"Недопустимая роль сообщения: {role!r}")
            if not isinstance(content, str):
                raise LLMConfigurationError("Содержимое сообщения должно быть строкой")
            normalized.append({"role": role, "content": content})
        return normalized

    def _chat_with_model(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float,
        max_tokens: int | None,
        json_mode: bool,
        cache: bool,
        cache_ttl_s: int | None,
        cache_validator: Callable[[LLMResult], bool] | None = None,
    ) -> LLMResult:
        cache_key = self._cache_key(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=json_mode,
        )

        if cache and self.settings.cache_enabled:
            cached = self._read_cache(cache_key, cache_ttl_s)
            if cached is not None:
                if cache_validator is None or cache_validator(cached):
                    logger.info("Кэш: model=%s tokens=%s", cached.model, cached.total_tokens)
                    return replace(cached, cached=True)
                logger.warning("В кэше невалидный ответ, запрашиваю модель заново")

        try:
            result = self._call_with_retries(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
            )
        except _JSONModeUnsupported:
            logger.warning(
                "Модель %s не поддерживает JSON mode, повторяю без response_format", model
            )
            result = self._call_with_retries(
                messages,
                model=model,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=False,
            )

        if cache and self.settings.cache_enabled:
            if cache_validator is None or cache_validator(result):
                self._write_cache(cache_key, result)
            else:
                logger.warning("Ответ не прошёл cache_validator, не кэширую")

        return result

    def _call_with_retries(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float,
        max_tokens: int | None,
        json_mode: bool,
    ) -> LLMResult:
        max_attempts = self.settings.max_retries + 1
        provider = self.settings.provider_label

        for attempt in range(max_attempts):
            try:
                return self._call_once(
                    messages,
                    model=model,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    json_mode=json_mode,
                )
            except openai.BadRequestError as exc:
                message = str(exc)
                if json_mode and _looks_like_json_mode_error(message):
                    raise _JSONModeUnsupported(message) from exc
                raise LLMBadRequest(
                    f"{provider} отклонил запрос (400): {message}"
                ) from exc
            except openai.AuthenticationError as exc:
                raise LLMAuthError(
                    f"{provider} не принял API-ключ (401). "
                    f"Проверьте {self.settings.api_key_env}."
                ) from exc
            except openai.PermissionDeniedError as exc:
                raise LLMAuthError(
                    f"{provider} запретил доступ (403): {exc}"
                ) from exc
            except openai.NotFoundError as exc:
                raise LLMModelNotFound(
                    f"Модель {model!r} не найдена (404). Проверьте ID модели для {provider}."
                ) from exc
            except openai.RateLimitError as exc:
                if attempt >= max_attempts - 1:
                    raise LLMRequestError(
                        f"{provider}: лимит запросов исчерпан после {max_attempts} попыток: {exc}"
                    ) from exc
                delay = _retry_delay(exc, attempt)
                logger.warning(
                    "429 rate limit, модель=%s, попытка %s/%s, пауза %.1f c",
                    model,
                    attempt + 1,
                    max_attempts,
                    delay,
                )
                time.sleep(delay)
            except openai.APIStatusError as exc:
                status = exc.status_code
                if status == 402:
                    raise LLMCreditError(
                        f"{provider} вернул 402: закончились кредиты/баланс. "
                        "Пополните баланс в кабинете провайдера."
                    ) from exc
                if status in _RETRYABLE_STATUS and attempt < max_attempts - 1:
                    delay = _retry_delay(exc, attempt)
                    logger.warning(
                        "HTTP %s, модель=%s, попытка %s/%s, пауза %.1f c",
                        status,
                        model,
                        attempt + 1,
                        max_attempts,
                        delay,
                    )
                    time.sleep(delay)
                    continue
                raise LLMRequestError(
                    f"{provider} вернул HTTP {status} для модели {model}: {exc}"
                ) from exc
            except (openai.APIConnectionError, openai.APITimeoutError) as exc:
                if attempt >= max_attempts - 1:
                    raise LLMRequestError(
                        f"Не удалось подключиться к {provider} после {max_attempts} попыток: {exc}"
                    ) from exc
                delay = _retry_delay(exc, attempt)
                logger.warning(
                    "Сетевая ошибка, модель=%s, попытка %s/%s, пауза %.1f c",
                    model,
                    attempt + 1,
                    max_attempts,
                    delay,
                )
                time.sleep(delay)
            except openai.APIError as exc:
                raise LLMRequestError(f"Ошибка {provider}: {exc}") from exc

        raise LLMRequestError(f"Не удалось выполнить запрос к модели {model}")

    def _call_once(
        self,
        messages: list[dict[str, str]],
        *,
        model: str,
        temperature: float,
        max_tokens: int | None,
        json_mode: bool,
    ) -> LLMResult:
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            kwargs["max_tokens"] = max_tokens
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if self.settings.provider == "deepseek" and not self.settings.llm_thinking:
            kwargs["extra_body"] = {"thinking": {"type": "disabled"}}

        started = time.perf_counter()
        response = self._client.chat.completions.create(**kwargs)
        latency = time.perf_counter() - started

        if not getattr(response, "choices", None):
            raise LLMRequestError(
                f"{self.settings.provider_label} вернул пустой choices"
            )

        choice = response.choices[0]
        text = choice.message.content or ""
        usage = getattr(response, "usage", None)

        prompt_tokens = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion_tokens = int(getattr(usage, "completion_tokens", 0) or 0)
        total_tokens = int(getattr(usage, "total_tokens", 0) or 0)
        actual_model = getattr(response, "model", None) or model

        logger.info(
            "LLM: model=%s latency=%.2fs tokens=%s/%s",
            actual_model,
            latency,
            prompt_tokens,
            completion_tokens,
        )

        return LLMResult(
            text=text,
            model=actual_model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=total_tokens,
            latency_s=latency,
            finish_reason=getattr(choice, "finish_reason", None),
        )

    # ------------------------------------------------------------------
    # Кэш
    # ------------------------------------------------------------------

    def _cache_key(
        self,
        *,
        model: str,
        messages: list[dict[str, str]],
        temperature: float,
        max_tokens: int | None,
        json_mode: bool,
    ) -> str:
        payload = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "json_mode": json_mode,
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()

    def _cache_path(self, key: str) -> Path:
        return self.settings.cache_dir / f"{key}.json"

    def _read_cache(self, key: str, ttl_s: int | None) -> LLMResult | None:
        path = self._cache_path(key)
        if not path.exists():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            created_at = float(data.get("created_at", 0))
            ttl = self.settings.cache_ttl_s if ttl_s is None else ttl_s
            if ttl >= 0 and time.time() - created_at > ttl:
                return None
            return LLMResult.from_dict(data["result"])
        except (OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Битый кэш %s: %s", path, exc)
            return None

    def _write_cache(self, key: str, result: LLMResult) -> None:
        path = self._cache_path(key)
        payload = {
            "created_at": time.time(),
            "result": replace(result, cached=False).to_dict(),
        }
        tmp = path.with_suffix(".tmp")
        try:
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("Не удалось записать кэш %s: %s", path, exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass


def _looks_like_json_mode_error(message: str) -> bool:
    text = message.lower()
    return any(
        marker in text
        for marker in (
            "response_format",
            "json_object",
            "json mode",
            "structured output",
        )
    )


def _retry_delay(exc: Exception, attempt: int) -> float:
    retry_after = None
    response = getattr(exc, "response", None)
    if response is not None:
        headers = getattr(response, "headers", {}) or {}
        retry_after = headers.get("retry-after") or headers.get("Retry-After")

    if retry_after:
        try:
            return min(60.0, max(0.5, float(retry_after)))
        except (TypeError, ValueError):
            pass

    base = min(30.0, 1.0 * (2**attempt))
    return base + random.uniform(0.0, 0.5)
