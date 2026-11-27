"""Django-тесты веб-слоя."""

from __future__ import annotations

import tempfile
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from heritage.demo_catalog import DEMO_OBJECTS
from heritage.models import (
    NO_NEED_TEXT,
    ConditionLevel,
    Document,
    DocumentStatus,
    Forecast,
    HeritageObject,
    LegalStatus,
    Notification,
    Obligation,
    ObligationStatus,
    StaffNotice,
    Subscription,
    Summary,
    traffic_for,
)
from heritage.services.notices import sync_staff_notices
from heritage.services.geocode import address_query, geocode_objects, precision_of
from heritage.services.object_search import build_index, rank_queryset
from heritage.services.order_text import facts_from_order_text
from heritage.services.orders import (
    add_years,
    backfill_order_numbers,
    import_manifest,
    normalize_work,
    number_from_title,
    parse_order_title,
)
from okn_core.io import mentions_revocation
from heritage.services.forecast import refresh_forecast
from okn_core.errors import LLMError


class BaseViewTest(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="inspector",
            password="test-password",
        )
        self.client = Client()
        self.client.force_login(self.user)
        self.document = Document.objects.create(
            doc_id="doc-1",
            filename="doc.txt",
            status=DocumentStatus.INDEXED,
        )
        self.heritage_object = HeritageObject.objects.create(
            name="Церковь Спаса",
            region="Новгородская область",
            object_type="церковь",
        )
        self.obligation = Obligation.objects.create(
            object=self.heritage_object,
            document=self.document,
            requirement_type="реставрация",
            deadline="2026-12-31",
            status=ObligationStatus.DRAFT,
            source_page=1,
            source_quote="Реставрация фасада",
        )


class HealthTests(TestCase):
    def test_health(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "ok")


