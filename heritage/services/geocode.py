"""Координаты только по адресу, который уже лежит в карточке.

Геокодер не ставит центр города, района или области. В карту попадает
ответ уровня дома или улицы внутри Новгородской области.
"""

from __future__ import annotations

import json
import logging
import re
import time
import urllib.parse
import urllib.request
from decimal import Decimal

from heritage.models import HeritageObject

logger = logging.getLogger(__name__)

NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
USER_AGENT = "OKN-Inspector/1.0 (Novgorod heritage inspection)"
SOURCE = "nominatim"

HOUSE_TYPES = frozenset(
    {
        "house",
        "building",
        "apartments",
        "detached",
        "terrace",
        "semidetached_house",
        "bungalow",
        "cabin",
        "farm",
        "hotel",
    }
)
STREET_TYPES = frozenset(
    {
        "road",
        "street",
        "pedestrian",
        "footway",
        "path",
        "living_street",
        "unclassified",
        "tertiary",
        "secondary",
        "primary",
        "service",
        "trunk",
        "square",
    }
)
PLACE_TYPES = frozenset(
    {
        "city",
        "town",
        "village",
        "hamlet",
        "municipality",
        "county",
        "state",
        "administrative",
        "suburb",
        "neighbourhood",
        "quarter",
        "city_district",
        "district",
        "region",
        "country",
        "postcode",
        "island",
        "isolated_dwelling",
    }
)

_SPACE_RE = re.compile(r"\s+")
_ADDRESS_MARK_RE = re.compile(
    r"по адресу(?:\s*\([^)]*\))?\s*:\s*",
    re.IGNORECASE,
)
_CUT_RE = re.compile(
    r"(?:Приказ\s+от|входящ\w*|включ\w*|в единый государственный)",
    re.IGNORECASE,
)
_STREET_PREFIX_RE = re.compile(
    r"(?:улица|ул\.|переулок|пер\.|проспект|пр-кт|пр\.|набережная|наб\.|"
    r"площадь|пл\.|шоссе|ш\.|проезд|бульвар|сквер|линия)\s+[^,;]+",
    re.IGNORECASE,
)
_STREET_SUFFIX_RE = re.compile(
    r"[^,;]+?\s+(?:улица|ул\.|переулок|пер\.|проспект|пр-кт|пр\.|"
    r"набережная|наб\.|площадь|пл\.|шоссе|ш\.)\b",
    re.IGNORECASE,
)
_HOUSE_RE = re.compile(
    r"(?:дом|д\.|строение)\s*(\d+\s*[а-яa-z]?(?:\s*/\s*\d+)?)",
    re.IGNORECASE,
)
_TAIL_HOUSE_RE = re.compile(
    r",\s*(\d+\s*/\s*\d+|\d+\s*[а-яa-z]?)\s*[\"»]?\s*$",
    re.IGNORECASE,
)


def _piece(value: str) -> str:
    return _SPACE_RE.sub(" ", value).strip(" ,.;\"«»")


def address_query(stored: str) -> str:
    """Населённый пункт, улица и дом. Длинный административный хвост геокодер не разбирает."""

    text = _SPACE_RE.sub(" ", (stored or "").strip())
    marker = _ADDRESS_MARK_RE.search(text)
    if marker:
        text = text[marker.end() :]
    cut = _CUT_RE.search(text)
    if cut:
        text = text[: cut.start()]
    text = text.strip(" ,.;")
    settlements = re.findall(r"(?:г\.|город)\s+([^,;]+)", text, flags=re.IGNORECASE)
    if not settlements:
        settlements = re.findall(r"(?:село|с\.)\s+([^,;]+)", text, flags=re.IGNORECASE)
    if not settlements:
        settlements = re.findall(
            r"(?:деревня|(?<!\w)д\.)\s+([А-ЯЁA-Z][^,;\d][^,;]*)",
            text,
        )
    settlement = _piece(settlements[-1]) if settlements else ""
    street_match = _STREET_PREFIX_RE.search(text) or _STREET_SUFFIX_RE.search(text)
    street = _piece(street_match.group(0)) if street_match else ""
    if street and settlement:
        settlement = _piece(re.sub(re.escape(street), "", settlement, flags=re.IGNORECASE))
    if not settlement and re.search(r"Великий Новгород", text, flags=re.IGNORECASE):
        settlement = "Великий Новгород"
    house_match = _HOUSE_RE.search(text)
    house = _piece(house_match.group(1)) if house_match else ""
    house = re.sub(r"(\d)\s+([а-яa-z])", r"\1\2", house, flags=re.IGNORECASE)
    if not house and street:
        tail = _TAIL_HOUSE_RE.search(text)
        house = _piece(tail.group(1)) if tail else ""
    if not street and not house:
        return ""
    return ", ".join(part for part in (settlement, street, house) if part)


