from __future__ import annotations

from django.urls import path

from . import views

urlpatterns = [
    path("health", views.health, name="health"),
    path("health/", views.health),
    path("login/", views.login_view, name="login"),
    path("logout/", views.logout_view, name="logout"),
    path("profile/", views.profile_view, name="profile"),
    path(
        "profile/password/",
        views.InspectorPasswordChangeView.as_view(),
        name="password_change",
    ),
    path("", views.dashboard, name="dashboard"),
    path("documents/", views.document_list, name="document_list"),
    path("documents/<uuid:pk>/", views.document_detail, name="document_detail"),
    path("documents/<uuid:pk>/file/", views.document_file, name="document_file"),
    path("documents/<uuid:pk>/delete/", views.document_delete, name="document_delete"),
    path("objects/", views.object_list, name="object_list"),
    path("objects/<uuid:pk>/", views.object_detail, name="object_detail"),
    path("obligations/", views.obligation_list, name="obligation_list"),
    path("obligations/<uuid:pk>/", views.obligation_detail, name="obligation_detail"),
    path(
        "control-visits/<uuid:pk>/attachment/",
        views.control_visit_attachment,
        name="control_visit_attachment",
    ),
    path("chat/", views.rag_chat, name="rag_chat"),
    path("summaries/", views.summary_list, name="summary_list"),
    path("summaries/from-filter/", views.summary_from_filter, name="summary_from_filter"),
    path("summaries/<uuid:pk>/download/", views.summary_download, name="summary_download"),
    path("map/", views.map_view, name="map"),
    path("calendar/", views.calendar_view, name="calendar"),
    path("archive/", views.archive_list, name="archive_list"),
    path("notices/", views.notice_list, name="notice_list"),
]
