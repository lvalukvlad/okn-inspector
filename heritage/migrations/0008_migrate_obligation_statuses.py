from django.db import migrations
from django.core.serializers.json import DjangoJSONEncoder
import json


def serialize_instance(instance):
    """Преобразование записи модели в JSON."""
    data = {
        field.attname: getattr(instance, field.attname)
        for field in instance._meta.concrete_fields
    }

    return json.loads(
        json.dumps(data, cls=DjangoJSONEncoder)
    )


def migrate_statuses(apps, schema_editor):
    Obligation = apps.get_model("heritage", "Obligation")
    Document = apps.get_model("heritage", "Document")

    db = schema_editor.connection.alias

    obligations = Obligation.objects.using(db)

    # 1. Проверяем наличие связанных записей.
    for model_name in (
        "WorkItem",
        "ControlVisit",
        "StaffNotice",
        "RiskScore",
    ):
        model = apps.get_model("heritage", model_name)

        if model.objects.using(db).filter(
            obligation__status__in=["draft", "rejected"]
        ).exists():
            raise RuntimeError(
                f"Обнаружены связанные записи {model_name}. "
                "Требуется ручная проверка перед миграцией."
            )

    # 2. Переносим черновики и отклонённые записи.
    document_ids = list(
        obligations.filter(
            status__in=["draft", "rejected"]
        ).order_by().values_list(
            "document_id", flat=True
        ).distinct()
    )

    for document_id in document_ids:
        document = Document.objects.using(db).get(
            pk=document_id
        )

        metadata = dict(document.metadata or {})

        drafts = list(
            obligations.filter(
                document_id=document_id,
                status="draft",
            ).select_related("object")
        )

        rejected = list(
            obligations.filter(
                document_id=document_id,
                status="rejected",
            ).select_related("object")
        )

        # Сохраняем полные исходные данные.
        archive = metadata.setdefault(
            "legacy_obligations", []
        )

        for item in drafts + rejected:
            archive.append({
                "obligation": serialize_instance(item),
                "object": serialize_instance(item.object),
            })

        # Формируем извлечённые сведения для карточки.
        extracted = []

        for item in drafts:
            extracted.append({
                "registration_number":
                    item.object.registration_number,
                "object_name": item.object.name,
                "object_address": item.object.address,
                "object_category": item.object.category,
                "object_kind": item.object.kind,
                "order_number": item.order_number,
                "issued_date": item.issued_date,
                "requirement_type": item.requirement_type,
                "work_name": item.requirement_type,
                "deadline": item.deadline,
                "deadline_raw": item.deadline_raw,
                "project_works_raw": item.project_works_raw,
                "project_works_date": item.project_works_date,
                "production_works_raw":
                    item.production_works_raw,
                "production_works_date":
                    item.production_works_date,
                "condition_level": item.condition_level,
                "condition_details": item.condition_details,
                "source_page": item.source_page,
                "source_quote": item.source_quote,
                "confidence": item.confidence,
                "notes": item.notes,
            })

        extracted = json.loads(
            json.dumps(extracted, cls=DjangoJSONEncoder)
        )

        if extracted and not metadata.get(
            "extracted_obligations"
        ):
            metadata["extracted_obligations"] = extracted

        # Заполняем форму только для документа,
        # относящегося к одному объекту.
        object_ids = {item.object_id for item in drafts}

        if (
            len(object_ids) == 1
            and not metadata.get("extraction_preview")
        ):
            field_map = {
                "registration_number": "registration_number",
                "object_name": "object_name",
                "address": "object_address",
                "category": "object_category",
                "kind": "object_kind",
                "order_number": "order_number",
                "issued_date": "issued_date",
                "condition_level": "condition_level",
                "condition_details": "condition_details",
                "project_works_raw": "project_works_raw",
                "project_works_date": "project_works_date",
                "production_works_raw": "production_works_raw",
                "production_works_date": "production_works_date",
            }

            preview = {}

            for form_field, source_field in field_map.items():
                values = []

                for item in extracted:
                    value = item.get(source_field)

                    if value and value not in values:
                        values.append(value)

                preview[form_field] = (
                    values[0] if len(values) == 1 else None
                )

            preview["condition_level"] = (
                preview.get("condition_level") or "unknown"
            )

            metadata["extraction_preview"] = preview

        elif len(object_ids) > 1:
            metadata["legacy_multiple_objects"] = True

        document.metadata = metadata
        document.save(
            using=db,
            update_fields=["metadata"],
        )

    # 3. Удаляем перенесённые записи.
    obligations.filter(
        status__in=["draft", "rejected"]
    ).delete()

    # 4. Преобразуем статусы выполнения.
    obligations.filter(
        status__in=["confirmed", "edited"]
    ).update(status="in_progress")

    # 5. Преобразуем статусы юридической актуальности.
    obligations.filter(
        legal_status="superseded"
    ).update(legal_status="voided")


class Migration(migrations.Migration):

    dependencies = [
        (
            "heritage",
            "0007_remove_obligation_heritage_ob_forecast_idx_and_more",
        ),
    ]

    operations = [
        migrations.RunPython(migrate_statuses),
    ]