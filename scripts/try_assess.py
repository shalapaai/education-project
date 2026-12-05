"""Прогон LLM-оценщика на заготовленных ответах (data/samples/answers.yaml).

Запуск: python scripts/try_assess.py [номер ответа ...]
Без аргументов — все ответы параллельно. Каждый ответ стоит один-два запроса к DeepSeek.
"""
import asyncio
import logging
import sys
import time

import yaml

from core.config import ROOT
from core.pipeline import evaluate
from core.questions import load_questions

SAMPLES = ROOT / "data" / "samples" / "answers.yaml"


async def one(n: int, sample: dict, questions: dict) -> str:
    q = questions[sample["question_id"]]
    t0 = time.perf_counter()
    e = await evaluate(q, sample["text"])
    a = e.llm
    dt = time.perf_counter() - t0
    c = a.criteria
    covered = [x.id for x in a.concepts if x.status == "covered"]
    partial = [x.id for x in a.concepts if x.status == "partial"]
    wrong = [x.id for x in a.concepts if x.status == "wrong"]
    reread = "".join(f"   перечитать про {h.concept_ids}: «{h.text[:150]}…»\n" for h in e.reread)
    return (
        f"#{n} {q.id} — {sample['kind']}  ({dt:.1f} с)\n"
        f"   ожидание: {sample['expect']}\n"
        f"   ИТОГ: S={e.score}  оценка {e.grade5}  «{e.verdict}»  M={e.penalty_m:.2f}"
        f"{'  ⚑ проверка: ' + '; '.join(e.review_reasons) if e.needs_review else ''}\n"
        f"   эмбеддинги: C_emb={e.c_emb}  C_llm={c.C:.2f} → C={e.criteria.C:.2f}  "
        f"раскрыто по близости: "
        f"{[m.concept_id for m in e.concept_matches if m.covered]}\n"
        f"   C={c.C:.2f} R={c.R:.2f} L={c.L:.2f} D={c.D:.2f} A={c.A:.2f}  "
        f"блум={a.bloom_level}  уверенность={a.confidence:.2f}\n"
        f"   понятия: covered={covered} partial={partial} wrong={wrong}\n"
        f"   заблуждения: {[m.id for m in a.misconceptions]}\n"
        f"   студенту: {a.feedback_student}\n"
        f"{reread}"
        f"   подсказка: {a.hint_question}\n"
        f"   преподавателю: {a.note_teacher}\n"
    )


async def main() -> None:
    samples = yaml.safe_load(SAMPLES.read_text(encoding="utf-8"))
    picked = [int(x) for x in sys.argv[1:]] or range(1, len(samples) + 1)
    questions = load_questions()
    t0 = time.perf_counter()
    results = await asyncio.gather(*(one(n, samples[n - 1], questions) for n in picked))
    print("\n".join(results))
    print(f"Всего: {time.perf_counter() - t0:.1f} с")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    asyncio.run(main())
