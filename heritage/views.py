"""Django-представления OKN Inspector."""

from __future__ import annotations

import calendar
import re
from datetime import date, timedelta
from pathlib import Path

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import authenticate, login, logout
from django.contrib.auth.views import PasswordChangeView
from django.core.paginator import Paginator
from django.db import connection
from django.db.models import OuterRef, Q, Subquery
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse, reverse_lazy
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from heritage.forms import (
    ControlVisitForm,
    DocumentUploadForm,
    MapFilterForm,
    ObligationEditForm,
    ObligationFilterForm,
    OrderSaveForm,
    ProfileForm,
    VoidOrderForm,
)
from heritage.login_guard import (
    LOCK_MESSAGE,
    client_ip,
    lock_active,
)
from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    ControlVisit,
    Document,
    DocumentStatus,
    HeritageObject,
    LegalStatus,
    Obligation,
    ObligationStatus,
    StaffNotice,
    Summary,
    VisitResult,
    traffic_for,
    is_no_need,
)
from heritage.services.filters import apply_obligation_filters, filter_payload
from heritage.services.ingestion import (
    extract_order_preview,
    ingest_document,
)
from heritage.services.notices import sync_staff_notices
from heritage.services.object_search import rank_queryset
from heritage.services.order_text import apply_order_text
from heritage.services.orders import (
    OrderConflict,
    apply_legal_status,
    level_label,
    match_order,
    refresh_expired_orders,
    restore_obligation,
    save_order,
    sync_deadline_from_works,
    void_obligation,
)
from heritage.services.places import filter_by_place, place_choices
from heritage.services.priority import active_obligations
from heritage.services.priority import (
    OBLIGATION_SORTS,
    _directed,
    annotate_object_priority,
    attention_obligations,
    order_obligations,
)
from heritage.services.rag import answer_question
from heritage.services.revocation import find_revoked_orders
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


def login_view(request):
    if request.user.is_authenticated:
        return redirect("dashboard")

    ip = client_ip(request)
    error = ""
    next_url = request.POST.get("next") or request.GET.get("next") or ""
    if lock_active(ip):
        error = LOCK_MESSAGE
    elif request.method == "POST":
        given_login = (request.POST.get("login") or "").strip()
        given = request.POST.get("password") or ""
        user = authenticate(request, username=given_login, password=given)
        if user is not None and user.is_active:
            login(request, user)
            if next_url and url_has_allowed_host_and_scheme(
                next_url,
                allowed_hosts={request.get_host()},
                require_https=request.is_secure(),
            ):
                return redirect(next_url)
            return redirect("dashboard")
        error = LOCK_MESSAGE if lock_active(ip) else "Неверный логин или пароль."
    return render(
        request,
        "heritage/login.html",
        {"error": error, "next": next_url},
    )


def logout_view(request):
    if request.method == "POST":
        logout(request)
    return redirect("login")


def profile_view(request):
    form = ProfileForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        request.user.username = form.cleaned_data["username"]
        request.user.save(update_fields=["username"])
        messages.success(request, "Логин изменён.")
        return redirect("profile")
    return render(request, "heritage/profile.html", {"form": form})


