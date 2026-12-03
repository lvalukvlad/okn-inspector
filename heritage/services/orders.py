"""Приказы: разбор карточки сайта, сроки работ и сохранение по рег. номеру."""

from __future__ import annotations

import csv
import os
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from heritage.demo_catalog import AUTHORITY
from heritage.models import (
    NO_NEED_TEXT,
    ConditionLevel,
    Document,
    DocumentStatus,
    HeritageObject,
    LegalStatus,
    Obligation,
    ObligationStatus,
    is_no_need,
)


def materials_root() -> Path:
    """Каталог с PDF: OKN_MATERIALS или materials рядом с репозиторием."""
    configured = os.getenv("OKN_MATERIALS")
    if configured:
        return Path(configured).expanduser()
    return Path(__file__).resolve().parents[3] / "materials"


MATERIALS = materials_root()
DEFAULT_MANIFEST = MATERIALS / "corpus" / "manifest.csv"


def corpus_source_path(local_path: str) -> str:
    """Путь из манифеста без каталога конкретной машины."""
    raw = (local_path or "").strip().replace("\\", "/")
    if not raw:
        return ""
    marker = "corpus/"
    index = raw.find(marker)
    if index >= 0:
        return raw[index:][:1000]
    path = Path(raw)
    if path.is_absolute():
        try:
            return path.relative_to(materials_root()).as_posix()[:1000]
        except ValueError:
            return raw[:1000]
    return raw[:1000]
ORDER_YEARS = 5

_SPACE_RE = re.compile(r"\s+")
_NAME_RE = re.compile(r"«([^»]+)»")
_ADDRESS_MARK_RE = re.compile(
    r"по адресу(?:\s*\([^)]*\))?\s*:\s*",
    re.IGNORECASE,
)
_ADDRESS_CUT_RE = re.compile(
    r"(?:Приказ\s+от|входящ\w*|включ\w*\s+в|"
    r"в\s+единый\s+государственн\w*|единый\s+государственн\w*|"
    r"об\s+утверждении\s+границ)",
    re.IGNORECASE,
)
_ADDRESS_STUB_RE = re.compile(
    r"^(?:н|но|нов|новг|новго|новгор|новгород(?:ск\w*)?|"
    r"новгородская(?:\s+облас\w*)?)$",
    re.IGNORECASE,
)
_CATEGORY_RE = re.compile(
    r"(федерального|регионального|местного(?:\s*\([^)]*\))?)\s+значения",
    re.IGNORECASE,
)
_KIND_RE = re.compile(r"значения\s*\(([^)]+)\)", re.IGNORECASE)
_ORDER_DATE_RE = re.compile(r"Приказ\s+от\s+(\d{2}\.\d{2}\.\d{4})", re.IGNORECASE)
_ORDER_NUMBER_RE = re.compile(r"№\s*(\d+)")
_DATE_FORMATS = ("%Y-%m-%d", "%d.%m.%Y", "%d/%m/%Y")
_KIND_WORDS = {
    "памятника": "памятник",
    "памятник": "памятник",
    "ансамбля": "ансамбль",
    "ансамбль": "ансамбль",
    "ансамоля": "ансамбль",
    "достопримечательного места": "достопримечательное место",
    "достопримечательное место": "достопримечательное место",
}
_LEVEL_LABELS = {
    "федеральное": "федеральный",
    "региональное": "региональный",
    "местное": "местный",
}
_TYPE_WORDS = {
    "амбар": "амбар",
    "ансамбль": "ансамбль",
    "башня": "башня",
    "гимназия": "гимназия",
    "гостиница": "гостиница",
    "дача": "дача",
    "двор": "двор",
    "дом": "дом",
    "здание": "здание",
    "здания": "здание",
    "казарма": "казарма",
    "колокольня": "колокольня",
    "комплекс": "комплекс",
    "конюшня": "конюшня",
    "корпус": "корпус",
    "кухня-столовая": "кухня-столовая",
    "лавка": "лавка",
    "лавки": "лавка",
    "ледник": "ледник",
    "магазин": "магазин",
    "манеж": "манеж",
    "могила": "могила",
    "монастырь": "монастырь",
    "монумент": "монумент",
    "ограда": "ограда",
    "павильон": "павильон",
    "памятник": "памятник",
    "парк": "парк",
    "погреб": "погреб",
    "подворье": "подворье",
    "постройка": "постройка",
    "руины": "руины",
    "сад": "сад",
    "сарай": "сарай",
    "склад": "склад",
    "собор": "собор",
    "столовая": "столовая",
    "танк": "танк",
    "усадьба": "усадьба",
    "флигель": "флигель",
    "хоз.постройка": "постройка",
    "хозпостройка": "постройка",
    "часовня": "часовня",
    "церковь": "церковь",
    "школа": "школа",
    "электростанция": "электростанция",
}


