"""Интегральная оценка: S = αC + βR + γL + δD + εA − ζM (статья, раздел «Архитектура»).

Положительные веса нормируются на их сумму, поэтому до штрафа S лежит в [0, 1].
Если вопрос не требует применения (уровень Блума ниже «применения»), ε = 0 —
и вклад остальных критериев перенормируется. Итог переводится в шкалу 0–100.
"""
from core.models import (
    NEW_MISCONCEPTION,
    ConceptMatch,
    Criteria,
    Evaluation,
    LLMAssessment,
    Question,
    Verdict,
)

NEW_MISCONCEPTION_SEVERITY = 0.3  # заблуждение не из базы: тяжесть неизвестна
SEVERE_MISCONCEPTION = 0.5  # с такой тяжестью ответ не может быть «полным»
LOW_CONFIDENCE = 0.6  # ниже — ответ уходит преподавателю

VERDICT_FULL = 75  # S ≥ 75 — полный
VERDICT_PARTIAL = 40  # 40 ≤ S < 75 — частичный, ниже — ошибочный

# Нижние границы S для оценок 5, 4, 3, 2; ниже последней — 1
GRADE_BOUNDS = ((85, 5), (70, 4), (40, 3), (10, 2))


def misconception_severities(question: Question, llm: LLMAssessment) -> list[float]:
    severities = []
    for found in llm.misconceptions:
        base = question.misconception(found.id)
        severities.append(base.severity if base else NEW_MISCONCEPTION_SEVERITY)
    return severities


def integral_score(question: Question, criteria: Criteria, m: float) -> float:
    """S в шкале 0–100."""
    w = question.weights
    epsilon = w.epsilon if question.requires_application else 0.0
    parts = (
        (w.alpha, criteria.C),
        (w.beta, criteria.R),
        (w.gamma, criteria.L),
        (w.delta, criteria.D),
        (epsilon, criteria.A),
    )
    total = sum(weight for weight, _ in parts)
    if total <= 0:
        raise ValueError(f"{question.id}: сумма положительных весов равна нулю")
    s = sum(weight * value for weight, value in parts) / total - w.zeta * m
    return round(100 * min(1.0, max(0.0, s)), 1)


def grade5(score: float) -> int:
    return next((g for bound, g in GRADE_BOUNDS if score >= bound), 1)


def verdict(score: float) -> Verdict:
    if score >= VERDICT_FULL:
        return "полный"
    return "частичный" if score >= VERDICT_PARTIAL else "ошибочный"


def build_evaluation(
    question: Question,
    answer: str,
    llm: LLMAssessment,
    c_emb: float | None = None,
    concept_matches: list[ConceptMatch] | None = None,
) -> Evaluation:
    """Досчитывает по ответу модели балл, вердикт, оценку и флаг ручной проверки."""
    criteria = llm.criteria  # в D2-4 полнота C станет гибридом с c_emb
    severities = misconception_severities(question, llm)
    m = min(1.0, sum(severities))  # M — сумма тяжестей, не больше 1
    score = integral_score(question, criteria, m)
    v, g = verdict(score), grade5(score)

    severe = any(s >= SEVERE_MISCONCEPTION for s in severities)
    if severe and v == "полный":  # грубое заблуждение — ответ не может быть полным
        v, g = "частичный", min(g, 4)

    reasons = []
    if llm.confidence < LOW_CONFIDENCE:
        reasons.append(f"модель не уверена в оценке ({llm.confidence:.2f})")
    if severe:
        reasons.append("грубое заблуждение")
    if any(f.id == NEW_MISCONCEPTION for f in llm.misconceptions):
        reasons.append("заблуждение не из базы — стоит проверить и, может быть, добавить в рубрику")

    return Evaluation(
        question_id=question.id,
        answer=answer,
        llm=llm,
        c_emb=c_emb,
        concept_matches=concept_matches or [],
        criteria=criteria,
        penalty_m=m,
        score=score,
        grade5=g,
        verdict=v,
        needs_review=bool(reasons),
        review_reasons=reasons,
    )
