"""Ingestion: файл → Chroma + extraction → Django ORM."""

from __future__ import annotations

import hashlib
import logging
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
from heritage.services.runtime import get_llm_client, get_settings, get_vector_store
from okn_core.chunking import chunk_document, split_pages
from okn_core.config import PROJECT_ROOT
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

def extract_order_preview(document: Document, *, ocr: bool = False) -> dict:
    """Прочитать реквизиты и сроки из текста приказа, без облачной модели."""

    from heritage.services.order_text import facts_from_order_text, text_layer
    from heritage.services.orders import number_from_title, parse_order_title

    path = _document_path(document)
    text = text_layer(path, ocr=ocr)
    parsed = parse_order_title(text) if text else None
    facts = facts_from_order_text(text) if text else {}
    quoted = "«" in (text or "")
    name = parsed.name if parsed and quoted else ""
    if name.casefold().startswith("приказ"):
        name = ""
    issued = parsed.issued_date if parsed else None
    project_date = facts.get("project_works_date") if facts else None
    production_date = facts.get("production_works_date") if facts else None
    preview = {
        "registration_number": (facts.get("registration_number") or "") if facts else "",
        "order_number": number_from_title(text) if text else "",
        "object_name": name,
        "address": parsed.address if parsed else "",
        "category": parsed.category if parsed else "",
        "kind": parsed.kind if parsed else "",
        "issued_date": issued.isoformat() if issued else "",
        "project_works_raw": (facts.get("project_works_raw") or "") if facts else "",
        "project_works_date": project_date.isoformat() if project_date else "",
        "production_works_raw": (facts.get("production_works_raw") or "") if facts else "",
        "production_works_date": production_date.isoformat() if production_date else "",
    }
    found = any(preview.values())
    metadata = dict(document.metadata or {})
    metadata["extraction_preview"] = preview
    metadata.pop("extracted_obligations", None)
    document.metadata = metadata
    document.save(update_fields=["metadata", "updated_at"])
    preview["found"] = found
    return preview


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

    # Проверяем, относится ли документ к одному объекту.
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