@dataclass
class ParsedTitle:
    name: str
    address: str
    category: str
    level: str
    kind: str
    issued_date: date | None


@dataclass
class OrderMatch:
    mode: str
    heritage_object: HeritageObject | None = None
    obligation: Obligation | None = None
    previous: list[Obligation] | None = None

    @property
    def hint(self) -> str:
        if self.mode == "missing_reg":
            return (
                "Регистрационный номер не указан. Совпадение проверить нельзя, "
                "карточка сохранится как новый объект."
            )
        if self.mode == "update" and self.obligation is not None:
            number = self.obligation.order_number or "без номера"
            return (
                f"Найден приказ №{number} с тем же регистрационным номером. "
                "«Сохранить» обновит эту карточку."
            )
        if self.mode == "branch" and self.heritage_object is not None:
            numbers = ", ".join(
                item.order_number or "без номера" for item in (self.previous or [])
            )
            return (
                f"Объект «{self.heritage_object.name}» уже есть. "
                f"Действующий приказ: №{numbers or '—'}. "
                "«Сохранить как новый» добавит приказ и отметит предыдущий неактуальным."
            )
        if self.heritage_object is None:
            return (
                "Объекта с таким регистрационным номером нет. "
                "«Сохранить» создаст новую карточку."
            )
        return (
            "«Сохранить» запишет приказ "
            "на найденный объект."
        )


class OrderConflict(Exception):
    def __init__(self, message: str, match: OrderMatch):
        super().__init__(message)
        self.match = match


def add_years(value: date, years: int = ORDER_YEARS) -> date:
    try:
        return value.replace(year=value.year + years)
    except ValueError:
        return value.replace(year=value.year + years, day=28)


def number_from_title(title: str) -> str:
    """Первый номер вида «№ 123» в названии. Пустая строка, если его нет."""
    match = _ORDER_NUMBER_RE.search(title or "")
    return match.group(1) if match else ""


def order_number_from_text(text: str, filename: str = "") -> str:
    """Номер приказа из шапки, не из ссылки на закон. Иначе число в начале имени файла."""

    head = text or ""
    preamble = re.search(r"в\s+соответствии", head, re.IGNORECASE)
    if preamble:
        head = head[: preamble.start()]
    for match in _ORDER_NUMBER_RE.finditer(head):
        tail = head[match.end() : match.end() + 8]
        if re.match(r"\s*[-–—]?\s*(?:фз|оз)\b", tail, re.IGNORECASE):
            continue
        return match.group(1)
    stem = Path(filename or "").stem
    named = re.match(r"(\d{1,4})(?:\s|$)", stem)
    if named is None:
        return ""
    number = named.group(1)
    if len(number) == 4 and 1900 <= int(number) <= 2100:
        return ""
    return number


def backfill_order_numbers() -> int:
    """Заполнить пустой номер из названия. Уже записанный номер не меняется."""
    updated = 0
    pending = Obligation.objects.filter(order_number="").exclude(site_title="")
    for obligation in pending.iterator():
        number = number_from_title(obligation.site_title)
        if not number:
            continue
        obligation.order_number = number[:50]
        obligation.save(update_fields=["order_number", "updated_at"])
        updated += 1
    return updated


