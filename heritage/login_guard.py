"""Пауза входа после пяти ошибок подряд с одного адреса."""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from heritage.models import LoginThrottle

FAILURE_LIMIT = 5
LOCK_MINUTES = 15
LOCK_MESSAGE = "Слишком много попыток с этого адреса. Подождите 15 минут."


def client_ip(request) -> str:
    """Адрес соединения. X-Forwarded-For не читаем: его можно подделать."""
    return (request.META.get("REMOTE_ADDR") or "")[:64]


def lock_active(ip: str) -> bool:
    if not ip:
        return False
    locked_until = (
        LoginThrottle.objects.filter(ip=ip)
        .values_list("locked_until", flat=True)
        .first()
    )
    return bool(locked_until and locked_until > timezone.now())


def note_failure(ip: str) -> None:
    if not ip:
        return
    now = timezone.now()
    with transaction.atomic():
        row, _created = LoginThrottle.objects.select_for_update().get_or_create(ip=ip)
        if row.locked_until and row.locked_until > now:
            return
        if row.locked_until and row.locked_until <= now:
            row.failures = 0
            row.locked_until = None
        row.failures += 1
        if row.failures >= FAILURE_LIMIT:
            row.failures = FAILURE_LIMIT
            row.locked_until = now + timedelta(minutes=LOCK_MINUTES)
        row.save(update_fields=["failures", "locked_until"])


def note_success(ip: str) -> None:
    if ip:
        LoginThrottle.objects.filter(ip=ip).delete()
