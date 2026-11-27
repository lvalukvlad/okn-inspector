"""Внутренние уведомления по светофору действующих обязательств."""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Q
from django.utils import timezone

from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    LegalStatus,
    NoticeKind,
    Obligation,
    StaffNotice,
)


def notice_kind(obligation: Obligation, today: date | None = None) -> str | None:
    today = today or timezone.localdate()
    if obligation.legal_status != LegalStatus.ACTIVE:
        return None
    if obligation.status not in ACTIVE_OBLIGATION_STATUSES:
        return None
    if obligation.deadline is None:
        return None
    days = (obligation.deadline - today).days
    if days < 0:
        return NoticeKind.OVERDUE
    if days <= 20:
        return NoticeKind.CRITICAL
    if days <= 30:
        return NoticeKind.WARNING
    return None


def sync_staff_notices(today: date | None = None) -> int:
    """Оставить в актуальном списке одну зону на обязательство, старые строки не удалять."""
    today = today or timezone.localdate()
    current_ids: list = []
    queryset = Obligation.objects.filter(
        legal_status=LegalStatus.ACTIVE,
        status__in=ACTIVE_OBLIGATION_STATUSES,
        deadline__isnull=False,
    ).filter(Q(deadline__lte=today + timedelta(days=30)))
    for obligation in queryset.iterator():
        kind = notice_kind(obligation, today)
        if kind is None:
            continue
        notice, _created = StaffNotice.objects.get_or_create(
            obligation=obligation,
            kind=kind,
            defaults={"active": True},
        )
        if not notice.active:
            notice.active = True
            notice.save(update_fields=["active", "updated_at"])
        current_ids.append(notice.pk)
    stale = StaffNotice.objects.filter(active=True)
    if current_ids:
        stale = stale.exclude(pk__in=current_ids)
    stale.update(active=False)
    return len(current_ids)
