
"""Pydantic-схемы, которые обязана вернуть LLM.

Схемы одновременно:
- описывают контракт для кода;
- подставляются в промпт как JSON Schema;
- валидируют ответ модели, чтобы в БД не попал «примерно такой» JSON.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _coerce_date(value: Any) -> date | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        return value.date()

    if isinstance(value, date):
        return value

    text = str(value).strip()
    folded = text.casefold().replace("ё", "е")

    if not text or folded in {
        "null",
        "none",
        "не указана",
        "не указан",
        "н/д",
        "нет",
    }:
        return None

    if "отсутствует необходимость" in folded:
        return None

    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue

    raise ValueError(
        f"Не удалось разобрать дату {value!r}. Ожидается ISO YYYY-MM-DD "
        "или DD.MM.YYYY."
    )


class ExtractedObligation(BaseModel):
    """Одно требование, извлечённое из охранного обязательства."""

    model_config = ConfigDict(extra="ignore")

    object_name: str | None = None
    object_address: str | None = None
    registration_number: str | None = None
    order_number: str | None = None
    object_category: str | None = None
    region: str | None = None
    object_kind: str | None = None
    object_type: str | None = None
    condition_level: str | None = None
    condition_details: str | None = None
    condition_level_source_page: int | None = Field(
        default=None,
        ge=1,
        description="Страница PDF с общей оценкой технического состояния объекта",
    )

    condition_details_source_pages: list[int] = Field(
        default_factory=list,
        description="Страницы PDF, содержащие описание технического состояния объекта",
    )
    requirement_type: str | None = None
    issued_date: date | None = None
    deadline: date | None = None
    deadline_raw: str | None = None
    responsible_party: str | None = None
    authority: str | None = None
    source_page: int | None = None
    project_works_raw: str | None = None
    project_works_date: date | None = None
    production_works_raw: str | None = None
    production_works_date: date | None = None

    source_quote: str | None = Field(
        default=None,
        max_length=1000,
    )

    confidence: float = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
    )

    notes: str | None = Field(
        default=None,
        description="Дополнительные комментарии ИИ",
    )

    table_note: str | None = Field(
        default=None,
        description=(
            "Дословное содержимое столбца Примечание "
            "исходной таблицы документа. "
            "Без комментариев и пояснений ИИ."
        ),
    )

    row_number: int | None = Field(
        default=None,
        ge=1,
        description="Оригинальный номер строки таблицы",
    )

    note_rowspan: int = Field(
        default=1,
        ge=1,
        description="Количество строк объединённой ячейки примечания",
    )

    note_covered: bool = Field(
        default=False,
        description="Строка покрыта объединённой ячейкой примечания выше",
    )

    work_name: str | None = Field(
        default=None,
        description="Дословное название работ без номера и срока",
    )

    table_type: str | None = Field(
        default=None,
        description=(
            "Тип исходной таблицы: "
            "preservation_works или access_conditions"
        ),
    )

    table_id: int = Field(
        default=1,
        ge=1,
        description=(
            "Порядковый номер отдельной исходной таблицы "
            "в документе. Все строки одной таблицы "
            "должны иметь одинаковый table_id."
        ),
    )

    table_group: str | None = Field(
        default=None,
        description=(
            "Дословный заголовок группы помещений "
            "с кадастровыми номерами, если он присутствует "
            "в исходной таблице."
        ),
    )

    @field_validator(
        "object_name",
        "object_address",
        "region",
        "object_kind",
        "object_type",
        "registration_number",
        "order_number",
        "object_category",
        "condition_level",
        "condition_details",
        "requirement_type",
        "deadline_raw",
        "responsible_party",
        "authority",
        "source_quote",
        "project_works_raw",
        "production_works_raw",
        "notes",
        "table_note",
        "work_name",
        "table_type",
        "table_group",
        mode="before",
    )
    @classmethod
    def _clean_optional_str(cls, value: Any) -> Any:
        if value is None:
            return None

        if not isinstance(value, str):
            value = str(value)

        value = value.strip()

        if not value or value.lower() in {
            "null",
            "none",
            "не указано",
            "не указан",
            "н/д",
        }:
            return None

        return value

    @field_validator(
        "issued_date",
        "deadline",
        "project_works_date",
        "production_works_date",
        mode="before",
    )
    @classmethod
    def _parse_date(cls, value: Any) -> Any:
        return _coerce_date(value)

    @field_validator("source_page", mode="before")
    @classmethod
    def _parse_source_page(cls, value: Any) -> Any:
        if value is None or value == "":
            return None

        if isinstance(value, bool):
            return None

        if isinstance(value, int):
            return value

        match = re.search(r"\d+", str(value))
        return int(match.group()) if match else None

    @field_validator("confidence", mode="before")
    @classmethod
    def _parse_confidence(cls, value: Any) -> Any:
        if value is None or value == "":
            return 0.5

        try:
            number = float(value)
        except (TypeError, ValueError):
            return 0.5

        return max(0.0, min(1.0, number))

class RevokedOrder(BaseModel):
    """Приказ, признанный утратившим силу."""

    model_config = ConfigDict(extra="ignore")

    order_number: str = Field(
        min_length=1,
        description="Номер отменённого приказа",
    )

    issued_date: date | None = Field(
        default=None,
        description="Дата издания отменённого приказа",
    )

    authority: str | None = Field(
        default=None,
        description="Орган, издавший отменённый приказ",
    )

    source_quote: str = Field(
        min_length=1,
        max_length=1500,
        description=(
            "Дословная цитата из документа, "
            "подтверждающая утрату силы приказа"
        ),
    )

    source_page: int | None = Field(
        default=None,
        ge=1,
        description="Номер страницы PDF",
    )

    @field_validator("issued_date", mode="before")
    @classmethod
    def _parse_date(cls, value: Any) -> Any:
        return _coerce_date(value)

class ExtractionResult(BaseModel):
    """Результат извлечения по одному документу."""

    model_config = ConfigDict(extra="ignore")

    document_type: str = "иное"

    objects: list[ExtractedObligation] = Field(
        default_factory=list
    )

    revoked_orders: list[RevokedOrder] = Field(
        default_factory=list,
        description="Приказы, признанные утратившими силу",
    )

    summary: str | None = None
    warnings: list[str] = Field(default_factory=list)

    @field_validator("document_type", mode="before")
    @classmethod
    def _default_document_type(cls, value: Any) -> Any:
        if value is None or not str(value).strip():
            return "иное"

        return str(value).strip()

    @field_validator("summary", mode="before")
    @classmethod
    def _clean_summary(cls, value: Any) -> Any:
        if value is None:
            return None

        text = str(value).strip()
        return text or None


class Citation(BaseModel):
    """Ссылка на фрагмент документа, подтверждающий ответ RAG."""

    model_config = ConfigDict(extra="ignore")

    doc_id: str
    page: int | None = None
    quote: str = Field(min_length=1, max_length=1500)

    @field_validator("doc_id", mode="before")
    @classmethod
    def _clean_doc_id(cls, value: Any) -> Any:
        return str(value).strip()

    @field_validator("page", mode="before")
    @classmethod
    def _parse_page(cls, value: Any) -> Any:
        if value is None or value == "":
            return None

        if isinstance(value, bool):
            return None

        if isinstance(value, int):
            return value

        match = re.search(r"\d+", str(value))
        return int(match.group()) if match else None

    @field_validator("quote", mode="before")
    @classmethod
    def _clean_quote(cls, value: Any) -> Any:
        return str(value).strip()


class RAGAnswer(BaseModel):
    """Ответ RAG-модуля. Всегда с проверяемыми цитатами."""

    model_config = ConfigDict(extra="ignore")

    found: bool = False
    answer: str = ""
    citations: list[Citation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    @field_validator("answer", mode="before")
    @classmethod
    def _clean_answer(cls, value: Any) -> Any:
        if value is None:
            return ""

        return str(value).strip()
