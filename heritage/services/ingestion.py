"""Ingestion: файл → Chroma + extraction → Django ORM."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from heritage.models import (
    ConditionLevel,
    Document,
    DocumentStatus,
    ExtractionRun,
)
from heritage.services.order_text import facts_from_order_text, text_layer
from heritage.services.orders import (
    address_from_order,
    order_number_from_text,
    parse_order_title,
)
from heritage.services.runtime import get_llm_client, get_settings, get_vector_store
from okn_core.chunking import chunk_document, split_pages
from okn_core.config import PROJECT_ROOT
from okn_core.errors import DocumentReadError
from okn_core.extraction import ExtractionService
from okn_core.io import read_document
from okn_core.schemas import ExtractionResult

CONDITION_MAP = {
    "good": ConditionLevel.GOOD,
    "хорошее": ConditionLevel.GOOD,
    "удовлетворительное": ConditionLevel.SATISFACTORY,
    "satisfactory": ConditionLevel.SATISFACTORY,
    "неудовлетворительное": ConditionLevel.UNSATISFACTORY,
    "unsatisfactory": ConditionLevel.UNSATISFACTORY,
    "аварийное": ConditionLevel.EMERGENCY,
    "emergency": ConditionLevel.EMERGENCY,
    "руинированное": ConditionLevel.RUINED,
    "ruined": ConditionLevel.RUINED,
}


def normalize_condition(value: str | None) -> str:
    if not value:
        return ConditionLevel.UNKNOWN
    return CONDITION_MAP.get(value.strip().lower(), ConditionLevel.UNKNOWN)


logger = logging.getLogger(__name__)


@dataclass
class IngestResult:
    document: Document
    chunks: int
    obligations: int
    extraction: ExtractionResult | None


def _document_path(document: Document) -> Path:
    from heritage.services.order_text import document_pdf

    found = document_pdf(document)
    if found is not None:
        return found
    if document.file:
        return Path(document.file.path)
    if document.source_path:
        path = Path(document.source_path)
        return path if path.is_absolute() else PROJECT_ROOT / path
    raise ValueError("У документа нет file и source_path")


def ingest_document(
    document: Document,
    *,
    extract: bool = True,
    model: str | None = None,
) -> IngestResult:
    """Проиндексировать документ и, опционально, извлечь обязательства."""

    settings = get_settings()
    path = _document_path(document)
    text = read_document(path)
    content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

    document.status = DocumentStatus.PROCESSING
    document.content_hash = content_hash
    document.filename = document.filename or path.name
    document.source_path = document.source_path or str(path)
    document.save(update_fields=["status", "content_hash", "filename", "source_path", "updated_at"])

    try:
        chunks = chunk_document(
            document.doc_id,
            text,
            max_chars=settings.chunk_size,
            overlap=settings.chunk_overlap,
            source_path=document.source_path,
        )
        store = get_vector_store()
        inserted = store.upsert_chunks(chunks, replace_document=True) if chunks else 0
        if not chunks:
            store.delete_document(document.doc_id, missing_ok=True)

        document.status = DocumentStatus.INDEXED
        document.page_count = len(split_pages(text))
        document.chunk_count = inserted
        document.indexed_at = timezone.now()
        document.save(
            update_fields=[
                "status",
                "page_count",
                "chunk_count",
                "indexed_at",
                "updated_at",
            ]
        )
    except Exception:
        document.status = DocumentStatus.FAILED
        document.save(update_fields=["status", "updated_at"])
        logger.exception("Не удалось проиндексировать документ %s", document.doc_id)
        raise

    extraction: ExtractionResult | None = None
    obligations_count = 0
    if extract:
        extraction = ExtractionService(get_llm_client()).extract(
            text,
            document_id=document.doc_id,
            model=model,
        )
        _save_extraction_preview(
            document,
            extraction,
            model=model,
        )

    return IngestResult(
        document=document,
        chunks=inserted,
        obligations=obligations_count,
        extraction=extraction,
    )

_QUOTE_RE = re.compile(r"«([^»]+)»")


def _order_text(path: Path) -> str:
    """Текст приказа. Скан PDF читается локально, пока не найдены сроки работ."""

    if path.suffix.lower() == ".pdf":
        return text_layer(path, ocr=True, fold=False)
    return read_document(path)


def _iso(value) -> str:
    return value.isoformat() if value else ""


_RU_MONTHS = {
    "января": 1,
    "февраля": 2,
    "марта": 3,
    "апреля": 4,
    "мая": 5,
    "июня": 6,
    "июля": 7,
    "августа": 8,
    "сентября": 9,
    "октября": 10,
    "ноября": 11,
    "декабря": 12,
}
_RU_DATE_RE = re.compile(
    r"от\s+(\d{1,2})\s+([а-яё]{3,12})\s+(\d{4})",
    re.IGNORECASE,
)
_LAW_NAME_RE = re.compile(r"^об\s+объектах\b", re.IGNORECASE)


def _issued_date(text: str) -> str:
    """Дата из шапки приказа. Даты законов и постановлений ниже не брать."""

    from datetime import date

    from heritage.services.orders import parse_date

    head = text or ""
    preamble = re.search(r"в\s+соответствии", head, re.IGNORECASE)
    if preamble:
        head = head[: preamble.start()]
    numeric = re.search(
        r"приказ\s+от\s+(\d{2}\.\d{2}\.\d{4})",
        head,
        re.IGNORECASE,
    )
    if numeric:
        found = parse_date(numeric.group(1))
        if found:
            return found.isoformat()
    match = _RU_DATE_RE.search(head)
    if match is None:
        return ""
    day = int(match.group(1))
    month = _RU_MONTHS.get(match.group(2).casefold().replace("ё", "е"))
    year = int(match.group(3))
    if month is None or not 1 <= day <= 31:
        return ""
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""


def _object_name(text: str) -> str:
    for match in _QUOTE_RE.finditer(text or ""):
        name = " ".join(match.group(1).split())
        if _LAW_NAME_RE.match(name):
            continue
        return name[:500]
    return ""


def preview_from_order_text(text: str, filename: str = "") -> dict:
    """Поля карточки из уже прочитанного текста приказа."""

    parsed = parse_order_title(text)
    facts = facts_from_order_text(text)
    preview = {
        "registration_number": facts.get("registration_number") or "",
        "order_number": order_number_from_text(text, filename),
        "object_name": _object_name(text),
        "address": address_from_order(text),
        "category": parsed.category or "",
        "kind": parsed.kind or "",
        "issued_date": _issued_date(text),
        "project_works_raw": facts.get("project_works_raw") or "",
        "project_works_date": _iso(facts.get("project_works_date")),
        "production_works_raw": facts.get("production_works_raw") or "",
        "production_works_date": _iso(facts.get("production_works_date")),
    }
    preview["found"] = any(preview.values())
    return preview


def extract_order_preview(document: Document) -> dict:
    """Извлечь сведения из документа через OCR и ИИ
    без создания объектов и обязательств.
    """

    path = _document_path(document)

    # Читаем документ с использованием OCR.
    text = read_document(path)

    if not text or not text.strip():
        raise DocumentReadError(
            "Скан не удалось распознать. "
            "Повторите попытку или заполните сведения вручную."
        )

    # Извлекаем структурированные сведения через DeepSeek.
    result = ExtractionService(get_llm_client()).extract(
        text,
        document_id=document.doc_id,
        cache=False,
    )

    # Сохраняем результаты предварительного извлечения.
    return _save_extraction_preview(document, result)



@transaction.atomic
def _save_extraction_preview(
    document: Document,
    result: ExtractionResult,
    model: str | None = None,
) -> dict:
    """Сохранить предварительные результаты извлечения."""

    if not result.objects:
        raise ValueError(
            "Не удалось извлечь сведения из документа."
        )

    identities = {
        item.registration_number or item.object_name
        for item in result.objects
        if item.registration_number or item.object_name
    }

    if len(identities) > 1:
        raise ValueError(
            "Обнаружено несколько объектов. "
            "Требуется ручная проверка документа."
        )

    field_map = {
        "registration_number": "registration_number",
        "order_number": "order_number",
        "object_name": "object_name",
        "address": "object_address",
        "category": "object_category",
        "kind": "object_kind",
        "condition_level": "condition_level",
        "condition_details": "condition_details",
        "issued_date": "issued_date",
        "project_works_raw": "project_works_raw",
        "project_works_date": "project_works_date",
        "production_works_raw": "production_works_raw",
        "production_works_date": "production_works_date",
    }

    preview = {}

    for form_field, schema_field in field_map.items():
        values = []

        for item in result.objects:
            value = item.model_dump(mode="json").get(schema_field)

            if value and value not in values:
                values.append(value)

        # При противоречивых значениях оставляем поле пустым.
        preview[form_field] = values[0] if len(values) == 1 else None
    preview["condition_level"] = normalize_condition(
        preview.get("condition_level")
    )
    metadata = dict(document.metadata or {})
    metadata["extraction_preview"] = preview
    metadata["revoked_orders"] = [
    item.model_dump(mode="json")
    for item in result.revoked_orders
    ]
    document.metadata = metadata
    level_pages = set()
    details_pages = set()

    for item in result.objects:
        if (
            item.condition_level_source_page
            and item.condition_level == preview.get("condition_level")
        ):
            level_pages.add(item.condition_level_source_page)

        if (
            item.condition_details
            and item.condition_details == preview.get("condition_details")
        ):
            details_pages.update(
                page
                for page in item.condition_details_source_pages
                if page > 0
            )

    metadata["condition_sources"] = {
        "level_pages": sorted(level_pages),
        "details_pages": sorted(details_pages),
    }
    metadata["extracted_obligations"] = [
    item.model_dump(mode="json")
    for item in result.objects
    ]

    document.metadata = metadata
    document.document_type = result.document_type

    document.save(
        update_fields=[
            "metadata",
            "document_type",
            "updated_at",
        ]
    )

    ExtractionRun.objects.create(
        document=document,
        model=model or get_settings().primary_model,
        raw_json=result.model_dump(mode="json"),
    )

    return preview
