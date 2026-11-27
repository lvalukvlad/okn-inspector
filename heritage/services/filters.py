"""Общие фильтры списка обязательств — их же берёт сводка."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Q, QuerySet

from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    WORKING_ORDERS_FROM,
    LegalStatus,
    Obligation,
    ObligationStatus,
)
from heritage.services.priority import order_obligations


def apply_obligation_filters(
    queryset: QuerySet[Obligation],
    data: dict | None,
    today: date,
) -> QuerySet[Obligation]:
    data = data or {}
    if data.get("q"):
        q = data["q"]
        queryset = queryset.filter(
            Q(object__name__icontains=q)
            | Q(object__address__icontains=q)
            | Q(object__registration_number__icontains=q)
            | Q(object__category__icontains=q)
            | Q(order_number__icontains=q)
            | Q(site_title__icontains=q)
            | Q(requirement_type__icontains=q)
            | Q(source_quote__icontains=q)
            | Q(responsible_party__icontains=q)
        )

    status = data.get("status")
    if status:
        queryset = queryset.filter(status=status)
    else:
        show = data.get("show") or "active"
        if show == "active":
            queryset = queryset.filter(status__in=ACTIVE_OBLIGATION_STATUSES)
        elif show == "closed":
            queryset = queryset.filter(
                status__in=[ObligationStatus.COMPLETED, ObligationStatus.REJECTED]
            )

    priority = data.get("priority")
    if priority == "overdue":
        queryset = queryset.filter(deadline__lt=today)
    elif priority == "critical":
        queryset = queryset.filter(
            deadline__gte=today,
            deadline__lte=today + timedelta(days=20),
        )
    elif priority == "warning":
        queryset = queryset.filter(
            deadline__gt=today + timedelta(days=20),
            deadline__lte=today + timedelta(days=30),
        )
    elif priority == "none":
        queryset = queryset.filter(deadline__isnull=True)

    if data.get("condition"):
        queryset = queryset.filter(condition_level=data["condition"])
    if data.get("forecast"):
        queryset = queryset.filter(forecast=data["forecast"])
    if data.get("region"):
        queryset = queryset.filter(object__region=data["region"])
    if data.get("kind"):
        queryset = queryset.filter(object__kind__icontains=data["kind"])
    if data.get("object_type"):
        queryset = queryset.filter(object__object_type=data["object_type"])
    if data.get("deadline_from"):
        queryset = queryset.filter(deadline__gte=data["deadline_from"])
    if data.get("deadline_to"):
        queryset = queryset.filter(deadline__lte=data["deadline_to"])

    legal = data.get("legal") or "active"
    if legal == "inactive":
        queryset = queryset.filter(
            legal_status__in=[
                LegalStatus.EXPIRED,
                LegalStatus.SUPERSEDED,
                LegalStatus.VOIDED,
            ]
        )
    elif legal != "all":
        queryset = queryset.filter(legal_status=LegalStatus.ACTIVE)

    if (data.get("scope") or "working") != "all":
        queryset = queryset.filter(
            Q(issued_date__isnull=True) | Q(issued_date__gte=WORKING_ORDERS_FROM)
        )

    return order_obligations(queryset, data.get("sort") or "priority")


def filter_payload(data: dict | None) -> dict:
    """Сделать cleaned_data пригодным для JSONField."""
    payload: dict = {}
    for key, value in (data or {}).items():
        if hasattr(value, "isoformat"):
            payload[key] = value.isoformat()
        elif value is None:
            payload[key] = ""
        else:
            payload[key] = value
    return payload
