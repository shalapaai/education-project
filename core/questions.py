"""Загрузка вопросов из YAML-файлов (data/questions/*.yaml)."""
from pathlib import Path

import yaml
from pydantic import ValidationError

from core.config import ROOT
from core.models import Question

QUESTIONS_DIR = ROOT / "data" / "questions"


class QuestionFileError(ValueError):
    """Ошибка в файле вопроса — с именем файла, чтобы было понятно, что чинить."""


def load_question(path: Path) -> Question:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return Question.model_validate(data)
    except (yaml.YAMLError, ValidationError) as e:
        raise QuestionFileError(f"{path.name}: {e}") from e


def load_questions(directory: Path = QUESTIONS_DIR) -> dict[str, Question]:
    """Все вопросы каталога по id. Имя файла должно совпадать с id вопроса."""
    questions: dict[str, Question] = {}
    for path in sorted(directory.glob("*.yaml")):
        q = load_question(path)
        if q.id != path.stem:
            raise QuestionFileError(f"{path.name}: id «{q.id}» не совпадает с именем файла")
        questions[q.id] = q
    return questions
