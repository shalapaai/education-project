"""D4-2: бейзлайны — ключевые слова, TF-IDF, только эмбеддинги, только LLM, гибрид."""
import json

import pytest
from test_bot import LLM_JSON, QUESTION

from core.models import LLMAssessment
from core.scoring import build_evaluation
from eval import baselines


def test_keywords_counts_named_concepts() -> None:
    assert baselines.keywords_score(QUESTION, "Про погоду и сад.") == 0
    some = baselines.keywords_score(QUESTION, "Хеш-функция даёт ячейку, бывают коллизии.")
    full = baselines.keywords_score(QUESTION, " ".join(c.name for c in QUESTION.concepts))
    assert 0 < some < full == 100


def test_tfidf_cosine() -> None:
    tfidf = baselines.TfIdf(baselines.tfidf_corpus({QUESTION.id: QUESTION}))
    ref = QUESTION.reference_answer
    assert tfidf.cosine(ref, ref) == pytest.approx(1.0)
    close = tfidf.cosine("Хеш-функция вычисляет индекс ячейки, коллизии дают O(n).", ref)
    far = tfidf.cosine("Сегодня солнечно, поливаю рассаду в теплице.", ref)
    assert close > far >= 0


def test_rows_from_saved_evaluations(tmp_path) -> None:
    llm = LLMAssessment.model_validate(LLM_JSON)
    answer = "Хеш-таблица всегда работает за O(1)."
    hybrid = build_evaluation(QUESTION, answer, llm, c_emb=0.9)
    path = tmp_path / "evaluations.jsonl"
    path.write_text(json.dumps({"answer_id": "a1", "evaluation": hybrid.model_dump(mode="json")},
                               ensure_ascii=False) + "\n", encoding="utf-8")
    items = [{"answer_id": "a1", "question_id": QUESTION.id, "kind": "full", "text": answer},
             {"answer_id": "a2", "question_id": QUESTION.id, "kind": "x", "text": "не оценён"}]
    rows = baselines.baseline_rows(items, baselines.load_evaluations(path),
                                   {QUESTION.id: QUESTION})
    assert len(rows) == 1  # неоценённый ответ пропущен
    row = rows[0]
    assert row["hybrid"] == hybrid.score and row["embeddings"] == 90.0
    assert row["llm"] == build_evaluation(QUESTION, answer, llm).score
    assert row["llm"] < row["hybrid"]  # высокий C_emb поднял гибрид
    assert set(baselines.METHODS) <= set(row)
    out = tmp_path / "baselines.csv"
    baselines.write_rows(rows, out)
    assert out.read_text(encoding="utf-8").startswith("answer_id,label_id,question_id,kind")
    assert "full" in baselines.summary(rows)
