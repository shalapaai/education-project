"""D2-2: логика покрытия понятий — с поддельной моделью (без скачивания e5)."""
import asyncio
import json
import re
from pathlib import Path

import numpy as np
import pytest
from conftest import FakeClient

import core.embeddings as emb
from core.embeddings import E5_PREFIX, answer_fragments, concept_coverage
from core.pipeline import evaluate
from core.questions import load_question

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")


class BagOfWordsModel:
    """Детерминированная «модель»: вектор — нормированный мешок слов (хеш слова → измерение)."""

    def __init__(self) -> None:
        self.calls = 0

    def encode(self, texts, normalize_embeddings, **kwargs):
        self.calls += 1
        out = np.zeros((len(texts), 256), dtype=np.float32)
        for i, t in enumerate(texts):
            for w in re.findall(r"[а-яa-z]+", t.removeprefix(E5_PREFIX).lower()):
                if len(w) > 3:
                    out[i, hash(w[:5]) % 256] += 1
        norms = np.linalg.norm(out, axis=1, keepdims=True)
        return out / np.where(norms == 0, 1, norms)


@pytest.fixture(autouse=True)
def fake_model(monkeypatch):
    model = BagOfWordsModel()
    monkeypatch.setattr(emb, "get_model", lambda: model)
    emb._concept_cache.clear()
    return model


def test_fragments_sentences_and_pairs() -> None:
    assert answer_fragments("Первое предложение. Второе предложение. Третье.") == [
        "Первое предложение.", "Второе предложение.", "Третье.",
        "Первое предложение. Второе предложение.", "Второе предложение. Третье.",
    ]
    assert answer_fragments("одна фраза без точки") == ["одна фраза без точки"]
    assert answer_fragments("   ") == []


def test_coverage_finds_concept_and_evidence() -> None:
    answer = "Бывает коллизия: разные ключи попадают в одну ячейку. Погода сегодня хорошая."
    c_emb, matches = concept_coverage(QUESTION, answer, threshold=0.5)
    by_id = {m.concept_id: m for m in matches}
    assert by_id["collision"].covered
    assert "коллизия" in by_id["collision"].evidence
    assert not by_id["rehash"].covered
    assert 0 < c_emb < 1
    assert c_emb == pytest.approx(sum(m.covered for m in matches) / len(matches), abs=1e-4)


def test_e5_prefix(monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(emb, "get_model", lambda: type("M", (), {
        "encode": lambda self, texts, **kw: seen.extend(texts) or np.ones((len(texts), 2))})())
    monkeypatch.setattr(emb.get_settings(), "embedding_model", "intfloat/multilingual-e5-small")
    emb.embed(["текст"])
    monkeypatch.setattr(emb.get_settings(), "embedding_model", "cointegrated/rubert-tiny2")
    emb.embed(["текст"])
    assert seen == ["query: текст", "текст"]


def test_threshold_monotonic() -> None:
    answer = "Хеш-функция вычисляет индекс ячейки по ключу. Коллизии разрешают цепочками."
    loose, _ = concept_coverage(QUESTION, answer, threshold=0.1)
    strict, _ = concept_coverage(QUESTION, answer, threshold=1.01)  # близость не бывает > 1
    assert loose >= strict and strict == 0


def test_empty_answer() -> None:
    c_emb, matches = concept_coverage(QUESTION, "  ")
    assert c_emb == 0 and len(matches) == len(QUESTION.concepts)
    assert not any(m.covered for m in matches)


def test_concept_embeddings_cached(fake_model) -> None:
    concept_coverage(QUESTION, "Первый ответ.", threshold=0.5)
    concept_coverage(QUESTION, "Второй ответ.", threshold=0.5)
    assert fake_model.calls == 3  # понятия — один раз, ответы — по разу


LLM_RAW = {
    "concepts": [{"id": "collision", "status": "covered"}],
    "criteria": {"C": 0.5, "R": 1, "L": 0.5, "D": 0.5, "A": 0},
    "bloom_level": "понимание", "feedback_student": "Хорошо.", "confidence": 0.9,
}


def test_pipeline_attaches_coverage() -> None:
    e = asyncio.run(evaluate(
        QUESTION, "Бывает коллизия: разные ключи попадают в одну ячейку.",
        FakeClient(json.dumps(LLM_RAW)),
    ))
    assert e.c_emb is not None and len(e.concept_matches) == len(QUESTION.concepts)


def test_pipeline_survives_embedding_failure(monkeypatch) -> None:
    def broken():
        raise OSError("модель не скачалась")

    monkeypatch.setattr(emb, "get_model", broken)
    e = asyncio.run(evaluate(QUESTION, "Бывает коллизия.", FakeClient(json.dumps(LLM_RAW))))
    assert e.c_emb is None and e.concept_matches == [] and e.score > 0
