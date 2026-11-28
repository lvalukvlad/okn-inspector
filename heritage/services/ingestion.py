"""Ingestion: файл → Chroma + extraction → Django ORM."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from heritage.models import (
    ConditionLevel,
    Document,
    DocumentStatus,
    ExtractionRun,
    HeritageObject,
    Obligation,
    ObligationStatus,
)
from heritage.services.forecast import refresh_forecast
from heritage.services.orders import apply_legal_status, normalize_work, sync_deadline_from_works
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
        with transaction.atomic():
            # Черновики пересоздаём, подтверждённые не трогаем.
            Obligation.objects.filter(
                document=document, status=ObligationStatus.DRAFT
            ).delete()
            obligations_count = _save_extraction(document, extraction)
            ExtractionRun.objects.create(
                document=document,
                model=model or settings.primary_model,
                raw_json=extraction.model_dump(mode="json"),
            )
            if extraction.document_type:
                document.document_type = extraction.document_type
                document.save(update_fields=["document_type", "updated_at"])

    return IngestResult(
        document=document,
        chunks=inserted,
        obligations=obligations_count,
        extraction=extraction,
    )


def _save_extraction(document: Document, result: ExtractionResult) -> int:
    created = 0
    fallback = f"Объект по документу {document.doc_id}"
    for item in result.objects:
        name = item.object_name or fallback
        reg = (item.registration_number or "").strip()
        heritage_object = None
        if reg:
            heritage_object = (
                HeritageObject.objects.filter(registration_number__iexact=reg)
                .order_by("created_at")
                .first()
            )
        if heritage_object is None:
            heritage_object = HeritageObject.objects.filter(name=name).first()
        if heritage_object is None:
            heritage_object = HeritageObject.objects.create(name=name)
        updates: list[str] = []
        if reg and not heritage_object.registration_number:
            heritage_object.registration_number = reg
            updates.append("registration_number")
        if item.object_address and not heritage_object.address:
            heritage_object.address = item.object_address
            updates.append("address")
        if item.object_category and not heritage_object.category:
            heritage_object.category = item.object_category
            updates.append("category")
        if item.region and not heritage_object.region:
            heritage_object.region = item.region
            updates.append("region")
        if item.object_kind and not heritage_object.kind:
            heritage_object.kind = item.object_kind
            updates.append("kind")
        if item.object_type and not heritage_object.object_type:
            heritage_object.object_type = item.object_type
            updates.append("object_type")
        if updates:
            heritage_object.save(update_fields=[*updates, "updated_at"])

        confidence = (
            Decimal(str(item.confidence)) if item.confidence is not None else None
        )
        project_raw, project_date = normalize_work(
            item.project_works_raw,
            item.project_works_date,
        )
        production_raw, production_date = normalize_work(
            item.production_works_raw,
            item.production_works_date,
        )
        obligation = Obligation(
            object=heritage_object,
            document=document,
            requirement_type=item.requirement_type or "",
            order_number=(item.order_number or "").strip(),
            issued_date=item.issued_date,
            deadline=item.deadline,
            deadline_raw=item.deadline_raw or "",
            project_works_raw=project_raw,
            project_works_date=project_date,
            production_works_raw=production_raw,
            production_works_date=production_date,
            responsible_party=item.responsible_party or "",
            authority=item.authority or "",
            status=ObligationStatus.DRAFT,
            condition_level=normalize_condition(item.condition_level),
            condition_details=item.condition_details or "",
            confidence=confidence,
            source_page=item.source_page,
            source_quote=item.source_quote or "",
            notes=item.notes or "",
        )
        apply_legal_status(obligation)
        sync_deadline_from_works(obligation)
        obligation.save()
        refresh_forecast(obligation)
        created += 1
    return created
def extract_order_preview(document: Document) -> dict:
    """Извлечь данные приказа без создания объектов и обязательств."""

    path = _document_path(document)
    text = read_document(path)

    result = ExtractionService(get_llm_client()).extract(
        text,
        document_id=document.doc_id,
        cache=False,
    )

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

    metadata = dict(document.metadata or {})
    metadata["extraction_preview"] = preview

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
        model=get_settings().primary_model,
        raw_json=result.model_dump(mode="json"),
    )

    return preview
