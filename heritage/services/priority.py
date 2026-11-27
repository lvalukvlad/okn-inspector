"""Приоритетная очередь обязательств и объектов."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Case, Count, IntegerField, Min, Q, QuerySet, Value, When
from django.utils import timezone

from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    Forecast,
    LegalStatus,
    Obligation,
    ObligationStatus,
)

ACTIVE_STATUSES = list(ACTIVE_OBLIGATION_STATUSES)


def priority_case(today: date | None = None):
    """Очередь по светофору: просрочка, ≤20, 21–30, дальше зелёная зона."""
    today = today or timezone.localdate()
    return Case(
        When(status__in=[ObligationStatus.COMPLETED, ObligationStatus.REJECTED], then=Value(9)),
        When(deadline__lt=today, then=Value(0)),
        When(deadline__lte=today + timedelta(days=20), then=Value(1)),
        When(deadline__lte=today + timedelta(days=30), then=Value(2)),
        When(deadline__isnull=False, then=Value(3)),
        default=Value(4),
        output_field=IntegerField(),
    )


def forecast_case():
    return Case(
        When(forecast=Forecast.CRITICAL, then=Value(0)),
        When(forecast=Forecast.UNFAVORABLE, then=Value(1)),
        When(forecast=Forecast.NEUTRAL, then=Value(2)),
        When(forecast=Forecast.FAVORABLE, then=Value(3)),
        default=Value(4),
        output_field=IntegerField(),
    )


def status_case():
    return Case(
        When(status=ObligationStatus.DRAFT, then=Value(0)),
        When(status=ObligationStatus.EDITED, then=Value(1)),
        When(status=ObligationStatus.CONFIRMED, then=Value(2)),
        default=Value(3),
        output_field=IntegerField(),
    )


def order_obligations(
    queryset: QuerySet[Obligation], sort: str = "priority"
) -> QuerySet[Obligation]:
    queryset = queryset.annotate(
        priority_order=priority_case(),
        forecast_rank=forecast_case(),
        status_rank=status_case(),
    )
    if sort == "forecast":
        return queryset.order_by(
            "forecast_rank",
            "priority_order",
            "deadline",
            "created_at",
        )
    if sort == "deadline":
        return queryset.order_by("deadline", "status_rank", "created_at")
    if sort == "object":
        return queryset.order_by("object__name", "deadline", "created_at")
    if sort == "issued":
        return queryset.order_by("-issued_date", "object__name", "created_at")
    return queryset.order_by(
        "priority_order",
        "deadline",
        "status_rank",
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
