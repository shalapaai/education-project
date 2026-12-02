"""Семантическое сопоставление (статья, этапы 2–3): эмбеддинги и покрытие понятий.

Каждое понятие рубрики («название: описание») и каждый фрагмент ответа кодируются
моделью эмбеддингов (по умолчанию rubert-tiny2) локально на CPU. Понятие считается раскрытым, если его
максимальная косинусная близость с фрагментами ответа не ниже порога.
C_emb — доля раскрытых понятий. Синонимы и пересказ ловятся, потому что сравниваются
смыслы, а не слова.
"""
import logging
from functools import lru_cache
from itertools import pairwise

import numpy as np

from core.config import get_settings
from core.models import Concept, ConceptMatch, Question
from core.preprocess import normalize, sentences

log = logging.getLogger(__name__)

# Для rubert-tiny2. Подобран scripts/tune_threshold.py на data/samples/answers.yaml:
# F1 0.83, точность 88% на 34 парах «понятие — ответ». Для e5 порог другой (~0.85) — задать
# EMBEDDING_THRESHOLD в .env. Уточняется на размеченном датасете в D4.
DEFAULT_THRESHOLD = 0.665
E5_PREFIX = "query: "  # e5 требует префикс; для симметричного сравнения — query у обеих сторон


def _prefix() -> str:
    return E5_PREFIX if "e5" in get_settings().embedding_model.lower() else ""


@lru_cache(maxsize=1)
def get_model():
    """Загрузка модели — секунды (первый раз — скачивание в кеш Hugging Face)."""
    from sentence_transformers import SentenceTransformer  # тяжёлый импорт — по требованию

    name = get_settings().embedding_model
    log.info("Загружаю модель эмбеддингов %s", name)
    try:  # сначала из кеша — без сетевых запросов к Hugging Face при каждом запуске
        return SentenceTransformer(name, device="cpu", local_files_only=True)
    except OSError:
        log.info("Модели нет в кеше — скачиваю")
        return SentenceTransformer(name, device="cpu")


def embed(texts: list[str]) -> np.ndarray:
    """Нормированные эмбеддинги: скалярное произведение = косинусная близость."""
    if not texts:
        return np.zeros((0, 0), dtype=np.float32)
    return get_model().encode(
        [_prefix() + t for t in texts],
        normalize_embeddings=True,
        batch_size=32,
        convert_to_numpy=True,
        show_progress_bar=False,
    )


def concept_text(c: Concept) -> str:
    return f"{c.name}: {c.description}" if c.description else c.name


# Ключ — тексты понятий: при правке YAML кеш не устаревает
_concept_cache: dict[tuple[str, ...], np.ndarray] = {}


def concept_embeddings(question: Question) -> np.ndarray:
    key = tuple(concept_text(c) for c in question.concepts)
    if key not in _concept_cache:
        _concept_cache[key] = embed(list(key))
    return _concept_cache[key]


def answer_fragments(answer: str) -> list[str]:
    """Предложения ответа и соседние пары: понятие может раскрываться на стыке двух фраз."""
    sents = sentences(answer)
    pairs = [f"{a} {b}" for a, b in pairwise(sents)]
    return sents + pairs or ([normalize(answer)] if answer.strip() else [])


def concept_coverage(
    question: Question, answer: str, threshold: float | None = None
) -> tuple[float, list[ConceptMatch]]:
    """(C_emb, сопоставление по каждому понятию)."""
    if threshold is None:
        threshold = get_settings().embedding_threshold or DEFAULT_THRESHOLD
    fragments = answer_fragments(answer)
    if not fragments:
        return 0.0, [
            ConceptMatch(concept_id=c.id, similarity=0.0, evidence="", covered=False)
            for c in question.concepts
        ]
    sim = concept_embeddings(question) @ embed(fragments).T  # понятия × фрагменты
    best = sim.argmax(axis=1)
    matches = [
        ConceptMatch(
            concept_id=c.id,
            similarity=round(float(sim[i, best[i]]), 4),
            evidence=fragments[best[i]],
            covered=bool(sim[i, best[i]] >= threshold),
        )
        for i, c in enumerate(question.concepts)
    ]
    c_emb = sum(m.covered for m in matches) / len(matches)
    return round(c_emb, 4), matches
