"""Сводка для преподавателя по вопросу (D3-4).

На вход — история попыток каждого студента (список Evaluation по порядку), на выход —
средние критерии, рост балла от первой попытки к последней, частые пробелы и
заблуждения, матрица «студент × понятие». Хранилище и Telegram здесь не нужны.

Что берём:
- текущее понимание (критерии, понятия, тепловая карта) — по ПОСЛЕДНЕЙ попытке
  студента: формирующий цикл для того и нужен, чтобы ответ улучшался;
- заблуждения — по ВСЕМ попыткам: преподавателю важно, что вообще встречалось, даже
  если студент потом исправился.
"""
from collections import Counter
from dataclasses import dataclass, field

from core.models import NEW_MISCONCEPTION, ConceptStatus, Evaluation, Question
from core.scoring import scored_criteria


@dataclass
class ConceptGap:
    concept_id: str
    name: str
    missing: int = 0
    partial: int = 0
    wrong: int = 0

    @property
    def total(self) -> int:
        return self.missing + self.partial + self.wrong


@dataclass
class MisconceptionCount:
    text: str
    students: int


@dataclass
class QuestionStats:
    question_id: str
    students: int
    attempts: int
    mean_first_score: float
    mean_last_score: float
    mean_criteria: dict[str, float]
    gaps: list[ConceptGap]  # от самых частых
    misconceptions: list[MisconceptionCount]  # от самых частых
    # (подпись студента, статус каждого понятия) — по последней попытке
    matrix: list[tuple[str, dict[str, ConceptStatus]]] = field(default_factory=list)


def _mean(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def question_stats(
    question: Question, histories: dict[str, list[Evaluation]]
) -> QuestionStats | None:
    """histories: псевдоним студента → его попытки по порядку. None — ответов нет."""
    histories = {k: v for k, v in histories.items() if v}
    if not histories:
        return None
    last = {k: v[-1] for k, v in histories.items()}

    gaps = {c.id: ConceptGap(c.id, c.name) for c in question.concepts}
    for e in last.values():
        for c in question.concepts:
            status = e.llm.concept_status(c.id)
            if status != "covered":
                setattr(gaps[c.id], status, getattr(gaps[c.id], status) + 1)

    seen: Counter[str] = Counter()
    for attempts in histories.values():
        texts = set()
        for e in attempts:
            for m in e.llm.misconceptions:
                known = question.misconception(m.id)
                if known is not None:
                    texts.add(known.text)
                elif m.id == NEW_MISCONCEPTION:
                    texts.add(f"новое: «{m.quote}»")
        seen.update(texts)  # один студент — один голос, сколько бы раз ни повторил

    # студенты в матрице — от лучшего ответа к худшему
    order = sorted(last, key=lambda k: last[k].score, reverse=True)
    return QuestionStats(
        question_id=question.id,
        students=len(histories),
        attempts=sum(len(v) for v in histories.values()),
        mean_first_score=_mean([v[0].score for v in histories.values()]),
        mean_last_score=_mean([e.score for e in last.values()]),
        mean_criteria={k: _mean([getattr(e.criteria, k) for e in last.values()])
                       for k in scored_criteria(question)},
        gaps=sorted((g for g in gaps.values() if g.total),
                    key=lambda g: (g.missing + g.wrong, g.total), reverse=True),
        misconceptions=[MisconceptionCount(t, n) for t, n in seen.most_common()],
        matrix=[(k[:6], {c.id: last[k].llm.concept_status(c.id) for c in question.concepts})
                for k in order],
    )
