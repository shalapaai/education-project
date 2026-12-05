"""D2-6: формирующий цикл — конец цикла, «было → стало», сводка попытки."""
from pathlib import Path

from core.formative import MAX_ATTEMPTS, AttemptSummary, criteria_deltas, is_final
from core.models import Criteria, LLMAssessment
from core.questions import load_question
from core.scoring import build_evaluation

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")
APPLIED = QUESTION.model_copy(update={"bloom_target": "применение"})


def evaluation(c: float):
    llm = LLMAssessment(concepts=[], criteria={"C": c, "R": c, "L": c, "D": c, "A": 0},
                        bloom_level="понимание", feedback_student="…", confidence=0.9,
                        hint_question="Почему?")
    return build_evaluation(QUESTION, "ответ", llm)


def test_cycle_ends_on_full_answer_or_last_attempt() -> None:
    assert not is_final(1, evaluation(0.3))
    assert is_final(1, evaluation(1.0))  # полный ответ — сразу эталон
    assert is_final(MAX_ATTEMPTS, evaluation(0.3))


def test_deltas_only_for_scored_criteria() -> None:
    before = Criteria(C=0.2, R=0.5, L=0.5, D=0.1, A=0)
    after = Criteria(C=0.6, R=0.5, L=0.4, D=0.1, A=0.9)
    assert criteria_deltas(QUESTION, before, after) == {"C": 0.4, "R": 0, "L": -0.1, "D": 0}
    assert criteria_deltas(APPLIED, before, after)["A"] == 0.9


def test_summary_survives_fsm_roundtrip() -> None:
    e = evaluation(0.5)
    summary = AttemptSummary.of(e)
    restored = AttemptSummary.model_validate(summary.model_dump())
    assert restored == summary and restored.score == e.score
    assert restored.hint_question == "Почему?"
