"""Место из текста адреса. Поле region у загруженных объектов одно и то же."""

from __future__ import annotations

import re

from django.db.models import QuerySet

UNKNOWN = "Место не указано"
OBLAST = "Новгородская область"

# Сначала более длинные названия, чтобы «Великий Новгород» не распался на район.
_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"велик\w*\s+новгород", re.IGNORECASE), "Великий Новгород"),
    (re.compile(r"старая\s+русса|старорусск", re.IGNORECASE), "Старорусский район"),
    (re.compile(r"борович", re.IGNORECASE), "Боровичский район"),
    (re.compile(r"валдай", re.IGNORECASE), "Валдайский район"),
    (re.compile(r"шимск", re.IGNORECASE), "Шимский район"),
    (re.compile(r"окулов", re.IGNORECASE), "Окуловский район"),
    (re.compile(r"любытин", re.IGNORECASE), "Любытинский район"),
    (re.compile(r"крестец", re.IGNORECASE), "Крестецкий район"),
    (re.compile(r"чудов", re.IGNORECASE), "Чудовский район"),
    (re.compile(r"маловишер|малая\s+вишера", re.IGNORECASE), "Маловишерский район"),
    (re.compile(r"солецк|сольц", re.IGNORECASE), "Солецкий район"),
    (re.compile(r"хвойн", re.IGNORECASE), "Хвойнинский район"),
    (re.compile(r"волотов", re.IGNORECASE), "Волотовский район"),
    (re.compile(r"демьян|демян", re.IGNORECASE), "Демянский район"),
    (re.compile(r"парфин", re.IGNORECASE), "Парфинский район"),
    (re.compile(r"пестов", re.IGNORECASE), "Пестовский район"),
    (re.compile(r"поддор", re.IGNORECASE), "Поддорский район"),
    (re.compile(r"мошен", re.IGNORECASE), "Мошенской район"),
    (re.compile(r"батец", re.IGNORECASE), "Батецкий район"),
    (re.compile(r"марёв|марев", re.IGNORECASE), "Марёвский район"),
    (
        re.compile(r"новгородск\w*\s+(?:район|муниципальн)", re.IGNORECASE),
        "Новгородский район",
    ),
)


def municipality(address: str | None) -> str:
    text = address or ""
    for pattern, label in _RULES:
        if pattern.search(text):
            return label
    return ""


def shown_place(address: str | None, region: str | None) -> str:
    found = municipality(address)
    if found:
        return found
    text = (region or "").strip()
    return text or UNKNOWN


def place_matches(address: str | None, region: str | None, selected: str) -> bool:
    if not selected:
        return True
    found = municipality(address)
    stored = (region or "").strip()
    if selected == UNKNOWN:
        return not found and stored in {"", OBLAST}
    if found == selected:
        return True
    return not found and stored == selected


def place_choices(queryset: QuerySet) -> list[str]:
    model_name = queryset.model.__name__
    if model_name == "Obligation":
        rows = queryset.values_list("object__address", "object__region")
    else:
        rows = queryset.values_list("address", "region")
    found: set[str] = set()
    unknown = False
    for address, region in rows.iterator():
        name = municipality(address)
        stored = (region or "").strip()
        if name:
            found.add(name)
        elif stored and stored != OBLAST:
            found.add(stored)
        else:
            unknown = True
    choices = sorted(found, key=str.casefold)
    if unknown:
        choices.append(UNKNOWN)
    return choices


def filter_by_place(queryset: QuerySet, selected: str) -> QuerySet:
    if not selected:
        return queryset
    model_name = queryset.model.__name__
    if model_name == "Obligation":
        rows = queryset.values_list("pk", "object__address", "object__region")
    else:
        rows = queryset.values_list("pk", "address", "region")
    matched = [
        pk
        for pk, address, region in rows.iterator()
        if place_matches(address, region, selected)
    ]
    return queryset.filter(pk__in=matched)