def parse_date(value: str | date | None) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if not text or is_no_need(text):
        return None
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text[:10], fmt).date()
        except ValueError:
            continue
    return None


def normalize_work(
    raw: str | None,
    explicit: date | None = None,
) -> tuple[str, date | None]:

    from heritage.services.order_text import period_end

    text = (raw or "").strip()

    # Пустой срок.
    if not text:
        return "", None

    # Работы не требуются.
    if is_no_need(text):
        return NO_NEED_TEXT, None

    if text.casefold() in (
        "постоянно",
        "не требуется",
        "не предусмотрено",
        "бессрочно",
    ):
        return text, None

    # Диапазон годов: 2025-2028, 2025–2028.
    match = re.fullmatch(
        r"(\d{4})\s*[-–—]\s*(\d{4})",
        text,
    )

    if match:
        start_year = int(match.group(1))
        end_year = int(match.group(2))

        if 1 <= start_year <= end_year <= 9999:
            return text, date(end_year, 12, 31)

        return text, None

    # Один год: 2028.
    if re.fullmatch(r"\d{4}", text):
        year = int(text)

        if 1 <= year <= 9999:
            return text, date(year, 12, 31)

        return text, None

    # Конкретная дата или срок внутри текста:
    # "До 2032 года включительно"
    # "2028 год"
    # "До 15.06.2027"
    calculated_date = parse_date(text) or period_end(text)

    if calculated_date is not None:
        return text, calculated_date

    # Ранее извлечённая дата, если срок
    # невозможно определить из текста.
    return text, explicit

def canonical_kind(raw: str) -> str:
    """В карточке сайта только три вида. «Ансамоля» — опечатка «ансамбль»."""
    text = (raw or "").strip().casefold().replace("ё", "е")
    return _KIND_WORDS.get(text, "")


def level_label(category: str) -> str:
    return _LEVEL_LABELS.get((category or "").strip(), category or "")


def type_from_name(name: str) -> str:
    """Первое слово названия, если это тип из корпуса. «Приказ» типом не является."""
    parts = (name or "").replace("ё", "е").split()
    if not parts:
        return ""
    word = parts[0].casefold().strip(".,;:«»()")
    if word in {"хоз", "хоз."} and len(parts) > 1 and parts[1].casefold().startswith("построй"):
        return "постройка"
    return _TYPE_WORDS.get(word, "")


def clean_address(raw: str) -> str:
    """Оставить место, улицу и дом. Текст приказа и хвост реестра убрать."""

    text = _SPACE_RE.sub(" ", (raw or "").strip())
    marks = list(_ADDRESS_MARK_RE.finditer(text))
    if marks:
        text = text[marks[-1].end() :]
    cut = _ADDRESS_CUT_RE.search(text)
    if cut:
        text = text[: cut.start()]
    text = text.strip(" ,.;")
    if not text or _ADDRESS_STUB_RE.match(text):
        return ""
    return text[:1000]


_ADDRESS_STOP_RE = re.compile(
    r"в\s+соответствии|приказываю|согласно\s+приложени|"
    r"градостроительн|проектн\w*\s+работ|производствен\w*\s+работ",
    re.IGNORECASE,
)


def address_from_order(text: str) -> str:
    """Адрес из первой пометки «по адресу», без предмета охраны и сроков работ."""

    for mark in _ADDRESS_MARK_RE.finditer(text or ""):
        rest = (text or "")[mark.end() : mark.end() + 400]
        stop = _ADDRESS_STOP_RE.search(rest)
        if stop:
            rest = rest[: stop.start()]
        cleaned = clean_address("по адресу: " + rest)
        cleaned = re.sub(r"\bг\s*,", "г.", cleaned)
        if cleaned:
            return cleaned
    return ""


def clean_stored_addresses() -> int:
    """Перезаписать адреса, в которых остался заголовок приказа или хвост реестра."""

    updated = 0
    pending = HeritageObject.objects.exclude(address="").iterator()
    for item in pending:
        cleaned = clean_address(item.address)
        if cleaned == item.address:
            continue
        item.address = cleaned
        item.save(update_fields=["address", "updated_at"])
        updated += 1
    return updated


