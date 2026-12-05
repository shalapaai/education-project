"""D2-5: радар-профиль и граф понятий в PNG."""
from pathlib import Path

from core.models import Criteria, LLMAssessment
from core.questions import load_question
from core.scoring import build_evaluation, scored_criteria
from core.visual import (
    concept_graph_png,
    radar_png,
    relation_status,
    render_images,
)

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")
APPLIED = QUESTION.model_copy(update={"bloom_target": "применение"})
PNG = b"\x89PNG\r\n\x1a\n"

LLM = LLMAssessment(
    concepts=[{"id": "hash_fn", "status": "covered"}, {"id": "collision", "status": "partial"},
              {"id": "worst_case", "status": "wrong"}],
    relations=[{"index": 0, "status": "correct"}, {"index": 1, "status": "wrong"}],
    criteria={"C": 0.4, "R": 0.3, "L": 0.5, "D": 0.2, "A": 0},
    bloom_level="понимание", feedback_student="…", confidence=0.8,
)


def test_application_axis_only_when_required() -> None:
    assert scored_criteria(QUESTION) == ["C", "R", "L", "D"]
    assert scored_criteria(APPLIED) == ["C", "R", "L", "D", "A"]


def test_radar_is_png() -> None:
    c = Criteria(C=0.8, R=1, L=0.6, D=0.4, A=0.5)
    assert radar_png(QUESTION, c).startswith(PNG)
    with_previous = radar_png(APPLIED, c, previous=Criteria(C=0.2, R=0.5, L=0.3, D=0.1, A=0))
    assert with_previous.startswith(PNG)


def test_relation_status_defaults_to_missing() -> None:
    assert relation_status(LLM, 0) == "correct"
    assert relation_status(LLM, 1) == "wrong"
    assert relation_status(LLM, 2) == "missing"  # модель промолчала


def test_graph_is_png_for_all_statuses() -> None:
    assert concept_graph_png(QUESTION, LLM, title="Карта понятий").startswith(PNG)


def test_render_images_pair() -> None:
    images = render_images(QUESTION, build_evaluation(QUESTION, "ответ", LLM))
    assert len(images) == 2 and all(i.startswith(PNG) and len(i) > 10_000 for i in images)
