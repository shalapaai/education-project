"""D2-2: подбор порога косинусной близости для «понятие раскрыто».

Опора — статусы понятий от LLM на data/samples/answers.yaml: covered — положительный
пример, missing — отрицательный (partial и wrong не используются: там понятие
упомянуто, но раскрыто плохо). Это начальная настройка, а не экспертная разметка:
порог уточняется на размеченном датасете в D4.

Запуск: python scripts/tune_threshold.py
Ответы LLM кешируются в eval/cache/llm/ — повторный запуск не тратит токены.
"""
import asyncio
import hashlib

import numpy as np
import yaml

from core.config import ROOT, get_settings
from core.embeddings import concept_coverage
from core.llm import SYSTEM_PROMPT, assess
from core.models import LLMAssessment, Question
from core.questions import load_questions

SAMPLES = ROOT / "data" / "samples" / "answers.yaml"
CACHE = ROOT / "eval" / "cache" / "llm"


async def cached_assess(q: Question, answer: str) -> LLMAssessment:
    """Кеш по вопросу, ответу, модели и промпту: изменится промпт — кеш не подхватится."""
    raw = f"{q.model_dump_json()}\0{answer}\0{get_settings().deepseek_model}\0{SYSTEM_PROMPT}"
    key = hashlib.sha256(raw.encode()).hexdigest()[:24]
    path = CACHE / f"{q.id}-{key}.json"
    if path.exists():
        return LLMAssessment.model_validate_json(path.read_text(encoding="utf-8"))
    result = await assess(q, answer)
    CACHE.mkdir(parents=True, exist_ok=True)
    path.write_text(result.model_dump_json(indent=1), encoding="utf-8")
    return result


async def main() -> None:
    samples = yaml.safe_load(SAMPLES.read_text(encoding="utf-8"))
    questions = load_questions()
    llm = await asyncio.gather(
        *(cached_assess(questions[s["question_id"]], s["text"]) for s in samples)
    )

    pos, neg, rows = [], [], []
    for s, a in zip(samples, llm, strict=True):
        q = questions[s["question_id"]]
        _, matches = concept_coverage(q, s["text"], threshold=1.0)
        for m in matches:
            status = a.concept_status(m.concept_id)
            rows.append((s["kind"], m.concept_id, status, m.similarity))
            if status == "covered":
                pos.append(m.similarity)
            elif status == "missing":
                neg.append(m.similarity)

    print(f"{'ответ':28} {'понятие':14} {'LLM':8} близость")
    for kind, cid, status, sim in rows:
        print(f"{kind[:28]:28} {cid:14} {status:8} {sim:.3f}")

    pos, neg = np.array(pos), np.array(neg)
    print(f"\ncovered: n={len(pos)}, min={pos.min():.3f}, среднее={pos.mean():.3f}")
    print(f"missing: n={len(neg)}, max={neg.max():.3f}, среднее={neg.mean():.3f}")

    best = None
    for t in np.arange(0.40, 0.951, 0.005):  # широкая сетка: у разных моделей разный масштаб
        tp, fn = (pos >= t).sum(), (pos < t).sum()
        fp, tn = (neg >= t).sum(), (neg < t).sum()
        acc = (tp + tn) / (len(pos) + len(neg))
        f1 = 2 * tp / (2 * tp + fp + fn) if tp else 0.0
        if best is None or (f1, acc) > best[1:]:  # по F1: пропущенных понятий намного больше
            best = (round(float(t), 3), f1, acc)
    t, f1, acc = best
    print(f"\nЛучший порог: {t} — точность {acc:.2%}, F1 {f1:.2f}")


if __name__ == "__main__":
    asyncio.run(main())
