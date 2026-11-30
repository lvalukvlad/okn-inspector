
"""Поиск приказов, признанных утратившими силу."""

from __future__ import annotations

from datetime import date

from django.urls import reverse

from heritage.models import Document, Obligation


def find_revoked_orders(
    document: Document,
    registration_number: str = "",
) -> list[dict]:
    """Поиск отменённых приказов по извлечённым реквизитам."""

    references = (document.metadata or {}).get(
        "revoked_orders", []
    ) or []

    registration_number = (
        registration_number or ""
    ).strip()

    results = []

    for reference in references:

        number = str(
            reference.get("order_number") or ""
        ).strip().removeprefix("№").strip()

        raw_date = reference.get("issued_date")

        if not number:
            continue

        issued_date = None

        if raw_date:
            try:
                issued_date = date.fromisoformat(
                    str(raw_date)
                )
            except ValueError:
                pass

        item = {
            "order_number": number,
            "issued_date": issued_date,
            "authority": reference.get("authority"),
            "source_quote": reference.get("source_quote"),
            "source_page": reference.get("source_page"),
            "found": False,
            "ambiguous": False,
            "incomplete": False,
            "url": None,
        }

        # Без даты или номера объекта нельзя
        # надёжно идентифицировать приказ.
        if not issued_date or not registration_number:
            item["incomplete"] = True
            results.append(item)
            continue

        queryset = Obligation.objects.filter(
            order_number__iexact=number,
            issued_date=issued_date,
            object__registration_number__iexact=(
                registration_number
            ),
        ).exclude(
            document_id=document.pk
        )

        matches = list(queryset[:2])

        if len(matches) == 1:

            obligation = matches[0]

            item["found"] = True

            item["url"] = reverse(
                "obligation_detail",
                kwargs={"pk": obligation.pk},
            )

        elif len(matches) > 1:

            item["ambiguous"] = True

        results.append(item)

    return results
