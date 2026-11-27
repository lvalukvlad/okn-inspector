#!/usr/bin/env python3
"""Извлечь требования из одного документа и сохранить JSON.

Примеры:
    python scripts/extract_demo.py data/obligation.pdf
    python scripts/extract_demo.py data/obligation.txt --output outputs/result.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from okn_core.config import PROJECT_ROOT, Settings  # noqa: E402
from okn_core.errors import DocumentReadError, LLMError  # noqa: E402
from okn_core.extraction import ExtractionService  # noqa: E402
from okn_core.io import read_document  # noqa: E402
from okn_core.llm import LLMClient  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Extraction охранного обязательства")
    parser.add_argument("path", help="Путь к .txt/.md/.pdf/.docx")
    parser.add_argument("--document-id", default=None, help="ID документа")
    parser.add_argument("--model", default=None, help="Переопределить модель")
    parser.add_argument("--output", default=None, help="Куда сохранить JSON")
    parser.add_argument("--no-cache", action="store_true", help="Не использовать кэш")
    args = parser.parse_args()

    path = Path(args.path)
    document_id = args.document_id or path.name

    settings = Settings.from_env()
    if not settings.api_key:
        print(
            f"{settings.api_key_env} не задан для {settings.provider_label}. "
            "Вставьте ключ в .env.",
            file=sys.stderr,
        )
        return 1

    try:
        text = read_document(path)
        service = ExtractionService(LLMClient(settings))
        result = service.extract(
            text,
            document_id=document_id,
            model=args.model,
            cache=not args.no_cache,
        )
    except (DocumentReadError, LLMError, ValueError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1

    payload = result.model_dump(mode="json")
    if args.output:
        output_path = Path(args.output)
    else:
        output_path = PROJECT_ROOT / "outputs" / f"{path.stem}.json"
    if not output_path.is_absolute():
        output_path = PROJECT_ROOT / output_path
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    print(json.dumps(payload, ensure_ascii=False, indent=2))
    print(f"\nСохранено: {output_path}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
