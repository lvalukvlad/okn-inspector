"""Загрузка и рендеринг промптов из okn_core/prompts/*.md."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

PROMPTS_DIR = Path(__file__).resolve().parent / "prompts"


@lru_cache(maxsize=32)
def load_prompt(name: str) -> str:
    path = PROMPTS_DIR / f"{name}.md"
    if not path.exists():
        raise FileNotFoundError(f"Промпт не найден: {path}")
    return path.read_text(encoding="utf-8")


def render_prompt(name: str, **kwargs: Any) -> str:
    """Подставить <<PLACEHOLDER>> без конфликтов с JSON-фигурными скобками."""

    text = load_prompt(name)
    for key, value in kwargs.items():
        text = text.replace(f"<<{key.upper()}>>", str(value))
    return text


def schema_json(schema: type[BaseModel]) -> str:
    return json.dumps(schema.model_json_schema(), ensure_ascii=False, indent=2)
