"""D3-4: сводка по вопросу — последняя попытка, рост, пробелы, заблуждения, матрица."""
from pathlib import Path

import pytest

from core.analytics import question_stats
from core.models import LLMAssessment
from core.questions import load_question
from core.scoring import build_evaluation
from core.visual import HEATMAP_MAX_ROWS, heatmap_png

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")


def ev(c: float, statuses: dict[str, str] | None = None, misconceptions=()):
    llm = LLMAssessment(
        concepts=[{"id": k, "status": v} for k, v in (statuses or {}).items()],
        criteria={"C": c, "R": c, "L": c, "D": c, "A": 0}, bloom_level="понимание",
        feedback_student="…", confidence=0.9,
        misconceptions=[{"id": m, "quote": "цитата", "explanation": "…"} for m in misconceptions],
    )
    return build_evaluation(QUESTION, "ответ", llm)


ALL_COVERED = {c.id: "covered" for c in QUESTION.concepts}


def test_empty() -> None:
    assert question_stats(QUESTION, {}) is None
    assert question_stats(QUESTION, {"a": []}) is None


def test_latest_attempt_and_growth() -> None:
    a1, a2 = ev(0.2, misconceptions=["always_o1"]), ev(0.8, ALL_COVERED)
    b1 = ev(0.4, ALL_COVERED | {"worst_case": "wrong", "rehash": "missing"},
            misconceptions=["always_o1", "new"])
    st = question_stats(QUESTION, {"aaaaaa11": [a1, a2], "bbbbbb22": [b1]})
    assert (st.students, st.attempts) == (2, 3)
    assert st.mean_first_score == pytest.approx((a1.score + b1.score) / 2)  # со штрафом M
    assert st.mean_last_score == pytest.approx((a2.score + b1.score) / 2)
    assert st.mean_last_score > st.mean_first_score
    assert st.mean_criteria["C"] == pytest.approx(0.6) and "A" not in st.mean_criteria
    # пробелы — только по последней попытке: у первого студента всё раскрыто
    assert [(g.concept_id, g.missing, g.wrong) for g in st.gaps][:2] == [
        ("worst_case", 0, 1), ("rehash", 1, 0)]
    assert all(g.total <= 1 for g in st.gaps)
    # заблуждение исправлено во второй попытке, но всё равно учтено; новое — с цитатой
    by_text = {m.text: m.students for m in st.misconceptions}
    assert by_text[QUESTION.misconception("always_o1").text] == 2
    assert by_text["новое: «цитата»"] == 1
    # в матрице лучший ответ сверху, подписи — короткий псевдоним
    assert [label for label, _ in st.matrix] == ["aaaaaa", "bbbbbb"]
    assert st.matrix[1][1]["worst_case"] == "wrong"


def test_same_student_counted_once_per_misconception() -> None:
    st = question_stats(QUESTION, {"a": [ev(0.2, misconceptions=["always_o1"]),
                                         ev(0.3, misconceptions=["always_o1"])]})
    assert [m.students for m in st.misconceptions] == [1]


def test_heatmap_png() -> None:
    st = question_stats(QUESTION, {f"s{i:05d}": [ev(i / 60, ALL_COVERED)] for i in range(50)})
    png = heatmap_png(QUESTION, st.matrix, "Карта")
    assert png.startswith(b"\x89PNG") and len(st.matrix) > HEATMAP_MAX_ROWS
