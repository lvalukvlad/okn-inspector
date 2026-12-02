"""Django-представления OKN Inspector."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from pathlib import Path

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import F, Max, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from heritage.services.revocation import find_revoked_orders

from heritage.forms import (
    ControlVisitForm,
    DocumentUploadForm,
    MapFilterForm,
    ObligationEditForm,
    ObligationFilterForm,
    OrderSaveForm,
    SubscriptionForm,
    VoidOrderForm,
)
from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    ControlVisit,
    Document,
    DocumentStatus,
    HeritageObject,
    LegalStatus,
    Notification,
    Obligation,
    ObligationStatus,
    StaffNotice,
    Subscription,
    Summary,
    VisitResult,
    traffic_for,
    is_no_need,
)
from heritage.services.filters import apply_obligation_filters, filter_payload
from heritage.services.ingestion import (
    ingest_document,
    extract_order_preview,
)
from heritage.services.notices import sync_staff_notices
from heritage.services.object_search import rank_queryset
from heritage.services.notifications import send_reminder
from heritage.services.orders import (
    OrderConflict,
    apply_legal_status,
    match_order,
    normalize_work,
    restore_obligation,
    save_order,
    sync_deadline_from_works,
    void_obligation,
)
from heritage.services.priority import (
    active_obligations,
    annotate_object_priority,
    attention_obligations,
    order_obligations,
)
from heritage.services.rag import answer_question
from heritage.services.summaries import generate_summary
from okn_core.errors import DocumentReadError, LLMError


def _make_doc_id(filename: str) -> str:
    stem = Path(filename).stem

    safe = re.sub(
        r"[^0-9A-Za-zА-Яа-яЁё._-]+",
        "_",
        stem,
    ).strip("_") or "document"

    max_length = Document._meta.get_field(
        "doc_id"
    ).max_length

    safe = safe[:max_length]
    candidate = safe
    counter = 2

    while Document.objects.filter(
        doc_id=candidate
    ).exists():
        suffix = f"-{counter}"
        candidate = (
            safe[:max_length - len(suffix)] + suffix
        )
        counter += 1

    return candidate


def _percent(part: int, total: int) -> int:
    return round(part * 100 / total) if total else 0


_MONTHS_RU = (
    "",
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)

def _shift_month(day: date, step: int) -> date:
    month = day.month + step
    year = day.year
    while month < 1:
        month += 12
        year -= 1
    while month > 12:
        month -= 12
        year += 1
    return date(year, month, 1)


def _filtered_obligations(data: dict):
    today = timezone.localdate()
    return apply_obligation_filters(
        Obligation.objects.select_related("object", "document"),
        data,
        today,
    )


def health(request):
    """Публичный health-check для мониторинга."""
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
        database_ok = True
    except Exception:
        database_ok = False
    return JsonResponse(
        {"status": "ok" if database_ok else "degraded", "database": database_ok},
        status=200 if database_ok else 503,
    )

def _registered_objects():
    return HeritageObject.objects.filter(
        obligations__isnull=False
    ).distinct()

@login_required
def dashboard(request):
    today = timezone.localdate()
    sync_staff_notices(today)

    obligations_count = _filtered_obligations({}).count()
    attention = attention_obligations(today)[:8]

    context = {
        "documents_count": Document.objects.count(),
        "objects_count": _registered_objects().count(),
        "obligations_count": obligations_count,
        "recent_documents": Document.objects.prefetch_related("obligations")[:5],
        "attention": attention,
        "today": today,
    }

    return render(request, "heritage/dashboard.html", context)



@login_required
def document_list(request):
    form = DocumentUploadForm(
        request.POST or None,
        request.FILES or None,
    )

    if request.method == "POST" and form.is_valid():
        document = form.save(commit=False)

        document.filename = Path(document.file.name).name
        document.doc_id = _make_doc_id(document.filename)

        document.document_type = "охранное_обязательство"

        document.save()

        try:
            extract_order_preview(document)

        except (DocumentReadError, LLMError, RuntimeError, ValueError):
            messages.error(
                request,
                "Не удалось автоматически извлечь данные "
                "из документа. Повторите попытку "
                "или заполните сведения вручную."
            )

        else:
            messages.success(
                request,
                "Данные успешно извлечены. "
                "Проверьте сведения перед сохранением."
            )

        return redirect(
            "document_detail",
            pk=document.pk,
        )

    documents = (
        Document.objects.prefetch_related("obligations")
        .order_by("-uploaded_at")
    )

    return render(
        request,
        "heritage/document_list.html",
        {
            "documents": documents,
            "form": form,
        },
    )


def _order_initial(document: Document) -> dict:
    obligation = (
        document.obligations
        .select_related("object")
        .order_by("-created_at")
        .first()
    )

    if obligation is None:
        return (document.metadata or {}).get(
            "extraction_preview", {}
        )
    heritage_object = obligation.object
    return {
        "registration_number": heritage_object.registration_number,
        "order_number": obligation.order_number,
        "object_name": heritage_object.name,
        "address": heritage_object.address,
        "category": heritage_object.category,
        "kind": heritage_object.kind,
        "condition_level": obligation.condition_level,
        "condition_details": obligation.condition_details,
        "issued_date": obligation.issued_date,
        "project_works_raw": obligation.project_works_raw,
        "project_works_date": obligation.project_works_date,
        "production_works_raw": obligation.production_works_raw,
        "production_works_date": obligation.production_works_date,
    }


def _order_match_from_data(data: dict):
    from heritage.services.orders import parse_date

    return match_order(
        data.get("registration_number") or "",
        data.get("order_number") or "",
        parse_date(data.get("issued_date")),
    )


def _document_text_note(document: Document) -> tuple[bool, str]:
    """Локально прочитать PDF: фраза об утрате силы или просьба вписать сроки."""
    from heritage.services.ingestion import _document_path
    from okn_core.io import mentions_revocation, read_document

    try:
        path = _document_path(document)
    except ValueError:
        return False, ""
    if not path.exists():
        return False, ""
    stamp = f"{path}:{path.stat().st_mtime_ns}:{path.stat().st_size}"
    cached = (document.metadata or {}).get("text_note") or {}
    if cached.get("stamp") == stamp:
        return bool(cached.get("revocation")), cached.get("error") or ""
    revocation = False
    error = ""
    try:
        text = read_document(path)
    except DocumentReadError as exc:
        error = str(exc)
    else:
        revocation = mentions_revocation(text)
    metadata = dict(document.metadata or {})
    metadata["text_note"] = {"stamp": stamp, "revocation": revocation, "error": error}
    document.metadata = metadata
    document.save(update_fields=["metadata", "updated_at"])
    return revocation, error

def _group_preservation_tables(rows):
    groups = {}

    for item in rows:
        item = item.copy()
        table_id = item.get("table_id") or 1

        if table_id not in groups:
            groups[table_id] = {
                "table_id": table_id,
                "table_group": item.get("table_group"),
                "rows": [],
            }

        groups[table_id]["rows"].append(item)

    for group in groups.values():
        group_rows = group["rows"]

        group_rows.sort(
            key=lambda item: (
                item.get("row_number") is None,
                item.get("row_number") or 0,
            )
        )

        # Проверяем корректность объединённых ячеек.
        covered = 0
        valid = True

        for index, item in enumerate(group_rows):
            span = item.get("note_rowspan") or 1

            if covered > 0:
                if not item.get("note_covered") or span != 1:
                    valid = False
                    break

                covered -= 1

            else:
                if item.get("note_covered"):
                    valid = False
                    break

                if span > len(group_rows) - index:
                    valid = False
                    break

                covered = span - 1

        # Если структура нарушена, отключаем объединение.
        if not valid:
            for item in group_rows:
                item["note_rowspan"] = 1
                item["note_covered"] = False

    return [groups[key] for key in sorted(groups)]

@login_required
def document_detail(request, pk):
    document = get_object_or_404(Document, pk=pk)

    initial_data = _order_initial(document)

    order_form = OrderSaveForm(
        initial=initial_data,
    )

    order_match = _order_match_from_data(initial_data)

    if request.method == "POST":
        action = request.POST.get("action")

        # Проверка регистрационного номера.
        if action == "check":

            order_form = OrderSaveForm(
                request.POST,
                initial=initial_data,
            )

            reg = request.POST.get(
                "registration_number", ""
            ).strip()

            order_match = _order_match_from_data(
                request.POST
            )

            if not reg or not reg.isdigit():
                messages.error(
                    request,
                    "Проверьте правильность "
                    "регистрационного номера."
                )

            elif HeritageObject.objects.filter(
                registration_number__iexact=reg
            ).count() > 1:
                messages.warning(
                    request,
                    "В системе найдено несколько объектов "
                    "с таким регистрационным номером. "
                    "Необходима ручная проверка."
                )

            elif order_match.mode == "new":
                messages.info(
                    request,
                    "Объект с указанным регистрационным "
                    "номером не найден. При сохранении "
                    "будет создана новая карточка объекта."
                )

            elif order_match.mode == "update":
                messages.success(
                    request,
                    "Объект и приказ найдены. "
                    "При сохранении существующая "
                    "карточка приказа будет обновлена."
                )

            elif order_match.mode == "branch":
                messages.success(
                    request,
                    "Объект с указанным регистрационным "
                    "номером найден. Новый приказ будет "
                    "привязан к существующему объекту."
                )

        # Сохранение приказа.
        elif action in {"save", "save_as_new"}:

            order_form = OrderSaveForm(
                request.POST,
                initial=initial_data,
            )

            if order_form.is_valid():

                order_match = _order_match_from_data(
                    order_form.cleaned_data
                )

                try:
                    obligation = save_order(
                        document,
                        order_form.cleaned_data,
                        as_new=action == "save_as_new",
                    )

                except OrderConflict as exc:
                    order_match = exc.match

                    messages.error(
                        request,
                        str(exc),
                    )

                else:
                    sync_staff_notices()

                    messages.success(
                        request,
                        "Приказ успешно сохранён."
                    )

                    return redirect(
                        "obligation_detail",
                        pk=obligation.pk,
                    )
            else:
                order_match = _order_match_from_data(
                    request.POST
                )

        # Повторное извлечение данных.
        elif action == "process":

            if document.obligations.exists():
                messages.warning(
                    request,
                    "Приказ уже сохранён. "
                    "Для изменения сведений используйте "
                    "редактирование карточки приказа."
                )

                return redirect(
                    "document_detail",
                    pk=document.pk,
                )

            try:
                extract_order_preview(document)

            except (
                DocumentReadError,
                LLMError,
                RuntimeError,
                ValueError,
            ):
                messages.error(
                    request,
                    "Не удалось автоматически извлечь "
                    "данные из документа. "
                    "Повторите попытку или заполните "
                    "сведения вручную."
                )

            else:
                messages.success(
                    request,
                    "Данные успешно извлечены. "
                    "Проверьте сведения перед сохранением."
                )

            return redirect(
                "document_detail",
                pk=document.pk,
            )

        # Переиндексация документа.
        elif action == "reindex":

            try:
                result = ingest_document(
                    document,
                    extract=False,
                )

            except (
                DocumentReadError,
                RuntimeError,
                ValueError,
            ):
                messages.error(
                    request,
                    "Не удалось обновить данные документа."
                )

            else:
                messages.success(
                    request,
                    "Данные документа успешно обновлены."
                )

            return redirect(
                "document_detail",
                pk=document.pk,
            )

    obligations = order_obligations(
        document.obligations.select_related("object")
    )

    revocation, read_error = _document_text_note(document)

    registration_number = (
        initial_data.get("registration_number") or ""
    ).strip()

    revoked_orders = find_revoked_orders(
        document,
        registration_number=registration_number,
    )

    is_saved = document.obligations.exists()
    metadata = document.metadata or {}

    condition_sources = metadata.get(
        "condition_sources", {}
    )

    extraction_preview = metadata.get(
        "extraction_preview", {}
    )

    level_source_pages = (
        condition_sources.get("level_pages", [])
        if order_form["condition_level"].value()
        == extraction_preview.get("condition_level")
        else []
    )

    details_source_pages = (
        condition_sources.get("details_pages", [])
        if order_form["condition_details"].value()
        == extraction_preview.get("condition_details")
        else []
    )
    return render(
        request,
        "heritage/document_detail.html",
        {
            "document": document,
            "obligations": obligations,
            "is_saved": is_saved,
            "extracted_obligations": (
                document.metadata or {}
            ).get("extracted_obligations", []),
            "preservation_tables": _group_preservation_tables(
                metadata.get("extracted_obligations", [])
            ),
            "order_form": order_form,
            "level_source_pages": level_source_pages,
            "details_source_pages": details_source_pages,
            "order_match": order_match,
            "revocation": revocation,
            "read_error": read_error,
             "revoked_orders": revoked_orders,
        },
    )


_OBJECT_SORTS = {
    "name": "name",
    "priority": "object_rank",
    "deadline": "nearest_deadline",
    "region": "region",
    "type": "object_type",
    "obligations": "obligation_count",
}
_OBJECT_PRIORITIES = {
    "overdue": "Просрочено",
    "critical": "Критично",
    "warning": "21–30 дней",
    "planned": "В плане",
    "none": "Без срока",
}


@login_required
def object_list(request):
    q = request.GET.get("q", "").strip()
    region = request.GET.get("region", "").strip()
    object_type = request.GET.get("object_type", "").strip()
    category = request.GET.get("category", "").strip()
    kind = request.GET.get("kind", "").strip()
    priority = request.GET.get("priority", "").strip()
    if priority not in _OBJECT_PRIORITIES:
        priority = ""
    deadline_raw = request.GET.get("deadline", "").strip()
    try:
        deadline_value = date.fromisoformat(deadline_raw) if deadline_raw else None
    except ValueError:
        deadline_value = None
        deadline_raw = ""
    obligations_raw = request.GET.get("obligations", "").strip()
    obligations_count = int(obligations_raw) if obligations_raw.isdigit() else None
    sort = request.GET.get("sort", "").strip()
    if sort not in _OBJECT_SORTS:
        sort = ""
    direction = "desc" if request.GET.get("dir") == "desc" else "asc"

    objects = annotate_object_priority(_registered_objects())
    if region:
        objects = objects.filter(region=region)
    if object_type:
        objects = objects.filter(object_type=object_type)
    if category:
        objects = objects.filter(category=category)
    if kind:
        objects = objects.filter(kind=kind)
    if priority == "overdue":
        objects = objects.filter(overdue_count__gt=0)
    elif priority == "critical":
        objects = objects.filter(object_rank=1)
    elif priority == "warning":
        objects = objects.filter(object_rank=2)
    elif priority == "planned":
        objects = objects.filter(object_rank=3)
    elif priority == "none":
        objects = objects.filter(object_rank=4)
    if deadline_value:
        objects = objects.filter(nearest_deadline=deadline_value)
    if obligations_count is not None:
        objects = objects.filter(obligation_count=obligations_count)
    text_query = (
        Q(name__icontains=q)
        | Q(address__icontains=q)
        | Q(registration_number__icontains=q)
    )
    semantic = False
    if q and not sort:
        ranked = rank_queryset(objects, q)
        if ranked is not None:
            objects = ranked
            semantic = True
        else:
            objects = objects.filter(text_query)
    elif q:
        objects = objects.filter(text_query)
    if not semantic:
        if sort:
            field = _OBJECT_SORTS[sort]
            if direction == "desc":
                field = f"-{field}"
            objects = objects.order_by(field, "name")
        objects = objects.prefetch_related("obligations")
    paginator = Paginator(objects, 50)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "heritage/object_list.html",
        {
            "page": page,
            "q": q,
            "semantic": semantic,
            "region": region,
            "object_type": object_type,
            "category": category,
            "kind": kind,
            "priority": priority,
            "priority_label": _OBJECT_PRIORITIES.get(priority, ""),
            "deadline": deadline_raw if deadline_value else "",
            "obligations": "" if obligations_count is None else str(obligations_count),
            "sort": sort,
            "direction": direction if sort else "",
            "regions": _registered_objects().exclude(region="")
            .values_list("region", flat=True)
            .distinct()
            .order_by("region"),
            "object_types": _registered_objects().exclude(object_type="")
            .values_list("object_type", flat=True)
            .distinct()
            .order_by("object_type"),
            "categories": _registered_objects().exclude(category="")
            .values_list("category", flat=True)
            .distinct()
            .order_by("category"),
            "kinds": _registered_objects().exclude(kind="")
            .values_list("kind", flat=True)
            .distinct()
            .order_by("kind"),
        },
    )


@login_required
def object_detail(request, pk):
    heritage_object = get_object_or_404(_registered_objects(), pk=pk)
    related = heritage_object.obligations.select_related("document")
    current = order_obligations(related.filter(legal_status=LegalStatus.ACTIVE))
    history = related.exclude(legal_status=LegalStatus.ACTIVE).order_by(
        "-voided_on", "-issued_date", "-created_at"
    )
    return render(
        request,
        "heritage/object_detail.html",
        {
            "object": heritage_object,
            "obligations": current,
            "history": history,
        },
    )


@login_required
def obligation_list(request):
    today = timezone.localdate()
    form = ObligationFilterForm(request.GET or None)
    data = form.cleaned_data if form.is_valid() else {
        "legal": "active",
        "sort": "priority",
    }
    obligations = _filtered_obligations(data)
    paginator = Paginator(obligations, 50)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "heritage/obligation_list.html",
        {
            "page": page,
            "form": form,
            "total": obligations.count(),
            "today": today,
        },
    )


def _save_obligation_card(obligation: Obligation, form: ObligationEditForm) -> Obligation | None:
    heritage_object = obligation.object
    new_reg = (form.cleaned_data.get("registration_number") or "").strip()
    if new_reg:
        conflict = (
            HeritageObject.objects.filter(registration_number__iexact=new_reg)
            .exclude(pk=heritage_object.pk)
            .exists()
        )
        if conflict:
            return None
    heritage_object.registration_number = new_reg
    name = (form.cleaned_data.get("object_name") or "").strip()
    if name:
        heritage_object.name = name[:500]
    heritage_object.address = (form.cleaned_data.get("address") or "").strip()[:1000]
    heritage_object.category = (form.cleaned_data.get("category") or "").strip()[:50]
    heritage_object.save()

    works_changed = any(
    field in form.changed_data
    for field in (
            "project_works_raw",
            "production_works_raw",
        )
    )

    obligation = form.save(commit=False)

    obligation.project_works_raw = form.cleaned_data.get(
        "project_works_raw", ""
    )
    obligation.project_works_date = form.cleaned_data.get(
        "project_works_date"
    )

    obligation.production_works_raw = form.cleaned_data.get(
        "production_works_raw", ""
    )
    obligation.production_works_date = form.cleaned_data.get(
        "production_works_date"
    )

    apply_legal_status(obligation)

    sync_deadline_from_works(
        obligation,
        clear_missing=works_changed,
    )

    obligation.save()
    return obligation


@login_required
def obligation_detail(request, pk):
    obligation = get_object_or_404(
        Obligation.objects.select_related("object", "document"), pk=pk
    )
    form = ObligationEditForm(instance=obligation)

    if request.method == "POST":
        action = request.POST.get("action")
        if action == "complete":
            obligation.status = ObligationStatus.COMPLETED
            obligation.completed_at = timezone.now()
            obligation.completed_by = request.user
            obligation.save(
                update_fields=["status", "completed_at", "completed_by", "updated_at"]
            )
            sync_staff_notices()
            messages.success(request, "Обязательство отмечено выполненным.")
            return redirect("obligation_detail", pk=obligation.pk)
        if action == "reopen":
            obligation.status = ObligationStatus.IN_PROGRESS
            obligation.completed_at = None
            obligation.completed_by = None
            obligation.save(
                update_fields=["status", "completed_at", "completed_by", "updated_at"]
            )
            sync_staff_notices()
            messages.info(request, "Обязательство возвращено в работу.")
            return redirect("obligation_detail", pk=obligation.pk)
        if action == "save":
            form = ObligationEditForm(request.POST, instance=obligation)
            if form.is_valid():
                saved = _save_obligation_card(obligation, form)
                if saved is None:
                    messages.error(
                        request,
                        "Этот регистрационный номер уже принадлежит другому объекту. "
                        "Загрузите новый файл и выберите «Сохранить как новый».",
                    )
                else:
                    sync_staff_notices()
                    messages.success(request, "Изменения сохранены.")
                    return redirect("obligation_detail", pk=saved.pk)
        if action == "visit":
            visit_form = ControlVisitForm(request.POST)
            if visit_form.is_valid():
                visit = ControlVisit.objects.create(
                    obligation=obligation,
                    visited_on=visit_form.cleaned_data["visited_on"],
                    result=visit_form.cleaned_data["result"],
                    comment=(visit_form.cleaned_data.get("comment") or "").strip(),
                )
                if visit.result == VisitResult.DONE:
                    obligation.status = ObligationStatus.COMPLETED
                    obligation.completed_at = timezone.now()
                    obligation.completed_by = request.user
                    obligation.save(
                        update_fields=[
                            "status",
                            "completed_at",
                            "completed_by",
                            "updated_at",
                        ]
                    )
                    sync_staff_notices()
                messages.success(request, "Обход записан.")
                return redirect("obligation_detail", pk=obligation.pk)
            messages.error(request, "Проверьте дату и результат обхода.")
        if action == "void":
            void_form = VoidOrderForm(request.POST)
            if void_form.is_valid() and obligation.legal_status == LegalStatus.ACTIVE:
                void_obligation(
                    obligation,
                    void_form.cleaned_data["voided_on"],
                    void_form.cleaned_data["void_reason"],
                )
                sync_staff_notices()
                messages.success(request, "Приказ перенесён в архив.")
                return redirect("archive_list")
            messages.error(request, "Укажите дату и основание утраты силы.")
        if action == "restore":
            if obligation.legal_status == LegalStatus.VOIDED:
                newer_exists = (
                    obligation.object.obligations
                    .exclude(pk=obligation.pk)
                    .filter(
                        legal_status=LegalStatus.ACTIVE,
                        issued_date__gt=obligation.issued_date,
                    )
                    .exists()
                    if obligation.issued_date
                    else False
                )

                if newer_exists:
                    messages.error(
                        request,
                        "Невозможно восстановить приказ: "
                        "существует более новый действующий приказ."
                    )
                else:
                    restore_obligation(obligation)
                    sync_staff_notices()

                    if obligation.legal_status == LegalStatus.ACTIVE:
                        messages.success(
                            request,
                            "Приказ снова в текущем контроле."
                        )
                    else:
                        messages.info(
                            request,
                            "Отметка об утрате силы снята, "
                            "но срок действия приказа истёк."
                        )

            return redirect("obligation_detail", pk=obligation.pk)
        if action == "remind":
            subscription = (
                Subscription.objects.filter(user=request.user, active=True)
                .order_by("-created_at")
                .first()
            )
            notification = send_reminder(
                obligation,
                threshold="manual",
                subscription=subscription,
                user_id=request.user.id,
            )
            if notification.status == "sent":
                messages.success(request, "Напоминание отправлено в Telegram и записано в журнал.")
            elif notification.status == "failed":
                messages.error(
                    request,
                    "Напоминание записано, но Telegram не принял сообщение. Смотрите журнал.",
                )
            else:
                messages.info(
                    request,
                    "Напоминание записано в журнал. Внешняя отправка не настроена.",
                )
            return redirect("obligation_detail", pk=obligation.pk)

    reminders = Notification.objects.filter(payload__obligation_id=str(obligation.pk))[:8]
    return render(
        request,
        "heritage/obligation_detail.html",
        {
            "obligation": obligation,
            "form": form,
            "extracted_obligations": (
                obligation.document.metadata or {}
            ).get("extracted_obligations", []),
            "preservation_tables": _group_preservation_tables(
                (obligation.document.metadata or {}).get(
                    "extracted_obligations", []
                )
            ),
            "reminders": reminders,
            "visits": obligation.visits.all(),
            "visit_form": ControlVisitForm(initial={"visited_on": timezone.localdate()}),
            "void_form": VoidOrderForm(initial={"voided_on": timezone.localdate()}),
        },
    )


@login_required
def rag_chat(request):
    question = ""
    result = None
    error = None
    if request.method == "POST":
        question = request.POST.get("question", "").strip()
        doc_id = request.POST.get("doc_id", "").strip() or None
        if not question:
            error = "Введите вопрос."
        else:
            try:
                result = answer_question(question, doc_id=doc_id)
            except LLMError as exc:
                error = f"Ошибка LLM: {exc}"
            except RuntimeError as exc:
                error = f"Ошибка RAG: {exc}"

    return render(
        request,
        "heritage/rag_chat.html",
        {
            "question": question,
            "result": result,
            "error": error,
            "documents": Document.objects.filter(status=DocumentStatus.INDEXED)[:100],
        },
    )


@login_required
def summary_from_filter(request):
    if request.method != "POST":
        return redirect("obligation_list")
    form = ObligationFilterForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Не удалось прочитать фильтр сводки.")
        return redirect("obligation_list")
    data = form.cleaned_data
    queryset = _filtered_obligations(data)
    generate_summary(
        queryset=queryset,
        user=request.user,
        filter_json=filter_payload(data),
        title="Сводка по текущему фильтру",
    )
    messages.success(request, "Сводка по фильтру сформирована.")
    return redirect("summary_list")


@login_required
def map_view(request):
    today = timezone.localdate()
    form = MapFilterForm(request.GET or None)
    data = form.cleaned_data if form.is_valid() else {}
    objects = _registered_objects()
    if data.get("region"):
        objects = objects.filter(region=data["region"])
    if data.get("object_type"):
        objects = objects.filter(object_type=data["object_type"])
    zone = data.get("priority") or ""
    current_orders = Q(
        obligations__status__in=ACTIVE_OBLIGATION_STATUSES,
        obligations__legal_status=LegalStatus.ACTIVE,
    )
    if zone == "overdue":
        objects = objects.filter(current_orders, obligations__deadline__lt=today)
    elif zone == "critical":
        objects = objects.filter(
            current_orders,
            obligations__deadline__gte=today,
            obligations__deadline__lte=today + timedelta(days=20),
        )
    elif zone == "warning":
        objects = objects.filter(
            current_orders,
            obligations__deadline__gt=today + timedelta(days=20),
            obligations__deadline__lte=today + timedelta(days=30),
        )
    objects = objects.distinct().prefetch_related("obligations").order_by("name")
    rows = []
    points = []
    zone_labels = {
        "overdue": "Просрочено",
        "critical": "До 20 дней",
        "warning": "21–30 дней",
        "ok": "Больше 30 дней",
        "none": "Без срока",
    }
    for item in objects:
        related = [
            ob
            for ob in item.obligations.all()
            if ob.is_active and ob.legal_status == LegalStatus.ACTIVE
        ]
        dated = [ob.deadline for ob in related if ob.deadline]
        nearest = min(dated) if dated else None
        traffic = traffic_for(nearest, today)
        current = max(related, key=lambda ob: (ob.issued_date or date.min, ob.created_at)) if related else None
        row = {
            "object": item,
            "order": current,
            "traffic": traffic,
            "traffic_label": zone_labels.get(traffic, "Без срока"),
            "has_coords": item.lat is not None and item.lon is not None,
        }
        rows.append(row)
        if row["has_coords"]:
            points.append(
                {
                    "name": item.name,
                    "lat": float(item.lat),
                    "lon": float(item.lon),
                    "traffic": traffic,
                    "url": reverse("object_detail", args=[item.pk]),
                    "region": item.region,
                    "object_type": item.object_type,
                    "precision": item.place_label(),
                }
            )
    return render(
        request,
        "heritage/map.html",
        {
            "form": form,
            "rows": rows,
            "points": points,
            "regions": _registered_objects().exclude(region="")
            .values_list("region", flat=True)
            .distinct()
            .order_by("region"),
            "object_types": _registered_objects().exclude(object_type="")
            .values_list("object_type", flat=True)
            .distinct()
            .order_by("object_type"),
        },
    )


@login_required
def calendar_view(request):
    today = timezone.localdate()

    # Режим отображения календаря.
    mode = request.GET.get("mode", "year")

    if mode not in {"year", "month"}:
        mode = "year"

    # Фильтрация по виду работ.
    work_type = request.GET.get("work", "all")

    if work_type not in {"all", "project", "production"}:
        work_type = "all"

    # Выбранный год и месяц.
    raw_month = request.GET.get("month", "")

    try:
        year_text, month_text = raw_month.split("-")
        current = date(int(year_text), int(month_text), 1)
    except (ValueError, AttributeError):
        current = today.replace(day=1)

    if not 1901 <= current.year <= 9998:
        current = today.replace(day=1)

    year = current.year
    month_key = current.strftime("%Y-%m")

    # Границы выбранного периода.
    if mode == "year":
        period_start = date(year, 1, 1)
        period_end = date(year, 12, 31)

        prev_period = current.replace(year=year - 1)
        next_period = current.replace(year=year + 1)

        period_title = f"{year} год"

    else:
        period_start = current
        period_end = _shift_month(current, 1) - timedelta(days=1)

        prev_period = _shift_month(current, -1)
        next_period = _shift_month(current, 1)

        period_title = (
            f"{_MONTHS_RU[current.month].capitalize()} {year}"
        )

    # Только действующие незавершённые обязательства.
    obligations = (
        active_obligations()
        .filter(
            Q(
                project_works_date__range=(
                    period_start,
                    period_end,
                )
            )
            | Q(
                production_works_date__range=(
                    period_start,
                    period_end,
                )
            )
        )
        .select_related("object", "document")
    )

    events = []

    for obligation in obligations:

        works = [
            (
                "project",
                "Проектные работы",
                obligation.project_works_raw,
                obligation.project_works_date,
            ),
            (
                "production",
                "Производственные работы",
                obligation.production_works_raw,
                obligation.production_works_date,
            ),
        ]

        for kind, label, raw, deadline in works:

            if work_type != "all" and work_type != kind:
                continue

            if not deadline or is_no_need(raw):
                continue

            if not period_start <= deadline <= period_end:
                continue

            days_left = (deadline - today).days

            urgency = traffic_for(deadline, today)

            if days_left < 0:
                days_label = (
                    f"Срок истёк {abs(days_left)} дн. назад"
                )
            elif days_left == 0:
                days_label = "Срок заканчивается сегодня"
            else:
                days_label = f"Осталось {days_left} дн."

            urgency_label = {
                "ok": "В плане",
                "warning": "Приближается срок",
                "critical": "Срочный срок",
                "overdue": "Срок истёк",
            }.get(urgency, "Без срока")

            events.append({
                "id": f"{obligation.pk}-{kind}",
                "pk": obligation.pk,
                "object": obligation.object,
                "order_number": obligation.order_number,
                "kind": kind,
                "label": label,
                "raw": raw or deadline.strftime("%d.%m.%Y"),
                "deadline": deadline,
                "check_from": deadline + timedelta(days=1),
                "days_left": days_left,
                "days_label": days_label,
                "urgency": urgency,
                "urgency_label": urgency_label,
            })

    events.sort(
        key=lambda item: (
            item["deadline"],
            item["object"].name.casefold(),
            item["kind"],
        )
    )

    # Общая статистика.
    project_count = sum(
        item["kind"] == "project" for item in events
    )

    production_count = sum(
        item["kind"] == "production" for item in events
    )

    overdue_count = sum(
        item["urgency"] == "overdue" for item in events
    )

    attention_count = sum(
        item["urgency"] in {"critical", "warning"}
        for item in events
    )

    # Годовой календарь.
    months = []

    urgency_rank = {
        "overdue": 0,
        "critical": 1,
        "warning": 2,
        "ok": 3,
    }

    for number in range(1, 13):

        month_events = [
            item for item in events
            if item["deadline"].month == number
        ]

        urgency = min(
            (item["urgency"] for item in month_events),
            key=lambda value: urgency_rank[value],
            default="none",
        )

        months.append({
            "number": number,
            "name": _MONTHS_RU[number].capitalize(),
            "key": f"{year:04d}-{number:02d}",
            "count": len(month_events),
            "project_count": sum(
                item["kind"] == "project"
                for item in month_events
            ),
            "production_count": sum(
                item["kind"] == "production"
                for item in month_events
            ),
            "urgency": urgency,
            "is_current": (
                year == today.year
                and number == today.month
            ),
        })

    # Месячный календарь.
    by_day = {}

    for item in events:
        if item["deadline"].month == current.month:
            by_day.setdefault(
                item["deadline"].day, []
            ).append(item)

    weeks = []

    for week in calendar.Calendar(
        firstweekday=0
    ).monthdayscalendar(year, current.month):

        weeks.append([
            {
                "day": day,
                "items": by_day.get(day, []) if day else [],
                "is_today": (
                    bool(day)
                    and date(year, current.month, day) == today
                ),
            }
            for day in week
        ])

    # Выбранный срок.
    selected_id = request.GET.get("event", "")

    selected = next(
        (
            item for item in events
            if item["id"] == selected_id
        ),
        None,
    )

    if selected is None and events:
        selected = min(
            events,
            key=lambda item: abs(item["days_left"]),
        )

    return render(
        request,
        "heritage/calendar.html",
        {
            "mode": mode,
            "work_type": work_type,
            "year": year,
            "period_title": period_title,
            "month_key": month_key,
            "prev_period": prev_period.strftime("%Y-%m"),
            "next_period": next_period.strftime("%Y-%m"),
            "today": today,
            "months": months,
            "weeks": weeks,
            "events": events,
            "selected": selected,
            "count": len(events),
            "project_count": project_count,
            "production_count": production_count,
            "overdue_count": overdue_count,
            "attention_count": attention_count,
        },
    )


@login_required
def subscription_view(request):
    subscription = (
        Subscription.objects.filter(user=request.user).order_by("-created_at").first()
    )
    form = SubscriptionForm(request.POST or None, instance=subscription)
    if request.method == "POST" and form.is_valid():
        saved = form.save(commit=False)
        saved.user = request.user
        saved.save()
        messages.success(request, "Подписка сохранена.")
        return redirect("subscription")

    notifications = Notification.objects.filter(
        Q(subscription__user=request.user) | Q(payload__user_id=request.user.id)
    ).select_related("subscription")[:40]
    return render(
        request,
        "heritage/subscription.html",
        {"form": form, "notifications": notifications, "subscription": subscription},
    )


@login_required
def summary_list(request):
    if request.method == "POST":
        status = request.POST.get("status") or ObligationStatus.IN_PROGRESS
        if status == "all":
            status = None
        generate_summary(status=status, user=request.user)
        messages.success(request, "Сводка сформирована.")
        return redirect("summary_list")

    summaries = Summary.objects.select_related("created_by")[:50]
    counts = {
        "in_progress": Obligation.objects.filter(
            status=ObligationStatus.IN_PROGRESS
        ).count(),
        "completed": Obligation.objects.filter(
            status=ObligationStatus.COMPLETED
        ).count(),
        "total": Obligation.objects.count(),
    }
    return render(
        request,
        "heritage/summary_list.html",
        {"summaries": summaries, "counts": counts},
    )


@login_required
def summary_download(request, pk):
    summary = get_object_or_404(Summary, pk=pk)
    response = HttpResponse(summary.content_md, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="summary-{summary.created_at:%Y%m%d-%H%M}.md"'
    )
    return response


@login_required
def archive_list(request):
    q = (request.GET.get("q") or "").strip()
    orders = (
        Obligation.objects.exclude(legal_status=LegalStatus.ACTIVE)
        .select_related("object", "document")
        .order_by("-voided_on", "-issued_date", "object__name")
    )
    if q:
        orders = orders.filter(
            Q(object__name__icontains=q)
            | Q(object__address__icontains=q)
            | Q(order_number__icontains=q)
            | Q(void_reason__icontains=q)
        )
    paginator = Paginator(orders, 50)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "heritage/archive_list.html",
        {"page": page, "q": q, "total": orders.count()},
    )


@login_required
def notice_list(request):
    sync_staff_notices()
    notices = StaffNotice.objects.filter(active=True).select_related(
        "obligation", "obligation__object"
    )
    return render(
        request,
        "heritage/notice_list.html",
        {"notices": notices},
    )
