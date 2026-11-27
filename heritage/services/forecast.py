"""Правила прогноза для MVP.

Прогноз — не ML, а прозрачная эвристика по состоянию, сроку и статусу.
Позже её заменит риск-модель, но поле и UI останутся.
"""

from __future__ import annotations

from django.utils import timezone

from heritage.models import ConditionLevel, Forecast, Obligation, ObligationStatus


def calculate_forecast(obligation: Obligation) -> tuple[str, str]:
    if obligation.status == ObligationStatus.COMPLETED:
        return Forecast.FAVORABLE, "Обязательство выполнено."
    if obligation.status == ObligationStatus.REJECTED:
        return Forecast.UNKNOWN, "Обязательство отклонено."

    days = obligation.days_left
    condition = obligation.condition_level

    if days is not None and days < 0:
        return Forecast.CRITICAL, f"Просрочено на {abs(days)} дн."
    if condition == ConditionLevel.EMERGENCY:
        return Forecast.CRITICAL, "Аварийное состояние объекта."
    if condition == ConditionLevel.RUINED:
        return Forecast.CRITICAL, "Руинированное состояние объекта."
    if days is not None and days <= 7:
        return Forecast.CRITICAL, f"До срока осталось {days} дн."

    if condition == ConditionLevel.UNSATISFACTORY:
        if days is None:
            return (
                Forecast.UNFAVORABLE,
                "Неудовлетворительное состояние, точный срок не установлен.",
            )
        if days <= 30:
            return Forecast.UNFAVORABLE, (
                f"Неудовлетворительное состояние и срок {days} дн."
            )

    if days is not None and days <= 30:
        return Forecast.NEUTRAL, f"Срок наступит через {days} дн."

    if days is None:
        if condition in {ConditionLevel.GOOD, ConditionLevel.SATISFACTORY}:
            return Forecast.NEUTRAL, "Состояние в норме, точный срок не установлен."
        return Forecast.UNKNOWN, "Нет точного срока и данных о состоянии."

    if condition in {ConditionLevel.GOOD, ConditionLevel.SATISFACTORY} and days > 90:
        return Forecast.FAVORABLE, f"Хорошее состояние и запас по сроку {days} дн."

    if days > 90:
        return Forecast.NEUTRAL, f"Срок через {days} дн., состояние требует уточнения."

    if condition in {ConditionLevel.GOOD, ConditionLevel.SATISFACTORY}:
        return Forecast.NEUTRAL, f"Состояние в норме, до срока {days} дн."

    return Forecast.NEUTRAL, f"До срока {days} дн., состояние не определено."


def refresh_forecast(obligation: Obligation, *, save: bool = True) -> Obligation:
    forecast, reason = calculate_forecast(obligation)
    obligation.forecast = forecast
    obligation.forecast_reason = reason
    obligation.forecast_updated_at = timezone.now()
    if save:
        obligation.save(
            update_fields=[
                "forecast",
                "forecast_reason",
                "forecast_updated_at",
                "updated_at",
            ]
        )
    return obligation


def refresh_all_forecasts() -> int:
    count = 0
    for obligation in Obligation.objects.select_related("object").iterator():
        refresh_forecast(obligation, save=True)
        count += 1
    return count