def parse_order_title(title: str) -> ParsedTitle:
    text = _SPACE_RE.sub(" ", (title or "").strip())
    name_match = _NAME_RE.search(text)
    category_match = _CATEGORY_RE.search(text)
    kind_match = _KIND_RE.search(text)
    date_match = _ORDER_DATE_RE.search(text)
    category_word = category_match.group(1).casefold() if category_match else ""
    if category_word.startswith("федеральн"):
        category, level = "федеральное", "Федеральный"
    elif category_word.startswith("региональн"):
        category, level = "региональное", "Региональный"
    elif category_word.startswith("местн"):
        category, level = "местное", "Местный"
    else:
        category, level = "", ""
    kind = ""
    if kind_match:
        kind = canonical_kind(kind_match.group(1))
    name = name_match.group(1).strip() if name_match else ""
    if not name:
        name = text[:500]
    address = clean_address(text) if _ADDRESS_MARK_RE.search(text) else ""
    return ParsedTitle(
        name=name[:500],
        address=address[:1000],
        category=category,
        level=level,
        kind=kind[:100],
        issued_date=parse_date(date_match.group(1)) if date_match else None,
    )


def apply_legal_status(obligation: Obligation, today: date | None = None) -> None:
    today = today or timezone.localdate()
    if obligation.issued_date:
        obligation.valid_until = add_years(obligation.issued_date)
    if obligation.legal_status == LegalStatus.VOIDED:
        return
    if obligation.valid_until and obligation.valid_until < today:
        obligation.legal_status = LegalStatus.EXPIRED
    else:
        obligation.legal_status = LegalStatus.ACTIVE


def refresh_expired_orders(today: date | None = None) -> int:
    """Перевести в архив действующие приказы, у которых срок действия уже прошёл.

    Срок работ и ручная отметка «утратил силу» здесь не меняются.
    Обновляются только строки, у которых статус действительно сменится.
    """

    today = today or timezone.localdate()
    return Obligation.objects.filter(
        legal_status=LegalStatus.ACTIVE,
        valid_until__lt=today,
    ).update(legal_status=LegalStatus.EXPIRED, updated_at=timezone.now())


def void_obligation(obligation: Obligation, voided_on: date, reason: str) -> None:
    obligation.legal_status = LegalStatus.VOIDED
    obligation.voided_on = voided_on
    obligation.void_reason = (reason or "").strip()
    obligation.save(
        update_fields=["legal_status", "voided_on", "void_reason", "updated_at"]
    )


def restore_obligation(obligation: Obligation, today: date | None = None) -> None:
    if obligation.legal_status != LegalStatus.VOIDED:
        return
    obligation.voided_on = None
    obligation.void_reason = ""
    obligation.legal_status = LegalStatus.ACTIVE
    apply_legal_status(obligation, today)
    obligation.save(
        update_fields=[
            "legal_status",
            "voided_on",
            "void_reason",
            "valid_until",
            "updated_at",
        ]
    )


def sync_deadline_from_works(
    obligation: Obligation,
    *,
    clear_missing: bool = False,
) -> None:

    dates = [
        item
        for item in (
            obligation.project_works_date,
            obligation.production_works_date,
        )
        if item is not None
    ]

    raws = [
        obligation.project_works_raw,
        obligation.production_works_raw,
    ]

    if dates:
        obligation.deadline = min(dates)
        return

    if any(is_no_need(item) for item in raws) and all(
        is_no_need(item) or not (item or "").strip()
        for item in raws
    ):
        obligation.deadline = None
        return

    if clear_missing:
        obligation.deadline = None


