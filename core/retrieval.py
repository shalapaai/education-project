"""RAG по лекции (D2-3, D3-8): нарезка на фрагменты и поиск нужных.

Источники:
- material из YAML вопроса — короткий конспект именно под этот вопрос;
- загруженные преподавателем лекции темы (D3-7) — полный текст, уже нарезанный.

Два применения:
1. Контекст для LLM. Короткий material идёт в промпт целиком (так точнее), длинный —
   самыми близкими фрагментами. Из загруженных лекций добавляются фрагменты, ближайшие
   к ответу и понятиям рубрики: модель опирается на материал курса, а не на свои знания.
2. Подсказка «перечитай»: для пропущенных, частичных и неверных понятий — 1–2
   фрагмента. Если лекция загружена, цитата берётся из неё: это текст, который у
   студента на руках.

Близость — смесь эмбеддингов и пересечения лемм; без torch — только леммы.
"""
import logging
import math
import re
from collections.abc import Sequence

from core.models import Concept, LectureHint, LectureSource, LLMAssessment, Question
from core.preprocess import lemmas, sentences

log = logging.getLogger(__name__)

MAX_FULL_MATERIAL_CHARS = 3000  # material короче — в промпт целиком
CHUNK_SENTENCES = 3
CHUNK_MAX_CHARS = 400
CONTEXT_CHUNKS = 4  # сколько фрагментов давать модели из длинного текста
MAX_HINTS = 2  # сколько фрагментов советовать перечитать
GAP_ORDER = ("wrong", "missing", "partial")  # сначала исправить ошибки, потом пробелы


HEADING_MAX_CHARS = 80


def _is_heading(paragraph: str) -> bool:
    """Короткая строка без точки в конце — заголовок раздела, а не мысль."""
    p = paragraph.strip()
    return 0 < len(p) <= HEADING_MAX_CHARS and p[-1] not in ".!?…:;"


def _paragraphs(material: str) -> list[str]:
    """Абзацы; заголовок приклеивается к следующему абзацу, а не становится фрагментом:
    иначе короткая строка «Хеш-таблица: O(1)» выигрывает поиск по леммам."""
    result: list[str] = []
    heading = ""
    for p in re.split(r"\n\s*\n", material):
        p = " ".join(p.split())
        if not p:
            continue
        if _is_heading(p):
            heading = f"{heading} {p}".strip()
            continue
        result.append(f"{heading} {p}".strip() if heading else p)
        heading = ""
    if heading:
        result.append(heading)
    return result


def chunk_material(material: str) -> list[str]:
    """Абзацы → фрагменты до 3 предложений и ~400 символов (фрагмент не пересекает абзац)."""
    chunks: list[str] = []
    for paragraph in _paragraphs(material):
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


# Кеши по набору фрагментов: лекция большая, а ответов на неё много
_lemma_cache: dict[tuple[str, ...], list[set[str]]] = {}
_chunk_cache: dict[tuple[str, ...], object] = {}


def _lexical_scores(queries: list[str], chunks: list[str]) -> list[list[float]]:
    """Запасной вариант без эмбеддингов: косинус множеств лемм."""
    key = tuple(chunks)
    if key not in _lemma_cache:
        _lemma_cache[key] = [set(lemmas(c)) for c in chunks]
    chunk_sets = _lemma_cache[key]
    result = []
    for q in queries:
        qs = set(lemmas(q))
        result.append([
            len(qs & cs) / math.sqrt(len(qs) * len(cs)) if qs and cs else 0.0
            for cs in chunk_sets
        ])
    return result


EMBEDDING_SHARE = 0.5  # доля эмбеддингов в близости; остальное — пересечение лемм


