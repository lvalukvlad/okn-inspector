#!/usr/bin/env python3
"""Проверка LLM-провайдера: ключ, модель, plain-ответ и JSON-режим.

    python scripts/check_llm.py
    python scripts/check_llm.py --list-models
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pydantic import BaseModel  # noqa: E402

from okn_core.config import Settings  # noqa: E402
from okn_core.errors import LLMError  # noqa: E402
from okn_core.llm import LLMClient  # noqa: E402


class Ping(BaseModel):
    ok: bool
    answer: str


def list_models(settings: Settings, limit: int = 40) -> None:
    url = f"{settings.base_url.rstrip('/')}/models"
    request = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {settings.api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        print(f"Не удалось получить список моделей: {exc}", file=sys.stderr)
        return

    models = payload.get("data", [])
    print(f"Провайдер: {settings.provider_label}; моделей: {len(models)}")
    for model in models[:limit]:
        model_id = model.get("id", "?")
        context = model.get("context_length", model.get("context_window", "?"))
        pricing = model.get("pricing") or {}
        prompt_price = pricing.get("prompt", "?")
        completion_price = pricing.get("completion", "?")
        print(
            f"{model_id:45s} ctx={context!s:>10s} "
            f"in={prompt_price!s:>10s} out={completion_price!s:>10s}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка LLM")
    parser.add_argument("--list-models", action="store_true")
    parser.add_argument("--model", default=None, help="Переопределить модель")
    parser.add_argument("--plain-only", action="store_true", help="Не проверять JSON")
    args = parser.parse_args()

    settings = Settings.from_env()
    print(f"Провайдер:  {settings.provider_label}")
    print(f"Base URL:   {settings.base_url}")
    print(f"Модель:     {args.model or settings.primary_model}")
    print(f"Fallback:   {settings.fallback_model or '—'}")
    print(f"Thinking:   {settings.llm_thinking}")
    if not settings.api_key:
        print(
            f"Ключ не задан. Укажите {settings.api_key_env} в .env.",
            file=sys.stderr,
        )
        return 1

    if args.list_models:
        list_models(settings)
        return 0

    try:
        llm = LLMClient(settings)
        print("\n[1/2] Plain-запрос...")
        plain = llm.chat(
            [
                {"role": "system", "content": "Отвечай кратко и по-русски."},
                {
                    "role": "user",
                    "content": "Что такое охранное обязательство? Одно предложение.",
                },
            ],
            model=args.model,
            temperature=0.0,
            max_tokens=200,
            cache=False,
        )
        print(f"OK: {plain.text.strip()[:300]}")
        print(
            f"model={plain.model} latency={plain.latency_s:.2f}s "
            f"tokens={plain.total_tokens} finish={plain.finish_reason}"
        )

        if not args.plain_only:
            print("\n[2/2] JSON-запрос...")
            ping = llm.chat_json(
                [
                    {
                        "role": "system",
                        "content": (
                            "Верни только JSON-объект с полями ok (boolean) "
                            "и answer (string)."
                        ),
                    },
                    {
                        "role": "user",
                        "content": 'Ответь JSON: {"ok": true, "answer": "работает"}',
                    },
                ],
                Ping,
                model=args.model,
                cache=False,
            )
            print(f"OK: {ping.model_dump_json()}")
    except LLMError as exc:
        print(f"Ошибка LLM: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