def match_order(
    registration_number: str,
    order_number: str,
    issued_date: date | None = None,
) -> OrderMatch:
    reg = (registration_number or "").strip()
    number = (order_number or "").strip()
    if not reg:
        return OrderMatch(mode="missing_reg")
    heritage_object = (
        HeritageObject.objects.filter(registration_number__iexact=reg)
        .order_by("created_at")
        .first()
    )
    if heritage_object is None:
        return OrderMatch(mode="new")

    same = None
    if number:
        same = (
            heritage_object.obligations
            .filter(
                order_number__iexact=number,
                issued_date=issued_date,
            )
            .order_by("-created_at")
            .first()
        )
    if same is not None:
        return OrderMatch(mode="update", heritage_object=heritage_object, obligation=same)
    previous = list(
        heritage_object.obligations.filter(legal_status=LegalStatus.ACTIVE).order_by(
            "-issued_date",
            "-created_at",
        )
    )
    return OrderMatch(
        mode="branch",
        heritage_object=heritage_object,
        previous=previous,
    )


def _fill_object(heritage_object: HeritageObject, data: dict) -> HeritageObject:
    name = (data.get("object_name") or "").strip()
    if name:
        heritage_object.name = name[:500]
    heritage_object.address = (data.get("address") or "").strip()[:1000]
    heritage_object.category = (data.get("category") or "").strip()[:50]
    heritage_object.kind = canonical_kind(data.get("kind") or heritage_object.kind or "")
    if name and not (heritage_object.object_type or "").strip():
        heritage_object.object_type = type_from_name(name)
    region = (data.get("region") or "").strip()
    if region:
        heritage_object.region = region[:200]
    elif not heritage_object.region:
        heritage_object.region = "Новгородская область"
    reg = (data.get("registration_number") or "").strip()
    heritage_object.registration_number = reg[:120]
    heritage_object.save()
    return heritage_object


def _fill_obligation(obligation: Obligation, data: dict) -> Obligation:
    from heritage.services.order_text import date_not_before_issue

    project_raw, project_date = normalize_work(
        data.get("project_works_raw"),
        parse_date(data.get("project_works_date")),
    )

    production_raw, production_date = normalize_work(
        data.get("production_works_raw"),
        parse_date(data.get("production_works_date")),
    )

    obligation.order_number = (data.get("order_number") or "").strip()[:50]
    obligation.issued_date = parse_date(data.get("issued_date"))

    obligation.project_works_raw = project_raw
    obligation.project_works_date = project_date

    if "condition_level" in data:
        obligation.condition_level = (
            data.get("condition_level")
            or ConditionLevel.UNKNOWN
        )

    if "condition_details" in data:
        obligation.condition_details = (
            data.get("condition_details") or ""
        ).strip()

    obligation.production_works_raw = production_raw
    obligation.production_works_date = production_date

    if data.get("authority"):
        obligation.authority = data["authority"]

    if data.get("level"):
        obligation.level = data["level"]

    if data.get("site_title"):
        obligation.site_title = data["site_title"]

    if data.get("source_url"):
        obligation.source_url = data["source_url"]

    if data.get("requirement_type"):
        obligation.requirement_type = data["requirement_type"]
    elif not obligation.requirement_type:
        obligation.requirement_type = "охранное обязательство"

    # Проверяем, что сроки работ не раньше даты приказа.
    obligation.project_works_date = date_not_before_issue(
        obligation.project_works_date,
        obligation.issued_date,
    )

    obligation.production_works_date = date_not_before_issue(
        obligation.production_works_date,
        obligation.issued_date,
    )

    # Определяем актуальность приказа.
    apply_legal_status(obligation)

    # Автоматически рассчитываем ближайший срок.
    sync_deadline_from_works(
        obligation,
        clear_missing=True,
    )

    return obligation

def _object_for_save(match: OrderMatch, data: dict) -> HeritageObject:
    if match.heritage_object is not None and match.mode in {"update", "branch", "new"}:
        if match.mode == "new":
            pass
        else:
            return _fill_object(match.heritage_object, data)
    reg = (data.get("registration_number") or "").strip()
    if reg and match.mode != "missing_reg":
        found = (
            HeritageObject.objects.filter(registration_number__iexact=reg)
            .order_by("created_at")
            .first()
        )
        if found is not None:
            return _fill_object(found, data)
    name = (data.get("object_name") or "").strip() or "Объект без названия"
    heritage_object = HeritageObject.objects.create(
        name=name[:500],
        region=(data.get("region") or "Новгородская область")[:200],
    )
    return _fill_object(heritage_object, data)


