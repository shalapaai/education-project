"""D4-1: прогон датасета через систему → eval/results/results.csv.

  python -m eval.run_eval                 # синтетика + ответы студентов (если есть)
  python -m eval.run_eval --no-embeddings # без эмбеддингов (только LLM)
  python -m eval.run_eval --limit 5       # первые N ответов — проверить, что всё работает

Ответы проходят тот же core.pipeline.evaluate(), что и в боте. Запросы к LLM кешируются
(eval/llm_cache.py): повторный прогон бесплатен, меняются только локальные части
(эмбеддинги, формула S). Лекции из базы бота не подмешиваются — прогон зависит только
от YAML вопросов и датасета.

Результаты (eval/results/, в .gitignore — там оценки ответов студентов):
- results.csv — по строке на ответ: оценка системы, критерии, понятия, заблуждения;
  label_id связывает строку с таблицей разметки (eval/generate.py labeling);
- evaluations.jsonl — Evaluation целиком, для бейзлайнов и разбора ошибок (D4-2, D4-3).
"""
import argparse
import asyncio
import csv
import json
import logging
import time
from collections import defaultdict
from pathlib import Path

from core.config import ROOT
from core.llm import AnswerError, LLMError
from core.models import Evaluation, Question
from core.pipeline import evaluate
from core.questions import load_questions
from eval.generate import ANSWERS_CSV, STUDENTS_CSV, blind_id, read_csv
from eval.llm_cache import CachingClient

log = logging.getLogger(__name__)

RESULTS_DIR = ROOT / "eval" / "results"
RESULTS_CSV = RESULTS_DIR / "results.csv"
EVALUATIONS_JSONL = RESULTS_DIR / "evaluations.jsonl"
PARALLEL = 5  # одновременных запросов к DeepSeek

RESULT_FIELDS = [
    "answer_id", "label_id", "question_id", "source", "kind", "status",
    "score", "grade5", "verdict", "needs_review", "review_reasons",
    "C", "R", "L", "D", "A", "C_llm", "C_emb", "penalty_m", "confidence", "bloom_level",
    "misconceptions", "covered", "partial", "missing", "wrong",
]


def load_dataset() -> list[dict[str, str]]:
    """Синтетика и ответы студентов в одном формате."""
    rows = read_csv(ANSWERS_CSV)
    rows += [{**r, "source": "student", "kind": "student"} for r in read_csv(STUDENTS_CSV)]
    return rows


def result_row(item: dict[str, str], q: Question, e: Evaluation) -> dict[str, object]:
    def concepts(status: str) -> str:
        return ";".join(c.id for c in q.concepts if e.llm.concept_status(c.id) == status)

    c = e.criteria
    return {
        "answer_id": item["answer_id"], "label_id": blind_id(item["answer_id"]),
        "question_id": q.id, "source": item.get("source", ""), "kind": item.get("kind", ""),
        "status": "ok", "score": e.score, "grade5": e.grade5, "verdict": e.verdict,
        "needs_review": int(e.needs_review), "review_reasons": "; ".join(e.review_reasons),
        "C": round(c.C, 4), "R": c.R, "L": c.L, "D": c.D, "A": c.A,
        "C_llm": e.llm.criteria.C, "C_emb": "" if e.c_emb is None else e.c_emb,
        "penalty_m": e.penalty_m, "confidence": e.llm.confidence,
        "bloom_level": e.llm.bloom_level,
        "misconceptions": ";".join(m.id for m in e.llm.misconceptions),
        "covered": concepts("covered"), "partial": concepts("partial"),
        "missing": concepts("missing"), "wrong": concepts("wrong"),
    }


async def run(
    items: list[dict[str, str]], questions: dict[str, Question], client: CachingClient,
    use_embeddings: bool = True,
) -> list[tuple[dict[str, object], Evaluation | None]]:
    semaphore = asyncio.Semaphore(PARALLEL)

    async def one(item: dict[str, str]) -> tuple[dict[str, object], Evaluation | None]:
        q = questions[item["question_id"]]
        base = {"answer_id": item["answer_id"], "label_id": blind_id(item["answer_id"]),
                "question_id": q.id, "source": item.get("source", ""),
                "kind": item.get("kind", "")}
        async with semaphore:
            try:
                e = await evaluate(q, item["text"], client=client,
                                   use_embeddings=use_embeddings)
            except AnswerError as err:  # слишком короткий/длинный — так и записываем
                return {**base, "status": f"answer_error: {err}"}, None
            except LLMError as err:
                log.warning("%s: %s", item["answer_id"], err)
                return {**base, "status": "llm_error"}, None
        return result_row(item, q, e), e

    return await asyncio.gather(*(one(i) for i in items))


def write_results(results: list[tuple[dict[str, object], Evaluation | None]],
                  csv_path: Path = RESULTS_CSV, jsonl_path: Path = EVALUATIONS_JSONL) -> None:
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=RESULT_FIELDS)
        writer.writeheader()
        writer.writerows(row for row, _ in results)
    with jsonl_path.open("w", encoding="utf-8") as f:
        for row, e in results:
            if e is not None:
                f.write(json.dumps({"answer_id": row["answer_id"],
                                    "evaluation": e.model_dump(mode="json")},
                                   ensure_ascii=False) + "\n")


def summary(results: list[tuple[dict[str, object], Evaluation | None]]) -> str:
    """Средний балл по типу ответа — быстрая проверка здравого смысла (не метрика!)."""
    by_kind: dict[str, list[dict[str, object]]] = defaultdict(list)
    for row, e in results:
        if e is not None:
            by_kind[str(row["kind"])].append(row)
    lines = [f"{'тип ответа':16} {'n':>3} {'S ср.':>6} {'оценка':>7} {'флаг':>5}"]
    for kind, rows in sorted(by_kind.items(), key=lambda kv: -sum(
            float(r["score"]) for r in kv[1]) / len(kv[1])):
        n = len(rows)
        lines.append(f"{kind:16} {n:>3} {sum(float(r['score']) for r in rows) / n:>6.1f} "
                     f"{sum(int(r['grade5']) for r in rows) / n:>7.2f} "
                     f"{sum(int(r['needs_review']) for r in rows):>5}")
    errors = [row for row, e in results if e is None]
    if errors:
        lines.append(f"ошибок: {len(errors)} — {[r['answer_id'] for r in errors]}")
    return "\n".join(lines)


async def main() -> None:
    parser = argparse.ArgumentParser(description="Прогон датасета через систему (D4-1)")
    parser.add_argument("--no-embeddings", action="store_true")
    parser.add_argument("--limit", type=int, default=0)
    args = parser.parse_args()

    questions = load_questions()
    items = load_dataset()
    if unknown := {i["question_id"] for i in items} - set(questions):
        raise SystemExit(f"В датасете неизвестные question_id: {sorted(unknown)}")
    if args.limit:
        items = items[: args.limit]
    client = CachingClient()
    t0 = time.perf_counter()
    results = await run(items, questions, client, use_embeddings=not args.no_embeddings)
    write_results(results)
    print(summary(results))
    print(f"\n{len(results)} ответов за {time.perf_counter() - t0:.0f} с; запросов к LLM: "
          f"{client.misses} новых, {client.hits} из кеша → {RESULTS_CSV.relative_to(ROOT)}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