def _scores(
    queries: list[str], chunks: list[str], use_embeddings: bool = True
) -> list[list[float]]:
    """Матрица близости «запрос × фрагмент».

    Смесь эмбеддингов и лемм: на лекции из нескольких тем одни эмбеддинги (rubert-tiny2)
    путались — «разрешение коллизий» находили в абзаце про очередь; леммы держат
    термины, эмбеддинги — смысл при пересказе своими словами.
    """
    lexical = _lexical_scores(queries, chunks)
    if not use_embeddings:
        return lexical
    try:
        from core.embeddings import embed

        key = tuple(chunks)
        if key not in _chunk_cache:
            _chunk_cache[key] = embed(chunks)
        dense = (embed(queries) @ _chunk_cache[key].T).tolist()
    except Exception:  # noqa: BLE001 — нет torch/модели: ищем по леммам
        log.warning("Эмбеддинги недоступны — ищу фрагменты лекции по леммам")
        return lexical
    return [[EMBEDDING_SHARE * d + (1 - EMBEDDING_SHARE) * x for d, x in zip(dr, xr, strict=True)]
            for dr, xr in zip(dense, lexical, strict=True)]


def warm_up(chunks: list[str], use_embeddings: bool = True) -> None:
    """Посчитать представления фрагментов заранее — сразу после загрузки лекции."""
    if chunks:
        _scores(["прогрев"], chunks, use_embeddings)


def _top_chunks(queries: list[str], chunks: list[str], k: int, use_embeddings: bool) -> list[int]:
    """Номера k фрагментов, ближайших хоть к одному запросу, — в порядке текста."""
    scores = _scores(queries, chunks, use_embeddings)
    best = [max(col) for col in zip(*scores, strict=True)]
    return sorted(sorted(range(len(chunks)), key=lambda i: best[i], reverse=True)[:k])


def select_context(
    question: Question,
    answer: str,
    use_embeddings: bool = True,
    lectures: Sequence[LectureSource] = (),
) -> str:
    """Что из материалов курса показать модели при оценке."""
    queries = [answer] + [c.text for c in question.concepts]
    material = question.material.strip()
    if len(material) > MAX_FULL_MATERIAL_CHARS:
        chunks = chunk_material(material)
        material = "\n…\n".join(
            chunks[i] for i in _top_chunks(queries, chunks, CONTEXT_CHUNKS, use_embeddings))

    pool = [(lec.title, c) for lec in lectures for c in lec.chunks]
    if not pool:
        return material
    top = _top_chunks(queries, [c for _, c in pool], CONTEXT_CHUNKS, use_embeddings)
    quotes = "\n".join(f"[{pool[i][0]}] {pool[i][1]}" for i in top)
    return f"{material}\n\nФрагменты лекции курса:\n{quotes}".strip()


def gap_concepts(question: Question, llm: LLMAssessment) -> list[Concept]:
    """Понятия, которые студенту стоит повторить, — от самых важных."""
    return [
        c for status in GAP_ORDER for c in question.concepts
        if llm.concept_status(c.id) == status
    ]


def reread_hints(
    question: Question,
    llm: LLMAssessment,
    use_embeddings: bool = True,
    lectures: Sequence[LectureSource] = (),
) -> list[LectureHint]:
    """До MAX_HINTS фрагментов по пробелам ответа: из загруженной лекции, если она есть."""
    gaps = gap_concepts(question, llm)
    pool = [(lec.title, c) for lec in lectures for c in lec.chunks]
    if not pool:
        pool = [("", c) for c in chunk_material(question.material)]
    if not gaps or not pool:
        return []
    scores = _scores([c.text for c in gaps], [c for _, c in pool], use_embeddings)
    picked: dict[int, list[str]] = {}  # фрагмент → понятия; dict хранит порядок важности
    for concept, row in zip(gaps, scores, strict=True):
        i = max(range(len(pool)), key=row.__getitem__)
        if i in picked:
            picked[i].append(concept.id)
        elif len(picked) < MAX_HINTS:
            picked[i] = [concept.id]
    return [LectureHint(concept_ids=ids, text=pool[i][1], source=pool[i][0])
            for i, ids in picked.items()]
