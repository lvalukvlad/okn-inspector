"""Приоритетная очередь обязательств и объектов."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Case, Count, F, IntegerField, Min, Q, QuerySet, Value, When
from django.db.models.functions import Cast, NullIf
from django.utils import timezone

from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    LegalStatus,
    Obligation,
    ObligationStatus,
)

ACTIVE_STATUSES = list(ACTIVE_OBLIGATION_STATUSES)


def priority_case(today: date | None = None):
    """Очередь по светофору: просрочка, ≤20, 21–30, дальше зелёная зона."""
    today = today or timezone.localdate()

    return Case(
        When(
            status=ObligationStatus.COMPLETED,
            then=Value(9),
        ),
        When(
            ~Q(legal_status=LegalStatus.ACTIVE),
            then=Value(9),
        ),
        When(deadline__lt=today, then=Value(0)),
        When(deadline__lte=today + timedelta(days=20), then=Value(1)),
        When(deadline__lte=today + timedelta(days=30), then=Value(2)),
        When(deadline__isnull=False, then=Value(3)),
        default=Value(4),
        output_field=IntegerField(),
    )

def execution_rank_case(today: date | None = None):
    """Порядок колонки «Статус исполнения»: истёк, в процессе, выполнено."""
    today = today or timezone.localdate()
    return Case(
        When(status=ObligationStatus.COMPLETED, then=Value(2)),
        When(deadline__lt=today, then=Value(0)),
        default=Value(1),
        output_field=IntegerField(),
    )


def numeric_text(field: str):
    """Целое из строки цифр. Пустая строка и текст становятся пустыми и уходят в конец."""
    return Case(
        When(**{f"{field}__regex": r"^[0-9]+$"}, then=Cast(F(field), IntegerField())),
        default=Value(None),
        output_field=IntegerField(),
    )


def status_case():
    return Case(
        When(
            status=ObligationStatus.IN_PROGRESS,
            then=Value(0),
        ),
        When(
            status=ObligationStatus.COMPLETED,
            then=Value(1),
        ),
        default=Value(2),
        output_field=IntegerField(),
    )


OBLIGATION_SORTS = {
    "order": ("order_number", False, True),
    "object": ("object__name", True, False),
    "address": ("object__address", True, False),
    "category": ("object__category", True, False),
    "project": ("project_works_date", False, False),
    "production": ("production_works_date", False, False),
    "status": ("execution_rank", False, False),
    "valid": ("valid_until", False, False),
    "deadline": ("deadline", False, False),
    "issued": ("issued_date", False, False),
}


def _directed(field: str, direction: str, *, text: bool = False, numeric: bool = False):
    if numeric:
        expr = numeric_text(field)
    elif text:
        expr = NullIf(F(field), Value(""))
    else:
        expr = F(field)
    if direction == "desc":
        return expr.desc(nulls_last=True)
    return expr.asc(nulls_last=True)


def order_obligations(
    queryset: QuerySet[Obligation],
    sort: str = "priority",
    direction: str | None = None,
) -> QuerySet[Obligation]:
    queryset = queryset.annotate(
        priority_order=priority_case(),
        status_rank=status_case(),
        execution_rank=execution_rank_case(),
    )
    if sort == "issued" and direction is None:
        direction = "desc"
    direction = direction or "asc"
    column = OBLIGATION_SORTS.get(sort)
    if column is None:
        return queryset.order_by(
            "priority_order",
            "deadline",
            "status_rank",
            "created_at",
        )
    field, text, numeric = column
    return queryset.order_by(
        _directed(field, direction, text=text, numeric=numeric),
        "object__name",
        "created_at",
    )


def annotate_object_priority(
    queryset: QuerySet,
    today: date | None = None,
) -> QuerySet:
    today = today or timezone.localdate()
    active = Q(
        obligations__status__in=ACTIVE_STATUSES,
        obligations__legal_status=LegalStatus.ACTIVE,
    )
    return queryset.annotate(
        obligation_count=Count("obligations", filter=active, distinct=True),
        overdue_count=Count(
            "obligations",
            filter=active & Q(obligations__deadline__lt=today),
            distinct=True,
        ),
        critical_count=Count(
            "obligations",
            filter=active
            & Q(obligations__deadline__gte=today)
            & Q(obligations__deadline__lte=today + timedelta(days=20)),
            distinct=True,
        ),
        warning_count=Count(
            "obligations",
            filter=active
            & Q(obligations__deadline__gt=today + timedelta(days=20))
            & Q(obligations__deadline__lte=today + timedelta(days=30)),
            distinct=True,
        ),
        nearest_deadline=Min("obligations__deadline", filter=active),
        object_rank=Case(
            When(overdue_count__gt=0, then=Value(0)),
            When(critical_count__gt=0, then=Value(1)),
            When(warning_count__gt=0, then=Value(2)),
            When(nearest_deadline__isnull=False, then=Value(3)),
            default=Value(4),
            output_field=IntegerField(),
        ),
    ).order_by("object_rank", "nearest_deadline", "name")


def active_obligations() -> QuerySet[Obligation]:
    return Obligation.objects.filter(
        status__in=ACTIVE_STATUSES,
        legal_status=LegalStatus.ACTIVE,
    )


def attention_obligations(today: date | None = None) -> QuerySet[Obligation]:
    """Просроченные, красные и жёлтые действующие сроки."""
    today = today or timezone.localdate()
    queryset = active_obligations().select_related("object", "document").filter(
        deadline__isnull=False,
        deadline__lte=today + timedelta(days=30),
    )
    return order_obligations(queryset)
