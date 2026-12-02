"""Данные оболочки: число актуальных напоминаний в шапке."""

from __future__ import annotations


def shell(request):
    from heritage.models import StaffNotice

    return {"notice_count": StaffNotice.objects.filter(active=True).count()}
