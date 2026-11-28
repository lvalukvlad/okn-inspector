"""Django ORM-модели OKN Inspector."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class DocumentStatus(models.TextChoices):
    UPLOADED = "uploaded", "Загружен"
    PROCESSING = "processing", "В обработке"
    INDEXED = "indexed", "Проиндексирован"
    FAILED = "failed", "Ошибка"


class ObligationStatus(models.TextChoices):
    DRAFT = "draft", "Черновик"
    CONFIRMED = "confirmed", "Подтверждено"
    EDITED = "edited", "Исправлено"
    COMPLETED = "completed", "Выполнено"
    REJECTED = "rejected", "Отклонено"


ACTIVE_OBLIGATION_STATUSES = (
    ObligationStatus.DRAFT,
    ObligationStatus.CONFIRMED,
    ObligationStatus.EDITED,
)

NO_NEED_TEXT = "Отсутствует необходимость"
WORKING_ORDERS_FROM = date(2021, 1, 1)


class LegalStatus(models.TextChoices):
    ACTIVE = "active", "Действует"
    EXPIRED = "expired", "Неактуален, срок истёк"
    SUPERSEDED = "superseded", "Неактуален, заменён"
    VOIDED = "voided", "Утратил силу"


def is_no_need(value: str | None) -> bool:
    text = (value or "").strip().casefold().replace("ё", "е")
    return "отсутствует необходимость" in text


def traffic_for(day: date | None, today: date | None = None) -> str:
    """Светофор срока: >30 зелёный, 21–30 жёлтый, ≤20 красный."""
    if day is None:
        return "none"
    today = today or timezone.localdate()
    days = (day - today).days
    if days < 0:
        return "overdue"
    if days <= 20:
        return "critical"
    if days <= 30:
        return "warning"
    return "ok"


def work_label(raw: str | None, work_date: date | None) -> str:
    if is_no_need(raw):
        return NO_NEED_TEXT
    if work_date is not None:
        return f"{work_date:%d.%m.%Y}"
    return (raw or "").strip()


class ConditionLevel(models.TextChoices):
    GOOD = "good", "Хорошее"
    SATISFACTORY = "satisfactory", "Удовлетворительное"
    UNSATISFACTORY = "unsatisfactory", "Неудовлетворительное"
    EMERGENCY = "emergency", "Аварийное"
    RUINED = "ruined", "Руинированное"
    UNKNOWN = "unknown", "Не определено"


class Forecast(models.TextChoices):
    FAVORABLE = "favorable", "Благоприятный"
    NEUTRAL = "neutral", "Умеренный"
    UNFAVORABLE = "unfavorable", "Неблагоприятный"
    CRITICAL = "critical", "Критический"
    UNKNOWN = "unknown", "Нет данных"


class SubscriptionFrequency(models.TextChoices):
    DAILY = "daily", "Ежедневно"
    WEEKLY = "weekly", "Еженедельно"
    MONTHLY = "monthly", "Ежемесячно"


class NotificationChannel(models.TextChoices):
    TELEGRAM = "telegram", "Telegram"
    EMAIL = "email", "Email"


class UUIDModel(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    class Meta:
        abstract = True


class TimestampedModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class Document(UUIDModel, TimestampedModel):
    doc_id = models.CharField(max_length=200, unique=True)
    file = models.FileField(upload_to="documents/%Y/%m/", blank=True)
    filename = models.CharField(max_length=500, blank=True)
    source_path = models.CharField(max_length=1000, blank=True)
    document_type = models.CharField(max_length=100, blank=True)
    content_hash = models.CharField(max_length=64, blank=True, db_index=True)
    status = models.CharField(
        max_length=32,
        choices=DocumentStatus.choices,
        default=DocumentStatus.UPLOADED,
        db_index=True,
    )
    page_count = models.PositiveIntegerField(default=0)
    chunk_count = models.PositiveIntegerField(default=0)
    uploaded_at = models.DateTimeField(auto_now_add=True)
    indexed_at = models.DateTimeField(null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-uploaded_at"]
        verbose_name = "Документ"
        verbose_name_plural = "Документы"

    def __str__(self) -> str:
        return self.filename or self.doc_id

    def order_numbers_label(self) -> str:
        seen: list[str] = []
        for item in self.obligations.all():
            number = (item.order_number or "").strip()
            if number and number not in seen:
                seen.append(number)
        return ", ".join(f"№{number}" for number in seen)

    def primary_obligation(self):
        items = list(self.obligations.all())
        if not items:
            return None
        return max(items, key=lambda item: (item.issued_date or date.min, item.created_at))


class HeritageObject(UUIDModel, TimestampedModel):
    external_id = models.CharField(max_length=100, unique=True, null=True, blank=True)
    registration_number = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        verbose_name="Регистрационный номер",
    )
    name = models.CharField(max_length=500, db_index=True)
    address = models.CharField(max_length=1000, blank=True)
    region = models.CharField(max_length=200, blank=True, db_index=True)
    category = models.CharField(max_length=50, blank=True)
    object_type = models.CharField(max_length=100, blank=True, db_index=True)
    kind = models.CharField(max_length=100, blank=True)
    lat = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    lon = models.DecimalField(max_digits=9, decimal_places=6, null=True, blank=True)
    metadata = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["name"]
        verbose_name = "Объект культурного наследия"
        verbose_name_plural = "Объекты культурного наследия"
        indexes = [
            models.Index(fields=["region", "object_type"], name="heritage_ob_region_type_idx"),
        ]

    def __str__(self) -> str:
        return self.name

    def place_label(self) -> str:
        precision = ((self.metadata or {}).get("geocode") or {}).get("precision")
        return {"house": "дом", "street": "улица"}.get(precision or "", "")

    def current_order(self):
        active = [
            item
            for item in self.obligations.all()
            if item.legal_status == LegalStatus.ACTIVE
            and item.status in ACTIVE_OBLIGATION_STATUSES
        ]
        if not active:
            return None
        return max(active, key=lambda item: (item.issued_date or date.min, item.created_at))


class Obligation(UUIDModel, TimestampedModel):
    object = models.ForeignKey(
        HeritageObject,
        on_delete=models.CASCADE,
        related_name="obligations",
        verbose_name="Объект",
    )
    document = models.ForeignKey(
        Document,
        on_delete=models.CASCADE,
        related_name="obligations",
        verbose_name="Документ",
    )
    requirement_type = models.CharField(max_length=200, blank=True)
    order_number = models.CharField(
        max_length=50,
        blank=True,
        db_index=True,
        verbose_name="Номер приказа",
    )
    site_title = models.TextField(blank=True, verbose_name="Название на сайте")
    source_url = models.CharField(max_length=1000, blank=True, verbose_name="Ссылка на PDF")
    level = models.CharField(max_length=50, blank=True, verbose_name="Уровень")
    issued_date = models.DateField(null=True, blank=True, verbose_name="Дата приказа")
    published_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Дата публикации",
    )
    valid_until = models.DateField(
        null=True,
        blank=True,
        db_index=True,
        verbose_name="Действует до",
    )
    project_works_raw = models.CharField(
        max_length=500,
        blank=True,
        verbose_name="Проектные работы",
    )
    project_works_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Срок проектных работ",
    )
    production_works_raw = models.CharField(
        max_length=500,
        blank=True,
        verbose_name="Производственные работы",
    )
    production_works_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Срок производственных работ",
    )
    legal_status = models.CharField(
        max_length=32,
        choices=LegalStatus.choices,
        default=LegalStatus.ACTIVE,
        db_index=True,
        verbose_name="Актуальность приказа",
    )
    voided_on = models.DateField(
        null=True,
        blank=True,
        verbose_name="Дата утраты силы",
    )
    void_reason = models.TextField(blank=True, verbose_name="Основание утраты силы")
    deadline = models.DateField(null=True, blank=True, db_index=True)
    deadline_raw = models.CharField(max_length=500, blank=True)
    responsible_party = models.CharField(max_length=500, blank=True)
    authority = models.CharField(max_length=500, blank=True)
    status = models.CharField(
        max_length=32,
        choices=ObligationStatus.choices,
        default=ObligationStatus.DRAFT,
        db_index=True,
    )
    completed_at = models.DateTimeField(null=True, blank=True)
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="completed_obligations",
        verbose_name="Кто закрыл",
    )
    condition_level = models.CharField(
        max_length=32,
        choices=ConditionLevel.choices,
        default=ConditionLevel.UNKNOWN,
        db_index=True,
        verbose_name="Состояние",
    )
    condition_details = models.TextField(blank=True, verbose_name="Детали состояния")
    forecast = models.CharField(
        max_length=32,
        choices=Forecast.choices,
        default=Forecast.UNKNOWN,
        db_index=True,
        verbose_name="Прогноз",
    )
    forecast_reason = models.TextField(blank=True, verbose_name="Обоснование прогноза")
    forecast_updated_at = models.DateTimeField(null=True, blank=True)
    confidence = models.DecimalField(
        max_digits=3,
        decimal_places=2,
        null=True,
        blank=True,
    )
    source_page = models.PositiveIntegerField(null=True, blank=True)
    source_quote = models.TextField(blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["deadline", "created_at"]
        verbose_name = "Охранное обязательство"
        verbose_name_plural = "Охранные обязательства"
        indexes = [
            models.Index(fields=["deadline", "status"], name="heritage_ob_deadline_idx"),
            models.Index(fields=["status", "requirement_type"], name="heritage_ob_status_idx"),
            models.Index(fields=["forecast", "status"], name="heritage_ob_forecast_idx"),
            models.Index(fields=["legal_status", "issued_date"], name="heritage_ob_legal_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.object.name}: {self.requirement_type or 'требование'}"

    @property
    def confidence_percent(self) -> int | None:
        if self.confidence is None:
            return None
        return int(Decimal(self.confidence) * 100)

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE_OBLIGATION_STATUSES

    @property
    def is_closed(self) -> bool:
        return self.status in {ObligationStatus.COMPLETED, ObligationStatus.REJECTED}

    @property
    def days_left(self) -> int | None:
        if self.deadline is None:
            return None
        return (self.deadline - timezone.localdate()).days

    @property
    def priority_bucket(self) -> str:
        if self.status in {ObligationStatus.COMPLETED, ObligationStatus.REJECTED}:
            return "closed"
        days = self.days_left
        if days is not None and days < 0:
            return "overdue"
        if days is not None and days <= 20:
            return "critical"
        if days is not None and days <= 30:
            return "warning"
        if days is not None:
            return "planned"
        return "none"

    @property
    def priority_rank(self) -> int:
        return {
            "overdue": 0,
            "critical": 1,
            "warning": 2,
            "planned": 3,
            "none": 4,
            "closed": 5,
        }[self.priority_bucket]

    @property
    def priority_label(self) -> str:
        return {
            "overdue": "Просрочено",
            "critical": "Критично",
            "warning": "21–30 дней",
            "planned": "В плане",
            "none": "Без срока",
            "closed": "Закрыто",
        }[self.priority_bucket]

    @property
    def condition_label(self) -> str:
        return self.get_condition_level_display()

    @property
    def forecast_label(self) -> str:
        return self.get_forecast_display()

    @property
    def deadline_label(self) -> str:
        if self.deadline:
            return f"{self.deadline:%d.%m.%Y} · {self.days_left_label}"
        return self.deadline_raw or "—"

    @property
    def project_works_label(self) -> str:
        return work_label(self.project_works_raw, self.project_works_date) or "—"

    @property
    def production_works_label(self) -> str:
        return work_label(self.production_works_raw, self.production_works_date) or "—"

    @property
    def project_works_traffic(self) -> str:
        if is_no_need(self.project_works_raw):
            return "none"
        return traffic_for(self.project_works_date)

    @property
    def production_works_traffic(self) -> str:
        if is_no_need(self.production_works_raw):
            return "none"
        return traffic_for(self.production_works_date)

    @property
    def valid_until_traffic(self) -> str:
        if self.legal_status in {LegalStatus.SUPERSEDED, LegalStatus.VOIDED}:
            return "none"
        return traffic_for(self.valid_until)

    @property
    def urgency(self) -> str:
        if self.status in {ObligationStatus.COMPLETED, ObligationStatus.REJECTED}:
            return "closed"
        days = self.days_left
        if days is None:
            return "none"
        if days < 0:
            return "overdue"
        if days <= 20:
            return "critical"
        if days <= 30:
            return "warning"
        return "ok"

    @property
    def days_left_label(self) -> str:
        if self.status == ObligationStatus.COMPLETED:
            return "выполнено"
        if self.status == ObligationStatus.REJECTED:
            return "отклонено"
        days = self.days_left
        if days is None:
            return "без срока"
        if days < 0:
            return f"просрочено на {abs(days)} дн."
        if days == 0:
            return "сегодня"
        return f"осталось {days} дн."

    @property
    def execution_status(self) -> str:
        if self.status == ObligationStatus.COMPLETED:
            return "completed"

        if self.status == ObligationStatus.REJECTED:
            return "rejected"

        if self.deadline and self.deadline < timezone.localdate():
            return "overdue"

        return "in_progress"

    @property
    def execution_status_label(self) -> str:
        labels = {
            "completed": "Выполнено",
            "overdue": "Срок истёк",
            "in_progress": "В процессе",
            "rejected": "Отклонено",
        }

        return labels[self.execution_status]

    @property
    def legal_status_label(self) -> str:
        labels = {
            LegalStatus.ACTIVE: "Действует",
            LegalStatus.EXPIRED: "Неактуален, срок истёк",
            LegalStatus.SUPERSEDED: "Утратил силу",
            LegalStatus.VOIDED: "Утратил силу",
        }

        return labels.get(self.legal_status, "Не определено")


class WorkItem(UUIDModel, TimestampedModel):
    obligation = models.ForeignKey(
        Obligation,
        on_delete=models.CASCADE,
        related_name="work_items",
        verbose_name="Обязательство",
    )
    title = models.CharField(max_length=500)
    planned_start = models.DateField(null=True, blank=True)
    planned_end = models.DateField(null=True, blank=True)
    actual_end = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=50, blank=True)
    source_page = models.PositiveIntegerField(null=True, blank=True)

    class Meta:
        ordering = ["planned_start", "title"]
        verbose_name = "Работа по графику"
        verbose_name_plural = "График работ"

    def __str__(self) -> str:
        return self.title


class Subscription(UUIDModel, TimestampedModel):
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="subscriptions",
        verbose_name="Пользователь",
    )
    filter_json = models.JSONField(default=dict, blank=True)
    frequency = models.CharField(
        max_length=32,
        choices=SubscriptionFrequency.choices,
        default=SubscriptionFrequency.WEEKLY,
    )
    channel = models.CharField(
        max_length=32,
        choices=NotificationChannel.choices,
        default=NotificationChannel.TELEGRAM,
    )
    telegram_chat_id = models.CharField(
        max_length=64,
        blank=True,
        verbose_name="Telegram chat id",
    )
    active = models.BooleanField(default=True)
    next_run_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Подписка"
        verbose_name_plural = "Подписки"

    def __str__(self) -> str:
        return f"{self.user} / {self.get_frequency_display()}"


class Notification(UUIDModel, TimestampedModel):
    subscription = models.ForeignKey(
        Subscription,
        on_delete=models.CASCADE,
        related_name="notifications",
        null=True,
        blank=True,
    )
    sent_at = models.DateTimeField(null=True, blank=True)
    channel = models.CharField(max_length=32, choices=NotificationChannel.choices)
    status = models.CharField(max_length=32, default="pending")
    payload = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Уведомление"
        verbose_name_plural = "Уведомления"

    def __str__(self) -> str:
        return f"{self.channel}: {self.status}"


class VisitResult(models.TextChoices):
    IN_PROGRESS = "in_progress", "Работы ведутся"
    NOT_STARTED = "not_started", "Работы не ведутся"
    DONE = "done", "Выполнено"


class ControlVisit(UUIDModel, TimestampedModel):
    obligation = models.ForeignKey(
        Obligation,
        on_delete=models.CASCADE,
        related_name="visits",
        verbose_name="Обязательство",
    )
    visited_on = models.DateField(verbose_name="Дата обхода")
    result = models.CharField(
        max_length=32,
        choices=VisitResult.choices,
        verbose_name="Результат",
    )
    comment = models.TextField(blank=True, verbose_name="Комментарий")

    class Meta:
        ordering = ["-visited_on", "-created_at"]
        verbose_name = "Контрольный обход"
        verbose_name_plural = "Контрольные обходы"

    def __str__(self) -> str:
        return f"{self.visited_on:%d.%m.%Y}: {self.get_result_display()}"


class NoticeKind(models.TextChoices):
    WARNING = "warning", "Жёлтая зона"
    CRITICAL = "critical", "Красная зона"
    OVERDUE = "overdue", "Просрочка"


class StaffNotice(UUIDModel, TimestampedModel):
    obligation = models.ForeignKey(
        Obligation,
        on_delete=models.CASCADE,
        related_name="staff_notices",
        verbose_name="Обязательство",
    )
    kind = models.CharField(max_length=32, choices=NoticeKind.choices)
    active = models.BooleanField(default=True, db_index=True)

    class Meta:
        ordering = ["-active", "-updated_at"]
        verbose_name = "Внутреннее уведомление"
        verbose_name_plural = "Внутренние уведомления"
        constraints = [
            models.UniqueConstraint(
                fields=["obligation", "kind"],
                name="heritage_notice_obligation_kind",
            )
        ]

    def __str__(self) -> str:
        return f"{self.get_kind_display()}: {self.obligation}"


class Summary(UUIDModel, TimestampedModel):
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="summaries",
    )
    filter_json = models.JSONField(default=dict, blank=True)
    content_md = models.TextField()
    file_path = models.CharField(max_length=1000, blank=True)
    model_version = models.CharField(max_length=100, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Сводка"
        verbose_name_plural = "Сводки"

    def __str__(self) -> str:
        return f"Сводка от {self.created_at:%d.%m.%Y %H:%M}"


class ExtractionRun(UUIDModel, TimestampedModel):
    document = models.ForeignKey(
        Document,
        on_delete=models.CASCADE,
        related_name="extraction_runs",
        verbose_name="Документ",
    )
    model = models.CharField(max_length=200)
    prompt_tokens = models.PositiveIntegerField(default=0)
    completion_tokens = models.PositiveIntegerField(default=0)
    raw_json = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Запуск extraction"
        verbose_name_plural = "Запуски extraction"

    def __str__(self) -> str:
        return f"{self.document} / {self.model}"


class RiskScore(UUIDModel, TimestampedModel):
    obligation = models.ForeignKey(
        Obligation,
        on_delete=models.CASCADE,
        related_name="risk_scores",
        verbose_name="Обязательство",
    )
    model_version = models.CharField(max_length=100)
    computed_at = models.DateTimeField(auto_now_add=True)
    risk_score = models.DecimalField(max_digits=4, decimal_places=3)
    risk_level = models.CharField(max_length=32)
    features_json = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["-computed_at"]
        verbose_name = "Оценка риска"
        verbose_name_plural = "Оценки риска"

    def __str__(self) -> str:
        return f"{self.obligation} / {self.risk_level}"
