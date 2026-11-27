"""Чанкинг юридических документов по страницам, разделам и пунктам.

Фиксированные чанки по 500 токенов режут пункт обязательства посередине.
Здесь границы по возможности совпадают с пунктами `1.`, `2.`, а метаданные
сохраняют страницу и раздел, чтобы RAG мог ссылаться на источник.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

PAGE_MARKER_RE = re.compile(r"^=====\s*СТРАНИЦА\s+(\d+)\s*=====\s*$", re.MULTILINE)
NUMBERED_CLAUSE_RE = re.compile(r"(?m)(?=^\s*\d+[\.\)]\s+)")
NUMBERED_START_RE = re.compile(r"^\s*\d+[\.\)]\s+")
SECTION_RE = re.compile(r"^(?:Раздел|Глава|Статья|Часть)\s+\d+", re.IGNORECASE)

SECTION_KEYWORDS = (
    "требован",
    "срок",
    "график",
    "ответственност",
    "общие положен",
    "предмет",
    "охрана",
    "реставрац",
    "консервац",
    "приспособлен",
    "техническ",
)


@dataclass(frozen=True)
class DocumentPage:
    number: int | None
    text: str


@dataclass(frozen=True)
class Chunk:
    doc_id: str
    text: str
    page: int | None = None
    section: str | None = None
    chunk_index: int = 0
    source_path: str | None = None

    @property
    def id(self) -> str:
        return f"{self.doc_id}:{self.chunk_index}"

    def to_metadata(self) -> dict[str, Any]:
        """Metadata для Chroma: только примитивы, без None."""
        metadata: dict[str, Any] = {
            "doc_id": self.doc_id,
            "chunk_index": self.chunk_index,
        }
        if self.page is not None:
            metadata["page"] = self.page
        if self.section:
            metadata["section"] = self.section
        if self.source_path:
            metadata["source_path"] = self.source_path
        return metadata


def split_pages(text: str) -> list[DocumentPage]:
    """Разобрать текст с маркерами `===== СТРАНИЦА N =====`."""

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    matches = list(PAGE_MARKER_RE.finditer(text))
    if not matches:
        return [DocumentPage(number=None, text=text)]

    pages: list[DocumentPage] = []
    prefix = text[: matches[0].start()].strip()
    if prefix:
        pages.append(DocumentPage(number=None, text=prefix))

    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        page_text = text[start:end].strip()
        if page_text:
            pages.append(DocumentPage(number=int(match.group(1)), text=page_text))
    return pages


def chunk_document(
    doc_id: str,
    text: str,
    *,
    max_chars: int = 1000,
    overlap: int = 150,
    source_path: str | None = None,
) -> list[Chunk]:
    """Разбить документ на чанки, не разрывая пункты без необходимости."""

    if not doc_id or not doc_id.strip():
        raise ValueError("doc_id не может быть пустым")
    if max_chars < 200:
        raise ValueError("max_chars должен быть не меньше 200")
    if overlap < 0 or overlap >= max_chars // 2:
        raise ValueError("overlap должен быть в диапазоне [0, max_chars/2)")

    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []

    chunks: list[Chunk] = []
    current_section: str | None = None

    for page in split_pages(text):
        block_iterator = _iter_blocks(page.text, current_section)
        buffer: list[str] = []
        buffer_section: str | None = None
        buffer_chars = 0
        last_section: str | None = current_section
        captured_page = page.number

        def flush(page_number: int | None = captured_page) -> None:
            nonlocal buffer, buffer_section, buffer_chars
            if not buffer:
                return
            body = "\n\n".join(buffer).strip()
            if body:
                chunks.append(
                    Chunk(
                        doc_id=doc_id,
                        text=body,
                        page=page_number,
                        section=buffer_section,
                        chunk_index=len(chunks),
                        source_path=source_path,
                    )
                )
            buffer = []
            buffer_section = None
            buffer_chars = 0

        for section, part in block_iterator:
            last_section = section
            # Каждый пронумерованный пункт — самостоятельная единица поиска.
            if buffer and NUMBERED_START_RE.match(part):
                flush()
            if len(part) > max_chars:
                flush()
                for sub_part in _split_long_text(part, max_chars=max_chars, overlap=overlap):
                    chunks.append(
                        Chunk(
                            doc_id=doc_id,
                            text=sub_part,
                            page=captured_page,
                            section=section,
                            chunk_index=len(chunks),
                            source_path=source_path,
                        )
                    )
                continue

            if buffer and (section != buffer_section or buffer_chars + len(part) + 2 > max_chars):
                flush()

            if not buffer:
                buffer_section = section
            buffer.append(part)
            buffer_chars += len(part) + 2

        flush()
        current_section = last_section

    return chunks


def _iter_blocks(text: str, initial_section: str | None) -> Iterator[tuple[str | None, str]]:
    """Идти по странице, обновляя раздел и отделяя пункты друг от друга."""

    section = initial_section
    paragraphs = re.split(r"\n\s*\n", text)

    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        lines = [line.strip() for line in paragraph.splitlines() if line.strip()]
        if not lines:
            continue

        if len(lines) == 1 and _is_heading(lines[0]):
            section = lines[0]
            continue

        if _is_heading(lines[0]) and len(lines) > 1:
            section = lines[0]
            paragraph = "\n".join(lines[1:]).strip()
            if not paragraph:
                continue

        parts = [part.strip() for part in NUMBERED_CLAUSE_RE.split(paragraph) if part.strip()]
        if not parts:
            parts = [paragraph]

        for part in parts:
            yield section, part


def _is_heading(line: str) -> bool:
    text = line.strip()
    if not text or len(text) > 120:
        return False
    if NUMBERED_START_RE.match(text):
        return False
    if text.endswith((".", ";", "!", "?")):
        return False
    if SECTION_RE.match(text):
        return True

    letters = [char for char in text if char.isalpha()]
    if not letters:
        return False
    upper_ratio = sum(1 for char in letters if char.isupper()) / len(letters)
    if upper_ratio >= 0.8 and len(letters) >= 3:
        return True

    lowered = text.lower()
    return len(text.split()) <= 8 and any(keyword in lowered for keyword in SECTION_KEYWORDS)


def _split_long_text(text: str, *, max_chars: int, overlap: int) -> list[str]:
    """Разбить длинный пункт по предложениям, с перекрытием."""

    text = text.strip()
    if len(text) <= max_chars:
        return [text]

    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    if len(sentences) <= 1:
        return _hard_split(text, max_chars=max_chars, overlap=overlap)

    chunks: list[str] = []
    current = ""

    for sentence in sentences:
        if len(sentence) > max_chars:
            if current:
                chunks.append(current.strip())
                current = ""
            chunks.extend(_hard_split(sentence, max_chars=max_chars, overlap=overlap))
            continue

        candidate = f"{current} {sentence}".strip() if current else sentence
        if len(candidate) <= max_chars:
            current = candidate
            continue

        if current:
            chunks.append(current.strip())
            tail = _tail(current, overlap) if overlap else ""
            next_part = f"{tail} {sentence}".strip() if tail else sentence
            current = next_part if len(next_part) <= max_chars else sentence
        else:
            current = sentence

    if current:
        chunks.append(current.strip())
    return chunks


def _hard_split(text: str, *, max_chars: int, overlap: int) -> list[str]:
    step = max(1, max_chars - overlap)
    result: list[str] = []
    for start in range(0, len(text), step):
        piece = text[start : start + max_chars].strip()
        if piece:
            result.append(piece)
        if start + max_chars >= len(text):
            break
    return result


def _tail(text: str, limit: int) -> str:
    if limit <= 0 or len(text) <= limit:
        return text
    tail = text[-limit:]
    space = tail.find(" ")
    if space != -1:
        tail = tail[space + 1 :]
    return tail.strip()
