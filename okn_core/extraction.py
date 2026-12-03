
"""Извлечение структурированных требований из текста охранного обязательства."""

from __future__ import annotations

import re
from pathlib import Path

from .llm import LLMClient
from .prompts import render_prompt, schema_json
from .schemas import ExtractionResult


class ExtractionService:
    """Обёртка над LLM: документ → валидированный ExtractionResult."""

    def __init__(
        self,
        llm: LLMClient,
        *,
        max_document_chars: int = 40_000,
    ) -> None:
        self.llm = llm
        self.max_document_chars = max(2_000, max_document_chars)

    def extract(
        self,
        document_text: str,
        *,
        document_id: str = "document",
        model: str | None = None,
        cache: bool = True,
    ) -> ExtractionResult:

        if not document_text or not document_text.strip():
            raise ValueError("Пустой текст документа")

        prepared, warnings = self._prepare_text(document_text)

        # Временные файлы для проверки качества OCR.
        Path("debug_ocr.txt").write_text(
            document_text,
            encoding="utf-8",
        )

        Path("debug_prepared.txt").write_text(
            prepared,
            encoding="utf-8",
        )

        # Формирование запроса к ИИ.
        messages = [
            {
                "role": "system",
                "content": render_prompt(
                    "extraction_system",
                    schema=schema_json(ExtractionResult),
                ),
            },
            {
                "role": "user",
                "content": render_prompt(
                    "extraction_user",
                    document_id=document_id,
                    document_text=prepared,
                ),
            },
        ]

        # Извлечение данных без использования кеша.
        result = self.llm.chat_json(
            messages,
            ExtractionResult,
            model=model,
            temperature=0.0,
            max_tokens=8_000,
            cache=False,
        )

        # Вывод полученных данных для диагностики.
        print("\n===== РЕЗУЛЬТАТ ИЗВЛЕЧЕНИЯ =====")

        for item in result.objects:
            print(item.model_dump_json(indent=2))

        print("\n===== ОТМЕНЁННЫЕ ПРИКАЗЫ =====")

        for order in result.revoked_orders:
            print(order.model_dump_json(indent=2))

        print(
            f"Найдено отменённых приказов: "
            f"{len(result.revoked_orders)}"
        )
        
        print("===== КОНЕЦ ИЗВЛЕЧЕНИЯ =====\n")

        result.warnings.extend(warnings)

        # Оставляем только строки таблицы работ
        # по сохранению объекта культурного наследия.
        original_count = len(result.objects)

        result.objects = [
            item
            for item in result.objects
            if item.table_type == "preservation_works"
            and (item.work_name or "").strip() not in {"", "—", "-"}
        ]

        removed_count = original_count - len(result.objects)

        if removed_count:
            result.warnings.append(
                f"Исключено записей из других таблиц: "
                f"{removed_count}"
            )

        # Восстанавливаем порядок таблиц и строк внутри них.
        result.objects.sort(
            key=lambda item: (
                item.table_id,
                item.row_number is None,
                item.row_number or 0,
            )
        )

        print(f"Получено записей от ИИ: {original_count}")
        print(f"Исключено лишних записей: {removed_count}")
        print(f"Осталось записей: {len(result.objects)}")

        return result

    def _prepare_text(self, text: str) -> tuple[str, list[str]]:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"\n{3,}", "\n\n", text).strip()

        warnings: list[str] = []

        if len(text) <= self.max_document_chars:
            return text, warnings

        head_size = int(self.max_document_chars * 0.8)
        tail_size = self.max_document_chars - head_size

        truncated = (
            text[:head_size]
            + "\n\n[... фрагмент документа пропущен из-за ограничения длины ...]\n\n"
            + text[-tail_size:]
        )

        warnings.append(
            "Документ длиннее лимита extraction; обработаны начало и конец. "
            "Для полного покрытия используйте RAG-чанки."
        )

        return truncated, warnings
