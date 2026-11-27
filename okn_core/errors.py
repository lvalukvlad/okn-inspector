"""Ошибки приложения с понятными сообщениями для пользователя."""

from __future__ import annotations


class LLMError(RuntimeError):
    """Базовая ошибка LLM-слоя."""


class LLMConfigurationError(LLMError):
    """Неверная конфигурация: ключ, модель, URL."""


class LLMAuthError(LLMError):
    """Провайдер не принял API-ключ."""


class LLMCreditError(LLMError):
    """Закончились кредиты/баланс провайдера (HTTP 402)."""


class LLMModelNotFound(LLMError):
    """Модель недоступна или ID устарел (HTTP 404)."""


class LLMBadRequest(LLMError):
    """Некорректный запрос (HTTP 400), обычно проблема в промпте или параметрах."""


class LLMRequestError(LLMError):
    """Сетевая ошибка, таймаут или 5xx после всех retry."""


class LLMJSONError(LLMError):
    """Модель вернула невалидный JSON даже после попытки исправления."""

    def __init__(self, message: str, raw_text: str | None = None) -> None:
        super().__init__(message)
        self.raw_text = raw_text


class DocumentReadError(RuntimeError):
    """Не удалось прочитать документ (PDF без текстового слоя, формат и т.п.)."""
