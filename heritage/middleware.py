"""Один общий вход инспекции. Пустой пароль в настройках оставляет сайт открытым."""

from __future__ import annotations

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import redirect

from heritage.login_guard import LOCK_MESSAGE, client_ip, lock_active


class InspectorGateMiddleware:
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
        password = (getattr(settings, "INSPECTOR_PASSWORD", "") or "").strip()
        if not password or request.session.get("okn_inspector"):
            return self.get_response(request)
        path = request.path
        if (
            path.startswith("/static/")
            or path.startswith("/media/")
            or path.startswith("/admin")
            or path in {"/health", "/health/", "/login", "/login/"}
        ):
            return self.get_response(request)
        return redirect("login")