@transaction.atomic
def save_order(
    document: Document,
    data: dict,
    *,
    as_new: bool,
) -> Obligation:
    reg = (data.get("registration_number") or "").strip()
    number = (data.get("order_number") or "").strip()

    issued_date = parse_date(data.get("issued_date"))

    match = match_order(reg, number, issued_date)

    if not as_new and match.mode == "branch":
        raise OrderConflict(
            "На этот регистрационный номер уже есть другой приказ. "
            "Нажмите «Сохранить как новый».",
            match,
        )

    if (
        match.mode == "update"
        and match.obligation is not None
    ):
        obligation = match.obligation

        obligation.document = document
        obligation.object = _fill_object(
            match.heritage_object,
            data,
        )

        _fill_obligation(obligation, data)

        obligation.save()

        return obligation

    heritage_object = _object_for_save(match, data)

    obligation = Obligation(
        document=document,
        object=heritage_object,
        status=ObligationStatus.IN_PROGRESS,
    )

    _fill_obligation(obligation, data)

    obligation.save()

    if as_new and reg and obligation.issued_date:
        newer = (
            heritage_object.obligations
            .exclude(pk=obligation.pk)
            .filter(
                legal_status=LegalStatus.ACTIVE,
                issued_date__gt=obligation.issued_date,
            )
            .order_by("-issued_date")
            .first()
        )

        if newer is not None:
            void_obligation(
                obligation,
                newer.issued_date,
                f"Заменён приказом №{newer.order_number} "
                f"от {newer.issued_date:%d.%m.%Y}",
            )

        elif obligation.legal_status == LegalStatus.ACTIVE:
            (
                heritage_object.obligations
                .exclude(pk=obligation.pk)
                .filter(
                    legal_status=LegalStatus.ACTIVE,
                    issued_date__lt=obligation.issued_date,
                )
                .update(
                    legal_status=LegalStatus.VOIDED,
                    voided_on=obligation.issued_date,
                    void_reason=(
                        f"Заменён приказом №{obligation.order_number} "
                        f"от {obligation.issued_date:%d.%m.%Y}"
                    ),
                    updated_at=timezone.now(),
                )
            )

    return obligation


def _requirement_from_title(title: str) -> str:
    folded = title.casefold().replace("ё", "е")
    if "внесении изменений" in folded or "внесение изменений" in folded:
        return "внесение изменений"
    return "охранное обязательство"


def _find_corpus_object(name: str, address: str) -> HeritageObject | None:
    if not name or not address:
        return None
    return (
        HeritageObject.objects.filter(
            name=name,
            address=address,
            metadata__source="igokn",
        )
        .order_by("created_at")
        .first()
    )


def _mark_corpus_status(today: date) -> tuple[int, int]:
    imported = list(
        Obligation.objects.filter(document__doc_id__startswith="igokn-").select_related("object")
    )
    groups: dict[tuple[str, str], list[Obligation]] = {}
    for obligation in imported:
        apply_legal_status(obligation, today)
        obligation.save(update_fields=["valid_until", "legal_status", "updated_at"])
        address = (obligation.object.address or "").strip()
        if not address:
            continue
        key = (obligation.object.name.casefold(), address.casefold())
        groups.setdefault(key, []).append(obligation)
    for items in groups.values():
        items.sort(key=lambda item: (item.issued_date or date.min, item.order_number))
        newest = items[-1]
        canonical = newest.object
        for old in items[:-1]:
            old.object = canonical
            old.save(update_fields=["object", "updated_at"])

            if (
                old.legal_status == LegalStatus.ACTIVE
                and newest.legal_status == LegalStatus.ACTIVE
                and old.issued_date
                and newest.issued_date
                and old.issued_date < newest.issued_date
            ):
                void_obligation(
                    old,
                    newest.issued_date,
                    f"Заменён приказом №{newest.order_number} "
                    f"от {newest.issued_date:%d.%m.%Y}",
                )
        apply_legal_status(newest, today)
        newest.save(update_fields=["valid_until", "legal_status", "updated_at"])
    HeritageObject.objects.filter(metadata__source="igokn", obligations__isnull=True).delete()
    expired = Obligation.objects.filter(
        document__doc_id__startswith="igokn-",
        legal_status=LegalStatus.EXPIRED,
    ).count()
    superseded = Obligation.objects.filter(
        document__doc_id__startswith="igokn-",
        legal_status=LegalStatus.VOIDED,
    ).count()
    return expired, superseded


