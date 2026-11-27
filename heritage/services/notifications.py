"""Напоминания по порогам срока и ручная отправка в журнал / Telegram."""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from dataclasses import dataclass

from django.conf import settings
from django.utils import timezone

from heritage.models import (
    ACTIVE_OBLIGATION_STATUSES,
    Notification,
    NotificationChannel,
    Obligation,
    Subscription,
)

THRESHOLD_OVERDUE = "overdue"
THRESHOLD_DUE_0 = "due_0"
THRESHOLD_DUE_7 = "due_7"
THRESHOLD_DUE_30 = "due_30"
THRESHOLD_MANUAL = "manual"

AUTOMATIC_THRESHOLDS = (
    THRESHOLD_OVERDUE,
    THRESHOLD_DUE_0,
    THRESHOLD_DUE_7,
    THRESHOLD_DUE_30,
)


class TelegramError(Exception):
    """Telegram Bot API не принял сообщение."""


@dataclass
class ReminderResult:
    created: int
    sent: int
    logged: int
    failed: int


def threshold_for(days: int | None) -> str | None:
    if days is None:
        return None
    if days < 0:
        return THRESHOLD_OVERDUE
    if days == 0:
        return THRESHOLD_DUE_0
    if days == 7:
        return THRESHOLD_DUE_7
    if days == 30:
        return THRESHOLD_DUE_30
    return None


def threshold_label(threshold: str) -> str:
    return {
        THRESHOLD_OVERDUE: "просрочено",
        THRESHOLD_DUE_0: "срок сегодня",
        THRESHOLD_DUE_7: "до срока 7 дней",
        THRESHOLD_DUE_30: "до срока 30 дней",
        THRESHOLD_MANUAL: "ручное напоминание",
    }.get(threshold, threshold)


def reminder_text(obligation: Obligation, threshold: str) -> str:
    deadline = obligation.deadline.strftime("%d.%m.%Y") if obligation.deadline else "без даты"
    return (
        f"ОКН.Инспектор: {obligation.object.name}\n"
        f"{obligation.requirement_type or 'требование'}\n"
        f"Срок: {deadline}. {obligation.days_left_label}.\n"
        f"Прогноз: {obligation.forecast_label}. {obligation.forecast_reason}\n"
        f"Порог: {threshold_label(threshold)}.\n"
        "Оценка по правилам инспектора, не статистическая модель."
    )


def subscription_matches(subscription: Subscription, obligation: Obligation) -> bool:
    filters = subscription.filter_json or {}
    region = (filters.get("region") or "").strip()
    object_type = (filters.get("object_type") or "").strip()
    if region and obligation.object.region != region:
        return False
    if object_type and obligation.object.object_type != object_type:
        return False
    return True


def already_sent(subscription: Subscription, obligation: Obligation, threshold: str) -> bool:
    return Notification.objects.filter(
        subscription=subscription,
        payload__obligation_id=str(obligation.pk),
        payload__threshold=threshold,
    ).exists()


def deliver_telegram(chat_id: str, text: str) -> None:
    token = (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    if not token or not chat_id:
        raise TelegramError("нет токена или chat id")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    body = json.dumps({"chat_id": chat_id, "text": text}).encode()
    request = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")[:300]
        raise TelegramError(f"Telegram HTTP {exc.code}: {detail}") from exc
    except urllib.error.URLError as exc:
        raise TelegramError(f"Telegram недоступен: {exc.reason}") from exc
    try:
        parsed = json.loads(raw.decode())
    except json.JSONDecodeError as exc:
        raise TelegramError("Telegram вернул не JSON") from exc
    if not parsed.get("ok"):
        raise TelegramError(str(parsed.get("description") or "Telegram отклонил сообщение"))


def send_reminder(
    obligation: Obligation,
    *,
    threshold: str,
    subscription: Subscription | None = None,
    user_id: int | None = None,
) -> Notification:
    text = reminder_text(obligation, threshold)
    channel = (
        subscription.channel if subscription else NotificationChannel.TELEGRAM
    )
    chat_id = (subscription.telegram_chat_id if subscription else "") or ""
    token = (getattr(settings, "TELEGRAM_BOT_TOKEN", "") or "").strip()
    payload = {
        "obligation_id": str(obligation.pk),
        "threshold": threshold,
        "object_name": obligation.object.name,
        "message": text,
        "user_id": user_id if user_id is not None else (
            subscription.user_id if subscription else None
        ),
    }
    notification = Notification.objects.create(
        subscription=subscription,
        channel=channel,
        status="pending",
        payload=payload,
    )

    can_send = (
        channel == NotificationChannel.TELEGRAM and bool(token) and bool(chat_id.strip())
    )
    if not can_send:
        notification.status = "logged"
        notification.sent_at = timezone.now()
        payload["delivery"] = (
            "журнал: Telegram не отправлен"
            if channel == NotificationChannel.TELEGRAM
            else "журнал: внешний канал не подключён"
        )
        notification.payload = payload
        notification.save(update_fields=["status", "sent_at", "payload", "updated_at"])
        return notification

    try:
        deliver_telegram(chat_id.strip(), text)
    except TelegramError as exc:
        notification.status = "failed"
        payload["error"] = str(exc)
        notification.payload = payload
        notification.save(update_fields=["status", "payload", "updated_at"])
        return notification

    notification.status = "sent"
    notification.sent_at = timezone.now()
    notification.save(update_fields=["status", "sent_at", "updated_at"])
    return notification


def send_due_reminders() -> ReminderResult:
    result = ReminderResult(created=0, sent=0, logged=0, failed=0)
    subscriptions = list(
        Subscription.objects.filter(active=True).select_related("user")
    )
    if not subscriptions:
        return result

    obligations = Obligation.objects.filter(
        status__in=ACTIVE_OBLIGATION_STATUSES,
        deadline__isnull=False,
    ).select_related("object")
    for obligation in obligations:
        threshold = threshold_for(obligation.days_left)
        if threshold not in AUTOMATIC_THRESHOLDS:
            continue
        for subscription in subscriptions:
            if not subscription_matches(subscription, obligation):
                continue
            if already_sent(subscription, obligation, threshold):
                continue
            notification = send_reminder(
                obligation,
                threshold=threshold,
                subscription=subscription,
            )
            result.created += 1
            if notification.status == "sent":
                result.sent += 1
            elif notification.status == "failed":
                result.failed += 1
            else:
                result.logged += 1
    return result
