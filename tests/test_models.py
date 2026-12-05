"""D1-1: схемы данных и загрузка вопросов."""
import copy
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from core.models import Evaluation, LLMAssessment, Question, Relation
from core.questions import QuestionFileError, load_question, load_questions

FIXTURES = Path(__file__).parent / "fixtures" / "questions"


@pytest.fixture
def raw() -> dict:
    return yaml.safe_load((FIXTURES / "hash_table.yaml").read_text(encoding="utf-8"))


@pytest.fixture
def question() -> Question:
    return load_question(FIXTURES / "hash_table.yaml")


@pytest.fixture
def llm_json() -> dict:
    return {
        "concepts": [
            {"id": "hash_fn", "status": "covered", "evidence": "хеш-функция считает индекс"},
            {"id": "collision", "status": "partial", "evidence": "иногда ключи совпадают"},
            {"id": "worst_case", "status": "wrong", "evidence": "всегда O(1)"},
        ],
        "relations": [{"index": 0, "status": "correct"}, {"index": 1, "status": "missing"}],
        "criteria": {"C": 0.5, "R": 0.4, "L": 0.7, "D": 0.3, "A": 0.0},
        "misconceptions": [
            {"id": "always_o1", "quote": "всегда O(1)", "explanation": "в худшем случае O(n)"}
        ],
        "bloom_level": "Понимание",
        "feedback_student": "Хорошее начало! Подумай, что происходит при коллизиях.",
        "hint_question": "Что будет, если все ключи попадут в одну ячейку?",
        "note_teacher": "Типичное заблуждение про O(1).",
        "confidence": 0.8,
        "лишнее_поле_от_модели": "игнорируется",
    }


# ----------------------------------------------------------------- вопрос


def test_example_question_loads(question: Question) -> None:
    assert question.id == "hash_table"
    assert question.bloom_target == "понимание"
    assert len(question.concepts) == 7
    assert question.relations[1] == Relation(
        source="collision", label="приводит к", target="worst_case"
    )
    assert question.misconception("always_o1").severity == 0.6
    assert question.weights.alpha == 0.30
    assert not question.requires_application


def test_load_questions_dir() -> None:
    assert list(load_questions(FIXTURES)) == ["hash_table"]


def test_weights_default_when_missing(raw: dict) -> None:
    del raw["weights"]
    assert Question.model_validate(raw).weights.zeta == 0.20


def test_application_level(raw: dict) -> None:
    raw["bloom_target"] = "применение"
    assert Question.model_validate(raw).requires_application


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["relations"].append(["hash_fn", "ломает", "нет_такого"]), "неизвестные понятия"),
        (lambda d: d["concepts"].append(dict(d["concepts"][0])), "повторяются id понятий"),
        (lambda d: d["misconceptions"].append(dict(d["misconceptions"][0])), "повторяются id заблуждений"),
        (lambda d: d["misconceptions"][0].update(id="new"), "зарезервирован"),
        (lambda d: d["misconceptions"][0].update(severity=1.5), "less than or equal"),
        (lambda d: d["relations"].append(["hash_fn", "bucket"]), "трёх элементов"),
        (lambda d: d.update(bloom_target="понять"), "bloom_target"),
        (lambda d: d["concepts"][0].update(id="Хеш"), "pattern"),
        (lambda d: d.update(questoin="опечатка в ключе"), "Extra inputs"),
        (lambda d: d.update(concepts=[]), "at least 1"),
    ],
)
def test_invalid_question(raw: dict, mutate, message: str) -> None:
    mutate(raw)
    with pytest.raises(ValidationError, match=message):
        Question.model_validate(raw)


def test_file_error_names_file(tmp_path: Path) -> None:
    bad = tmp_path / "broken.yaml"
    bad.write_text("id: broken\ntopic: [незакрытый", encoding="utf-8")
    with pytest.raises(QuestionFileError, match="broken.yaml"):
        load_question(bad)