def _flash_identity(title: str, local_path: str) -> dict[str, str]:
    blob = f"{title} {local_path}".casefold().replace("ё", "е")
    if "важн" in blob:
        return {
            "name": "Важня (Сенные весы)",
            "address": "Новгородская область, Великий Новгород, Сенная площадь, д. 1",
            "category": "региональное",
            "kind": "памятник",
            "level": "Региональный",
            "order_number": "303",
        }
    stem = title or Path(local_path).stem
    prefix = "Охранное обязательство_"
    if stem.startswith(prefix):
        stem = stem[len(prefix) :]
    name = stem.strip(" _") or "Скан без названия"
    return {
        "name": name[:500],
        "address": "",
        "category": "",
        "kind": "",
        "level": "",
        "order_number": "",
    }


def _import_flash_row(row: dict[str, str], stats: dict[str, int]) -> None:
    """Местный скан. Дату не выдумывает, номер пишет только у «Важни»."""
    digest = (row.get("sha256") or "").strip()
    local_path = (row.get("local_path") or "").strip()
    title = (row.get("title") or "").strip()
    if not digest and not local_path:
        stats["skipped"] += 1
        return
    identity = _flash_identity(title, local_path)
    doc_id = f"flash-{digest[:16]}" if digest else f"flash-{Path(local_path).stem}"
    source_path = corpus_source_path(local_path)
    filename = Path(local_path).name if local_path else f"{doc_id}.pdf"
    with transaction.atomic():
        document, _ = Document.objects.update_or_create(
            doc_id=doc_id[:200],
            defaults={
                "filename": filename[:500],
                "source_path": source_path[:1000],
                "document_type": "приказ",
                "content_hash": digest,
                "status": DocumentStatus.UPLOADED,
                "metadata": {"source": "flash"},
            },
        )
        existing = document.obligations.select_related("object").order_by("created_at").first()
        heritage_object = existing.object if existing is not None else None
        if heritage_object is None:
            heritage_object = HeritageObject.objects.filter(external_id=doc_id[:100]).first()
        if heritage_object is None:
            heritage_object = HeritageObject.objects.create(
                external_id=doc_id[:100],
                name=identity["name"],
                metadata={"source": "flash"},
            )
            stats["created"] += 1
        else:
            stats["updated"] += 1
        metadata = dict(heritage_object.metadata or {})
        metadata["source"] = "flash"
        heritage_object.metadata = metadata
        heritage_object.name = identity["name"]
        heritage_object.address = identity["address"]
        heritage_object.category = identity["category"]
        heritage_object.kind = identity["kind"]
        heritage_object.region = heritage_object.region or "Новгородская область"
        if not heritage_object.external_id:
            heritage_object.external_id = doc_id[:100]
        heritage_object.save()
        if existing is None:
            obligation = Obligation(
                document=document,
                object=heritage_object,
                status=ObligationStatus.IN_PROGRESS,
            )
        else:
            obligation = existing
            obligation.object = heritage_object
        number = identity["order_number"] or (existing.order_number if existing else "")
        _fill_obligation(
            obligation,
            {
                "object_name": heritage_object.name,
                "order_number": number,
                "authority": AUTHORITY,
                "level": identity["level"],
                "site_title": title,
                "requirement_type": "охранное обязательство",
            },
        )
        obligation.save()
    stats["rows"] += 1


