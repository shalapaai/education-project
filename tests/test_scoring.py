"""D1-4, D2-4: интегральная оценка, гибридная полнота, вердикт, шкала, флаг проверки."""
import asyncio
import json
from pathlib import Path

import pytest
from conftest import FakeClient

from core.models import ConceptAssessment, ConceptMatch, Criteria, LLMAssessment
from core.pipeline import evaluate
from core.questions import load_question
from core.scoring import (
    build_evaluation,
    embedding_coverage,
    grade5,
    hybrid_completeness,
    integral_score,
    verdict,
)

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")
# Тот же вопрос, но на уровне «применение» — критерий A учитывается
APPLIED = QUESTION.model_copy(update={"bloom_target": "применение"})


def crit(C=0.0, R=0.0, L=0.0, D=0.0, A=0.0) -> Criteria:
    return Criteria(C=C, R=R, L=L, D=D, A=A)


def llm(criteria: Criteria, misconceptions=(), confidence=0.9) -> LLMAssessment:
    return LLMAssessment(
        concepts=[], criteria=criteria, bloom_level="понимание",
        feedback_student="…", confidence=confidence,
        misconceptions=[{"id": i, "quote": "…", "explanation": "…"} for i in misconceptions],
    )


# ----------------------------------------------------------------- формула


def test_perfect_and_zero() -> None:
    assert integral_score(QUESTION, crit(1, 1, 1, 1, 0), 0) == 100.0
    assert integral_score(APPLIED, crit(1, 1, 1, 1, 1), 0) == 100.0
    assert integral_score(QUESTION, crit(), 0) == 0.0


def test_application_ignored_when_not_required() -> None:
    # A не влияет на вопрос уровня «понимание»...
    assert integral_score(QUESTION, crit(1, 1, 1, 1, 0), 0) == integral_score(
        QUESTION, crit(1, 1, 1, 1, 1), 0
    )
    # ...и снижает оценку вопроса уровня «применение»: (1 − 0.15) / 1.0
    assert integral_score(APPLIED, crit(1, 1, 1, 1, 0), 0) == 85.0


def test_weighted_sum_by_hand() -> None:
    # (0.30·0.8 + 0.25·1 + 0.15·0.9 + 0.15·0.75) / 0.85 = 0.8676…
    assert integral_score(QUESTION, crit(0.8, 1, 0.9, 0.75), 0) == 86.8


def test_penalty_and_clipping() -> None:
    # 1.0 − 0.20·0.6 = 0.88
    assert integral_score(QUESTION, crit(1, 1, 1, 1), 0.6) == 88.0
    assert integral_score(QUESTION, crit(0.1, 0, 0, 0), 1.0) == 0.0  # не уходит в минус


def test_custom_weights() -> None:
    only_c = QUESTION.model_copy(
        update={"weights": QUESTION.weights.model_copy(
            update={"beta": 0, "gamma": 0, "delta": 0, "epsilon": 0, "zeta": 0})}
    )
    assert integral_score(only_c, crit(C=0.5, R=1), 0) == 50.0


def test_zero_weights_rejected() -> None:
    zero = QUESTION.model_copy(update={"weights": QUESTION.weights.model_copy(
        update={"alpha": 0, "beta": 0, "gamma": 0, "delta": 0})})
    with pytest.raises(ValueError, match="сумма"):
        integral_score(zero, crit(1, 1, 1, 1), 0)


# ----------------------------------------------------------------- шкалы


@pytest.mark.parametrize(
    ("s", "g", "v"),
    [(100, 5, "полный"), (85, 5, "полный"), (84.9, 4, "полный"), (75, 4, "полный"),
     (74.9, 4, "частичный"), (70, 4, "частичный"), (69.9, 3, "частичный"),
     (40, 3, "частичный"), (39.9, 2, "ошибочный"), (10, 2, "ошибочный"), (9.9, 1, "ошибочный"),
     (0, 1, "ошибочный")],
)
def test_grade_and_verdict(s: float, g: int, v: str) -> None:
    assert grade5(s) == g and verdict(s) == v


# ----------------------------------------------------------------- итог


def test_clean_good_answer() -> None:
    e = build_evaluation(QUESTION, "ответ", llm(crit(0.9, 1, 0.9, 0.9)))
    assert e.verdict == "полный" and e.grade5 == 5 and not e.needs_review
    assert e.penalty_m == 0


