"""Django-тесты веб-слоя."""

from __future__ import annotations

import os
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
    Document,
    DocumentStatus,
    HeritageObject,
    LegalStatus,
    LoginThrottle,
    Obligation,
    ObligationStatus,
    StaffNotice,
    Summary,
    traffic_for,
)
from heritage.services.geocode import address_query, geocode_objects, precision_of
from heritage.services.notices import sync_staff_notices
from heritage.services.object_search import build_index, rank_queryset
from heritage.services.order_text import (
    date_not_before_issue,
    document_pdf,
    facts_from_order_text,
    keep_work_raw,
    pages_until_works,
    text_layer,
    work_period,
)
from heritage.services.orders import (
    add_years,
    backfill_order_numbers,
    clean_address,
    corpus_source_path,
    import_manifest,
    normalize_work,
    number_from_title,
    parse_order_title,
    type_from_name,
)
from okn_core.errors import LLMError
from okn_core.io import mentions_revocation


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
            deadline=timezone.localdate() + timedelta(days=60),
            status=ObligationStatus.IN_PROGRESS,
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
        response = Client().get(reverse("dashboard"))

        self.assertRedirects(
            response,
            f"{reverse('login')}?next={reverse('dashboard')}",
            fetch_redirect_response=False,
        )

    def test_login_works_and_logout_closes_the_session(self):
        client = Client()

        wrong = client.post(
            reverse("login"),
            {"login": "inspector", "password": "no"},
        )
        self.assertContains(wrong, "Неверный логин или пароль")

        other = client.post(
            reverse("login"),
            {"login": "чужой", "password": "test-password"},
        )
        self.assertContains(other, "Неверный логин или пароль")

        ok = client.post(
            reverse("login"),
            {"login": "inspector", "password": "test-password"},
        )
        self.assertRedirects(ok, reverse("dashboard"), fetch_redirect_response=False)
        self.assertEqual(client.get(reverse("dashboard")).status_code, 200)

        client.post(reverse("logout"))
        again = client.get(reverse("dashboard"))
        self.assertRedirects(
            again,
            f"{reverse('login')}?next={reverse('dashboard')}",
            fetch_redirect_response=False,
        )

    def test_login_pauses_after_five_failures_from_one_address(self):
        client = Client()

        for _ in range(4):
            wrong = client.post(
                reverse("login"),
                {"login": "inspector", "password": "no"},
            )
            self.assertContains(wrong, "Неверный логин или пароль")

        still_open = client.post(
            reverse("login"),
            {"login": "inspector", "password": "test-password"},
        )
        self.assertRedirects(still_open, reverse("dashboard"), fetch_redirect_response=False)
        self.assertFalse(LoginThrottle.objects.exists())
        client.post(reverse("logout"))

        for _ in range(5):
            paused = client.post(
                reverse("login"),
                {"login": "inspector", "password": "no"},
            )
        self.assertContains(paused, "Подождите 15 минут")

        blocked = client.post(
            reverse("login"),
            {"login": "inspector", "password": "test-password"},
        )
        self.assertContains(blocked, "Подождите 15 минут")
        self.assertNotIn("_auth_user_id", client.session)

        row = LoginThrottle.objects.get()
        row.locked_until = timezone.now() - timedelta(seconds=1)
        row.save(update_fields=["locked_until"])

        opened = client.post(
            reverse("login"),
            {"login": "inspector", "password": "test-password"},
        )
        self.assertRedirects(opened, reverse("dashboard"), fetch_redirect_response=False)

    def test_admin_login_uses_the_same_pause(self):
        client = Client()
        for _ in range(5):
            client.post(reverse("admin:login"), {"username": "nobody", "password": "no"})

        blocked = client.post(
            reverse("admin:login"),
            {"username": "nobody", "password": "secret"},
        )
        self.assertEqual(blocked.status_code, 429)
        self.assertContains(blocked, "Подождите 15 минут", status_code=429)

    def test_profile_changes_username(self):
        response = self.client.post(reverse("profile"), {"username": "inspector2"})

        self.assertRedirects(response, reverse("profile"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "inspector2")

    def test_profile_rejects_taken_username(self):
        get_user_model().objects.create_user(
            username="busy",
            password="test-password",
        )

        response = self.client.post(reverse("profile"), {"username": "busy"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "уже занят")

    def test_password_change(self):
        response = self.client.post(
            reverse("password_change"),
            {
                "old_password": "test-password",
                "new_password1": "new-test-password-123",
                "new_password2": "new-test-password-123",
            },
        )

        self.assertRedirects(response, reverse("profile"))
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("new-test-password-123"))

    def test_dashboard_authenticated(self):
        response = self.client.get(reverse("dashboard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Обзор")
        self.assertEqual(response.context["objects_count"], 1)
        self.assertEqual(response.context["obligations_count"], 1)
        self.assertNotContains(response, "Наследие под контролем")
        self.assertNotContains(response, "чанков")

    def test_dashboard_excludes_unsaved_objects(self):
        HeritageObject.objects.create(
            name="Неподтверждённый объект"
        )

        response = self.client.get(reverse("dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["objects_count"], 1)


class IndexCorpusTests(TestCase):
    @patch("heritage.management.commands.index_corpus.get_vector_store")
    @patch("heritage.management.commands.index_corpus.ingest_document")
    def test_command_indexes_documents(self, mock_ingest, mock_store):
        document = Document.objects.create(
            doc_id="index-me",
            filename="index.pdf",
        )
        mock_ingest.return_value = SimpleNamespace(chunks=3)

        call_command("index_corpus", "--limit", "1")

        mock_ingest.assert_called_once()
        self.assertEqual(mock_ingest.call_args.args[0].pk, document.pk)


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
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertIn("Церковь Спаса", names)
        self.assertNotIn("Дом", names)

    def test_edit_action_preserves_status(self):
        original_requirement_type = self.obligation.requirement_type
        original_source_quote = self.obligation.source_quote

        response = self.client.post(
            reverse("obligation_detail", args=[self.obligation.pk]),
            {
                "action": "save",
                "notes": "Новое примечание",
                "requirement_type": "ремонт",
                "source_quote": "Новая цитата",
            },
        )

        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()

        self.assertEqual(
            self.obligation.status,
            ObligationStatus.IN_PROGRESS,
        )
        self.assertEqual(
            self.obligation.notes,
            "Новое примечание",
        )
        self.assertEqual(
            self.obligation.requirement_type,
            original_requirement_type,
        )
        self.assertEqual(
            self.obligation.source_quote,
            original_source_quote,
        )


class DocumentViewTests(BaseViewTest):
    def test_documents_follow_upload_date_descending(self):
        older = Document.objects.create(doc_id="old-order", filename="old.pdf")
        newer = Document.objects.create(doc_id="new-order", filename="new.pdf")
        Obligation.objects.create(
            object=self.heritage_object,
            document=older,
            issued_date=date(2026, 6, 1),
            status=ObligationStatus.IN_PROGRESS,
        )
        Obligation.objects.create(
            object=self.heritage_object,
            document=newer,
            issued_date=date(2022, 3, 1),
            status=ObligationStatus.IN_PROGRESS,
        )
        unsaved = Document.objects.create(
            doc_id="unsaved",
            filename="unsaved.pdf",
        )

        now = timezone.now()

        Document.objects.filter(pk=self.document.pk).update(
            uploaded_at=now - timedelta(days=3)
        )
        Document.objects.filter(pk=older.pk).update(
            uploaded_at=now - timedelta(days=2)
        )
        Document.objects.filter(pk=newer.pk).update(
            uploaded_at=now - timedelta(days=1)
        )
        Document.objects.filter(pk=unsaved.pk).update(
            uploaded_at=now
        )
        response = self.client.get(reverse("document_list"))
        ids = [item.doc_id for item in response.context["documents"]]
        self.assertEqual(ids[0], "unsaved")
        self.assertLess(ids.index("new-order"), ids.index("old-order"))
        self.assertLess(ids.index("old-order"), ids.index("doc-1"))

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    @patch("heritage.views.extract_order_preview")
    def test_upload_document(self, mock_extract):
        upload = SimpleUploadedFile(
            "obligation.pdf",
            b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF",
            content_type="application/pdf",
        )

        response = self.client.post(
            reverse("document_list"),
            {"file": upload},
        )

        self.assertEqual(response.status_code, 302)

        document = Document.objects.get(filename="obligation.pdf")

        self.assertEqual(
            document.document_type,
            "охранное_обязательство",
        )

        mock_extract.assert_called_once()
        self.assertEqual(mock_extract.call_args.args[0].pk, document.pk)
        self.assertFalse(document.obligations.exists())
        self.assertEqual(HeritageObject.objects.count(), 1)

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_upload_rejects_non_pdf(self):
        upload = SimpleUploadedFile(
            "obligation.txt",
            "ОХРАННОЕ ОБЯЗАТЕЛЬСТВО".encode(),
            content_type="text/plain",
        )
        response = self.client.post(reverse("document_list"), {"file": upload})
        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "Выберите документ в формате PDF."
        )
        self.assertFalse(Document.objects.filter(filename="obligation.txt").exists())

    @patch("heritage.views.extract_order_preview")
    def test_process_document(self, mock_extract):
        document = Document.objects.create(doc_id="pending", filename="pending.pdf")
        response = self.client.post(
            reverse("document_detail", args=[document.pk]),
            {"action": "process"},
        )
        self.assertEqual(response.status_code, 302)
        mock_extract.assert_called_once()
        self.assertEqual(mock_extract.call_args.args[0].pk, document.pk)
        self.assertFalse(document.obligations.exists())

    @patch("heritage.views.extract_order_preview")
    def test_saved_document_cannot_be_processed_again(self, mock_extract):
        response = self.client.post(
            reverse("document_detail", args=[self.document.pk]),
            {"action": "process"},
        )
        self.assertEqual(response.status_code, 302)
        mock_extract.assert_not_called()

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    @patch("heritage.services.order_text.ocr_until_works")
    @patch("heritage.services.ingestion.get_llm_client")
    def test_reread_deadlines_uses_local_ocr_not_cloud(self, mock_llm, mock_ocr):
        from django.core.files import File
        from reportlab.pdfgen import canvas

        mock_ocr.return_value = (
            "проектные работы 2026-2027 производственные работы 2028"
        )
        folder = Path(tempfile.mkdtemp())
        path = folder / "scan.pdf"
        sheet = canvas.Canvas(str(path))
        sheet.drawString(40, 800, "scan")
        sheet.save()
        document = Document.objects.create(doc_id="scan-1", filename="scan.pdf")
        with path.open("rb") as handle:
            document.file.save("scan.pdf", File(handle), save=True)
        obligation = Obligation.objects.create(
            object=self.heritage_object,
            document=document,
            requirement_type="ремонт",
            issued_date=date(2026, 1, 15),
            status=ObligationStatus.IN_PROGRESS,
        )
        response = self.client.post(
            reverse("document_detail", args=[document.pk]),
            {"action": "reread_deadlines"},
        )
        self.assertRedirects(
            response,
            reverse("document_detail", args=[document.pk]) + "?reread=1",
            fetch_redirect_response=False,
        )
        obligation.refresh_from_db()
        self.assertEqual(obligation.project_works_raw, "2026-2027")
        self.assertEqual(obligation.project_works_date, date(2027, 12, 31))
        self.assertEqual(obligation.production_works_raw, "2028")
        self.assertEqual(obligation.production_works_date, date(2028, 12, 31))
        mock_ocr.assert_called_once()
        mock_llm.assert_not_called()
        page = self.client.get(response["Location"])
        self.assertContains(page, "2026-2027")
        self.assertContains(page, "31.12.2027")
        self.assertContains(page, "2028")
        self.assertNotContains(page, "Дочитать сроки")

    @patch("heritage.services.order_text.ocr_until_works", return_value="")
    def test_reread_deadlines_reports_unread_scan(self, mock_ocr):
        self.obligation.project_works_raw = ""
        self.obligation.production_works_raw = ""
        self.obligation.save(update_fields=["project_works_raw", "production_works_raw"])
        response = self.client.post(
            reverse("document_detail", args=[self.document.pk]),
            {"action": "reread_deadlines"},
            follow=True,
        )
        self.assertContains(response, "в скане срок не прочитан")
        self.assertContains(response, "Дочитать сроки")
        mock_ocr.assert_not_called()
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.project_works_raw, "")

    @patch("heritage.views.ingest_document")
    def test_reindex_does_not_extract(self, mock_ingest):
        mock_ingest.return_value = SimpleNamespace(chunks=7, obligations=0)
        response = self.client.post(
            reverse("document_detail", args=[self.document.pk]),
            {"action": "reindex"},
        )
        self.assertEqual(response.status_code, 302)
        mock_ingest.assert_called_once()
        self.assertFalse(mock_ingest.call_args.kwargs["extract"])

    def test_preview_persists_without_registry_entry(self):
        document = Document.objects.create(
            doc_id="preview", filename="preview.pdf",
            metadata={"extraction_preview": {"object_name": "Новый объект"}},
        )
        for _ in range(2):
            response = self.client.get(reverse("document_detail", args=[document.pk]))
            self.assertEqual(response.status_code, 200)
            self.assertFalse(response.context["is_saved"])
            self.assertEqual(response.context["order_form"].initial["object_name"], "Новый объект")
        self.assertFalse(document.obligations.exists())
        self.assertFalse(HeritageObject.objects.filter(name="Новый объект").exists())
    @patch("heritage.views.extract_order_preview")
    def test_upload_long_filename(self, mock_extract):
        with tempfile.TemporaryDirectory() as folder:
            with override_settings(MEDIA_ROOT=folder):

                for length in (120, 240):
                    with self.subTest(length=length):

                        filename = "Приказ_" + "а" * length + ".pdf"

                        content = b"%PDF-1.4\n%%EOF"

                        upload = SimpleUploadedFile(
                            filename,
                            content,
                            content_type="application/pdf",
                        )

                        response = self.client.post(
                            reverse("document_list"),
                            {"file": upload},
                        )

                        self.assertEqual(response.status_code, 302)

                        document = Document.objects.get(
                            filename=filename
                        )

                        self.assertEqual(
                            document.filename,
                            filename,
                        )

                        self.assertLessEqual(
                            len(document.doc_id),
                            200,
                        )

                        self.assertLess(
                            len(document.file.name),
                            100,
                        )

                        self.assertTrue(
                            document.file.storage.exists(
                                document.file.name
                            )
                        )

                        with document.file.open("rb") as saved_file:
                            self.assertEqual(
                                saved_file.read(),
                                content,
                            )

                self.assertEqual(mock_extract.call_count, 2)

    @patch("heritage.views.extract_order_preview")
    def test_upload_duplicate_filename(self, mock_extract):
        with tempfile.TemporaryDirectory() as folder:
            with override_settings(MEDIA_ROOT=folder):

                filename = "Приказ_" + "а" * 220 + ".pdf"

                for content in (
                    b"%PDF-1.4\nfirst\n%%EOF",
                    b"%PDF-1.4\nsecond\n%%EOF",
                ):
                    upload = SimpleUploadedFile(
                        filename,
                        content,
                        content_type="application/pdf",
                    )

                    response = self.client.post(
                        reverse("document_list"),
                        {"file": upload},
                    )

                    self.assertEqual(response.status_code, 302)

                documents = list(
                    Document.objects.filter(filename=filename)
                )

                self.assertEqual(len(documents), 2)

                self.assertNotEqual(
                    documents[0].file.name,
                    documents[1].file.name,
                )

                self.assertNotEqual(
                    documents[0].doc_id,
                    documents[1].doc_id,
                )

                saved_contents = set()

                for document in documents:
                    self.assertLessEqual(
                        len(document.doc_id),
                        200,
                    )

                    with document.file.open("rb") as saved_file:
                        saved_contents.add(saved_file.read())

                self.assertEqual(
                    saved_contents,
                    {
                        b"%PDF-1.4\nfirst\n%%EOF",
                        b"%PDF-1.4\nsecond\n%%EOF",
                    },
                )

                self.assertEqual(mock_extract.call_count, 2)

    @patch("heritage.views.extract_order_preview")
    def test_upload_rejects_large_file(self, mock_extract):
        upload = SimpleUploadedFile(
            "large.pdf",
            b"x" * (100 * 1024 * 1024 + 1),
            content_type="application/pdf",
        )

        response = self.client.post(
            reverse("document_list"),
            {"file": upload},
        )

        self.assertEqual(response.status_code, 200)

        self.assertContains(
            response,
            "Размер файла не должен превышать 100 МБ.",
        )

        self.assertFalse(
            Document.objects.filter(
                filename="large.pdf"
            ).exists()
        )

        mock_extract.assert_not_called()

    def test_document_list_save_statuses(self):
        unsaved = Document.objects.create(
            doc_id="unsaved-status",
            filename="unsaved.pdf",
            status=DocumentStatus.INDEXED,
        )

        response = self.client.get(
            reverse("document_list")
        )

        self.assertContains(
            response,
            'class="badge document-uploaded"',
            count=1,
        )

        self.assertContains(
            response,
            'class="badge document-saved"',
            count=1,
        )

        self.assertContains(response, "Загружен")
        self.assertContains(response, "Сохранён")

        Obligation.objects.create(
            object=self.heritage_object,
            document=unsaved,
            requirement_type="реставрация",
        )

        response = self.client.get(
            reverse("document_list")
        )

        self.assertNotContains(
            response,
            'class="badge document-uploaded"',
        )

        self.assertContains(
            response,
            'class="badge document-saved"',
            count=2,
        )

    def test_upload_form_without_document_type(self):
        response = self.client.get(
            reverse("document_list")
        )

        self.assertNotIn(
            "document_type",
            response.context["form"].fields,
        )

        self.assertContains(
            response,
            "Загрузить документ в формате PDF",
        )

        self.assertNotContains(
            response,
            "Тип документа",
        )

    @patch("heritage.views.extract_order_preview")
    def test_upload_preserved_after_extraction_error(
        self,
        mock_extract,
    ):
        mock_extract.side_effect = LLMError(
            "Ошибка извлечения данных"
        )

        with tempfile.TemporaryDirectory() as folder:
            with override_settings(MEDIA_ROOT=folder):

                upload = SimpleUploadedFile(
                    "failed-extraction.pdf",
                    b"%PDF-1.4\n%%EOF",
                    content_type="application/pdf",
                )

                response = self.client.post(
                    reverse("document_list"),
                    {"file": upload},
                )

                self.assertEqual(response.status_code, 302)

                document = Document.objects.get(
                    filename="failed-extraction.pdf"
                )

                self.assertFalse(
                    document.obligations.exists()
                )

                self.assertTrue(
                    document.file.storage.exists(
                        document.file.name
                    )
                )

                self.assertEqual(
                    response.url,
                    reverse(
                        "document_detail",
                        args=[document.pk],
                    ),
                )

                mock_extract.assert_called_once()

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    @patch("heritage.services.ingestion.ExtractionService")
    @patch("heritage.services.ingestion.get_llm_client")
    def test_extract_reads_pdf_and_saves_ai_preview(
        self,
        mock_llm,
        mock_service,
    ):
        from django.core.files import File
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas

        from heritage.services.ingestion import extract_order_preview
        from heritage.models import ExtractionRun

        font_candidates = [
            Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
            Path(
                "/usr/share/fonts/truetype/liberation2/"
                "LiberationSans-Regular.ttf"
            ),
            Path(os.environ.get("WINDIR", "C:/Windows"))
            / "Fonts"
            / "arial.ttf",
        ]

        font_path = next(
            (path for path in font_candidates if path.is_file()),
            None,
        )

        self.assertIsNotNone(
            font_path,
            "Не найден шрифт с поддержкой кириллицы",
        )

        pdfmetrics.registerFont(
            TTFont("DejaVu", str(font_path))
        )

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "proba.pdf"

            sheet = canvas.Canvas(str(path))
            sheet.setFont("DejaVu", 11)

            lines = [
                "531510269760006 (регистрационный номер объекта)",
                "Приказ от 01.06.2026 №9001",
                "объекта культурного наследия регионального значения "
                "(памятника) «Пробный дом»",
                "по адресу (местонахождение): Новгородская область, "
                "Великий Новгород, Тестовая ул., д. 1",
                "2. Проектные работы по сохранению 2026-2027",
                "3. Производственные работы по сохранению 2028",
            ]

            y = 800

            for line in lines:
                sheet.drawString(40, y, line)
                y -= 18

            sheet.save()

            document = Document.objects.create(
                doc_id="proba-9001",
                filename="proba.pdf",
            )

            with path.open("rb") as handle:
                document.file.save(
                    "proba.pdf",
                    File(handle),
                    save=True,
                )

            # Имитируем структурированный ответ DeepSeek.
            extracted_data = {
                "object_name": "Пробный дом",
                "order_number": "9001",
                "object_kind": "памятник",
                "object_category": "региональное",
                "issued_date": "2026-06-01",
                "registration_number": "531510269760006",
                "object_address": (
                    "Новгородская область, Великий Новгород, "
                    "Тестовая ул., д. 1"
                ),
                "project_works_raw": "2026-2027",
                "project_works_date": "2027-12-31",
                "production_works_raw": "2028",
                "production_works_date": "2028-12-31",
                "condition_level": None,
                "condition_details": None,
                "source_page": 1,
                "source_quote": (
                    "Проектные работы по сохранению 2026-2027. "
                    "Производственные работы по сохранению 2028."
                ),
            }

            extracted_item = SimpleNamespace(
                registration_number="531510269760006",
                object_name="Пробный дом",
                condition_level=None,
                condition_details=None,
                condition_level_source_page=None,
                condition_details_source_pages=[],
                model_dump=lambda **kwargs: extracted_data.copy(),
            )

            extraction_result = SimpleNamespace(
                objects=[extracted_item],
                revoked_orders=[],
                document_type="охранное_обязательство",
                model_dump=lambda **kwargs: {
                    "document_type": "охранное_обязательство",
                    "objects": [extracted_data.copy()],
                    "revoked_orders": [],
                },
            )

            mock_service.return_value.extract.return_value = (
                extraction_result
            )

            objects_before = HeritageObject.objects.count()
            obligations_before = Obligation.objects.count()

            # Запускаем реальное чтение PDF и сохранение результата.
            preview = extract_order_preview(document)

            # Проверяем обращение к сервису извлечения.
            mock_llm.assert_called_once()

            mock_service.assert_called_once_with(
                mock_llm.return_value
            )

            mock_extract = mock_service.return_value.extract
            mock_extract.assert_called_once()

            extracted_text = mock_extract.call_args.args[0]

            self.assertIn("Пробный дом", extracted_text)
            self.assertIn("9001", extracted_text)

            self.assertEqual(
                mock_extract.call_args.kwargs["document_id"],
                document.doc_id,
            )

            self.assertFalse(
                mock_extract.call_args.kwargs["cache"]
            )

            # Проверяем извлечённые сведения.
            self.assertEqual(
                preview["object_name"],
                "Пробный дом",
            )

            self.assertEqual(preview["order_number"], "9001")
            self.assertEqual(preview["kind"], "памятник")
            self.assertEqual(preview["category"], "региональное")
            self.assertEqual(preview["issued_date"], "2026-06-01")

            self.assertEqual(
                preview["registration_number"],
                "531510269760006",
            )

            self.assertEqual(
                preview["project_works_raw"],
                "2026-2027",
            )

            self.assertEqual(
                preview["project_works_date"],
                "2027-12-31",
            )

            self.assertEqual(
                preview["production_works_raw"],
                "2028",
            )

            self.assertEqual(
                preview["production_works_date"],
                "2028-12-31",
            )

            self.assertIn(
                "Тестовая ул.",
                preview["address"],
            )

            # Проверяем сохранение результата в базе.
            document.refresh_from_db()

            self.assertEqual(
                document.metadata["extraction_preview"],
                preview,
            )

            self.assertEqual(
                len(document.metadata["extracted_obligations"]),
                1,
            )

            self.assertEqual(
                document.metadata["revoked_orders"],
                [],
            )

            self.assertEqual(
                document.metadata["condition_sources"],
                {
                    "level_pages": [],
                    "details_pages": [],
                },
            )

            self.assertTrue(
                ExtractionRun.objects.filter(
                    document=document
                ).exists()
            )

            # До подтверждения карточки объект и приказ
            # не должны создаваться автоматически.
            self.assertEqual(
                HeritageObject.objects.count(),
                objects_before,
            )

            self.assertEqual(
                Obligation.objects.count(),
                obligations_before,
            )

            self.assertFalse(
                document.obligations.exists()
            )

            # Проверяем отображение карточки документа.
            response = self.client.get(
                reverse(
                    "document_detail",
                    args=[document.pk],
                )
            )

            self.assertEqual(response.status_code, 200)

            self.assertNotContains(
                response,
                "Не удалось прочитать документ",
            )

            self.assertNotContains(
                response,
                "Поиск по тексту приказов",
            )

            self.assertContains(
                response,
                "Пробный дом",
            )
 
    @override_settings(MEDIA_ROOT=tempfile.mkdtemp())
    def test_delete_document_removes_file_and_orphan_object(self):
        document = Document.objects.create(
            doc_id="delete-me",
            filename="delete-me.pdf",
        )
        document.file.save(
            "delete-me.pdf",
            SimpleUploadedFile(
                "delete-me.pdf",
                b"%PDF-1.4\n",
                content_type="application/pdf",
            ),
            save=True,
        )
        path = Path(document.file.path)
        heritage_object = HeritageObject.objects.create(name="Удаляемый объект")
        Obligation.objects.create(
            object=heritage_object,
            document=document,
            requirement_type="ремонт",
        )

        response = self.client.post(
            reverse("document_delete", args=[document.pk])
        )

        self.assertRedirects(
            response,
            reverse("document_list"),
            fetch_redirect_response=False,
        )
        self.assertFalse(Document.objects.filter(pk=document.pk).exists())
        self.assertFalse(
            HeritageObject.objects.filter(pk=heritage_object.pk).exists()
        )
        self.assertFalse(path.exists())

    def test_delete_document_keeps_object_with_other_order(self):
        document = Document.objects.create(
            doc_id="delete-shared",
            filename="shared.pdf",
        )
        other_document = Document.objects.create(
            doc_id="keep-shared",
            filename="keep.pdf",
        )
        heritage_object = HeritageObject.objects.create(name="Общий объект")
        Obligation.objects.create(object=heritage_object, document=document)
        kept = Obligation.objects.create(
            object=heritage_object,
            document=other_document,
        )

        response = self.client.post(
            reverse("document_delete", args=[document.pk])
        )

        self.assertRedirects(
            response,
            reverse("document_list"),
            fetch_redirect_response=False,
        )
        self.assertTrue(
            HeritageObject.objects.filter(pk=heritage_object.pk).exists()
        )
        self.assertTrue(Obligation.objects.filter(pk=kept.pk).exists())

    def test_delete_document_keeps_corpus_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "corpus.pdf"
            path.write_bytes(b"%PDF-1.4\n")
            document = Document.objects.create(
                doc_id="delete-corpus",
                filename="corpus.pdf",
                source_path=str(path),
            )
            heritage_object = HeritageObject.objects.create(name="Корпусный объект")
            Obligation.objects.create(
                object=heritage_object,
                document=document,
            )

            response = self.client.post(
                reverse("document_delete", args=[document.pk])
            )

            self.assertRedirects(
                response,
                reverse("document_list"),
                fetch_redirect_response=False,
            )
            self.assertTrue(path.exists())
            self.assertFalse(Document.objects.filter(pk=document.pk).exists())

    def test_delete_document_is_post_only(self):
        response = self.client.get(
            reverse("document_delete", args=[self.document.pk])
        )

        self.assertEqual(response.status_code, 405)
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_delete_document_requires_login(self):
        response = Client().post(
            reverse("document_delete", args=[self.document.pk])
        )

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
        self.assertTrue(Document.objects.filter(pk=self.document.pk).exists())

    def test_document_detail_has_delete_button(self):
        response = self.client.get(
            reverse("document_detail", args=[self.document.pk])
        )

        self.assertContains(response, "Удалить документ")
        self.assertContains(
            response,
            reverse("document_delete", args=[self.document.pk]),
        )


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

    def make_obligation(self, name, deadline, status=ObligationStatus.IN_PROGRESS):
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
        self.make_obligation("Скоро", self.today + timedelta(days=25))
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
        assert names.index("Без срока") < names.index("Выполненный")

    def test_completed_filter_shows_completed(self):
        self.make_obligation(
            "Выполненный",
            self.today - timedelta(days=10),
            status=ObligationStatus.COMPLETED,
        )
        response = self.client.get(reverse("obligation_list"), {"status": "completed"})
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertEqual(names, ["Выполненный"])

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
        response = self.client.get(
            reverse("object_list"), {"category": "региональное", "kind": "памятник"}
        )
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

        response = self.client.get(reverse("obligation_list"), {"status": "in_progress"})
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertNotIn("Закрываемый", names)
        response = self.client.get(reverse("obligation_list"), {"status": "completed"})
        completed_names = [
            item.object.name for item in response.context["page"].object_list
        ]
        self.assertIn("Закрываемый", completed_names)
        response = self.client.post(
            reverse("obligation_detail", args=[target.pk]), {"action": "reopen"}
        )
        self.assertEqual(response.status_code, 302)
        target.refresh_from_db()
        self.assertEqual(target.status, ObligationStatus.IN_PROGRESS)
        self.assertIsNone(target.completed_at)

    def test_complete_and_visit_require_login(self):
        client = Client()
        target = self.make_obligation("Без входа", self.today + timedelta(days=4))
        response = client.post(
            reverse("obligation_detail", args=[target.pk]),
            {"action": "complete"},
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
        target.refresh_from_db()
        self.assertEqual(target.status, ObligationStatus.IN_PROGRESS)
        self.assertIsNone(target.completed_at)

        response = client.post(
            reverse("obligation_detail", args=[target.pk]),
            {
                "action": "visit",
                "visited_on": self.today.isoformat(),
                "result": "done",
                "comment": "",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])
        target.refresh_from_db()
        self.assertEqual(target.status, ObligationStatus.IN_PROGRESS)
        self.assertIsNone(target.completed_at)

    def test_dashboard_attention_includes_overdue(self):
        self.make_obligation("Просроченный", self.today - timedelta(days=1))
        response = self.client.get(reverse("dashboard"))
        names = [item.object.name for item in response.context["attention"]]
        self.assertIn("Просроченный", names)

class DeadlineTests(BaseViewTest):
    def test_raw_deadline_is_displayed(self):
        self.obligation.deadline = None
        self.obligation.deadline_raw = "3–5 лет"
        self.assertEqual(self.obligation.deadline_label, "3–5 лет")

class SummaryTests(BaseViewTest):
    def test_generate_summary(self):
        self.obligation.status = ObligationStatus.IN_PROGRESS
        self.obligation.save(update_fields=["status"])
        response = self.client.post(reverse("summary_list"), {"status": "in_progress"})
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
            status=ObligationStatus.IN_PROGRESS,
        )
        response = self.client.post(
            reverse("summary_from_filter"),
            {"region": "Новгородская область", "status": ""},
        )
        self.assertRedirects(
            response,
            reverse("summary_list"),
            fetch_redirect_response=False,
        )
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

        self.obligation.project_works_raw = today.strftime("%d.%m.%Y")
        self.obligation.project_works_date = today
        self.obligation.deadline = today
        self.obligation.save()

        response = self.client.get(
            reverse("calendar"),
            {
                "mode": "month",
                "month": today.strftime("%Y-%m"),
                "work": "all",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Церковь Спаса")
        self.assertContains(response, "Срок заканчивается сегодня")
        self.assertEqual(response.context["count"], 1)

    def test_calendar_year_shows_both_work_types(self):
        self.obligation.project_works_raw = "2030"
        self.obligation.project_works_date = date(2030, 12, 31)
        self.obligation.production_works_raw = "2030"
        self.obligation.production_works_date = date(2030, 12, 31)
        self.obligation.deadline = date(2030, 12, 31)
        self.obligation.save()

        response = self.client.get(
            reverse("calendar"),
            {
                "mode": "year",
                "month": "2030-01",
                "work": "all",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["count"], 2)
        self.assertEqual(response.context["project_count"], 1)
        self.assertEqual(response.context["production_count"], 1)
        self.assertContains(response, "Церковь Спаса")

    def test_calendar_filters_by_work_type(self):
        self.obligation.project_works_raw = "2030"
        self.obligation.project_works_date = date(2030, 12, 31)
        self.obligation.production_works_raw = "2030"
        self.obligation.production_works_date = date(2030, 12, 31)
        self.obligation.save()

        for work_type in ("project", "production"):
            with self.subTest(work_type=work_type):
                response = self.client.get(
                    reverse("calendar"),
                    {
                        "mode": "year",
                        "month": "2030-01",
                        "work": work_type,
                    },
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["count"], 1)
                self.assertEqual(
                    response.context["events"][0]["kind"],
                    work_type,
                )

    def test_calendar_filters_by_month(self):
        self.obligation.project_works_date = date(2030, 6, 30)
        self.obligation.production_works_date = date(2030, 12, 31)
        self.obligation.save()

        response = self.client.get(
            reverse("calendar"),
            {
                "mode": "month",
                "month": "2030-06",
                "work": "all",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["count"], 1)
        self.assertEqual(response.context["events"][0]["kind"], "project")

    def test_calendar_excludes_inactive_orders(self):
        self.obligation.project_works_raw = "2030"
        self.obligation.project_works_date = date(2030, 12, 31)

        for legal_status in (LegalStatus.EXPIRED, LegalStatus.VOIDED):
            with self.subTest(legal_status=legal_status):
                self.obligation.legal_status = legal_status
                self.obligation.save()

                response = self.client.get(
                    reverse("calendar"),
                    {"mode": "year", "month": "2030-01"},
                )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["count"], 0)

    def test_calendar_excludes_completed_orders(self):
        self.obligation.project_works_raw = "2030"
        self.obligation.project_works_date = date(2030, 12, 31)
        self.obligation.status = ObligationStatus.COMPLETED
        self.obligation.save()

        response = self.client.get(
            reverse("calendar"),
            {"mode": "year", "month": "2030-01"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["count"], 0)

    def test_calendar_check_date_after_deadline(self):
        self.obligation.production_works_raw = "2030"
        self.obligation.production_works_date = date(2030, 12, 31)
        self.obligation.save()

        response = self.client.get(
            reverse("calendar"),
            {"mode": "year", "month": "2030-01"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["count"], 1)
        self.assertEqual(
            response.context["events"][0]["check_from"],
            date(2031, 1, 1),
        )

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
    def test_normalize_work_calculates_period_end(self):
        cases = [
            ("2026", date(2026, 12, 31)),
            ("2028 год", date(2028, 12, 31)),
            ("2025-2029", date(2029, 12, 31)),
            ("До 2032 года включительно", date(2032, 12, 31)),
            ("До 15.06.2027", date(2027, 6, 15)),
            ("Постоянно", None),
            ("Не требуется", None),
            ("Отсутствует необходимость", None),
        ]

        for raw, expected_date in cases:
            with self.subTest(raw=raw):
                _, calculated_date = normalize_work(raw)
                self.assertEqual(calculated_date, expected_date)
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

    def test_clean_address_drops_order_text_and_registry_tail(self):
        glued = (
            "НоПриказ от 16.10.2023 №233 Об утверждении охранного обязательства "
            "расположенного по адресу (местонахождение): НоПриказ от 16.10.2023 №233 "
            "расположенного по адресу (местонахождение): "
            "Новгородская область, Старорусский район, ул. Кириллова, д. 6"
        )
        self.assertEqual(
            clean_address(glued),
            "Новгородская область, Старорусский район, ул. Кириллова, д. 6",
        )
        registry = (
            "Новгородская область, г. Старая Русса ул. Возрождения, 34 "
            "в единый государственный реестр объектов культурного наследия "
            "об утверждении границ его территории и предмета охраны"
        )
        self.assertEqual(
            clean_address(registry),
            "Новгородская область, г. Старая Русса ул. Возрождения, 34",
        )
        self.assertEqual(clean_address("Н"), "")
        self.assertEqual(clean_address("Новго"), "")
        self.assertEqual(
            clean_address("Новгородская область, Валдайский район"),
            "Новгородская область, Валдайский район",
        )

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
        typo = parse_order_title(
            "регионального значения (ансамоля) «Парк»"
        )
        self.assertEqual(typo.kind, "ансамбль")
        self.assertEqual(type_from_name("Церковь Ильи"), "церковь")
        self.assertEqual(type_from_name("Приказ"), "")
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

    def test_ocr_block_stops_before_the_rest_of_the_scan(self):
        pages = [
            "приказ",
            "2. Проектные работы 2026-2027",
            "3. Производственные работы 2028",
            "следующая страница",
            "акт и фотографии",
        ]
        kept = pages_until_works(pages)
        self.assertEqual(kept, pages[:4])

    def test_scan_line_keeps_the_year_range_not_the_letter_date(self):
        facts = facts_from_order_text(
            "2. проектные работы по сохранению объекта. 2026-2027 тт. 12.12.2025 "
            "производственные работы по сохранению 2026-2030 гг. "
            "содержание, использование постоянно"
        )
        self.assertEqual(facts["project_works_raw"], "2026-2027")
        self.assertEqual(facts["project_works_date"], date(2027, 12, 31))
        self.assertEqual(facts["production_works_raw"], "2026-2030")
        self.assertEqual(facts["production_works_date"], date(2030, 12, 31))

    def test_work_year_before_the_order_is_not_a_deadline(self):
        issued = date(2024, 7, 16)
        self.assertIsNone(date_not_before_issue(date(2004, 12, 31), issued))
        self.assertEqual(keep_work_raw("2004", issued), "")
        self.assertEqual(
            date_not_before_issue(date(2027, 12, 31), issued),
            date(2027, 12, 31),
        )
        self.assertEqual(keep_work_raw("2026-2030", issued), "2026-2030")
        self.assertEqual(keep_work_raw("не требуется", issued), "не требуется")

    def test_not_required_is_not_a_date(self):
        raw, parsed = work_period("не требуется письмо")
        self.assertEqual(raw, "не требуется")
        self.assertIsNone(parsed)

    def test_ocr_gap_still_reads_no_need(self):
        raw, parsed = work_period(
            "по сохранению объекта отсутствует от 14.01.2026 "
            "культурного наследия необходимость"
        )
        self.assertEqual(raw, NO_NEED_TEXT)
        self.assertIsNone(parsed)

    def test_letter_date_is_not_a_work_deadline(self):
        raw, parsed = work_period("по сохранению объекта 12.12.2025")
        self.assertEqual(raw, "")
        self.assertIsNone(parsed)
        raw, parsed = work_period("от 14.01.2026")
        self.assertEqual(raw, "")
        self.assertIsNone(parsed)
        raw, parsed = work_period("31.12.2030")
        self.assertEqual(parsed, date(2030, 12, 31))

    def test_empty_pdf_is_not_sent_to_ocr_unless_asked(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "scan.pdf"
            path.write_bytes(b"not a pdf")
            with patch("heritage.services.order_text.ocr_until_works") as mocked:
                self.assertEqual(text_layer(path, ocr=False), "")
                mocked.assert_not_called()
                mocked.return_value = "проектные работы 2027 производственные работы 2028"
                self.assertIn("проектные", text_layer(path, ocr=True))
                mocked.assert_called_once()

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
                "\"Приказ от 01.05.2019 №50 объекта культурного наследия "
                "регионального значения «Старый дом»\","
                "no,https://example.test/50.pdf,corpus/50.pdf,10,aaa\n"
                "site,2021,100,10.01.2023,"
                "\"Приказ от 10.01.2023 №100 объекта культурного наследия "
                "регионального значения (памятника) «Дом тест», расположенного "
                "по адресу: Новгородская область, город, ул. Тестовая, д. 1\","
                "no,https://example.test/100.pdf,corpus/100.pdf,10,bbb\n"
                "site,2026,200,01.02.2026,"
                "\"Приказ от 01.02.2026 №200 объекта культурного наследия "
                "регионального значения (памятника) «Дом тест», расположенного "
                "по адресу: Новгородская область, город, ул. Тестовая, д. 1\","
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
        self.assertEqual(older.legal_status, LegalStatus.VOIDED)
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
                "\"Приказ от 18.03.2016 №15 объекта культурного наследия "
                "регионального значения «Старый дом»\","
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


class CorpusFileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username="corpus-inspector",
            password="test-password",
        )
        self.client.force_login(self.user)

    def test_scan_opens_from_materials_and_rejects_other_paths(self):
        self.assertEqual(
            corpus_source_path(
                "/srv/okn/materials/corpus/prikazy/2026/a.pdf"
            ),
            "corpus/prikazy/2026/a.pdf",
        )
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = base / "materials"
            target = root / "corpus" / "prikazy" / "2026"
            target.mkdir(parents=True)
            pdf = target / "a.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            outside = base / "secret.pdf"
            outside.write_bytes(b"%PDF-secret")
            document = Document.objects.create(
                doc_id="pdf-test",
                filename="a.pdf",
                source_path="/srv/okn/materials/corpus/prikazy/2026/a.pdf",
            )
            with patch.dict(os.environ, {"OKN_MATERIALS": str(root)}):
                self.assertEqual(document_pdf(document), pdf)
                opened = self.client.get(reverse("document_file", args=[document.pk]))
                self.assertEqual(opened.status_code, 200)
                self.assertEqual(opened["Content-Type"], "application/pdf")
                self.assertTrue(b"".join(opened.streaming_content).startswith(b"%PDF"))
                document.source_path = "corpus/prikazy/2026/a.pdf"
                document.save(update_fields=["source_path"])
                self.assertEqual(document_pdf(document), pdf)
                document.source_path = str(outside)
                document.save(update_fields=["source_path"])
                hidden = self.client.get(reverse("document_file", args=[document.pk]))
                self.assertEqual(hidden.status_code, 404)
            document.source_path = "corpus/prikazy/2026/a.pdf"
            document.save(update_fields=["source_path"])
            with patch.dict(os.environ, {"OKN_MATERIALS": str(root)}):
                closed = Client().get(
                    reverse("document_file", args=[document.pk])
                )
            self.assertEqual(closed.status_code, 302)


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
        document = Document.objects.create(doc_id="new-upload", filename="new.pdf")
        self.assertFalse(document.obligations.exists())
        response = self._post(document, "save", order_number="20")
        self.assertEqual(response.status_code, 302)
        obligation = document.obligations.get(order_number="20")
        self.assertEqual(obligation.status, ObligationStatus.IN_PROGRESS)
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
        self.obligation.issued_date = date(2025, 1, 15)
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.status = ObligationStatus.IN_PROGRESS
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
        self.assertEqual(self.obligation.legal_status, LegalStatus.VOIDED)
        created = Obligation.objects.get(order_number="20")
        self.assertEqual(created.legal_status, LegalStatus.ACTIVE)
        self.assertEqual(created.object_id, self.heritage_object.pk)

    def test_same_order_number_updates_card(self):
        self.heritage_object.registration_number = "5310001"
        self.heritage_object.save()
        self.obligation.order_number = "20"
        self.obligation.issued_date = date(2026, 1, 15)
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

    def test_older_order_does_not_replace_newer(self):
        self.heritage_object.registration_number = "5310001"
        self.heritage_object.save()
        self.obligation.order_number = "30"
        self.obligation.issued_date = date(2026, 6, 1)
        self.obligation.save()
        document = Document.objects.create(doc_id="older-upload", filename="older.pdf")
        response = self._post(document, "save_as_new", order_number="20")
        self.assertEqual(response.status_code, 302)
        self.obligation.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.ACTIVE)
        older = Obligation.objects.get(order_number="20")
        self.assertEqual(older.legal_status, LegalStatus.VOIDED)
        self.assertTrue(older.void_reason)

    def test_save_preserves_condition(self):
        document = Document.objects.create(doc_id="condition-upload", filename="condition.pdf")
        response = self._post(
            document,
            "save",
            condition_level="satisfactory",
            condition_details="Требуется ремонт кровли",
        )
        self.assertEqual(response.status_code, 302)
        obligation = document.obligations.get()
        self.assertEqual(obligation.condition_level, "satisfactory")
        self.assertEqual(obligation.condition_details, "Требуется ремонт кровли")

    def test_list_searches_order_number_and_hides_inactive(self):
        self.obligation.order_number = "946"
        self.obligation.issued_date = date(2024, 1, 1)
        self.obligation.save()
        response = self.client.get(reverse("obligation_list"), {"q": "946"})
        self.assertContains(response, "№946")
        self.obligation.legal_status = LegalStatus.EXPIRED
        self.obligation.save()
        shown = self.client.get(reverse("obligation_list"), {"q": "946"})
        self.assertContains(shown, "№946")
        hidden = self.client.get(
            reverse("obligation_list"),
            {"q": "946", "legal": "active"},
        )
        self.assertNotContains(hidden, "№946")

    def test_list_shows_every_year_until_a_start_year_is_chosen(self):
        old_object = HeritageObject.objects.create(name="Приказ восемнадцатого")
        new_object = HeritageObject.objects.create(name="Приказ двадцать четвёртого")
        Obligation.objects.create(
            object=old_object,
            document=self.document,
            issued_date=date(2018, 3, 1),
            legal_status=LegalStatus.EXPIRED,
            order_number="18",
        )
        Obligation.objects.create(
            object=new_object,
            document=self.document,
            issued_date=date(2024, 3, 1),
            legal_status=LegalStatus.ACTIVE,
            order_number="24",
        )
        everything = self.client.get(reverse("obligation_list"))
        self.assertContains(everything, "Все годы.")
        self.assertContains(everything, "№18")
        self.assertContains(everything, "№24")
        self.assertContains(everything, "с 2018")
        self.assertContains(everything, "с 2024")
        narrowed = self.client.get(reverse("obligation_list"), {"scope": "2018"})
        self.assertContains(narrowed, "Приказы с 2018 года.")
        self.assertContains(narrowed, "№18")
        self.assertContains(narrowed, "№24")
        names = [item.object.name for item in narrowed.context["page"].object_list]
        self.assertLess(
            names.index("Приказ восемнадцатого"),
            names.index("Приказ двадцать четвёртого"),
        )
        hidden = self.client.get(reverse("obligation_list"), {"scope": "2024"})
        self.assertContains(hidden, "Приказы с 2024 года.")
        self.assertNotContains(hidden, "№18")
        self.assertContains(hidden, "№24")


class CustomerRuleTests(BaseViewTest):
    def setUp(self):
        super().setUp()
        self.today = timezone.localdate()

    def test_traffic_buckets_match_inspector_zones(self):
        samples = {
            self.today + timedelta(days=31): "planned",
            self.today + timedelta(days=30): "warning",
            self.today + timedelta(days=21): "warning",
            self.today + timedelta(days=20): "critical",
            self.today: "critical",
            self.today - timedelta(days=1): "overdue",
            None: "none",
        }
        for deadline, bucket in samples.items():
            self.obligation.deadline = deadline
            self.obligation.status = ObligationStatus.IN_PROGRESS
            self.assertEqual(self.obligation.priority_bucket, bucket)

        self.obligation.deadline = self.today + timedelta(days=90)
        self.assertEqual(self.obligation.priority_bucket, "planned")

    def test_voided_order_leaves_search_and_can_return(self):
        self.obligation.order_number = "15"
        self.obligation.issued_date = date(2024, 6, 1)
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.status = ObligationStatus.IN_PROGRESS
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
        shown_by_default = self.client.get(reverse("obligation_list"), {"q": "15"})
        self.assertContains(shown_by_default, "№15")
        hidden = self.client.get(
            reverse("obligation_list"),
            {"q": "15", "legal": "active"},
        )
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

    def test_expired_order_moves_to_archive_on_open(self):
        today = timezone.localdate()
        self.obligation.order_number = "15"
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.valid_until = today - timedelta(days=1)
        self.obligation.deadline = today + timedelta(days=40)
        self.obligation.save()
        still_working = Obligation.objects.create(
            object=self.heritage_object,
            document=self.document,
            requirement_type="содержание",
            order_number="16",
            legal_status=LegalStatus.ACTIVE,
            valid_until=today + timedelta(days=30),
            deadline=today - timedelta(days=5),
            status=ObligationStatus.IN_PROGRESS,
        )
        voided = Obligation.objects.create(
            object=self.heritage_object,
            document=self.document,
            requirement_type="содержание",
            order_number="17",
            legal_status=LegalStatus.VOIDED,
            valid_until=today - timedelta(days=10),
            void_reason="Признать утратившим силу",
            status=ObligationStatus.IN_PROGRESS,
        )

        self.client.get(reverse("obligation_list"))
        self.obligation.refresh_from_db()
        still_working.refresh_from_db()
        voided.refresh_from_db()
        self.assertEqual(self.obligation.legal_status, LegalStatus.EXPIRED)
        self.assertEqual(still_working.legal_status, LegalStatus.ACTIVE)
        self.assertEqual(voided.legal_status, LegalStatus.VOIDED)

        shown = self.client.get(reverse("obligation_list"), {"q": "15"})
        self.assertContains(shown, "№15")
        hidden = self.client.get(
            reverse("obligation_list"),
            {"q": "15", "legal": "active"},
        )
        self.assertNotContains(hidden, "№15")
        archive = self.client.get(reverse("archive_list"), {"q": "15"})
        self.assertContains(archive, "№15")

    def test_yellow_notice_is_created_once(self):
        self.obligation.deadline = self.today + timedelta(days=25)
        self.obligation.status = ObligationStatus.IN_PROGRESS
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
        self.obligation.status = ObligationStatus.IN_PROGRESS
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
            for item in self.client.get(
                reverse("obligation_list"), {"status": "in_progress"}
            ).context["page"].object_list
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
        for obj in (near, far):
            Obligation.objects.create(object=obj, document=self.document)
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
        Obligation.objects.create(object=item, document=self.document)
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


    @patch("heritage.views.rank_queryset", return_value=None)
    def test_unsaved_object_is_hidden(self, _rank):
        obj = HeritageObject.objects.create(name="Неподтверждённая Важня")
        response = self.client.get(reverse("object_list"), {"q": "Неподтверждённая Важня"})
        self.assertNotIn(obj.pk, [item.pk for item in response.context["page"].object_list])
        self.assertEqual(self.client.get(reverse("object_detail", args=[obj.pk])).status_code, 404)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "search.npz"
            self.assertEqual(build_index(self._embedder(), path), 1)


class RegistryRegressionTests(BaseViewTest):
    def test_map_excludes_unsaved_object(self):
        HeritageObject.objects.create(name="Неподтверждённый объект", lat="58.52", lon="31.27")
        response = self.client.get(reverse("map"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Неподтверждённый объект")

    def test_obligation_header_sorts_by_name(self):
        late = HeritageObject.objects.create(name="Якорь", region="Новгородская область")
        early = HeritageObject.objects.create(name="Арка", region="Новгородская область")
        Obligation.objects.create(
            object=late,
            document=self.document,
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        Obligation.objects.create(
            object=early,
            document=self.document,
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        response = self.client.get(
            reverse("obligation_list"),
            {"sort": "object", "dir": "asc"},
        )
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertLess(names.index("Арка"), names.index("Якорь"))
        self.assertContains(response, "sort=object")
        self.assertContains(response, "Название ↑")

    def test_obligation_header_sorts_order_number_as_integer(self):
        late = HeritageObject.objects.create(name="Сотня", region="Новгородская область")
        early = HeritageObject.objects.create(name="Девяносто", region="Новгородская область")
        early.registration_number = "532111322020145"
        early.save(update_fields=["registration_number"])
        Obligation.objects.create(
            object=late,
            document=self.document,
            order_number="100",
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        Obligation.objects.create(
            object=early,
            document=self.document,
            order_number="99",
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        response = self.client.get(
            reverse("obligation_list"),
            {"sort": "order", "dir": "asc"},
        )
        numbers = [item.order_number for item in response.context["page"].object_list]
        self.assertLess(numbers.index("99"), numbers.index("100"))
        self.assertContains(response, "Приказ ↑")
        self.assertContains(response, "рег. номер: 532111322020145")

    def test_execution_status_column_sorts_overdue_first(self):
        today = timezone.localdate()
        overdue = HeritageObject.objects.create(name="Истёк", region="Новгородская область")
        running = HeritageObject.objects.create(name="Идёт", region="Новгородская область")
        Obligation.objects.create(
            object=overdue,
            document=self.document,
            deadline=today - timedelta(days=2),
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        Obligation.objects.create(
            object=running,
            document=self.document,
            deadline=today + timedelta(days=40),
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        self.obligation.status = ObligationStatus.COMPLETED
        self.obligation.legal_status = LegalStatus.ACTIVE
        self.obligation.save(update_fields=["status", "legal_status"])
        response = self.client.get(
            reverse("obligation_list"),
            {"sort": "status", "dir": "asc"},
        )
        names = [item.object.name for item in response.context["page"].object_list]
        self.assertLess(names.index("Истёк"), names.index("Идёт"))
        self.assertLess(names.index("Идёт"), names.index("Церковь Спаса"))

    def test_region_filter_reads_district_from_address(self):
        self.heritage_object.address = (
            "Новгородская область, Боровичекий район, д. Шегрино"
        )
        self.heritage_object.save(update_fields=["address"])
        other = HeritageObject.objects.create(
            name="Дом в Пскове",
            region="Псковская область",
        )
        Obligation.objects.create(
            object=other,
            document=self.document,
            status=ObligationStatus.IN_PROGRESS,
            legal_status=LegalStatus.ACTIVE,
        )
        response = self.client.get(
            reverse("obligation_list"),
            {"region": "Боровичский район"},
        )
        self.assertContains(response, "Церковь Спаса")
        self.assertNotContains(response, "Дом в Пскове")
        self.assertContains(response, "Боровичский район")

    def test_notice_list_paginates(self):
        for index in range(51):
            obj = HeritageObject.objects.create(
                name=f"Дом {index:02d}",
                region="Новгородская область",
            )
            Obligation.objects.create(
                object=obj,
                document=self.document,
                deadline=self.today if hasattr(self, "today") else timezone.localdate(),
                status=ObligationStatus.IN_PROGRESS,
                legal_status=LegalStatus.ACTIVE,
            )
        response = self.client.get(reverse("notice_list"))
        self.assertEqual(response.context["page"].paginator.num_pages, 2)
        self.assertContains(response, "из 2")

    def test_execution_status_is_computed(self):
        self.obligation.deadline = timezone.localdate() - timedelta(days=1)
        self.assertEqual(self.obligation.execution_status, "overdue")
        self.obligation.status = ObligationStatus.COMPLETED
        self.assertEqual(self.obligation.execution_status, "completed")
        self.obligation.status = ObligationStatus.IN_PROGRESS
        self.obligation.deadline = None
        self.assertEqual(self.obligation.execution_status, "in_progress")
