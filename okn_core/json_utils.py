"""Аккуратный разбор JSON из ответов LLM."""

from __future__ import annotations

import json
from typing import Any


class JSONParseError(ValueError):
    """Ответ модели не содержит валидный JSON-объект."""


def _strip_code_fence(text: str) -> str:
    text = text.strip()
    if not text.startswith("```"):
        return text

    lines = text.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def parse_json_object(text: str) -> dict[str, Any]:
    """Вернуть JSON-объект из ответа модели.

    Поддерживает:
    - чистый JSON;
    - JSON в ```json ... ```;
    - JSON с небольшим текстом до/после.
    """

    if not text or not text.strip():
        raise JSONParseError("Пустой ответ модели")

    cleaned = _strip_code_fence(text)

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start == -1 or end <= start:
            raise JSONParseError("В ответе модели не найден JSON-объект") from None
        try:
            data = json.loads(cleaned[start : end + 1])
        except json.JSONDecodeError as exc:
            raise JSONParseError(f"Невалидный JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise JSONParseError(f"Ожидался JSON-объект, получено: {type(data).__name__}")
    return data
