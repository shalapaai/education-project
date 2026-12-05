"""RAG по лекции (D2-3): нарезка на фрагменты и поиск нужных.

Два применения:
1. Контекст для LLM. Короткая лекция идёт в промпт целиком (так точнее). Длинная —
   только самые близкие к ответу и понятиям рубрики фрагменты (задел для загрузки
   лекций, D3-7/D3-8): модель опирается на материал, а не на свои знания.
2. Подсказка «перечитай»: для пропущенных, частичных и неверных понятий — 1–2
   фрагмента лекции, где о них сказано.

Близость — по эмбеддингам; если их нет (не установлен torch), по пересечению лемм.
"""
import logging
import math
import re

from core.models import Concept, LectureHint, LLMAssessment, Question
from core.preprocess import lemmas, sentences

log = logging.getLogger(__name__)

MAX_FULL_MATERIAL_CHARS = 3000  # лекция короче — в промпт целиком
CHUNK_SENTENCES = 3
CHUNK_MAX_CHARS = 400
CONTEXT_CHUNKS = 4  # сколько фрагментов длинной лекции давать модели
MAX_HINTS = 2  # сколько фрагментов советовать перечитать
GAP_ORDER = ("wrong", "missing", "partial")  # сначала исправить ошибки, потом пробелы


def chunk_material(material: str) -> list[str]:
    """Абзацы → фрагменты до 3 предложений и ~400 символов (фрагмент не пересекает абзац)."""
    chunks: list[str] = []
    for paragraph in re.split(r"\n\s*\n", material):
        current: list[str] = []
        for sent in sentences(paragraph):
            too_long = len(" ".join([*current, sent])) > CHUNK_MAX_CHARS
            if current and (len(current) >= CHUNK_SENTENCES or too_long):
                chunks.append(" ".join(current))
                current = []
            current.append(sent)
        if current:
            chunks.append(" ".join(current))
    return chunks


def _lexical_scores(queries: list[str], chunks: list[str]) -> list[list[float]]:
    """Запасной вариант без эмбеддингов: косинус множеств лемм."""
    chunk_sets = [set(lemmas(c)) for c in chunks]
    result = []
    for q in queries:
        qs = set(lemmas(q))
        result.append([
            len(qs & cs) / math.sqrt(len(qs) * len(cs)) if qs and cs else 0.0
            for cs in chunk_sets
        ])
    return result


_chunk_cache: dict[tuple[str, ...], object] = {}


def _scores(
    queries: list[str], chunks: list[str], use_embeddings: bool = True
) -> list[list[float]]:
    """Матрица близости «запрос × фрагмент»."""
    if not use_embeddings:
        return _lexical_scores(queries, chunks)
    try:
        from core.embeddings import embed

        key = tuple(chunks)
        if key not in _chunk_cache:
            _chunk_cache[key] = embed(chunks)
        return (embed(queries) @ _chunk_cache[key].T).tolist()
    except Exception:  # noqa: BLE001 — нет torch/модели: ищем по леммам
        log.warning("Эмбеддинги недоступны — ищу фрагменты лекции по леммам")
        return _lexical_scores(queries, chunks)


def select_context(question: Question, answer: str, use_embeddings: bool = True) -> str:
    """Что из лекции показать модели при оценке."""
    material = question.material.strip()
    if len(material) <= MAX_FULL_MATERIAL_CHARS:
        return material
    chunks = chunk_material(material)
    queries = [answer] + [c.text for c in question.concepts]
    scores = _scores(queries, chunks, use_embeddings)
    best = [max(col) for col in zip(*scores, strict=True)]  # по каждому фрагменту
    top = sorted(range(len(chunks)), key=lambda i: best[i], reverse=True)[:CONTEXT_CHUNKS]
    return "\n…\n".join(chunks[i] for i in sorted(top))  # в порядке лекции


def gap_concepts(question: Question, llm: LLMAssessment) -> list[Concept]:
    """Понятия, которые студенту стоит повторить, — от самых важных."""
    return [
        c for status in GAP_ORDER for c in question.concepts
        if llm.concept_status(c.id) == status
    ]


def reread_hints(
    question: Question, llm: LLMAssessment, use_embeddings: bool = True
) -> list[LectureHint]:
    """До MAX_HINTS фрагментов лекции по пробелам ответа."""
    gaps = gap_concepts(question, llm)
    chunks = chunk_material(question.material)
    if not gaps or not chunks:
        return []
    scores = _scores([c.text for c in gaps], chunks, use_embeddings)
    picked: dict[int, list[str]] = {}  # фрагмент → понятия; dict хранит порядок важности
    for concept, row in zip(gaps, scores, strict=True):
        i = max(range(len(chunks)), key=row.__getitem__)
        if i in picked:
            picked[i].append(concept.id)
        elif len(picked) < MAX_HINTS:
            picked[i] = [concept.id]
    return [LectureHint(concept_ids=ids, text=chunks[i]) for i, ids in picked.items()]