def test_severe_misconception_caps_verdict() -> None:
    # S = 100 − 0.20·0.6·100 = 88 → был бы «полный» и 5
    e = build_evaluation(QUESTION, "ответ", llm(crit(1, 1, 1, 1), ["always_o1"]))
    assert e.score == 88.0
    assert e.verdict == "частичный" and e.grade5 == 4
    assert e.needs_review and "грубое заблуждение" in e.review_reasons


def test_mild_misconception_no_cap() -> None:
    e = build_evaluation(QUESTION, "ответ", llm(crit(1, 1, 1, 1), ["sorted"]))  # severity 0.4
    assert e.penalty_m == 0.4 and e.verdict == "полный" and not e.needs_review


def test_new_misconception_flagged() -> None:
    e = build_evaluation(QUESTION, "ответ", llm(crit(1, 1, 1, 1), ["new"]))
    assert e.penalty_m == 0.3
    assert any("не из базы" in r for r in e.review_reasons)


def test_penalty_capped_at_one() -> None:
    e = build_evaluation(
        QUESTION, "ответ", llm(crit(1, 1, 1, 1), ["always_o1", "no_collisions", "sorted"])
    )
    assert e.penalty_m == 1.0


def test_low_confidence_flagged() -> None:
    e = build_evaluation(QUESTION, "ответ", llm(crit(0.5, 0.5, 0.5, 0.5), confidence=0.4))
    assert e.needs_review and "не уверена" in e.review_reasons[0]


def test_pipeline_end_to_end() -> None:
    raw = {
        "concepts": [{"id": "hash_fn", "status": "covered"}],
        "criteria": {"C": 0.8, "R": 1, "L": 0.9, "D": 0.75, "A": 0},
        "bloom_level": "понимание", "feedback_student": "Молодец.", "confidence": 0.85,
    }
    e = asyncio.run(evaluate(
        QUESTION, "Хеш-функция считает индекс.", FakeClient(json.dumps(raw)), use_embeddings=False
    ))
    assert (e.score, e.grade5, e.verdict) == (86.8, 5, "полный")


# ----------------------------------------------------------------- гибрид (D2-4)


def matches(**covered: bool) -> list[ConceptMatch]:
    return [ConceptMatch(concept_id=k, similarity=0.7 if v else 0.3, evidence="…", covered=v)
            for k, v in covered.items()]


def test_hybrid_completeness() -> None:
    assert hybrid_completeness(0.4, None) == 0.4  # без эмбеддингов — только модель
    assert hybrid_completeness(0.4, 0.8) == pytest.approx(0.6)


def test_hybrid_c_goes_into_score() -> None:
    e = build_evaluation(QUESTION, "ответ", llm(crit(0.8, 1, 0.9, 0.75)), c_emb=0.6)
    assert e.criteria.C == pytest.approx(0.7) and e.llm.criteria.C == 0.8
    assert e.score == integral_score(QUESTION, crit(0.7, 1, 0.9, 0.75), 0)
    assert not e.needs_review  # расхождение 0.2 — в пределах нормы


def test_divergence_flagged() -> None:
    # «вода» с ключевыми словами: близко по смыслу, но модель видит, что ничего не объяснено
    e = build_evaluation(QUESTION, "ответ", llm(crit(0.15, 0.5, 0.3, 0.1)), c_emb=0.57)
    assert e.needs_review and any("расходятся" in r for r in e.review_reasons)
    e = build_evaluation(QUESTION, "ответ", llm(crit(0.7, 1, 1, 1)), c_emb=0.3)
    assert e.needs_review  # в обратную сторону тоже


def test_wrong_concepts_not_credited_by_embeddings() -> None:
    a = llm(crit(0.5, 0.5, 0.5, 0.5)).model_copy(update={"concepts": [
        ConceptAssessment(id="worst_case", status="wrong"),
        ConceptAssessment(id="hash_fn", status="covered"),
    ]})
    ms = matches(worst_case=True, hash_fn=True, bucket=False, collision=False)
    assert embedding_coverage(a, 0.5, ms) == 0.25  # worst_case близко, но неверно
    e = build_evaluation(QUESTION, "ответ", a, c_emb=0.5, concept_matches=ms)
    assert e.c_emb == 0.25 and e.criteria.C == pytest.approx(0.375)
