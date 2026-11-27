"""Регистрационный номер и сроки работ из текстового слоя PDF.

Скан без текста не распознаётся. Год и диапазон лет остаются текстом как в файле.
Календарный срок — 31 декабря последнего года периода, не 1 января.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path

from heritage.models import NO_NEED_TEXT, Obligation, is_no_need

logger = logging.getLogger(__name__)

_SPACE_RE = re.compile(r"\s+")
_RANGE_RE = re.compile(r"\d{4}\s*[-–—]\s*\d{4}")
_FULL_DATE_RE = re.compile(r"\d{2}\.\d{2}\.\d{4}")
_YEAR_RE = re.compile(r"\b(?:19|20)\d{2}\b")
_NO_NEED_RE = re.compile(r"отсутствует\s+необходимость", re.IGNORECASE)
_REG_RE = re.compile(
    r"(\d(?:[\s\u00a0]*\d){9,19})\s*\(?\s*регистрационный\s+номер",
    re.IGNORECASE,
)


def registration_from_text(text: str) -> str:
    match = _REG_RE.search(text or "")
    if match is None:
        return ""
    digits = re.sub(r"\D", "", match.group(1))
    if not 10 <= len(digits) <= 20:
        return ""
    return digits


def period_end(raw: str | None) -> date | None:
    """Последний день периода. Полная дата остаётся собой, 1 января не ставится."""
    from heritage.services.orders import parse_date

    text = (raw or "").strip()
    if not text or is_no_need(text) or text.casefold() == "постоянно":
        return None
    found_date = _FULL_DATE_RE.search(text)
    if found_date:
        return parse_date(found_date.group(0))
    found_range = _RANGE_RE.search(text)
    if found_range:
        years = [int(item) for item in re.findall(r"\d{4}", found_range.group(0))]
        return date(max(years), 12, 31)
    found_year = _YEAR_RE.search(text)
    if found_year:
        return date(int(found_year.group(0)), 12, 31)
    return None


def work_period(section: str) -> tuple[str, date | None]:
    """Текст срока и его последний день, если период можно прочитать."""
    text = _SPACE_RE.sub(" ", section or "").strip()
    if not text:
        return "", None
    if _NO_NEED_RE.search(text) or is_no_need(text):
        return NO_NEED_TEXT, None
    found_range = _RANGE_RE.search(text)
    if found_range:
        raw = re.sub(r"\s+", "", found_range.group(0))
        raw = raw.replace("–", "-").replace("—", "-")
        return raw, period_end(raw)
    found_date = _FULL_DATE_RE.search(text)
    if found_date:
        raw = found_date.group(0)
        return raw, period_end(raw)
    if re.search(r"постоянно", text, re.IGNORECASE):
        return "постоянно", None
    found_year = _YEAR_RE.search(text)
    if found_year:
        raw = found_year.group(0)
        return raw, period_end(raw)
    return "", None


def _section(text: str, start: str, ends: tuple[str, ...]) -> str:
    folded = (text or "").casefold().replace("ё", "е")
    at = folded.find(start)
    if at < 0:
        return ""
    rest = text[at + len(start) : at + len(start) + 500]
    folded_rest = rest.casefold().replace("ё", "е")
    cut = len(rest)
    for label in ends:
        pos = folded_rest.find(label)
        if pos >= 0:
            cut = min(cut, pos)
    return rest[:cut]


def facts_from_order_text(text: str) -> dict[str, str | None]:
    project_raw, project_date = work_period(
        _section(
            text,
            "проектные работы",
            ("производственные работы", "содержание, использование"),
        )
    )
    production_raw, production_date = work_period(
        _section(
            text,
            "производственные работы",
            ("содержание, использование", "установка информационной"),
        )
    )
    return {
        "registration_number": registration_from_text(text),
        "project_works_raw": project_raw,
        "project_works_date": project_date,
        "production_works_raw": production_raw,
        "production_works_date": production_date,
    }


def text_layer(path: Path) -> str:
    if not path.exists() or path.suffix.lower() != ".pdf":
        return ""
    try:
        from pypdf import PdfReader
    except ImportError:
        return ""
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(str(path))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception:
        logger.info("Не удалось прочитать текстовый слой %s", path.name)
        return ""


def document_pdf(document) -> Path | None:
    source = (document.source_path or "").strip()
    if source.lower().endswith(".pdf"):
        return Path(source)
    upload = getattr(document, "file", None)
    name = getattr(upload, "name", "") or ""
    if name.lower().endswith(".pdf"):
        try:
            return Path(upload.path)
        except (ValueError, OSError):
            return None
    return None


def apply_order_text(obligation: Obligation) -> bool:
    """Заполнить пустые поля из текста PDF. Уже вписанное не меняется."""
    from heritage.services.orders import normalize_work, sync_deadline_from_works

    path = document_pdf(obligation.document)
    if path is None:
        return False
    facts = facts_from_order_text(text_layer(path))
    changed = False
    heritage_object = obligation.object
    number = facts["registration_number"] or ""
    if number and not (heritage_object.registration_number or "").strip():
        heritage_object.registration_number = number[:120]
        heritage_object.save(update_fields=["registration_number", "updated_at"])
        changed = True
    fields: list[str] = []
    if facts["project_works_raw"] and not (obligation.project_works_raw or "").strip():
        raw, parsed = normalize_work(facts["project_works_raw"], facts["project_works_date"])
        obligation.project_works_raw = raw
        obligation.project_works_date = parsed
        fields.extend(["project_works_raw", "project_works_date"])
    if facts["production_works_raw"] and not (obligation.production_works_raw or "").strip():
        raw, parsed = normalize_work(
            facts["production_works_raw"],
            facts["production_works_date"],
        )
        obligation.production_works_raw = raw
        obligation.production_works_date = parsed
        fields.extend(["production_works_raw", "production_works_date"])
    if not fields:
        return changed
    sync_deadline_from_works(obligation)
    fields.extend(["deadline", "deadline_raw", "updated_at"])
    obligation.save(update_fields=fields)
    return True


def backfill_period_ends() -> int:
    """Поставить 31 декабря, если текст периода уже есть, а дата ещё пустая."""
    from django.db.models import Q

    from heritage.services.orders import sync_deadline_from_works

    updated = 0
    pending = Obligation.objects.filter(
        Q(project_works_date__isnull=True) & ~Q(project_works_raw="")
        | Q(production_works_date__isnull=True) & ~Q(production_works_raw="")
    )
    for obligation in pending.iterator():
        fields: list[str] = []
        if obligation.project_works_date is None:
            end = period_end(obligation.project_works_raw)
            if end is not None:
                obligation.project_works_date = end
                fields.append("project_works_date")
        if obligation.production_works_date is None:
            end = period_end(obligation.production_works_raw)
            if end is not None:
                obligation.production_works_date = end
                fields.append("production_works_date")
        if not fields:
            continue
        sync_deadline_from_works(obligation)
        fields.extend(["deadline", "deadline_raw", "updated_at"])
        obligation.save(update_fields=fields)
        updated += 1
    return updated


def fill_order_texts() -> dict[str, int]:
    stats = {"seen": 0, "filled": 0, "unchanged": 0}
    obligations = (
        Obligation.objects.select_related("document", "object")
        .order_by("created_at")
    )
    for obligation in obligations.iterator(chunk_size=20):
        stats["seen"] += 1
        if apply_order_text(obligation):
            stats["filled"] += 1
        else:
            stats["unchanged"] += 1
    stats["dated"] = backfill_period_ends()
    return stats
