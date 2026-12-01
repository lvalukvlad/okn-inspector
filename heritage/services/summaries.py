"""Сводки по обязательствам. MVP: детерминированная Markdown-сводка из БД."""

from __future__ import annotations

from datetime import date

from django.db.models import QuerySet
from django.utils import timezone

from heritage.models import (
    LegalStatus,
    Obligation,
    ObligationStatus,
    Summary,
)


def _format_deadline(deadline: date | None, raw: str) -> str:
    if deadline:
        return deadline.strftime("%d.%m.%Y")
    return raw or "—"


def build_summary_markdown(
    queryset: QuerySet[Obligation],
    *,
    title: str = "Сводка по охранным обязательствам",
) -> str:
    today = timezone.localdate()
    rows = list(queryset)
    overdue = sum(
        1 for item in rows
        if item.is_active
        and item.legal_status == LegalStatus.ACTIVE
        and item.deadline
        and item.deadline < today
    )

    lines = [
        f"# {title}",
        "",
        f"Дата формирования: {today.strftime('%d.%m.%Y')}",
        f"Всего обязательств: {len(rows)}",
        f"Просрочено: {overdue}",
        "",
        "| Объект | Состояние | Требование | Срок | Статус | Документ |",
        "|---|---|---|---|---|---|---|",
    ]
    for item in rows:
        lines.append(
            (
                "| {object} | {condition} | {requirement} | {deadline} | "
                "{status} | {doc} |"
            ).format(
                object=item.object.name.replace("|", "\\|"),
                condition=item.condition_label,
                requirement=(item.requirement_type or "—").replace("|", "\\|"),
                deadline=_format_deadline(item.deadline, item.deadline_raw),
                status=item.execution_status_label,
                doc=item.document.doc_id,
            )
        )

    if not rows:
        lines.extend(["", "_Обязательств по выбранному фильтру нет._"])
    return "\n".join(lines)


def generate_summary(
    *,
    status: str | None = ObligationStatus.IN_PROGRESS,
    user=None,
    limit: int = 1000,
    queryset: QuerySet[Obligation] | None = None,
    filter_json: dict | None = None,
    title: str | None = None,
) -> Summary:
    if queryset is None:
        queryset = Obligation.objects.all()
        if status:
            queryset = queryset.filter(status=status)
        if title is None:
            title = "Сводка по охранным обязательствам"
            if status == ObligationStatus.IN_PROGRESS:
                title += " (невыполненные)"
            elif status == ObligationStatus.COMPLETED:
                title += " (выполненные)"
        stored_filter = {"status": status or "all", "limit": limit}
    else:
        if title is None:
            title = "Сводка по текущему фильтру"
        stored_filter = {"limit": limit, **(filter_json or {})}

    rows = queryset.select_related("object", "document").order_by("deadline", "created_at")[
        :limit
    ]
    content = build_summary_markdown(rows, title=title)
    return Summary.objects.create(
        created_by=user,
        content_md=content,
        filter_json=stored_filter,
        model_version="db-v1",
    )
