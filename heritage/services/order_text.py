"""Регистрационный номер и сроки работ из текста приказа.

Сначала читается текстовый слой. Если его нет, страницы скана распознаются
локально, пока не встретятся проектные и производственные работы.
Год и диапазон лет остаются текстом как в файле.
Календарный срок — 31 декабря последнего года периода, не 1 января.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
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
_MARK_PROJECT = "проектные работы"
_MARK_PRODUCTION = "производственные работы"
_LOOKALIKE_LETTERS = str.maketrans(
    {
        "a": "а",
        "e": "е",
        "o": "о",
        "p": "р",
        "c": "с",
        "y": "у",
        "x": "х",
        "A": "А",
        "B": "В",
        "C": "С",
        "E": "Е",
        "H": "Н",
        "K": "К",
        "M": "М",
        "O": "О",
        "P": "Р",
        "T": "Т",
        "X": "Х",
        "Y": "У",
    }
)
_OCR_DPI = "140"
_OCR_MAX_PAGES = 16


def registration_from_text(text: str) -> str:
    match = _REG_RE.search(text or "")
    if match is None:
        return ""
    digits = re.sub(r"\D", "", match.group(1))
    if not 10 <= len(digits) <= 20:
        return ""
    return digits


def _work_full_date(text: str) -> str | None:
    """Полная дата срока — 31 декабря. Дата после «от» относится к письму, не к работам."""
    for match in _FULL_DATE_RE.finditer(text or ""):
        prefix = text[max(0, match.start() - 6) : match.start()]
        if re.search(r"от\s*$", prefix, re.IGNORECASE):
            continue
        parsed = period_end(match.group(0))
        if parsed is not None and parsed.day == 31 and parsed.month == 12:
            return match.group(0)
    return None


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


def _without_foreign_dates(text: str) -> str:
    """Убрать даты писем: «от 14.01.2026» и любую полную дату, кроме 31 декабря."""

    def replace(match: re.Match[str]) -> str:
        prefix = text[max(0, match.start() - 6) : match.start()]
        if re.search(r"от\s*$", prefix, re.IGNORECASE):
            return " "
        parsed = period_end(match.group(0))
        if parsed is not None and parsed.day == 31 and parsed.month == 12:
            return match.group(0)
        return " "

    return _FULL_DATE_RE.sub(replace, text)


def date_not_before_issue(work_date: date | None, issued: date | None) -> date | None:
    """Год из скана раньше приказа не является сроком работ."""
    if work_date is not None and issued is not None and work_date < issued:
        return None
    return work_date


def keep_work_raw(raw: str, issued: date | None) -> str:
    """Не оставлять текст срока, если его конец раньше даты приказа."""
    end = period_end(raw)
    if issued is not None and end is not None and end < issued:
        return ""
    return raw


def _ocr_no_need(text: str) -> bool:
    """OCR часто вставляет мусор между «отсутствует» и «необходимость»."""
    folded = (text or "").casefold().replace("ё", "е")
    left = folded.find("отсутств")
    right = folded.find("необходим")
    return left >= 0 and right > left and right - left <= 120


def work_period(section: str) -> tuple[str, date | None]:
    """Текст срока и его последний день, если период можно прочитать."""
    text = _SPACE_RE.sub(" ", section or "").strip()
    if not text:
        return "", None
    if _NO_NEED_RE.search(text) or is_no_need(text) or _ocr_no_need(text):
        return NO_NEED_TEXT, None
    if re.search(r"не\s+требуется", text, re.IGNORECASE):
        return "не требуется", None
    text = _without_foreign_dates(text)
    found_range = _RANGE_RE.search(text)
    if found_range:
        raw = re.sub(r"\s+", "", found_range.group(0))
        raw = raw.replace("–", "-").replace("—", "-")
        return raw, period_end(raw)
    found_date = _work_full_date(text)
    if found_date:
        return found_date, period_end(found_date)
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


def _folded(text: str) -> str:
    prepared = (text or "").translate(_LOOKALIKE_LETTERS).replace("\n", " ")
    return _SPACE_RE.sub(" ", prepared).casefold().replace("ё", "е")


def works_section_ready(text: str) -> bool:
    folded = _folded(text)
    return _MARK_PROJECT in folded and _MARK_PRODUCTION in folded


def prepare_ocr_text(text: str) -> str:
    """Склеить строки скана и заменить латинские буквы, похожие на русские."""
    return _folded(text)


def pages_until_works(page_texts: list[str]) -> list[str]:
    """Страницы до блока сроков и одна следующая: дата может быть под заголовком."""
    kept: list[str] = []
    follow = False
    for page in page_texts:
        if follow:
            kept.append(page)
            break
        kept.append(page)
        if works_section_ready("\n".join(kept)):
            follow = True
    return kept


def text_layer(path: Path, *, ocr: bool = False, fold: bool = True) -> str:
    extracted = _pdf_text(path)
    if not ocr or works_section_ready(extracted) or len(extracted.strip()) > 80:
        return extracted
    recognized = ocr_until_works(path, fold=fold)
    return recognized or extracted


def _pdf_text(path: Path) -> str:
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


def _tesseract() -> tuple[str, dict[str, str]]:
    env = os.environ.copy()
    env["OMP_THREAD_LIMIT"] = "1"
    binary = shutil.which("tesseract") or ""
    if binary:
        return binary, env
    root = Path.home() / ".local" / "tesseract"
    local = root / "usr" / "bin" / "tesseract"
    if not local.is_file():
        return "", env
    lib = root / "usr" / "lib" / "x86_64-linux-gnu"
    data = root / "usr" / "share" / "tesseract-ocr" / "4.00" / "tessdata"
    env["LD_LIBRARY_PATH"] = str(lib) + (
        f":{env['LD_LIBRARY_PATH']}" if env.get("LD_LIBRARY_PATH") else ""
    )
    env["TESSDATA_PREFIX"] = str(data)
    return str(local), env


def _page_count(path: Path) -> int:
    try:
        info = subprocess.run(
            ["pdfinfo", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0
    for line in info.stdout.splitlines():
        if line.startswith("Pages:"):
            try:
                return int(line.split()[1])
            except (IndexError, ValueError):
                return 0
    return 0


def _ocr_page(path: Path, page: int, binary: str, env: dict[str, str], folder: Path) -> str:
    image = folder / f"p{page}.png"
    try:
        rendered = subprocess.run(
            [
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-png",
                "-r",
                _OCR_DPI,
                "-gray",
                "-singlefile",
                str(path),
                str(image.with_suffix("")),
            ],
            check=False,
            capture_output=True,
            timeout=40,
        )
        if rendered.returncode != 0 or not image.exists():
            return ""
        result = subprocess.run(
        [binary, str(image), "stdout", "-l", "rus", "--psm", "6"],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=40,
        env=env,
    )
    except (OSError, subprocess.TimeoutExpired):
        logger.info("Не удалось распознать страницу %s файла %s", page, path.name)
        return ""
    finally:
        image.unlink(missing_ok=True)
    return (result.stdout or "") if result.returncode == 0 else ""


def ocr_until_works(
    path: Path,
    *,
    max_pages: int = _OCR_MAX_PAGES,
    fold: bool = True,
) -> str:
    """Распознать страницы скана, пока не найден блок сроков. Весь файл не читать."""
    if not path.exists():
        return ""
    binary, env = _tesseract()
    if not binary:
        logger.info("Tesseract не найден, скан %s пропущен", path.name)
        return ""
    total = _page_count(path)
    if total <= 0:
        return ""
    pages: list[str] = []
    follow = False
    with tempfile.TemporaryDirectory(prefix="okn-ocr-") as tmp:
        folder = Path(tmp)
        for number in range(1, min(total, max_pages) + 1):
            pages.append(_ocr_page(path, number, binary, env, folder))
            if follow:
                break
            if works_section_ready("\n".join(pages)):
                follow = True
    pages_text = "\n".join(pages_until_works(pages))
    if not fold:
        return pages_text.translate(_LOOKALIKE_LETTERS).strip()
    return prepare_ocr_text(pages_text)


def materials_root() -> Path:
    """Каталог с PDF: OKN_MATERIALS или materials рядом с репозиторием."""
    configured = os.getenv("OKN_MATERIALS")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[3] / "materials"


def resolve_pdf_path(source: str) -> Path | None:
    """Найти PDF по записанному пути, относительному corpus/ или хвосту corpus/."""
    raw = (source or "").strip()
    if not raw.lower().endswith(".pdf"):
        return None
    direct = Path(raw)
    if direct.is_file():
        return direct
    root = materials_root()
    normalized = raw.replace("\\", "/")
    relative = Path(normalized)
    if not relative.is_absolute():
        candidate = root / relative
        if candidate.is_file():
            return candidate
    marker = "corpus/"
    index = normalized.find(marker)
    if index >= 0:
        candidate = root / normalized[index:]
        if candidate.is_file():
            return candidate
    return None


def document_pdf(document) -> Path | None:
    found = resolve_pdf_path(getattr(document, "source_path", "") or "")
    if found is not None:
        return found
    upload = getattr(document, "file", None)
    name = getattr(upload, "name", "") or ""
    if name.lower().endswith(".pdf"):
        try:
            path = Path(upload.path)
        except (ValueError, OSError):
            return None
        if path.is_file():
            return path
    return None


def apply_order_text(obligation: Obligation, *, ocr: bool = False) -> bool:
    """Заполнить пустые поля из текста PDF. Уже вписанное не меняется."""
    from heritage.services.orders import normalize_work, sync_deadline_from_works

    path = document_pdf(obligation.document)
    if path is None:
        return False
    facts = facts_from_order_text(text_layer(path, ocr=ocr))
    changed = False
    heritage_object = obligation.object
    number = facts["registration_number"] or ""
    if number and not (heritage_object.registration_number or "").strip():
        heritage_object.registration_number = number[:120]
        heritage_object.save(update_fields=["registration_number", "updated_at"])
        changed = True
    fields: list[str] = []
    issued = obligation.issued_date
    if facts["project_works_raw"] and not (obligation.project_works_raw or "").strip():
        raw, parsed = normalize_work(facts["project_works_raw"], facts["project_works_date"])
        raw = keep_work_raw(raw, issued)
        parsed = date_not_before_issue(parsed, issued)
        if raw:
            obligation.project_works_raw = raw
            obligation.project_works_date = parsed
            fields.extend(["project_works_raw", "project_works_date"])
    if facts["production_works_raw"] and not (obligation.production_works_raw or "").strip():
        raw, parsed = normalize_work(
            facts["production_works_raw"],
            facts["production_works_date"],
        )
        raw = keep_work_raw(raw, issued)
        parsed = date_not_before_issue(parsed, issued)
        if raw:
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
            end = date_not_before_issue(
                period_end(obligation.project_works_raw),
                obligation.issued_date,
            )
            if end is not None:
                obligation.project_works_date = end
                fields.append("project_works_date")
        if obligation.production_works_date is None:
            end = date_not_before_issue(
                period_end(obligation.production_works_raw),
                obligation.issued_date,
            )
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


def _fill_one(pk) -> dict:
    from django.db import close_old_connections

    close_old_connections()
    try:
        obligation = Obligation.objects.select_related("document", "object").get(pk=pk)
        had_project = bool((obligation.project_works_raw or "").strip())
        had_production = bool((obligation.production_works_raw or "").strip())
        apply_order_text(obligation, ocr=True)
        filled = (bool((obligation.project_works_raw or "").strip()) and not had_project) or (
            bool((obligation.production_works_raw or "").strip()) and not had_production
        )
        return {
            "order_number": obligation.order_number,
            "name": obligation.object.name,
            "project": obligation.project_works_raw,
            "project_date": obligation.project_works_date,
            "production": obligation.production_works_raw,
            "production_date": obligation.production_works_date,
            "filled": filled,
        }
    except Exception:
        logger.exception("Не удалось прочитать приказ %s", pk)
        return {
            "order_number": "",
            "name": "",
            "project": "",
            "project_date": None,
            "production": "",
            "production_date": None,
            "filled": False,
        }
    finally:
        close_old_connections()


def fill_order_texts(
    *,
    limit: int | None = 10,
    active_only: bool = True,
    workers: int = 4,
    progress=None,
) -> dict:
    """Прочитать сроки действующих приказов. Без limit обходит все подходящие."""
    from concurrent.futures import ThreadPoolExecutor, as_completed

    from django.db.models import F, Q

    from heritage.models import ACTIVE_OBLIGATION_STATUSES, LegalStatus
    from heritage.services.notices import sync_staff_notices

    queryset = Obligation.objects.filter(
        Q(project_works_raw="") | Q(production_works_raw="")
    )
    if active_only:
        queryset = queryset.filter(
            legal_status=LegalStatus.ACTIVE,
            status__in=ACTIVE_OBLIGATION_STATUSES,
        )
    ids = list(
        queryset.order_by(F("issued_date").desc(nulls_last=True), "created_at").values_list(
            "pk", flat=True
        )
    )
    if limit is not None:
        ids = ids[:limit]
    stats: dict = {"seen": 0, "filled": 0, "unchanged": 0, "reports": []}
    if not ids:
        stats["dated"] = backfill_period_ends()
        stats["notices"] = sync_staff_notices()
        return stats
    pool_size = max(1, min(workers, len(ids)))
    with ThreadPoolExecutor(max_workers=pool_size) as pool:
        futures = [pool.submit(_fill_one, pk) for pk in ids]
        for future in as_completed(futures):
            row = future.result()
            stats["seen"] += 1
            stats["reports"].append(row)
            if row["filled"]:
                stats["filled"] += 1
            else:
                stats["unchanged"] += 1
            if progress is not None:
                progress(stats["seen"], len(ids), row)
    stats["dated"] = backfill_period_ends()
    stats["notices"] = sync_staff_notices()
    return stats