def test_id_must_match_filename(tmp_path: Path, raw: dict) -> None:
    (tmp_path / "other_name.yaml").write_text(yaml.safe_dump(raw, allow_unicode=True), "utf-8")
    with pytest.raises(QuestionFileError, match="не совпадает с именем файла"):
        load_questions(tmp_path)


# ----------------------------------------------------------------- ответ LLM


def test_llm_assessment_valid(question: Question, llm_json: dict) -> None:
    a = LLMAssessment.model_validate(llm_json, context={"question": question})
    assert a.bloom_level == "понимание"  # регистр нормализован
    assert a.concept_status("collision") == "partial"
    assert a.concept_status("rehash") == "missing"  # модель промолчала → пропущено


def test_llm_new_misconception_allowed(question: Question, llm_json: dict) -> None:
    llm_json["misconceptions"].append({"id": "new", "quote": "хеш = шифр", "explanation": "нет"})
    LLMAssessment.model_validate(llm_json, context={"question": question})


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (lambda d: d["concepts"].append({"id": "magic", "status": "covered"}), "неизвестные id понятий"),
        (lambda d: d["relations"].append({"index": 9, "status": "correct"}), "нет связей"),
        (lambda d: d["misconceptions"][0].update(id="выдумка"), "неизвестные id заблуждений"),
        (lambda d: d["criteria"].update(C=1.2), "less than or equal"),
        (lambda d: d["concepts"][0].update(status="good"), "status"),
        (lambda d: d.pop("feedback_student"), "feedback_student"),
    ],
)
def test_llm_assessment_invalid(question: Question, llm_json: dict, mutate, message: str) -> None:
    data = copy.deepcopy(llm_json)
    mutate(data)
    with pytest.raises(ValidationError, match=message):
        LLMAssessment.model_validate(data, context={"question": question})


def test_llm_without_context_skips_cross_check(llm_json: dict) -> None:
    llm_json["concepts"].append({"id": "magic", "status": "covered"})
    LLMAssessment.model_validate(llm_json)  # без вопроса сверка не делается


# ----------------------------------------------------------------- итог


def test_evaluation_roundtrip(question: Question, llm_json: dict) -> None:
    a = LLMAssessment.model_validate(llm_json, context={"question": question})
    e = Evaluation(
        question_id=question.id, answer="…", llm=a, criteria=a.criteria,
        penalty_m=0.6, score=31.5, grade5=2, verdict="ошибочный",
        needs_review=True, review_reasons=["грубое заблуждение"],
    )
    assert Evaluation.model_validate_json(e.model_dump_json()) == e


# ----------------------------------------------------------------- реальные вопросы


def test_data_questions_valid() -> None:
    """Все вопросы в data/questions загружаются; ловит поломки при ручной правке YAML."""
    questions = load_questions()
    assert {"hash_table", "sorting", "stack_queue", "recursion", "login_lookup"} <= set(questions)
    for q in questions.values():
        assert 5 <= len(q.concepts) <= 7, q.id
        assert 3 <= len(q.relations) <= 4, q.id
        assert 2 <= len(q.misconceptions) <= 3, q.id


def test_llm_extra_keys_in_nested_objects_ignored() -> None:
    """D4-1: модель иногда добавляет «note» в понятие — это не повод для повтора."""
    data = {
        "concepts": [{"id": "hash_fn", "status": "covered", "note": ""}],
        "relations": [{"index": 0, "status": "correct", "why": "…"}],
        "criteria": {"C": 0.5, "R": 1, "L": 0.5, "D": 0.5, "A": 0, "M": 0.1},
        "misconceptions": [{"id": "new", "quote": "…", "explanation": "…", "severity": 1}],
        "bloom_level": "понимание", "feedback_student": "…", "confidence": 0.9,
    }
    a = LLMAssessment.model_validate(data)
    assert a.concepts[0].status == "covered" and a.criteria.C == 0.5
