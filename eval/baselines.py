"""D4-2: бейзлайны из статьи → eval/results/baselines.csv.

  python -m eval.baselines   (после python -m eval.run_eval)

Пять предсказаний на каждый ответ, все в шкале 0–100:
- keywords   — доля понятий рубрики, чьи ключевые слова (леммы названия) есть в ответе;
- tfidf      — косинус TF-IDF (по леммам) ответа и эталона; IDF обучен на эталонах и
               лекциях вопросов, а не на ответах, — ответы остаются «тестом»;
- embeddings — только эмбеддинги: покрытие понятий C_emb (core.embeddings);
- llm        — только LLM: формула S с полнотой C_llm, без эмбеддингов;
- hybrid     — система целиком: S с гибридной полнотой (как в боте).

keywords, tfidf и embeddings — сырые доли и косинусы, их шкала не совпадает со шкалой
эксперта. Поэтому в D4-3 для MAE/RMSE каждое предсказание переводится в шкалу эксперта
линейно на кросс-валидации; корреляции Спирмена это не нужно.
Новых запросов к LLM нет: llm и hybrid берутся из eval/results/evaluations.jsonl.
"""
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from core.config import ROOT
from core.models import Evaluation, Question
from core.preprocess import lemmas
from core.questions import load_questions
from core.retrieval import chunk_material
from core.scoring import build_evaluation
from eval.generate import blind_id
from eval.run_eval import EVALUATIONS_JSONL, RESULTS_DIR, load_dataset

BASELINES_CSV = RESULTS_DIR / "baselines.csv"
METHODS = ("keywords", "tfidf", "embeddings", "llm", "hybrid")
FIELDS = ["answer_id", "label_id", "question_id", "kind", *METHODS]
KEYWORD_SHARE = 0.5  # понятие «названо», если в ответе есть хотя бы половина лемм названия


# --------------------------------------------------------------------------- keywords


def keywords_score(question: Question, answer: str) -> float:
    words = set(lemmas(answer))
    hits = 0
    for c in question.concepts:
        key = set(lemmas(c.name))
        if key and len(key & words) >= math.ceil(KEYWORD_SHARE * len(key)):
            hits += 1
    return round(100 * hits / len(question.concepts), 1)


# --------------------------------------------------------------------------- TF-IDF


class TfIdf:
    """TF-IDF по леммам без внешних библиотек: idf = ln((1+N)/(1+df)) + 1, L2-норма."""

    def __init__(self, documents: list[str]) -> None:
        df: Counter[str] = Counter()
        for doc in documents:
            df.update(set(lemmas(doc)))
        n = len(documents)
        self.idf = {w: math.log((1 + n) / (1 + k)) + 1 for w, k in df.items()}
        self.default_idf = math.log(1 + n) + 1  # слово, которого нет в корпусе

    def vector(self, text: str) -> dict[str, float]:
        tf = Counter(lemmas(text))
        vec = {w: k * self.idf.get(w, self.default_idf) for w, k in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {w: v / norm for w, v in vec.items()}

    def cosine(self, a: str, b: str) -> float:
        va, vb = self.vector(a), self.vector(b)
        return sum(v * vb.get(w, 0.0) for w, v in va.items())


def tfidf_corpus(questions: dict[str, Question]) -> list[str]:
    """Эталоны и фрагменты лекций — то, что известно до ответов студентов."""
    docs: list[str] = []
    for q in questions.values():
        docs.append(q.reference_answer)
        docs += chunk_material(q.material)
    return docs


# --------------------------------------------------------------------------- сборка


def load_evaluations(path: Path = EVALUATIONS_JSONL) -> dict[str, Evaluation]:
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        item = json.loads(line)
        result[item["answer_id"]] = Evaluation.model_validate(item["evaluation"])
    return result


def llm_only_score(question: Question, e: Evaluation) -> float:
    """Та же формула S, но полнота — только оценка модели."""
    return build_evaluation(question, e.answer, e.llm, c_emb=None).score


def embedding_score(question: Question, e: Evaluation) -> float:
    if e.c_emb is None:  # прогон был без эмбеддингов — посчитаем сейчас
        from core.embeddings import concept_coverage

        c_emb, _ = concept_coverage(question, e.answer)
        return round(100 * c_emb, 1)
    return round(100 * e.c_emb, 1)


def baseline_rows(
    items: list[dict[str, str]], evaluations: dict[str, Evaluation],
    questions: dict[str, Question],
) -> list[dict[str, object]]:
    tfidf = TfIdf(tfidf_corpus(questions))
    rows = []
    for item in items:
        e = evaluations.get(item["answer_id"])
        if e is None:  # ответ не оценён (ошибка или слишком короткий) — пропускаем
            continue
        q = questions[item["question_id"]]
        rows.append({
            "answer_id": item["answer_id"], "label_id": blind_id(item["answer_id"]),
            "question_id": q.id, "kind": item.get("kind", ""),
            "keywords": keywords_score(q, item["text"]),
            "tfidf": round(100 * tfidf.cosine(item["text"], q.reference_answer), 1),
            "embeddings": embedding_score(q, e),
            "llm": llm_only_score(q, e),
            "hybrid": e.score,
        })
    return rows


def write_rows(rows: list[dict[str, object]], path: Path = BASELINES_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def summary(rows: list[dict[str, object]]) -> str:
    """Средние по задуманному типу ответа — как ведёт себя каждый метод (не метрика)."""
    by_kind: dict[str, list[dict[str, object]]] = defaultdict(list)
    for r in rows:
        by_kind[str(r["kind"])].append(r)
    lines = [f"{'тип ответа':16}" + "".join(f"{m:>11}" for m in METHODS)]
    for kind, group in sorted(by_kind.items(),
                              key=lambda kv: -sum(float(r["hybrid"]) for r in kv[1])):
        means = [sum(float(r[m]) for r in group) / len(group) for m in METHODS]
        lines.append(f"{kind:16}" + "".join(f"{v:>11.1f}" for v in means))
    return "\n".join(lines)


def main() -> None:
    if not EVALUATIONS_JSONL.exists():
        raise SystemExit("Сначала прогон датасета: python -m eval.run_eval")
    rows = baseline_rows(load_dataset(), load_evaluations(), load_questions())
    write_rows(rows)
    print(summary(rows))
    print(f"\n{len(rows)} ответов → {BASELINES_CSV.relative_to(ROOT)}")


if __name__ == "__main__":
    main()
