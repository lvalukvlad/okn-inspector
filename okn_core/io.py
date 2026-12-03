"""Чтение документов: txt/md/pdf/docx. Сканы PDF читает локальный Tesseract."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .errors import DocumentReadError

REVOCATION_PHRASE = "признать утратившим силу"


def mentions_revocation(text: str | None) -> bool:
    folded = (text or "").casefold().replace("ё", "е")
    return REVOCATION_PHRASE in folded


def read_document(path: str | Path) -> str:
    """Прочитать документ в текст.

    Для PDF сохраняются маркеры страниц, чтобы extraction мог ссылаться
    на источник, а RAG — на page.
    """

    file_path = Path(path)
    if not file_path.exists():
        raise DocumentReadError(f"Файл не найден: {file_path}")

    suffix = file_path.suffix.lower()

    if suffix in {".txt", ".md", ".csv"}:
        return file_path.read_text(encoding="utf-8", errors="replace").strip()

    if suffix == ".pdf":
        return _read_pdf(file_path)

    if suffix == ".docx":
        return _read_docx(file_path)

    raise DocumentReadError(
        f"Формат {suffix or '(без расширения)'} не поддерживается. "
        "Поддерживаются: .txt, .md, .pdf, .docx."
    )


def _read_pdf(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise DocumentReadError("Для PDF установите pypdf: pip install pypdf") from exc

    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        raise DocumentReadError(f"Не удалось открыть PDF {path}: {exc}") from exc

    pages: list[str] = []
    for index, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception as exc:
            raise DocumentReadError(
                f"Не удалось извлечь текст со страницы {index} файла {path}: {exc}"
            ) from exc
        text = text.strip()
        if text:
            pages.append(f"===== СТРАНИЦА {index} =====\n{text}")

    if pages:
        return "\n\n".join(pages).strip()

    ocr_text = _ocr_pdf(path)
    if ocr_text.strip():
        return ocr_text.strip()
    raise DocumentReadError(
        f"В PDF {path.name} нет текстового слоя, распознать скан не удалось. "
        "Впишите сроки вручную."
    )


def _pdf_page_count(path: Path) -> int:
    try:
        result = subprocess.run(
            ["pdfinfo", str(path)],
            check=False,
            capture_output=True,
            text=True,
            timeout=20,
        )
        for line in result.stdout.splitlines():
            if line.startswith("Pages:"):
                return int(line.split()[1])
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    try:
        from pypdf import PdfReader

        return len(PdfReader(str(path)).pages)
    except Exception:
        return 0


def _ocr_page(path: Path, page: int, folder: Path) -> str:
    image = folder / f"page-{page}.png"
    try:
        rendered = subprocess.run(
            [
                "pdftoppm",
                "-f",
                str(page),
                "-l",
                str(page),
                "-png",
                "-r",
                "150",
                "-singlefile",
                str(path),
                str(image.with_suffix("")),
            ],
            check=False,
            capture_output=True,
            timeout=60,
        )
        if rendered.returncode != 0 or not image.exists():
            return ""
        result = subprocess.run(
            ["tesseract", str(image), "stdout", "-l", "rus+eng"],
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except (subprocess.SubprocessError, OSError, UnicodeDecodeError):
        return ""
    finally:
        image.unlink(missing_ok=True)
    text = (result.stdout or "").strip()
    if not text:
        return ""
    return f"===== СТРАНИЦА {page} =====\n{text}"


def _ocr_pdf(path: Path) -> str:
    if shutil.which("pdftoppm") is None or shutil.which("tesseract") is None:
        return ""
    total = _pdf_page_count(path)
    if total <= 0:
        return ""
    try:
        workers = int(os.getenv("OKN_OCR_WORKERS", "4"))
    except ValueError:
        workers = 4
    workers = max(1, min(workers, total))
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with ThreadPoolExecutor(max_workers=workers) as pool:
            pages = pool.map(
                lambda page: _ocr_page(path, page, folder),
                range(1, total + 1),
            )
            chunks = [page for page in pages if page]
    return "\n\n".join(chunks)


def _read_docx(path: Path) -> str:
    try:
        import docx
    except ImportError as exc:  # pragma: no cover - зависит от окружения
        raise DocumentReadError(
            "Для DOCX установите python-docx: pip install python-docx"
        ) from exc

    try:
        document = docx.Document(str(path))
    except Exception as exc:
        raise DocumentReadError(f"Не удалось открыть DOCX {path}: {exc}") from exc

    paragraphs = [paragraph.text.strip() for paragraph in document.paragraphs]
    text = "\n".join(paragraph for paragraph in paragraphs if paragraph)
    if not text:
        raise DocumentReadError(f"DOCX {path} не содержит текста")
    return text
