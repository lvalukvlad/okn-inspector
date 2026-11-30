"""Один общий вход инспекции. Пустой пароль в настройках оставляет сайт открытым."""

from __future__ import annotations

from django.conf import settings
from django.shortcuts import redirect


class InspectorGateMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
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