def import_manifest(
    path: Path | None = None,
    *,
    from_date: date | None = None,
) -> dict[str, int]:
    """Загрузить в базу приказы сайта с даты from_date и местные сканы."""
    manifest = Path(path or DEFAULT_MANIFEST)
    start = from_date or date(2016, 1, 1)
    today = timezone.localdate()
    stats = {
        "rows": 0,
        "created": 0,
        "updated": 0,
        "skipped": 0,
        "expired": 0,
        "superseded": 0,
    }
    with manifest.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            source = (row.get("source") or "").strip()
            if source == "flash":
                _import_flash_row(row, stats)
                continue
            if source != "site":
                stats["skipped"] += 1
                continue
            published = parse_date(row.get("date"))
            parsed = parse_order_title(row.get("title") or "")
            issued = parsed.issued_date or published
            if issued is None or issued < start:
                stats["skipped"] += 1
                continue
            stats["rows"] += 1
            digest = (row.get("sha256") or "").strip()
            title = (row.get("title") or "").strip()
            number = (row.get("number") or "").strip() or number_from_title(title)
            doc_id = f"igokn-{digest[:16]}" if digest else f"igokn-{issued:%Y}-{number}"
            local_path = (row.get("local_path") or "").strip()
            source_path = corpus_source_path(local_path)
            filename = Path(local_path).name if local_path else f"{doc_id}.pdf"
            with transaction.atomic():
                document, _ = Document.objects.update_or_create(
                    doc_id=doc_id,
                    defaults={
                        "filename": filename[:500],
                        "source_path": source_path[:1000],
                        "document_type": "приказ",
                        "content_hash": digest,
                        "status": DocumentStatus.UPLOADED,
                        "metadata": {
                            "source": "igokn",
                            "year": (row.get("year") or "")[:4],
                            "url": row.get("url") or "",
                            "archaeology": row.get("archaeology") or "",
                        },
                    },
                )
                heritage_object = _find_corpus_object(parsed.name, parsed.address)
                existing = (
                    document.obligations.select_related("object").order_by("created_at").first()
                )
                if heritage_object is None and existing is not None:
                    heritage_object = existing.object
                if heritage_object is None:
                    heritage_object = (
                        HeritageObject.objects.filter(external_id=doc_id[:100]).first()
                    )
                if heritage_object is None:
                    heritage_object = HeritageObject.objects.create(
                        external_id=doc_id[:100],
                        name=parsed.name or filename,
                        metadata={"source": "igokn"},
                    )
                metadata = dict(heritage_object.metadata or {})
                metadata["source"] = "igokn"
                heritage_object.metadata = metadata
                heritage_object.name = parsed.name or heritage_object.name
                heritage_object.address = parsed.address
                heritage_object.category = parsed.category
                heritage_object.kind = parsed.kind
                if not (heritage_object.object_type or "").strip():
                    heritage_object.object_type = type_from_name(heritage_object.name)
                heritage_object.region = heritage_object.region or "Новгородская область"
                if not heritage_object.external_id:
                    heritage_object.external_id = doc_id[:100]
                heritage_object.save()
                values = {
                    "object_name": heritage_object.name,
                    "order_number": number,
                    "issued_date": issued,
                    "authority": AUTHORITY,
                    "level": parsed.level,
                    "site_title": title,
                    "source_url": (row.get("url") or "").strip(),
                    "requirement_type": _requirement_from_title(row.get("title") or ""),
                }
                if existing is None:
                    obligation = Obligation(
                        document=document,
                        object=heritage_object,
                        status=ObligationStatus.IN_PROGRESS,
                    )
                    stats["created"] += 1
                else:
                    obligation = existing
                    obligation.object = heritage_object
                    stats["updated"] += 1
                obligation.published_date = published
                _fill_obligation(obligation, values)
                obligation.save()
                from heritage.services.order_text import apply_order_text

                apply_order_text(obligation)
    stats["numbered"] = backfill_order_numbers()
    expired, superseded = _mark_corpus_status(today)
    stats["expired"] = expired
    stats["superseded"] = superseded
    return stats