def _blob(hit: dict) -> str:
    address = hit.get("address") or {}
    parts = [
        address.get("state") or "",
        address.get("county") or "",
        address.get("city") or "",
        address.get("town") or "",
        hit.get("display_name") or "",
    ]
    return " ".join(parts).casefold()


def precision_of(hit: dict) -> str:
    """Вернуть house, street или пустую строку, если точку писать нельзя."""

    try:
        lat = float(hit["lat"])
        lon = float(hit["lon"])
    except (KeyError, TypeError, ValueError):
        return ""
    if not (57.0 <= lat <= 59.95 and 29.0 <= lon <= 37.6):
        return ""
    if "новгород" not in _blob(hit):
        return ""
    address = hit.get("address") or {}
    addresstype = str(hit.get("addresstype") or "").casefold()
    category = str(hit.get("category") or hit.get("class") or "").casefold()
    kind = str(hit.get("type") or "").casefold()
    house_number = str(address.get("house_number") or "").strip()
    if not house_number and (addresstype in PLACE_TYPES or kind in PLACE_TYPES):
        return ""
    if house_number or addresstype in HOUSE_TYPES or kind in HOUSE_TYPES:
        return "house"
    if category == "building" and kind not in PLACE_TYPES and addresstype not in PLACE_TYPES:
        return "house"
    if category == "highway" or addresstype in STREET_TYPES or kind in STREET_TYPES:
        return "street"
    return ""


def fetch_nominatim(query: str) -> list[dict]:
    params = urllib.parse.urlencode(
        {
            "q": query,
            "format": "jsonv2",
            "addressdetails": 1,
            "limit": 5,
            "countrycodes": "ru",
        }
    )
    request = urllib.request.Request(
        f"{NOMINATIM_URL}?{params}",
        headers={"User-Agent": USER_AGENT, "Accept-Language": "ru"},
    )
    with urllib.request.urlopen(request, timeout=20) as response:
        payload = json.loads(response.read().decode())
    return payload if isinstance(payload, list) else []


def _choose(hits: list[dict]) -> tuple[str, dict] | None:
    for hit in hits:
        precision = precision_of(hit)
        if precision:
            return precision, hit
    return None


def _coord(value: object) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.000001"))


def geocode_objects(*, fetcher=fetch_nominatim, pause: float = 1.1, clock=time.sleep) -> dict:
    """Записать дом или улицу. Уже найденную точку повторный запуск не затирает."""

    stats = {"seen": 0, "skipped": 0, "house": 0, "street": 0, "missed": 0, "errors": 0}
    pending = HeritageObject.objects.exclude(address="").order_by("pk")
    asked = False
    for item in pending.iterator():
        stats["seen"] += 1
        stored = dict(item.metadata or {})
        previous = stored.get("geocode") or {}
        precise = previous.get("precision") in {"house", "street"}
        if precise and item.lat is not None and item.lon is not None:
            stats["skipped"] += 1
            continue
        query = address_query(item.address)
        if len(query) < 8:
            stats["missed"] += 1
            continue
        if asked and pause:
            clock(pause)
        asked = True
        try:
            hits = fetcher(query)
        except Exception:
            logger.exception("Геокодер не ответил: %s", query)
            stats["errors"] += 1
            continue
        chosen = _choose(hits if isinstance(hits, list) else [])
        if chosen is None:
            stored["geocode"] = {
                "source": SOURCE,
                "precision": "",
                "query": item.address,
                "label": "",
            }
            item.metadata = stored
            item.save(update_fields=["metadata", "updated_at"])
            stats["missed"] += 1
            continue
        precision, hit = chosen
        item.lat = _coord(hit["lat"])
        item.lon = _coord(hit["lon"])
        stored["geocode"] = {
            "source": SOURCE,
            "precision": precision,
            "query": item.address,
            "label": str(hit.get("display_name") or ""),
        }
        item.metadata = stored
        item.save(update_fields=["lat", "lon", "metadata", "updated_at"])
        stats[precision] += 1
    return stats
