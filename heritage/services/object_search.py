"""Поиск объектов по смыслу названия и адреса.

Считает векторы локальная модель multilingual-e5-large. Текст наружу не уходит.
Если модель или кэш недоступны, вызывающий код возвращается к поиску по строке.
"""

from __future__ import annotations

import logging
from pathlib import Path

from django.conf import settings
from django.db.models import Q

logger = logging.getLogger(__name__)

MIN_SCORE = 0.80


def cache_path() -> Path:
    return Path(settings.BASE_DIR) / ".cache" / "object_search.npz"


def passage(name: str, address: str) -> str:
    text = (name or "").strip()
    if address:
        text = f"{text}\n{address.strip()}"
    return text


def build_index(embedder, path: Path | None = None) -> int:
    """Посчитать векторы всех объектов и записать локальный кэш."""

    import numpy as np

    from heritage.models import HeritageObject

    rows = list(
        HeritageObject.objects.filter(
            obligations__isnull=False
        ).distinct().order_by("pk").values_list(
            "pk", "name", "address"
        )
    )
    target = path or cache_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        np.savez(target, ids=np.array([], dtype="U36"), vectors=np.zeros((0, 0), dtype=np.float32))
        return 0
    vectors = np.asarray(
        embedder.embed_documents([passage(name, address) for _, name, address in rows]),
        dtype=np.float32,
    )
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1
    vectors = vectors / norms
    ids = np.array([str(pk) for pk, _, _ in rows])
    np.savez(target, ids=ids, vectors=vectors)
    return len(rows)


def _load(path: Path):
    import numpy as np

    if not path.exists():
        return None
    payload = np.load(path, allow_pickle=False)
    ids = [str(item) for item in payload["ids"]]
    vectors = payload["vectors"]
    if len(ids) == 0 or vectors.ndim != 2 or vectors.shape[0] != len(ids):
        return None
    return ids, vectors


def rank_queryset(queryset, query: str, *, embedder=None, path: Path | None = None):
    """Упорядочить карточки по смыслу. None — модель или кэш недоступны."""

    text = (query or "").strip()
    if not text:
        return None
    target = path or cache_path()
    try:
        import numpy as np

        loaded = _load(target)
        if loaded is None:
            return None
        ids, vectors = loaded
        if embedder is None:
            from heritage.services.runtime import get_embedder

            embedder = get_embedder()
        query_vector = np.asarray(embedder.embed_query(text), dtype=np.float32)
        norm = float(np.linalg.norm(query_vector))
        if norm == 0:
            return None
        query_vector = query_vector / norm
        scores = vectors @ query_vector
        by_score = {pk: float(score) for pk, score in zip(ids, scores, strict=True)}
        literal = {
            str(pk)
            for pk in queryset.filter(
                Q(name__icontains=text)
                | Q(address__icontains=text)
                | Q(registration_number__icontains=text)
            ).values_list("pk", flat=True)
        }
        ranked: list[tuple[float, object]] = []
        for pk in queryset.values_list("pk", flat=True):
            key = str(pk)
            score = by_score.get(key, 0.0)
            if score >= MIN_SCORE or key in literal:
                ranked.append((score if key in by_score else 0.0, pk))
        ranked.sort(key=lambda item: (-item[0], str(item[1])))
        order = [pk for _, pk in ranked]
        found = {
            item.pk: item
            for item in queryset.filter(pk__in=order).prefetch_related("obligations")
        }
        return [found[pk] for pk in order if pk in found]
    except Exception:
        logger.exception("Локальный поиск объектов недоступен")
        return None
