"""Django admin: рабочая таблица инспектора и human-in-the-loop."""

from __future__ import annotations

import csv

from django.contrib import admin, messages
from django.http import HttpResponse
from django.utils import timezone

from .models import (
    Document,
    ExtractionRun,
    HeritageObject,
    Notification,
    Obligation,
    ObligationStatus,
    RiskScore,
    Subscription,
    Summary,
    WorkItem,
)


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = (
        "doc_id",
        "filename",
        "status",
        "page_count",
        "chunk_count",
        "uploaded_at",
    )
    list_filter = ("status", "document_type", "uploaded_at")
    search_fields = ("doc_id", "filename", "content_hash")
    readonly_fields = ("id", "uploaded_at", "indexed_at", "created_at", "updated_at")


class WorkItemInline(admin.TabularInline):
    model = WorkItem
    extra = 0


@admin.register(HeritageObject)
class HeritageObjectAdmin(admin.ModelAdmin):
    list_display = (
        "name",
        "registration_number",
        "region",
        "object_type",
        "category",
        "external_id",
    )
    list_filter = ("region", "object_type", "category")
    search_fields = ("name", "address", "external_id", "registration_number")
    readonly_fields = ("id", "created_at", "updated_at")


@admin.register(Obligation)
class ObligationAdmin(admin.ModelAdmin):
    list_display = (
        "object",
        "order_number",
        "legal_status",
        "requirement_type",
        "priority",
        "condition_level",
        "forecast",
        "deadline",
        "valid_until",
        "status",
        "confidence",
    )
    list_filter = (
        "status",
        "legal_status",
        "condition_level",
        "forecast",
        "deadline",
        "object__region",
        "object__object_type",
        "object__kind",
        "object__category",
    )
    search_fields = (
        "object__name",
        "object__address",
        "object__registration_number",
        "order_number",
        "requirement_type",
        "source_quote",
        "responsible_party",
    )
    date_hierarchy = "deadline"
    readonly_fields = (
        "id",
        "forecast",
        "forecast_reason",
        "forecast_updated_at",
        "completed_at",
        "completed_by",
        "created_at",
        "updated_at",
    )
    inlines = [WorkItemInline]
    actions = [
        "confirm_selected",
        "complete_selected",
        "reopen_selected",
        "reject_selected",
        "refresh_forecasts",
        "export_csv",
    ]

    @admin.display(description="Приоритет", ordering="deadline")
    def priority(self, obj):
        return obj.priority_label

    def _refresh_queryset(self, queryset):
        from .services.forecast import refresh_forecast

        for obligation in queryset:
            refresh_forecast(obligation)

    @admin.action(description="Подтвердить выбранные обязательства")
    def confirm_selected(self, request, queryset):
        updated = queryset.update(
            status=ObligationStatus.CONFIRMED,
            completed_at=None,
            completed_by=None,
            updated_at=timezone.now(),
        )
        self._refresh_queryset(queryset)
        self.message_user(request, f"Подтверждено: {updated}", messages.SUCCESS)

    @admin.action(description="Отметить выбранные выполненными")
    def complete_selected(self, request, queryset):
        updated = queryset.update(
            status=ObligationStatus.COMPLETED,
            completed_at=timezone.now(),
            completed_by=request.user,
            updated_at=timezone.now(),
        )
        self._refresh_queryset(queryset)
        self.message_user(request, f"Выполнено: {updated}", messages.SUCCESS)

    @admin.action(description="Вернуть выбранные в работу")
    def reopen_selected(self, request, queryset):
        updated = queryset.update(
            status=ObligationStatus.CONFIRMED,
            completed_at=None,
            completed_by=None,
            updated_at=timezone.now(),
        )
        self._refresh_queryset(queryset)
        self.message_user(request, f"Возвращено в работу: {updated}", messages.INFO)

    @admin.action(description="Отклонить выбранные обязательства")
    def reject_selected(self, request, queryset):
        updated = queryset.update(
            status=ObligationStatus.REJECTED,
            completed_at=None,
            completed_by=None,
            updated_at=timezone.now(),
        )
        self._refresh_queryset(queryset)
        self.message_user(request, f"Отклонено: {updated}", messages.WARNING)

    @admin.action(description="Пересчитать прогноз выбранных")
    def refresh_forecasts(self, request, queryset):
        from .services.forecast import refresh_forecast

        for obligation in queryset:
            refresh_forecast(obligation)
        self.message_user(
            request,
            f"Прогноз пересчитан: {queryset.count()}",
            messages.SUCCESS,
        )

    def save_model(self, request, obj, form, change):
        super().save_model(request, obj, form, change)
        from .services.forecast import refresh_forecast

        refresh_forecast(obj)

    @admin.action(description="Экспорт выбранных в CSV")
    def export_csv(self, request, queryset):
        response = HttpResponse(content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = 'attachment; filename="obligations.csv"'
        response.write("\ufeff")
        writer = csv.writer(response)
        writer.writerow(
            [
                "doc_id",
                "object",
                "region",
                "object_type",
                "requirement_type",
                "deadline",
                "status",
                "responsible_party",
                "source_page",
                "source_quote",
            ]
        )
        for obligation in queryset.select_related("object", "document"):
            writer.writerow(
                [
                    obligation.document.doc_id,
                    obligation.object.name,
                    obligation.object.region,
                    obligation.object.object_type,
                    obligation.requirement_type,
                    obligation.deadline or "",
                    obligation.get_status_display(),
                    obligation.responsible_party,
                    obligation.source_page or "",
                    obligation.source_quote,
                ]
            )
        return response


@admin.register(WorkItem)
class WorkItemAdmin(admin.ModelAdmin):
    list_display = ("title", "obligation", "planned_end", "actual_end", "status")
    list_filter = ("status",)
    search_fields = ("title", "obligation__object__name")


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "frequency", "channel", "telegram_chat_id", "active", "next_run_at")
    list_filter = ("frequency", "channel", "active")
    search_fields = ("user__username", "user__email")


@admin.register(Notification)
class NotificationAdmin(admin.ModelAdmin):
    list_display = ("channel", "status", "sent_at", "subscription")
    list_filter = ("channel", "status")
    readonly_fields = ("created_at", "updated_at")


@admin.register(Summary)
class SummaryAdmin(admin.ModelAdmin):
    list_display = ("created_at", "created_by", "model_version")
    list_filter = ("model_version",)
    search_fields = ("content_md",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(ExtractionRun)
class ExtractionRunAdmin(admin.ModelAdmin):
    list_display = ("document", "model", "prompt_tokens", "completion_tokens", "created_at")
    list_filter = ("model",)
    readonly_fields = ("created_at", "updated_at")


@admin.register(RiskScore)
class RiskScoreAdmin(admin.ModelAdmin):
    list_display = ("obligation", "risk_level", "risk_score", "model_version", "computed_at")
    list_filter = ("risk_level", "model_version")
    readonly_fields = ("computed_at",)


admin.site.site_header = "OKN Inspector"
admin.site.site_title = "OKN Inspector"
admin.site.index_title = "Управление охранными обязательствами"
