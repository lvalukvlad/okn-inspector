"""Формы Django для загрузки, фильтров и редактирования."""

from __future__ import annotations

from django import forms

from .models import (
    ConditionLevel,
    Document,
    HeritageObject,
    Obligation,
)


class DocumentUploadForm(forms.ModelForm):
    class Meta:
        model = Document
        fields = ["file"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        self.fields["file"].required = True
        self.fields["file"].max_length = 500

        self.fields["file"].widget.attrs.update({
            "accept": ".pdf,application/pdf",
        })

    def clean_file(self):
        file = self.cleaned_data["file"]

        if file and file.size > 100 * 1024 * 1024:
            raise forms.ValidationError(
                "Размер файла не должен превышать 100 МБ."
            )

        name = (getattr(file, "name", "") or "").lower()

        if file and not name.endswith(".pdf"):
            raise forms.ValidationError(
                "Выберите документ в формате PDF."
            )

        return file


class _DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("format", "%Y-%m-%d")
        super().__init__(*args, **kwargs)


class ObligationEditForm(forms.ModelForm):
    object_name = forms.CharField(required=False, label="Название объекта")
    registration_number = forms.CharField(required=False, label="Регистрационный номер")
    address = forms.CharField(required=False, label="Адрес")
    category = forms.CharField(required=False, label="Категория объекта")

    class Meta:
        model = Obligation
        fields = [
            "order_number",
            "condition_level",
            "condition_details",
            "issued_date",
            "project_works_raw",
            "production_works_raw",
            "deadline_raw",
            "notes",
        ]
        labels = {
            "order_number": "Номер приказа",
            "condition_level": "Состояние объекта",
            "condition_details": "Описание состояния объекта",
            "issued_date": "Дата приказа",
            "project_works_raw": "Проектные работы",
            "production_works_raw": "Производственные работы",
            "deadline_raw": "Срок в исходной формулировке",
            "notes": "Примечания инспектора",
        }
        widgets = {
            "issued_date": _DateInput(),
            "project_works_raw": forms.TextInput(
                attrs={"placeholder": "дата или «Отсутствует необходимость»"}
            ),
            "production_works_raw": forms.TextInput(
                attrs={"placeholder": "дата или «Отсутствует необходимость»"}
            ),
            "condition_details": forms.Textarea(attrs={"rows": 2}),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["condition_level"].required = False
        heritage_object = getattr(self.instance, "object", None)
        if heritage_object is not None and heritage_object.pk:
            self.fields["object_name"].initial = heritage_object.name
            self.fields["registration_number"].initial = heritage_object.registration_number
            self.fields["address"].initial = heritage_object.address
            self.fields["category"].initial = heritage_object.category

    def clean_condition_level(self):
        return self.cleaned_data.get("condition_level") or ConditionLevel.UNKNOWN

    def clean(self):
        from .services.order_text import date_not_before_issue
        from .services.orders import normalize_work

        cleaned = super().clean()
        issued = cleaned.get("issued_date")

        for prefix in ("project_works", "production_works"):
            raw_field = f"{prefix}_raw"
            date_field = f"{prefix}_date"

            raw = (cleaned.get(raw_field) or "").strip()

            initial_raw = (
                getattr(self.instance, raw_field, "") or ""
            ).strip()

            if raw == initial_raw:
                explicit_date = getattr(
                    self.instance, date_field, None
                )
            else:
                explicit_date = None

            normalized_raw, normalized_date = normalize_work(
                raw,
                explicit_date,
            )

            if (
                normalized_date is not None
                and date_not_before_issue(
                    normalized_date, issued
                ) is None
            ):
                self.add_error(
                    raw_field,
                    "Срок окончания работ не может быть раньше даты приказа."
                )
                continue

            cleaned[raw_field] = normalized_raw
            cleaned[date_field] = normalized_date

        return cleaned

class ObligationFilterForm(forms.Form):
    q = forms.CharField(required=False, label="Поиск")
    status = forms.ChoiceField(
        label="Статус исполнения",
        required=False,
        choices=[
            ("", "Все статусы"),
            ("in_progress", "В процессе"),
            ("completed", "Выполнено"),
            ("overdue", "Просрочено"),
        ],
    )
    priority = forms.ChoiceField(
        required=False,
        label="Приоритет",
        choices=[
            ("", "Любой"),
            ("overdue", "Просрочено"),
            ("critical", "До 20 дней"),
            ("warning", "21–30 дней"),
            ("planned", "Более 30 дней"),
            ("none", "Без срока"),
        ],
    )
    condition = forms.ChoiceField(
        required=False,
        label="Состояние",
        choices=[("", "Любое"), *Obligation._meta.get_field("condition_level").choices],
    )
    kind = forms.CharField(required=False, label="Вид объекта")
    region = forms.CharField(required=False, label="Регион")
    object_type = forms.CharField(required=False, label="Тип объекта")
    deadline_from = forms.DateField(
        required=False,
        label="Срок от",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    deadline_to = forms.DateField(
        required=False,
        label="Срок до",
        widget=forms.DateInput(format="%Y-%m-%d", attrs={"type": "date"}),
    )
    sort = forms.CharField(required=False, label="Сортировка")
    legal = forms.ChoiceField(
        label="Актуальность",
        required=False,
        choices=[
            ("all", "Все приказы"),
            ("active", "Действует"),
            ("expired", "Неактуален, срок истёк"),
            ("voided", "Утратил силу"),
        ],
        initial="all",
    )
    scope = forms.ChoiceField(
        required=False,
        label="Период",
        choices=[("all", "Все годы")],
        initial="all",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        years = Obligation.objects.exclude(issued_date__isnull=True).dates(
            "issued_date", "year"
        )
        self.fields["scope"].choices = [
            ("all", "Все годы"),
            *[(str(item.year), f"с {item.year}") for item in years],
        ]



class OrderSaveForm(forms.Form):
    registration_number = forms.CharField(
        required=False,
        label="Регистрационный номер",
    )

    order_number = forms.CharField(
        required=False,
        label="Номер приказа",
    )

    object_name = forms.CharField(
        required=False,
        label="Название",
    )

    address = forms.CharField(
        required=False,
        label="Адрес",
    )

    category = forms.CharField(
        required=False,
        label="Категория объекта",
    )

    kind = forms.CharField(
        required=False,
        label="Вид",
    )

    issued_date = forms.DateField(
        required=False,
        label="Дата приказа",
        widget=_DateInput(),
    )
    condition_level = forms.ChoiceField(
        label="Состояние объекта",
        choices=ConditionLevel.choices,
        required=False,
        initial=ConditionLevel.UNKNOWN,
    )

    condition_details = forms.CharField(
        label="Описание состояния объекта",
        required=False,
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def clean_condition_level(self):
        return (
            self.cleaned_data.get("condition_level")
            or ConditionLevel.UNKNOWN
        )

    project_works_raw = forms.CharField(
        required=False,
        label="Проектные работы",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например: 2025–2028",
            }
        ),
    )

    project_works_date = forms.DateField(
        required=False,
        widget=forms.HiddenInput(),
    )

    production_works_raw = forms.CharField(
        required=False,
        label="Производственные работы",
        widget=forms.TextInput(
            attrs={
                "placeholder": "Например: 2025–2029",
            }
        ),
    )

    production_works_date = forms.DateField(
        required=False,
        widget=forms.HiddenInput(),
    )

    def clean(self):
        from .services.orders import normalize_work, parse_date

        cleaned = super().clean()

        if not (cleaned.get("object_name") or "").strip() and not (
            cleaned.get("order_number") or ""
        ).strip():
            raise forms.ValidationError(
                "Укажите название объекта или номер приказа."
            )

        reg = (cleaned.get("registration_number") or "").strip()

        if reg and HeritageObject.objects.filter(
            registration_number__iexact=reg
        ).count() > 1:
            raise forms.ValidationError(
                "В базе найдено несколько объектов "
                "с таким регистрационным номером."
            )

        for prefix in ("project_works", "production_works"):
            raw_field = f"{prefix}_raw"
            date_field = f"{prefix}_date"

            raw = (cleaned.get(raw_field) or "").strip()

            initial_raw = (
                self.initial.get(raw_field) or ""
            ).strip()

            # Текст срока не меняли — остаётся прежняя дата.
            if raw == initial_raw:
                explicit_date = parse_date(
                    self.initial.get(date_field)
                )
            else:
                explicit_date = None

            normalized_raw, normalized_date = normalize_work(
                raw,
                explicit_date,
            )

            cleaned[raw_field] = normalized_raw
            cleaned[date_field] = normalized_date

        return cleaned



class MapFilterForm(forms.Form):
    region = forms.CharField(required=False, label="Регион")
    object_type = forms.CharField(required=False, label="Тип объекта")
    priority = forms.ChoiceField(
        required=False,
        label="Срок",
        choices=[
            ("", "Любой"),
            ("overdue", "Просрочено"),
            ("critical", "До 20 дней"),
            ("warning", "21–30 дней"),
            ("planned", "Больше 30 дней"),
            ("none", "Без срока"),
        ],
    )


class ControlVisitForm(forms.Form):
    visited_on = forms.DateField(
        label="Дата обхода",
        widget=_DateInput(),
    )

    result = forms.ChoiceField(
        label="Результат",
        choices=[
            ("in_progress", "Работы ведутся"),
            ("not_started", "Работы не ведутся"),
            ("done", "Выполнено"),
        ],
    )

    comment = forms.CharField(
        required=False,
        label="Комментарий",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    attachment = forms.FileField(
        required=False,
        label="Подтверждающий документ",
        max_length=255,
        widget=forms.ClearableFileInput(
            attrs={"accept": ".pdf,.doc,.docx"}
        ),
    )

    def clean_attachment(self):
        file = self.cleaned_data.get("attachment")

        if file:
            if file.size > 100 * 1024 * 1024:
                raise forms.ValidationError(
                    "Размер файла не должен превышать 100 МБ."
                )

            if not file.name.lower().endswith(
                (".pdf", ".doc", ".docx")
            ):
                raise forms.ValidationError(
                    "Допустимые форматы: PDF, DOC, DOCX."
                )

        return file

    def clean(self):
        cleaned = super().clean()

        if (
            not cleaned.get("attachment")
            and "attachment" not in self.errors
        ):
            self.add_error(
                "attachment",
                "Прикрепите подтверждающий документ.",
            )

        return cleaned


class VoidOrderForm(forms.Form):
    voided_on = forms.DateField(label="Дата утраты силы", widget=_DateInput())
    void_reason = forms.CharField(
        label="Основание",
        widget=forms.Textarea(attrs={"rows": 2}),
    )

    def clean_void_reason(self):
        reason = (self.cleaned_data.get("void_reason") or "").strip()
        if len(reason) < 3:
            raise forms.ValidationError("Укажите основание утраты силы.")
        return reason


class ProfileForm(forms.Form):
    username = forms.CharField(label="Логин", max_length=150)

    def __init__(self, *args, user=None, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_username(self):
        import re

        from django.contrib.auth import get_user_model

        username = (self.cleaned_data.get("username") or "").strip()
        if not username:
            raise forms.ValidationError("Логин не может быть пустым.")
        if not re.fullmatch(r"[\w.@+-]+", username):
            raise forms.ValidationError(
                "Логин может содержать буквы, цифры и символы @ . + - _."
            )

        taken = get_user_model().objects.filter(username__iexact=username)
        if self.user is not None:
            taken = taken.exclude(pk=self.user.pk)
        if taken.exists():
            raise forms.ValidationError("Такой логин уже занят.")
        return username


