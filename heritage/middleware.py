"""Доступ в приложение только после входа Django-пользователем."""

from __future__ import annotations

from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponse

from heritage.login_guard import LOCK_MESSAGE, client_ip, lock_active


class InspectorGateMiddleware:
    """Закрывает приложение для анонимных пользователей.

    Админка, health-check, статика и страница входа доступны без сессии.
    """

    PUBLIC_PREFIXES = (
        "/static/",
        "/media/",
        "/admin",
        "/health",
        "/login",
    )

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (
            request.method == "POST"
            and request.path.rstrip("/") == "/admin/login"
            and lock_active(client_ip(request))
        ):
            return HttpResponse(
                LOCK_MESSAGE,
                status=429,
                content_type="text/plain; charset=utf-8",
            )
        if request.user.is_authenticated:
            return self.get_response(request)
        path = request.path
        if path.startswith(self.PUBLIC_PREFIXES):
            return self.get_response(request)
        return redirect_to_login(request.get_full_path())
