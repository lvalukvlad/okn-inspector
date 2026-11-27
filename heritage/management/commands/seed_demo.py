"""python manage.py seed_demo"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from heritage.demo_catalog import AUTHORITY, DEMO_OBJECTS
from heritage.models import Document, DocumentStatus, HeritageObject, Obligation, ObligationStatus
from heritage.services.forecast import refresh_forecast

DEMO_DOC_ID = "demo-novgorod"


class Command(BaseCommand):
    help = "Заполнить базу демонстрационными объектами Новгородской области"

    def handle(self, *args, **options):
        today = timezone.localdate()
        with transaction.atomic():
            document, _ = Document.objects.update_or_create(
                doc_id=DEMO_DOC_ID,
                defaults={
                    "filename": "novgorod_demo_obligation.txt",
                    "source_path": "examples/novgorod_demo_obligation.txt",
                    "document_type": "охранное_обязательство",
                    "status": DocumentStatus.UPLOADED,
                    "page_count": 1,
                    "metadata": {
                        "demo": True,
                        "note": "Карточки сида уже в базе. Файл можно обработать отдельно.",
                    },
                },
            )
            ids = [item["external_id"] for item in DEMO_OBJECTS]
            HeritageObject.objects.filter(external_id__startswith="demo-").exclude(
                external_id__in=ids
            ).delete()

            for item in DEMO_OBJECTS:
                heritage_object, _ = HeritageObject.objects.update_or_create(
                    external_id=item["external_id"],
                    defaults={
                        "name": item["name"],
                        "address": item["address"],
                        "region": item["region"],
                        "object_type": item["object_type"],
                        "kind": item["kind"],
                        "lat": Decimal(item["lat"]),
                        "lon": Decimal(item["lon"]),
                        "category": "демо",
                        "metadata": {"demo": True, "coords": "approximate"},
                    },
                )
                days = item.get("days")
                deadline = None if days is None else today + timedelta(days=days)
                status = item["status"]
                obligation, _ = Obligation.objects.update_or_create(
                    object=heritage_object,
                    document=document,
                    defaults={
                        "requirement_type": item["requirement_type"],
                        "issued_date": today - timedelta(days=400),
                        "deadline": deadline,
                        "deadline_raw": item.get("deadline_raw", ""),
                        "responsible_party": item["responsible"],
                        "authority": AUTHORITY,
                        "status": status,
                        "condition_level": item["condition"],
                        "condition_details": "Демонстрационная карточка для защиты.",
                        "source_page": 1,
                        "source_quote": (
                            f"{item['name']}: {item['requirement_type']}."
                        ),
                        "completed_at": timezone.now()
                        if status == ObligationStatus.COMPLETED
                        else None,
                        "completed_by": None,
                    },
                )
                refresh_forecast(obligation)

        self.stdout.write(
            self.style.SUCCESS(
                f"Демо-набор: {len(DEMO_OBJECTS)} объектов, документ {DEMO_DOC_ID}."
            )
        )
        self.stdout.write(
            "Файл для живой загрузки: examples/novgorod_demo_obligation.txt"
        )
