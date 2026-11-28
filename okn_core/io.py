"""Чтение документов: txt/md/pdf/docx. Сканы PDF читает локальный Tesseract."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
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


def _ocr_pdf(path: Path) -> str:
    if shutil.which("pdftoppm") is None or shutil.which("tesseract") is None:
        return ""
    with tempfile.TemporaryDirectory() as tmp:
        prefix = str(Path(tmp) / "page")
        try:
            subprocess.run(
                ["pdftoppm", "-png", "-r", "150", str(path), prefix],
                check=True,
                capture_output=True,
                timeout=180,
            )
        except (subprocess.SubprocessError, OSError):
            return ""
        chunks: list[str] = []
        for index, image in enumerate(sorted(Path(tmp).glob("page*.png")), start=1):
            try:
                result = subprocess.run(
                    ["tesseract", str(image), "stdout", "-l", "rus+eng"],
                    check=True,
                    capture_output=True,
                    timeout=120,
                    text=True,
                    encoding="utf-8",
                )
            except (subprocess.SubprocessError, OSError):
                continue
            text = (result.stdout or "").strip()
            if text:
                chunks.append(f"===== СТРАНИЦА {index} =====\n{text}")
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