class AuthTests(BaseViewTest):
    def test_dashboard_requires_login(self):
        client = Client()
        response = client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response.url)

    def test_dashboard_authenticated(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Обзор")
        self.assertContains(response, "priority=overdue")
        self.assertNotContains(response, "Наследие под контролем")
        self.assertNotContains(response, "чанков")


class ObligationViewTests(BaseViewTest):
    def test_list_filters_by_region(self):
        other_object = HeritageObject.objects.create(
            name="Дом",
            region="Псковская область",
            object_type="дом",
        )
        Obligation.objects.create(
            object=other_object,
            document=self.document,
            requirement_type="ремонт",
        )
        response = self.client.get(
            reverse("obligation_list"),
            {"region": "Новгородская область"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Церковь Спаса")
        self.assertNotContains(response, "Псковская область")

    def test_confirm_action(self):
        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {"action": "confirm"},
        )
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.status, ObligationStatus.CONFIRMED)

    def test_edit_action_sets_edited_status(self):
        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {
                "action": "save",
                "requirement_type": "ремонт",
                "source_quote": "Новая цитата",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.status, ObligationStatus.EDITED)
        self.assertEqual(self.obligation.requirement_type, "ремонт")


class DocumentViewTests(BaseViewTest):
    def test_documents_follow_order_date_descending(self):
        older = Document.objects.create(doc_id="old-order", filename="old.pdf")
        newer = Document.objects.create(doc_id="new-order", filename="new.pdf")
        Obligation.objects.create(
            object=self.heritage_object,
            document=older,
            issued_date=date(2022, 3, 1),
            status=ObligationStatus.CONFIRMED,
        )
        Obligation.objects.create(
            object=self.heritage_object,
            document=newer,
            issued_date=date(2026, 6, 1),
            status=ObligationStatus.CONFIRMED,
        )
        response = self.client.get(reverse("document_list"))
        ids = [item.doc_id for item in response.context["documents"]]
        self.assertLess(ids.index("new-order"), ids.index("old-order"))
        self.assertLess(ids.index("old-order"), ids.index("doc-1"))

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_upload_document(self):
        upload = SimpleUploadedFile(
            "obligation.pdf",
            b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF",
            content_type="application/pdf",
        )
        response = self.client.post(
            reverse("document_list"),
            {"file": upload, "document_type": "охранное_обязательство"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Document.objects.filter(filename="obligation.pdf").exists())

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_upload_rejects_non_pdf(self):
        upload = SimpleUploadedFile(
            "obligation.txt",
            "ОХРАННОЕ ОБЯЗАТЕЛЬСТВО".encode(),
            content_type="text/plain",
        )
        response = self.client.post(reverse("document_list"), {"file": upload})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Нужен файл PDF")
        self.assertFalse(Document.objects.filter(filename="obligation.txt").exists())

    @patch("heritage.views.ingest_document")
    def test_process_document(self, mock_ingest):
        mock_ingest.return_value = SimpleNamespace(chunks=7, obligations=2)
        response = self.client.post(
            reverse("document_detail", args=[self.document.pk]),
            {"action": "process", "extract": "1"},
        )
        self.assertEqual(response.status_code, 302)
        mock_ingest.assert_called_once()
        self.assertFalse(mock_ingest.call_args.kwargs.get("extract", True))


class ChatViewTests(BaseViewTest):
    @patch("heritage.views.answer_question")
    def test_chat_handles_llm_error(self, mock_answer):
        mock_answer.side_effect = LLMError("нет ключа")
        response = self.client.post(reverse("rag_chat"), {"question": "Что с фасадом?"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Ошибка LLM")

    @patch("heritage.views.answer_question")
    def test_chat_renders_answer(self, mock_answer):
        mock_answer.return_value = SimpleNamespace(
            answer=SimpleNamespace(
                found=True,
                answer="Нужно отреставрировать фасад.",
                citations=[],
                warnings=[],
            ),
            chunks=[],
        )
        response = self.client.post(reverse("rag_chat"), {"question": "Что с фасадом?"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Нужно отреставрировать фасад")


class PriorityTests(BaseViewTest):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()
        self.doc = self.document

    def make_obligation(self, name, deadline, status=ObligationStatus.CONFIRMED):
        obj = HeritageObject.objects.create(name=name, region="Новгородская область")
        return Obligation.objects.create(
            object=obj,
            document=self.doc,
            requirement_type="требование",
            deadline=deadline,
            status=status,
        )

    def test_obligation_list_orders_by_urgency(self):
        self.make_obligation("Просроченный", self.today - timedelta(days=3))
        self.make_obligation("Критичный", self.today + timedelta(days=2))
        self.make_obligation("Скоро", self.today + timedelta(days=20))
        self.make_obligation("В плане", self.today + timedelta(days=90))
        self.make_obligation("Без срока", None)
        self.make_obligation(
            "Выполненный",
            self.today - timedelta(days=10),
            status=ObligationStatus.COMPLETED,
        )

        response = self.client.get(reverse("obligation_list"))
        names = [item.object.name for item in response.context["page"].object_list]

        # Базовая запись из BaseViewTest имеет будущий срок.
        assert names.index("Просроченный") < names.index("Критичный")
        assert names.index("Критичный") < names.index("Скоро")
        assert names.index("Скоро") < names.index("В плане")
        assert names.index("В плане") < names.index("Без срока")
        assert "Выполненный" not in names

    def test_closed_filter_shows_completed(self):
        self.make_obligation(
            "Выполненный",
            self.today - timedelta(days=10),
            status=ObligationStatus.COMPLETED,
        )
        response = self.client.get(reverse("obligation_list"), {"show": "closed"})
        names = [item.object.name for item in response.context["page"].object_list]
        assert "Выполненный" in names

    def test_object_list_orders_by_priority(self):
        self.make_obligation("Объект с просрочкой", self.today - timedelta(days=2))
        self.make_obligation("Объект с критичным", self.today + timedelta(days=3))
        self.make_obligation("Объект в плане", self.today + timedelta(days=90))

        response = self.client.get(reverse("object_list"))
        names = [item.name for item in response.context["page"].object_list]

        assert names.index("Объект с просрочкой") < names.index("Объект с критичным")
        assert names.index("Объект с критичным") < names.index("Объект в плане")

    def test_object_list_filters_by_column_values(self):
        overdue = self.make_obligation("Просроченный дом", self.today - timedelta(days=1))
        overdue.object.region = "Старая Русса"
        overdue.object.object_type = "дом"
        overdue.object.category = "региональное"
        overdue.object.kind = "памятник"
        overdue.object.save()
        planned = self.make_obligation("Плановый дом", self.today + timedelta(days=80))
        planned.object.region = "Великий Новгород"
        planned.object.save()

        response = self.client.get(reverse("object_list"), {"priority": "overdue"})
        self.assertContains(response, "Просроченный дом")
        self.assertNotContains(response, "Плановый дом")
        response = self.client.get(reverse("object_list"), {"category": "региональное", "kind": "памятник"})
        self.assertContains(response, "Просроченный дом")
        self.assertNotContains(response, "Плановый дом")
        response = self.client.get(reverse("object_list"), {"sort": "name", "dir": "desc"})
        names = [item.name for item in response.context["page"].object_list]
        self.assertLess(names.index("Просроченный дом"), names.index("Плановый дом"))
        response = self.client.get(reverse("object_list"))
        self.assertContains(response, "priority=overdue")
        self.assertContains(response, "sort=name")

    def test_complete_action_removes_from_active_list(self):
        target = self.make_obligation(
            "Закрываемый",
            self.today + timedelta(days=2),
        )
        response = self.client.post(
            reverse("obligation_detail", args=[target.pk]),
            {"action": "complete"},
        )
        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        self.assertEqual(target.status, ObligationStatus.COMPLETED)
        self.assertIsNotNone(target.completed_at)
        self.assertEqual(target.completed_by, self.user)

        response = self.client.get(reverse("obligation_list"))
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertNotIn("Закрываемый", names)

    def test_dashboard_attention_includes_overdue(self):
        self.make_obligation("Просроченный", self.today - timedelta(days=1))
        response = self.client.get(reverse("dashboard"))
        names = [item.object.name for item in response.context["attention"]]
        self.assertIn("Просроченный", names)


class ForecastTests(BaseViewTest):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def test_overdue_is_critical(self):
        self.obligation.deadline = self.today - timedelta(days=3)
        refresh_forecast(self.obligation)
        self.assertEqual(self.obligation.forecast, Forecast.CRITICAL)
        self.assertIn("Просрочено", self.obligation.forecast_reason)

    def test_emergency_far_deadline_is_critical(self):
        self.obligation.deadline = self.today + timedelta(days=300)
        self.obligation.condition_level = ConditionLevel.EMERGENCY
        refresh_forecast(self.obligation)
        self.assertEqual(self.obligation.forecast, Forecast.CRITICAL)
        self.assertIn("Аварийное", self.obligation.forecast_reason)

    def test_unsatisfactory_near_deadline_is_unfavorable(self):
        self.obligation.deadline = self.today + timedelta(days=20)
        self.obligation.condition_level = ConditionLevel.UNSATISFACTORY
        refresh_forecast(self.obligation)
        self.assertEqual(self.obligation.forecast, Forecast.UNFAVORABLE)

    def test_good_long_deadline_is_favorable(self):
        self.obligation.deadline = self.today + timedelta(days=120)
        self.obligation.condition_level = ConditionLevel.GOOD
        refresh_forecast(self.obligation)
        self.assertEqual(self.obligation.forecast, Forecast.FAVORABLE)

    def test_raw_deadline_is_displayed(self):
        self.obligation.deadline = None
        self.obligation.deadline_raw = "3–5 лет"
        self.obligation.condition_level = ConditionLevel.UNSATISFACTORY
        refresh_forecast(self.obligation)
        self.assertEqual(self.obligation.deadline_label, "3–5 лет")
        self.assertEqual(self.obligation.forecast, Forecast.UNFAVORABLE)

    def test_forecast_filter(self):
        self.obligation.forecast = Forecast.CRITICAL
        self.obligation.save(update_fields=["forecast"])
        response = self.client.get(reverse("obligation_list"), {"forecast": "critical"})
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertIn("Церковь Спаса", names)

        response = self.client.get(reverse("obligation_list"), {"forecast": "favorable"})
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertNotIn("Церковь Спаса", names)


class SummaryTests(BaseViewTest):
    def test_generate_summary(self):
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.save(update_fields=["status"])
        response = self.client.post(reverse("summary_list"), {"status": "confirmed"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Summary.objects.count(), 1)
        summary = Summary.objects.first()
        self.assertIn("Церковь Спаса", summary.content_md)

    def test_summary_from_current_filter(self):
        other = HeritageObject.objects.create(
            name="Дом на отшибе",
            region="Псковская область",
            object_type="дом",
        )
        Obligation.objects.create(
            object=other,
            document=self.document,
            requirement_type="ремонт",
            status=ObligationStatus.CONFIRMED,
        )
        response = self.client.post(
            reverse("summary_from_filter"),
            {"region": "Новгородская область", "show": "all"},
        )
        self.assertEqual(response.status_code, 302)
        summary = Summary.objects.latest("created_at")
        self.assertIn("Церковь Спаса", summary.content_md)
        self.assertNotIn("Дом на отшибе", summary.content_md)
        self.assertEqual(summary.filter_json["region"], "Новгородская область")


class MapCalendarTests(BaseViewTest):
    def test_map_names_house_precision(self):
        self.heritage_object.lat = "58.520000"
        self.heritage_object.lon = "31.270000"
        self.heritage_object.metadata = {
            "geocode": {"precision": "house", "source": "nominatim"}
        }
        self.heritage_object.save()
        response = self.client.get(reverse("map"))
        self.assertContains(response, "дом")
        self.assertContains(response, "Церковь Спаса")

    def test_map_lists_object_with_coordinates(self):
        self.heritage_object.lat = "58.520000"
        self.heritage_object.lon = "31.270000"
        self.heritage_object.save(update_fields=["lat", "lon"])
        response = self.client.get(reverse("map"), {"object_type": "церковь"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Церковь Спаса")
        self.assertContains(response, "data-map")

    def test_map_hides_other_type(self):
        self.heritage_object.lat = "58.520000"
        self.heritage_object.lon = "31.270000"
        self.heritage_object.save(update_fields=["lat", "lon"])
        response = self.client.get(reverse("map"), {"object_type": "замок"})
        self.assertNotContains(response, "Церковь Спаса")

    def test_calendar_shows_deadline(self):
        today = timezone.localdate()
        self.obligation.deadline = today
        self.obligation.save(update_fields=["deadline"])
        response = self.client.get(
            reverse("calendar"),
            {"month": f"{today.year:04d}-{today.month:02d}"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Церковь Спаса")
        self.assertContains(response, "сегодня")


class ReminderTests(BaseViewTest):
    def test_manual_reminder_is_logged_without_token(self):
        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {"action": "remind"},
        )
        self.assertEqual(response.status_code, 302)
        note = Notification.objects.get()
        self.assertEqual(note.status, "logged")
        self.assertEqual(note.payload["threshold"], "manual")

    def test_due_reminder_is_sent_once(self):
        today = timezone.localdate()
        self.obligation.deadline = today + timedelta(days=100)
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.save(update_fields=["deadline", "status"])
        target_object = HeritageObject.objects.create(
            name="Порог 30",
            region="Новгородская область",
            object_type="церковь",
        )
        target = Obligation.objects.create(
            object=target_object,
            document=self.document,
            requirement_type="ремонт",
            deadline=today + timedelta(days=30),
            status=ObligationStatus.CONFIRMED,
        )
        Subscription.objects.create(
            user=self.user,
            telegram_chat_id="100",
            active=True,
        )
        with override_settings(TELEGRAM_BOT_TOKEN="test-token"):
            with patch("heritage.services.notifications.deliver_telegram") as mocked:
                call_command("send_reminders")
                call_command("send_reminders")
        self.assertEqual(mocked.call_count, 1)
        self.assertEqual(Notification.objects.filter(payload__obligation_id=str(target.pk)).count(), 1)
        self.assertEqual(Notification.objects.get(payload__obligation_id=str(target.pk)).status, "sent")

    def test_subscription_page_saves_chat_id(self):
        response = self.client.post(
            reverse("subscription"),
            {
                "frequency": "weekly",
                "channel": "telegram",
                "telegram_chat_id": "4242",
                "region": "Великий Новгород",
                "object_type": "церковь",
                "active": "on",
            },
        )
        self.assertEqual(response.status_code, 302)
        sub = Subscription.objects.get(user=self.user)
        self.assertEqual(sub.telegram_chat_id, "4242")
        self.assertEqual(sub.filter_json["object_type"], "церковь")


class SeedDemoTests(TestCase):
    def test_seed_is_idempotent(self):
        call_command("seed_demo")
        call_command("seed_demo")
        self.assertEqual(
            HeritageObject.objects.filter(external_id__startswith="demo-").count(),
            len(DEMO_OBJECTS),
        )
        sophia = HeritageObject.objects.get(external_id="demo-sophia")
        self.assertIsNotNone(sophia.lat)
        self.assertTrue(sophia.obligations.exists())


class OrderFieldTests(TestCase):
    def test_title_parser_reads_name_address_and_category(self):
        parsed = parse_order_title(
            "Приказ от 02.11.2026 №946 О внесении изменений в охранное обязательство "
            "собственника объекта культурного наследия регионального значения "
            "«Дом Н.П. Кузнецова», расположенного по адресу (местонахождение): "
            "Новгородская область, Великий Новгород, Никольская ул., д. 4"
        )
        self.assertEqual(parsed.name, "Дом Н.П. Кузнецова")
        self.assertEqual(parsed.category, "региональное")
        self.assertEqual(parsed.level, "Региональный")
        self.assertEqual(parsed.issued_date, date(2026, 11, 2))
        self.assertIn("Никольская ул., д. 4", parsed.address)

    def test_kind_and_leap_day(self):
        parsed = parse_order_title(
            "Приказ от 16.10.2026 №885 объекта культурного наследия "
            "федерального значения (ансамбля) «Ансамбль Воскресенского собора»"
        )
        self.assertEqual(number_from_title("Приказ от 16.10.2026 №885 объекта"), "885")
        self.assertEqual(number_from_title("Приказ от 29.06.2026 № 558 Об утверждении"), "558")
        self.assertEqual(number_from_title("Приказ от 11.07.2024 №352О включении"), "352")
        self.assertEqual(number_from_title("без номера"), "")
        self.assertEqual(parsed.kind, "ансамбль")
        self.assertEqual(parsed.category, "федеральное")
        self.assertEqual(add_years(date(2024, 2, 29)), date(2029, 2, 28))

    def test_text_layer_keeps_years_without_inventing_a_day(self):
        text = (
            "5 3 1 5 1 0 2 6 9 7 6 0 0 0 6\n"
            "(регистрационный номер объекта культурного наследия)\n"
            "2. Проектные работы по сохранению объекта культурного наследия\n"
            "2026-2027\n"
            "3. Производственные работы по сохранению объекта культурного наследия\n"
            "31.12.2030\n"
            "4. Содержание, использование и ремонт постоянно\n"
        )
        facts = facts_from_order_text(text)
        self.assertEqual(facts["registration_number"], "531510269760006")
        self.assertEqual(facts["project_works_raw"], "2026-2027")
        self.assertEqual(facts["project_works_date"], date(2027, 12, 31))
        self.assertEqual(facts["production_works_raw"], "31.12.2030")
        self.assertEqual(facts["production_works_date"], date(2030, 12, 31))
        self.assertNotEqual(facts["project_works_date"], date(2026, 1, 1))

        phrase = facts_from_order_text(
            "Проектные работы\nОтсутствует необходимость\n"
            "Производственные работы\n2028\n"
            "Содержание, использование"
        )
        self.assertEqual(phrase["project_works_raw"], NO_NEED_TEXT)
        self.assertIsNone(phrase["project_works_date"])
        self.assertEqual(phrase["production_works_raw"], "2028")
        self.assertEqual(phrase["production_works_date"], date(2028, 12, 31))

    def test_phrase_is_not_a_deadline(self):
        raw, parsed = normalize_work(" отсутствует необходимость ")
        self.assertEqual(raw, NO_NEED_TEXT)
        self.assertIsNone(parsed)
        self.assertEqual(traffic_for(date(2026, 12, 20), date(2026, 11, 26)), "warning")
        self.assertEqual(traffic_for(date(2026, 12, 10), date(2026, 11, 26)), "critical")
        self.assertEqual(traffic_for(date(2027, 1, 1), date(2026, 11, 26)), "ok")


class OrderImportTests(TestCase):
    def test_import_keeps_orders_from_2021_and_marks_old_ones(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.csv"
            path.write_text(
                "source,year,number,date,title,archaeology,url,local_path,bytes,sha256\n"
                "site,2019,50,01.05.2019,"
                "\"Приказ от 01.05.2019 №50 объекта культурного наследия регионального значения «Старый дом»\","
                "no,https://example.test/50.pdf,corpus/50.pdf,10,aaa\n"
                "site,2021,100,10.01.2021,"
                "\"Приказ от 10.01.2021 №100 объекта культурного наследия регионального значения (памятника) «Дом тест», расположенного по адресу: Новгородская область, город, ул. Тестовая, д. 1\","
                "no,https://example.test/100.pdf,corpus/100.pdf,10,bbb\n"
                "site,2026,200,01.02.2026,"
                "\"Приказ от 01.02.2026 №200 объекта культурного наследия регионального значения (памятника) «Дом тест», расположенного по адресу: Новгородская область, город, ул. Тестовая, д. 1\","
                "no,https://example.test/200.pdf,corpus/200.pdf,10,ccc\n",
                encoding="utf-8",
            )
            stats = import_manifest(path, from_date=date(2021, 1, 1))
            stats_again = import_manifest(path, from_date=date(2021, 1, 1))
        self.assertEqual(stats["rows"], 2)
        self.assertEqual(stats["created"], 2)
        self.assertEqual(stats_again["created"], 0)
        self.assertEqual(stats_again["updated"], 2)
        self.assertFalse(Obligation.objects.filter(order_number="50").exists())
        newer = Obligation.objects.get(order_number="200")
        older = Obligation.objects.get(order_number="100")
        self.assertEqual(newer.legal_status, LegalStatus.ACTIVE)
        self.assertEqual(newer.valid_until, date(2031, 2, 1))
        self.assertEqual(older.legal_status, LegalStatus.SUPERSEDED)
        self.assertEqual(newer.object_id, older.object_id)
        self.assertEqual(newer.object.category, "региональное")
        self.assertIn("Тестовая", newer.object.address)
        self.assertEqual(HeritageObject.objects.filter(name="Дом тест").count(), 1)

    def test_older_site_orders_and_vazhnya_scan_are_imported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.csv"
            path.write_text(
                "source,year,number,date,title,archaeology,url,local_path,bytes,sha256\n"
                "site,2016,15,18.03.2016,"
                "\"Приказ от 18.03.2016 №15 объекта культурного наследия регионального значения «Старый дом»\","
                "no,https://example.test/15.pdf,corpus/15.pdf,10,eee\n"
                "flash,,,,"
                "Охранное обязательство_ВАЖНЯ,no,,corpus/missing-vazhnya.pdf,10,fff\n"
                "flash,,,,"
                "Охранное обязательство_Костел,no,,corpus/missing-kostel.pdf,10,ggg\n",
                encoding="utf-8",
            )
            stats = import_manifest(path, from_date=date(2016, 1, 1))
        self.assertEqual(stats["rows"], 3)
        old = Obligation.objects.get(order_number="15")
        self.assertEqual(old.legal_status, LegalStatus.EXPIRED)
        self.assertEqual(old.valid_until, date(2021, 3, 18))
        vazhnya = Obligation.objects.get(order_number="303")
        self.assertEqual(vazhnya.object.name, "Важня (Сенные весы)")
        self.assertIn("Сенная площадь", vazhnya.object.address)
        self.assertIsNone(vazhnya.issued_date)
        church = HeritageObject.objects.get(name="Костел")
        self.assertEqual(church.obligations.get().order_number, "")

    def test_missing_number_is_read_from_title_without_replacing_one(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "manifest.csv"
            path.write_text(
                "source,year,number,date,title,archaeology,url,local_path,bytes,sha256\n"
                "site,2026,,"
                "29.06.2026,"
                "\"Приказ от 29.06.2026 № 558 Об утверждении охранного обязательства\","
                "no,https://example.test/558.pdf,corpus/558.pdf,10,ddd\n",
                encoding="utf-8",
            )
            import_manifest(path, from_date=date(2021, 1, 1))
        obligation = Obligation.objects.get()
        self.assertEqual(obligation.order_number, "558")
        obligation.order_number = "10"
        obligation.site_title = "Приказ от 29.06.2026 № 999"
        obligation.save(update_fields=["order_number", "site_title"])
        self.assertEqual(backfill_order_numbers(), 0)
        obligation.refresh_from_db()
        self.assertEqual(obligation.order_number, "10")
        obligation.order_number = ""
        obligation.save(update_fields=["order_number"])
        self.assertEqual(backfill_order_numbers(), 1)
        obligation.refresh_from_db()
        self.assertEqual(obligation.order_number, "999")


class OrderSaveTests(BaseViewTest):
    def _post(self, document, action, **extra):
        payload = {
            "action": action,
            "registration_number": "5310001",
            "order_number": "20",
            "object_name": "Дом",
            "address": "ул. 1",
            "category": "региональное",
            "issued_date": "2026-01-15",
            "project_works_raw": "Отсутствует необходимость",
            "production_works_raw": "31.12.2027",
        }
        payload.update(extra)
        return self.client.post(reverse("document_detail", args=[document.pk]), payload)

    def test_save_creates_object_and_keeps_phrase(self):
        response = self._post(self.document, "save", order_number="20")
        self.assertEqual(response.status_code, 302)
        obligation = Obligation.objects.get(order_number="20")
        self.assertEqual(obligation.project_works_raw, NO_NEED_TEXT)
        self.assertIsNone(obligation.project_works_date)
        self.assertEqual(obligation.production_works_date, date(2027, 12, 31))
        self.assertEqual(obligation.deadline, date(2027, 12, 31))
        self.assertEqual(obligation.valid_until, date(2031, 1, 15))
        self.assertEqual(obligation.object.registration_number, "5310001")

    def test_same_registration_and_new_order_needs_save_as_new(self):
        self.heritage_object.registration_number = "5310001"
        self.heritage_object.save()
        self.obligation.order_number = "10"
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.save()
        response = self._post(self.document, "save", order_number="20")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Сохранить как новый")
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.ACTIVE)
        new_doc = Document.objects.create(doc_id="upload-2", filename="new.pdf")
        response = self._post(new_doc, "save_as_new", order_number="20")
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.SUPERSEDED)
        created = Obligation.objects.get(order_number="20")
        self.assertEqual(created.legal_status, LegalStatus.ACTIVE)
        self.assertEqual(created.object_id, self.heritage_object.pk)

    def test_same_order_number_updates_card(self):
        self.heritage_object.registration_number = "5310001"
        self.heritage_object.save()
        self.obligation.order_number = "20"
        self.obligation.save()
        response = self._post(
            self.document,
            "save",
            order_number="20",
            object_name="Дом купца",
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(Obligation.objects.filter(order_number="20").count(), 1)
        self.heritage_object.refresh_from_db()
        self.assertEqual(self.heritage_object.name, "Дом купца")

    def test_list_searches_order_number_and_hides_inactive(self):
        self.obligation.order_number = "946"
        self.obligation.issued_date = date(2024, 1, 1)
        self.obligation.save()
        response = self.client.get(reverse("obligation_list"), {"q": "946"})
        self.assertContains(response, "№946")
        self.obligation.legal_status = LegalStatus.EXPIRED
        self.obligation.save()
        hidden = self.client.get(reverse("obligation_list"), {"q": "946"})
        self.assertNotContains(hidden, "№946")
        shown = self.client.get(
            reverse("obligation_list"),
            {"q": "946", "legal": "inactive"},
        )
        self.assertContains(shown, "Неактуален, срок истёк")


class CustomerRuleTests(BaseViewTest):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def test_traffic_buckets_match_inspector_zones(self):
        samples = {
            self.today + timedelta(days=31): "planned",
            self.today + timedelta(days=25): "warning",
            self.today + timedelta(days=20): "critical",
            self.today - timedelta(days=1): "overdue",
        }
        for deadline, bucket in samples.items():
            self.obligation.deadline = deadline
            self.obligation.status = ObligationStatus.CONFIRMED
            self.assertEqual(self.obligation.priority_bucket, bucket)

        self.obligation.forecast = Forecast.CRITICAL
        self.obligation.deadline = self.today + timedelta(days=90)
        self.assertEqual(self.obligation.priority_bucket, "planned")

    def test_voided_order_leaves_search_and_can_return(self):
        self.obligation.order_number = "15"
        self.obligation.issued_date = date(2024, 6, 1)
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.save()
        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {
                "action": "void",
                "voided_on": "2026-11-01",
                "void_reason": "Признать утратившим силу приказом № 99",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.VOIDED)
        hidden = self.client.get(reverse("obligation_list"), {"q": "15"})
        self.assertNotContains(hidden, "№15")
        archive = self.client.get(reverse("archive_list"), {"q": "15"})
        self.assertContains(archive, "приказом № 99")
        self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {"action": "restore"},
        )
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.ACTIVE)
        shown = self.client.get(reverse("obligation_list"), {"q": "15"})
        self.assertContains(shown, "№15")

    def test_yellow_notice_is_created_once(self):
        self.obligation.deadline = self.today + timedelta(days=25)
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.save()
        sync_staff_notices(self.today)
        sync_staff_notices(self.today)
        notices = StaffNotice.objects.filter(obligation=self.obligation, kind="warning")
        self.assertEqual(notices.count(), 1)
        self.assertTrue(notices.get().active)
        page = self.client.get(reverse("notice_list"))
        self.assertContains(page, "Церковь Спаса")
        self.assertContains(page, reverse("object_detail", args=[self.heritage_object.pk]))

    def test_completed_visit_leaves_deadline_control(self):
        self.obligation.deadline = self.today + timedelta(days=10)
        self.obligation.status = ObligationStatus.CONFIRMED
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.save()
        sync_staff_notices(self.today)
        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {
                "action": "visit",
                "visited_on": self.today.isoformat(),
                "result": "done",
                "comment": "Кровля отремонтирована",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.status, ObligationStatus.COMPLETED)
        self.assertEqual(self.obligation.legal_status, LegalStatus.ACTIVE)
        self.assertEqual(self.obligation.visits.count(), 1)
        sync_staff_notices(self.today)
        self.assertFalse(
            StaffNotice.objects.filter(obligation=self.obligation, active=True).exists()
        )
        names = [
            item.object.name
            for item in self.client.get(reverse("obligation_list")).context["page"].object_list
        ]
        self.assertNotIn("Церковь Спаса", names)

    def test_revocation_phrase_is_local(self):
        self.assertTrue(mentions_revocation("Признать утратившим силу приказ № 12"))
        self.assertFalse(mentions_revocation("Охранное обязательство действует"))

    def test_menu_hides_admin_chat_and_summaries(self):
        response = self.client.get(reverse("dashboard"))
        self.assertNotContains(response, "Админка")
        self.assertNotContains(response, "RAG-чат")
        self.assertNotContains(response, "Сводки")
        self.assertContains(response, "Архив")


class GeocodeTests(TestCase):
    def test_address_query_drops_the_next_order(self):
        raw = (
            "Новгородская обласПриказ от 05.04.2021 № 103 "
            "расположенного по адресу (местонахождение): "
            "Новгородская область, Старорусский район, д. Леохново, д. 2, "
            "входящего в состав объекта культурного наследия"
        )
        self.assertEqual(address_query(raw), "Леохново, 2")

    def test_query_keeps_settlement_street_and_house(self):
        raw = (
            "Новгородская область, Боровичский муниципальный округ, "
            "г. Боровичи, ул. Советская, д. 26"
        )
        self.assertEqual(address_query(raw), "Боровичи, ул. Советская, 26")

    def test_settlement_alone_is_not_sent(self):
        self.assertEqual(
            address_query("Новгородская область, Любытинский район, д. Городно"),
            "",
        )

    def test_city_centroid_is_not_stored(self):
        item = HeritageObject.objects.create(
            name="Село",
            address="Новгородская область, Старорусский район, д. Леохново, ул. Центральная",
        )
        stats = geocode_objects(
            fetcher=lambda query: [
                {
                    "lat": "58.200000",
                    "lon": "31.200000",
                    "addresstype": "village",
                    "type": "village",
                    "category": "place",
                    "display_name": "Леохново, Новгородская область",
                    "address": {"state": "Новгородская область", "village": "Леохново"},
                }
            ],
            pause=0,
        )
        item.refresh_from_db()
        self.assertIsNone(item.lat)
        self.assertEqual(item.metadata["geocode"]["precision"], "")
        self.assertEqual(stats["missed"], 1)
        self.assertEqual(stats["house"], 0)

    def test_house_is_stored_once(self):
        item = HeritageObject.objects.create(
            name="Дом",
            address="Новгородская область, г. Боровичи, ул. Невского, д. 6",
        )
        calls = {"n": 0}

        def fetcher(query):
            calls["n"] += 1
            return [
                {
                    "lat": "58.391000",
                    "lon": "33.911000",
                    "addresstype": "house",
                    "type": "house",
                    "category": "building",
                    "display_name": "улица Невского, 6, Боровичи, Новгородская область",
                    "address": {
                        "state": "Новгородская область",
                        "house_number": "6",
                        "road": "улица Невского",
                    },
                }
            ]

        geocode_objects(fetcher=fetcher, pause=0)
        item.refresh_from_db()
        self.assertEqual(item.place_label(), "дом")
        self.assertEqual(str(item.lat), "58.391000")
        self.assertEqual(str(item.lon), "33.911000")
        geocode_objects(fetcher=fetcher, pause=0)
        self.assertEqual(calls["n"], 1)

    def test_moscow_house_is_rejected(self):
        self.assertEqual(
            precision_of(
                {
                    "lat": "55.750000",
                    "lon": "37.610000",
                    "addresstype": "house",
                    "type": "house",
                    "category": "building",
                    "display_name": "Москва",
                    "address": {"state": "Москва", "house_number": "1"},
                }
            ),
            "",
        )

    def test_road_inside_oblast_is_street(self):
        self.assertEqual(
            precision_of(
                {
                    "lat": "58.520000",
                    "lon": "31.270000",
                    "addresstype": "road",
                    "type": "residential",
                    "category": "highway",
                    "display_name": "улица, Великий Новгород, Новгородская область",
                    "address": {"state": "Новгородская область", "road": "улица"},
                }
            ),
            "street",
        )


class ObjectSearchTests(BaseViewTest):
    def _embedder(self):
        class Embedder:
            def embed_documents(self, texts):
                vectors = []
                for text in texts:
                    if "Важн" in text:
                        vectors.append([1.0, 0.0])
                    else:
                        vectors.append([0.0, 1.0])
                return vectors

            def embed_query(self, text):
                return [1.0, 0.0]

        return Embedder()

    def test_rank_puts_similar_name_first(self):
        near = HeritageObject.objects.create(name="Важня", address="Сенная площадь, 1")
        far = HeritageObject.objects.create(name="Мост", address="река Ярынья")
        path = Path(tempfile.mkdtemp()) / "search.npz"
        embedder = self._embedder()
        build_index(embedder, path)
        ranked = rank_queryset(
            HeritageObject.objects.all(),
            "сенные весы",
            embedder=embedder,
            path=path,
        )
        self.assertIsNotNone(ranked)
        self.assertEqual(ranked[0].pk, near.pk)
        self.assertNotIn(far.pk, [item.pk for item in ranked])

    def test_literal_number_stays_when_vectors_differ(self):
        item = HeritageObject.objects.create(
            name="Дом Кузнецова",
            registration_number="531510269760006",
        )
        path = Path(tempfile.mkdtemp()) / "search.npz"
        embedder = self._embedder()
        build_index(embedder, path)
        ranked = rank_queryset(
            HeritageObject.objects.all(),
            "531510269760006",
            embedder=embedder,
            path=path,
        )
        self.assertIn(item.pk, [row.pk for row in ranked])

    def test_missing_cache_returns_none(self):
        self.assertIsNone(
            rank_queryset(
                HeritageObject.objects.all(),
                "дом",
                path=Path(tempfile.mkdtemp()) / "missing.npz",
            )
        )

    @patch("heritage.views.rank_queryset", return_value=None)
    def test_object_list_falls_back_to_text(self, _rank):
        response = self.client.get(reverse("object_list"), {"q": "Спаса"})
        self.assertContains(response, "Церковь Спаса")
        self.assertNotContains(response, "локальная модель")

    def test_object_list_labels_local_model(self):
        with patch("heritage.views.rank_queryset", return_value=[self.heritage_object]):
            response = self.client.get(reverse("object_list"), {"q": "спас"})
        self.assertContains(response, "локальная модель, без облака")
        self.assertContains(response, "Церковь Спаса")