class InspectorPasswordChangeView(PasswordChangeView):
    template_name = "heritage/password_change.html"
    success_url = reverse_lazy("profile")

    def form_valid(self, form):
        messages.success(self.request, "Пароль изменён.")
        return super().form_valid(form)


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
            preview = extract_order_preview(document)

        except DocumentReadError as exc:
            messages.error(request, str(exc))

        except (LLMError, RuntimeError, ValueError):
            messages.error(
                request,
                "Не удалось прочитать файл. "
                "Заполните сведения вручную."
            )

        else:
            if preview.get("found"):
                messages.success(
                    request,
                    "Данные прочитаны из текста приказа. "
                    "Проверьте сведения перед сохранением."
                )
            else:
                messages.info(
                    request,
                    "В тексте документа нет реквизитов и сроков. "
                    "Заполните сведения вручную."
                )

        return redirect(
            "document_detail",
            pk=document.pk,
        )

    documents = Document.objects.prefetch_related("obligations").annotate(
        order_number=Subquery(
            Obligation.objects.filter(document=OuterRef("pk"))
            .order_by("-issued_date", "-created_at")
            .values("order_number")[:1]
        )
    )
    sort, direction = _sort_request(request, {"name", "uploaded", "order"})
    if sort == "name":
        documents = documents.order_by(_directed("filename", direction, text=True))
    elif sort == "uploaded":
        documents = documents.order_by(_directed("uploaded_at", direction))
    elif sort == "order":
        documents = documents.order_by(_directed("order_number", direction, numeric=True))
    else:
        documents = documents.order_by("-uploaded_at")
    paginator = Paginator(documents, 50)
    page = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "heritage/document_list.html",
        {
            "page": page,
            "documents": page.object_list,
            "documents_count": paginator.count,
            "form": form,
            "sort": sort,
            "direction": direction if sort else "",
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
    """Фраза об утрате силы из текстового слоя. Скан без слоя ошибкой не считается."""
    from heritage.services.ingestion import _document_path
    from heritage.services.order_text import text_layer
    from okn_core.io import mentions_revocation

    try:
        path = _document_path(document)
    except ValueError:
        return False, ""
    if not path.exists():
        return False, ""
    text = text_layer(path, ocr=False)
    revocation = mentions_revocation(text)
    metadata = dict(document.metadata or {})
    cached = metadata.get("text_note") or {}
    if cached.get("error") or cached.get("revocation") != revocation:
        metadata["text_note"] = {"revocation": revocation, "error": ""}
        document.metadata = metadata
        document.save(update_fields=["metadata", "updated_at"])
    return revocation, ""



def _inside_directory(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
    except (OSError, ValueError):
        return False
    return True


def document_file(request, pk):
    """PDF этого приказа: загрузка или скан корпуса. Чужие пути не отдаются."""
    from heritage.services.order_text import document_pdf, materials_root

    document = get_object_or_404(Document, pk=pk)
    found = document_pdf(document)
    if found is None:
        raise Http404
    resolved = found.resolve()
    corpus = materials_root() / "corpus"
    allowed = _inside_directory(resolved, Path(settings.MEDIA_ROOT)) or _inside_directory(
        resolved, materials_root()
    )
    if corpus.is_symlink() or corpus.exists():
        allowed = allowed or _inside_directory(resolved, corpus)
    if not allowed or resolved.suffix.lower() != ".pdf":
        raise Http404
    return FileResponse(resolved.open("rb"), content_type="application/pdf", filename=resolved.name)


def _pdf_url(document) -> str:
    from heritage.services.order_text import document_pdf

    if document_pdf(document) is None:
        return ""
    return reverse("document_file", args=[document.pk])


def _group_preservation_tables(rows):
    groups = {}

    for item in rows:
        item = item.copy()

        # Исключаем записи без содержимого мероприятия.
        work_name = (item.get("work_name") or "").strip()
        source_quote = (item.get("source_quote") or "").strip()

        if not work_name and not source_quote:
            continue

        table_type = item.get("table_type")

        if table_type and table_type != "preservation_works":
            continue

        table_id = item.get("table_id") or 1

        if table_id not in groups:
            groups[table_id] = {
                "table_id": table_id,
                "table_group": item.get("table_group"),
                "rows": [],
            }

        if not groups[table_id]["table_group"]:
            groups[table_id]["table_group"] = item.get("table_group")

        groups[table_id]["rows"].append(item)

    for group in groups.values():
        group_rows = group["rows"]

        group_rows.sort(
            key=lambda item: (
                item.get("row_number") is None,
                item.get("row_number") or 0,
            )
        )

        # Проверяем объединённые ячейки отдельно
        # для каждой исходной таблицы.
        covered = 0
        valid = True

        for index, item in enumerate(group_rows):
            span = item.get("note_rowspan") or 1

            if covered > 0:
                if (
                    not item.get("note_covered")
                    or span != 1
                    or item.get("table_note")
                ):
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

        # При ошибочной структуре не скрываем примечания.
        if not valid:
            for item in group_rows:
                item["note_rowspan"] = 1
                item["note_covered"] = False

    return [groups[key] for key in sorted(groups)]


def document_detail(request, pk):
    document = get_object_or_404(Document, pk=pk)

    initial_data = _order_initial(document)

    order_form = OrderSaveForm(
        initial=initial_data,
    )

    order_match = _order_match_from_data(initial_data)

    if request.method == "POST":
        action = request.POST.get("action")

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
                preview = extract_order_preview(document)

            except DocumentReadError as exc:
                messages.error(request, str(exc))

            except (
                LLMError,
                RuntimeError,
                ValueError,
            ):
                messages.error(
                    request,
                    "Не удалось прочитать файл. "
                    "Заполните сведения вручную."
                )

            else:
                if preview.get("found"):
                    messages.success(
                        request,
                        "Данные прочитаны из текста приказа. "
                        "Проверьте сведения перед сохранением."
                    )
                else:
                    messages.info(
                        request,
                        "В тексте документа нет реквизитов и сроков. "
                        "Заполните сведения вручную."
                    )

            return redirect(
                "document_detail",
                pk=document.pk,
            )

        elif action == "reread_deadlines":
            pending = [
                item
                for item in document.obligations.all()
                if not (item.project_works_raw or "").strip()
                or not (item.production_works_raw or "").strip()
            ]
            if not pending:
                messages.info(request, "Сроки работ уже заполнены.")
                return redirect("document_detail", pk=document.pk)
            filled = 0
            for obligation in pending:
                before = (
                    (obligation.project_works_raw or "").strip(),
                    (obligation.production_works_raw or "").strip(),
                )
                apply_order_text(obligation, ocr=True)
                obligation.refresh_from_db()
                after = (
                    (obligation.project_works_raw or "").strip(),
                    (obligation.production_works_raw or "").strip(),
                )
                if after != before and any(after):
                    filled += 1
            if filled:
                sync_staff_notices()
                messages.success(
                    request,
                    "Сроки прочитаны из приказа. Проверьте формулировки.",
                )
            else:
                messages.info(request, "В скане срок не прочитан.")
            url = reverse("document_detail", args=[document.pk])
            return redirect(f"{url}?reread=1")

        elif action == "reindex":

            try:
                ingest_document(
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
    needs_deadline_reread = any(
        not (item.project_works_raw or "").strip()
        or not (item.production_works_raw or "").strip()
        for item in obligations
    )
    return render(
        request,
        "heritage/document_detail.html",
        {
            "document": document,
            "pdf_url": _pdf_url(document),
            "obligations": obligations,
            "is_saved": is_saved,
            "needs_deadline_reread": needs_deadline_reread,
            "reread_attempted": request.GET.get("reread") == "1",
            "extracted_obligations": (
                document.metadata or {}
            ).get("extracted_obligations", []),
            "preservation_tables": _group_preservation_tables(
            (document.metadata or {}).get(
           "extracted_obligations", []
             )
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


@require_POST
def document_delete(request, pk):
    """Удалить документ, его обязательства и осиротевшие объекты."""
    document = get_object_or_404(Document, pk=pk)
    label = document.filename or document.doc_id
    object_ids = list(
        document.obligations.values_list("object_id", flat=True).distinct()
    )
    upload = document.file if document.file else None

    document.delete()

    if upload:
        try:
            upload.delete(save=False)
        except OSError:
            messages.warning(
                request,
                "Документ удалён, но файл не удалось удалить с диска.",
            )

    deleted_objects = 0
    if object_ids:
        deleted_objects, _ = HeritageObject.objects.filter(
            pk__in=object_ids,
            obligations__isnull=True,
        ).delete()

    messages.success(request, f"Документ «{label}» удалён.")
    if deleted_objects:
        messages.info(
            request,
            f"Также удалено объектов без других приказов: {deleted_objects}.",
        )
    return redirect("document_list")


_OBJECT_SORTS = {
    "name": "name",
    "priority": "object_rank",
    "deadline": "nearest_deadline",
    "region": "region",
    "type": "object_type",
    "obligations": "obligation_count",
    "order": "current_order_number",
}


def _sort_request(request, allowed: set[str]) -> tuple[str, str]:
    sort = (request.GET.get("sort") or "").strip()
    if sort not in allowed:
        sort = ""
    direction = "desc" if request.GET.get("dir") == "desc" else "asc"
    return sort, direction


def _catalog_choices() -> dict:
    objects = _registered_objects()
    return {
        "regions": place_choices(objects),
        "object_types": objects.exclude(object_type="")
        .values_list("object_type", flat=True)
        .distinct()
        .order_by("object_type"),
        "kinds": objects.exclude(kind="")
        .values_list("kind", flat=True)
        .distinct()
        .order_by("kind"),
        "categories": objects.exclude(category="")
        .values_list("category", flat=True)
        .distinct()
        .order_by("category"),
    }
_OBJECT_PRIORITIES = {
    "overdue": "Просрочено",
    "critical": "Критично",
    "warning": "21–30 дней",
    "planned": "В плане",
    "none": "Без срока",
}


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
    sort, direction = _sort_request(request, set(_OBJECT_SORTS))

    objects = annotate_object_priority(_registered_objects()).annotate(
        current_order_number=Subquery(
            Obligation.objects.filter(
                object=OuterRef("pk"),
                legal_status=LegalStatus.ACTIVE,
                status__in=ACTIVE_OBLIGATION_STATUSES,
            )
            .order_by("-issued_date", "-created_at")
            .values("order_number")[:1]
        )
    )
    if region:
        objects = filter_by_place(objects, region)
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
        objects = objects.prefetch_related("obligations")
        if sort == "region":
            objects = sorted(
                objects,
                key=lambda item: (
                    (item.shown_place or "").casefold(),
                    item.name.casefold(),
                ),
                reverse=direction == "desc",
            )
        elif sort:
            field = _OBJECT_SORTS[sort]
            objects = objects.order_by(
                _directed(
                    field,
                    direction,
                    text=field in {"name", "region", "object_type"},
                    numeric=field == "current_order_number",
                ),
                "name",
            )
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
            "level_label": level_label(category),
            **_catalog_choices(),
        },
    )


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


def _obligation_list_form(request):
    """Пустой период и актуальность не прячут старые годы."""
    params = request.GET.copy()
    if not (params.get("legal") or "").strip():
        params["legal"] = "all"
    if (params.get("scope") or "").strip() in {"", "working"}:
        params["scope"] = "all"
    return ObligationFilterForm(params)


def obligation_list(request):
    refresh_expired_orders()
    today = timezone.localdate()
    form = _obligation_list_form(request)
    data = form.cleaned_data if form.is_valid() else {
        "legal": "all",
        "scope": "all",
        "sort": "priority",
    }
    data = dict(data)
    sort = (data.get("sort") or "").strip()
    if sort not in OBLIGATION_SORTS:
        sort = "priority"
    data["sort"] = sort
    if request.GET.get("dir") in {"asc", "desc"}:
        data["dir"] = request.GET.get("dir")
    scope = (data.get("scope") or "all").strip()
    column_sort = sort if request.GET.get("sort") in OBLIGATION_SORTS else ""
    if scope.isdigit() and not column_sort:
        data["sort"] = "issued"
        data["dir"] = "asc"
    period_note = (
        f"Приказы с {scope} года." if scope.isdigit() else "Все годы."
    )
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
            "period_note": period_note,
            "today": today,
            "sort": column_sort,
            "direction": data.get("dir") or "",
            **_catalog_choices(),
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


def _signed_user(request):
    user = getattr(request, "user", None)
    if getattr(user, "is_authenticated", False):
        return user
    return None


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
            obligation.completed_by = _signed_user(request)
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
                    obligation.completed_by = _signed_user(request)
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

    return render(
        request,
        "heritage/obligation_detail.html",
        {
            "obligation": obligation,
            "pdf_url": _pdf_url(obligation.document),
            "form": form,
            "extracted_obligations": (
                obligation.document.metadata or {}
            ).get("extracted_obligations", []),
            "preservation_tables": _group_preservation_tables(
            (obligation.document.metadata or {}).get(
                "extracted_obligations", []
            )
        ),
            "visits": obligation.visits.all(),
            "visit_form": ControlVisitForm(initial={"visited_on": timezone.localdate()}),
            "void_form": VoidOrderForm(initial={"voided_on": timezone.localdate()}),
        },
    )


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


def map_view(request):
    today = timezone.localdate()
    form = MapFilterForm(request.GET or None)
    data = form.cleaned_data if form.is_valid() else {}
    objects = annotate_object_priority(_registered_objects())
    if data.get("region"):
        objects = filter_by_place(objects, data["region"])
    if data.get("object_type"):
        objects = objects.filter(object_type=data["object_type"])
    rank = {
        "overdue": 0,
        "critical": 1,
        "warning": 2,
        "planned": 3,
        "none": 4,
    }.get(data.get("priority") or "")
    if rank is not None:
        objects = objects.filter(object_rank=rank)
    objects = objects.prefetch_related("obligations").order_by("name")
    rows = []
    points = []
    zone_labels = {
        "overdue": "Просрочено",
        "critical": "До 20 дней",
        "warning": "21–30 дней",
        "ok": "Больше 30 дней",
        "none": "Без срока",
    }
    rank_traffic = {0: "overdue", 1: "critical", 2: "warning", 3: "ok", 4: "none"}
    for item in objects:
        related = [
            ob
            for ob in item.obligations.all()
            if ob.is_active and ob.legal_status == LegalStatus.ACTIVE
        ]
        traffic = rank_traffic.get(item.object_rank, "none")
        current = (
            max(related, key=lambda ob: (ob.issued_date or date.min, ob.created_at))
            if related
            else None
        )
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
                    "region": item.shown_place,
                    "object_type": item.object_type,
                    "precision": item.place_label(),
                }
            )
    catalog = _catalog_choices()
    return render(
        request,
        "heritage/map.html",
        {
            "form": form,
            "rows": rows,
            "points": points,
            "regions": catalog["regions"],
            "object_types": catalog["object_types"],
            "today": today,
        },
    )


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


def summary_download(request, pk):
    summary = get_object_or_404(Summary, pk=pk)
    response = HttpResponse(summary.content_md, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = (
        f'attachment; filename="summary-{summary.created_at:%Y%m%d-%H%M}.md"'
    )
    return response


def archive_list(request):
    refresh_expired_orders()
    q = (request.GET.get("q") or "").strip()
    orders = (
        Obligation.objects.exclude(legal_status=LegalStatus.ACTIVE)
        .select_related("object", "document")
    )
    if q:
        orders = orders.filter(
            Q(object__name__icontains=q)
            | Q(object__address__icontains=q)
            | Q(order_number__icontains=q)
            | Q(void_reason__icontains=q)
        )
    sort, direction = _sort_request(request, {"object", "order", "date"})
    if sort == "object":
        orders = orders.order_by(_directed("object__name", direction, text=True))
    elif sort == "order":
        orders = orders.order_by(_directed("order_number", direction, numeric=True))
    elif sort == "date":
        orders = orders.order_by(
            _directed("voided_on", direction),
            _directed("issued_date", direction),
        )
    else:
        orders = orders.order_by("-voided_on", "-issued_date", "object__name")
    paginator = Paginator(orders, 50)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "heritage/archive_list.html",
        {
            "page": page,
            "q": q,
            "total": orders.count(),
            "sort": sort,
            "direction": direction if sort else "",
        },
    )


def notice_list(request):
    sync_staff_notices()
    notices = StaffNotice.objects.filter(active=True).select_related(
        "obligation", "obligation__object"
    )
    sort, direction = _sort_request(request, {"object", "kind", "deadline"})
    if sort == "object":
        notices = notices.order_by(
            _directed("obligation__object__name", direction, text=True)
        )
    elif sort == "kind":
        notices = notices.order_by(_directed("kind", direction, text=True))
    elif sort == "deadline":
        notices = notices.order_by(_directed("obligation__deadline", direction))
    paginator = Paginator(notices, 50)
    page = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "heritage/notice_list.html",
        {
            "page": page,
            "sort": sort,
            "direction": direction if sort else "",
        },
    )
