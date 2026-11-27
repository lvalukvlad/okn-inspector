#!/usr/bin/env python3
"""Мини-оценка RAG: retrieval hit@k, наличие факта в ответе, no-answer.

Примеры:
    python scripts/eval_rag.py --retrieval-only
    python scripts/eval_rag.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from okn_core.config import PROJECT_ROOT, Settings  # noqa: E402
from okn_core.embeddings import FastEmbedder  # noqa: E402
from okn_core.errors import LLMError  # noqa: E402
from okn_core.llm import LLMClient  # noqa: E402
from okn_core.rag import RAGService  # noqa: E402
from okn_core.vector_store import ChromaVectorStore  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Оценка RAG на наборе вопросов")
    parser.add_argument(
        "--questions",
        default=str(PROJECT_ROOT / "examples" / "eval_questions.json"),
        help="JSON с вопросами",
    )
    parser.add_argument("--k", type=int, default=None, help="top-k для retrieval")
    parser.add_argument(
        "--retrieval-only",
        action="store_true",
        help="Не вызывать LLM, оценить только поиск",
    )
    args = parser.parse_args()

    settings = Settings.from_env()
    questions = json.loads(Path(args.questions).read_text(encoding="utf-8"))
    if not isinstance(questions, list) or not questions:
        print("Файл вопросов пуст или имеет неверный формат.", file=sys.stderr)
        return 1

    k = args.k or settings.rag_top_k
    try:
        embedder = FastEmbedder(
            model_name=settings.embedding_model,
            cache_dir=settings.embedding_cache_dir,
            query_prefix=settings.embedding_query_prefix,
            passage_prefix=settings.embedding_passage_prefix,
            batch_size=settings.embedding_batch_size,
        )
        store = ChromaVectorStore(
            path=settings.chroma_dir,
            collection_name=settings.chroma_collection,
            embedder=embedder,
        )
    except RuntimeError as exc:
        print(f"Ошибка RAG-контура: {exc}", file=sys.stderr)
        return 1
    if store.count() == 0:
        print("Коллекция пуста. Сначала запустите python manage.py index_docs.", file=sys.stderr)
        return 1

    rag: RAGService | None = None
    if not args.retrieval_only:
        try:
            rag = RAGService(LLMClient(settings))
        except LLMError as exc:
            print(f"Ошибка LLM: {exc}", file=sys.stderr)
            print("Для оценки без LLM используйте --retrieval-only.", file=sys.stderr)
            return 1

    retrieval_hits = 0
    answer_hits = 0
    no_answer_hits = 0
    no_answer_total = 0

    for index, item in enumerate(questions, start=1):
        question = str(item.get("question", "")).strip()
        if not question:
            continue
        expected_doc = item.get("expected_doc_id")
        expected_contains = [str(value).lower() for value in item.get("expected_contains", [])]
        expect_no_answer = bool(item.get("expect_no_answer", False))

        chunks = store.search(question, k=k)
        context = "\n".join(chunk.text for chunk in chunks).lower()
        retrieval_ok = True
        if expected_doc:
            retrieval_ok = expected_doc in {chunk.doc_id for chunk in chunks}
        if expected_contains:
            retrieval_ok = retrieval_ok and all(value in context for value in expected_contains)
        retrieval_hits += int(retrieval_ok)

        print(f"\n[{index}] {question}")
        print(f"  retrieval: {'OK' if retrieval_ok else 'FAIL'} (top-{k})")
        for chunk in chunks[:3]:
            page = f" p.{chunk.page}" if chunk.page is not None else ""
            print(f"    - {chunk.doc_id}{page}: {chunk.text[:90].replace(chr(10), ' ')}...")

        if rag is None:
            continue

        answer = rag.answer(question, chunks)
        answer_text = answer.answer.lower()
        if expect_no_answer:
            no_answer_total += 1
            ok = not answer.found
            no_answer_hits += int(ok)
            print(f"  no-answer: {'OK' if ok else 'FAIL'}")
        else:
            ok = (
                all(value in answer_text for value in expected_contains)
                if expected_contains
                else True
            )
            answer_hits += int(ok)
            print(f"  answer: {'OK' if ok else 'FAIL'}")
            print(f"    {answer.answer[:180]}")

    total = len(questions)
    print("\n=== ИТОГО ===")
    print(f"Вопросов: {total}")
    print(f"Retrieval hit@{k}: {retrieval_hits}/{total}")
    if rag is not None:
        answered_total = total - no_answer_total
        print(f"Answer contains expected: {answer_hits}/{answered_total}")
        if no_answer_total:
            print(f"No-answer correct: {no_answer_hits}/{no_answer_total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
