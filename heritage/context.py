"""Данные оболочки: число актуальных напоминаний в шапке."""

from __future__ import annotations


def shell(request):
    if not getattr(request, "user", None) or not request.user.is_authenticated:
        return {"notice_count": 0}
    from heritage.models import StaffNotice

    return {"notice_count": StaffNotice.objects.filter(active=True).count()}
