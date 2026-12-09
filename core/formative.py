"""Формирующий цикл (D2-6): несколько попыток ответа на один вопрос.

После каждой попытки студент получает разбор, наводящий вопрос и что перечитать,
но не эталон. Со второй попытки показываем «было → стало» по критериям. Эталон
открывается, когда цикл закончен: ответ полный или попытки исчерпаны.

Здесь только логика без Telegram: бот хранит историю попыток (сейчас в FSM,
с D3-1 — в SQLite) и зовёт эти функции.
"""
from pydantic import BaseModel

from core.models import Criteria, Evaluation, Question, Verdict
from core.scoring import scored_criteria

MAX_ATTEMPTS = 5  # было 3; больше попыток — больше шансов дойти до понимания


class AttemptSummary(BaseModel):
    """Что нужно помнить о прошлой попытке, чтобы показать прогресс."""

    score: float
    grade5: int
    verdict: Verdict
    criteria: Criteria
    hint_question: str = ""

    @classmethod
    def of(cls, e: Evaluation) -> "AttemptSummary":
        return cls(score=e.score, grade5=e.grade5, verdict=e.verdict, criteria=e.criteria,
                   hint_question=e.llm.hint_question)


def is_final(attempt: int, e: Evaluation) -> bool:
    """Цикл закончен: ответ полный или это была последняя попытка."""
    return attempt >= MAX_ATTEMPTS or e.verdict == "полный"


def criteria_deltas(
    question: Question, previous: Criteria, current: Criteria
) -> dict[str, float]:
    """Изменение каждого учитываемого критерия: стало − было."""
    return {
        k: round(getattr(current, k) - getattr(previous, k), 2)
        for k in scored_criteria(question)
    }
