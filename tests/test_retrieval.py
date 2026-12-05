"""D2-3: нарезка лекции, контекст для LLM, подсказка «перечитай»."""
import asyncio
import json
from pathlib import Path

import pytest
from conftest import FakeClient

from bot.render import render_evaluation
from core.models import LLMAssessment
from core.pipeline import evaluate
from core.questions import load_question
from core.retrieval import (
    CHUNK_MAX_CHARS,
    MAX_FULL_MATERIAL_CHARS,
    chunk_material,
    gap_concepts,
    reread_hints,
    select_context,
)

QUESTION = load_question(Path(__file__).parent.parent / "data" / "questions" / "hash_table.yaml")


def llm_with(statuses: dict[str, str]) -> LLMAssessment:
    return LLMAssessment(
        concepts=[{"id": k, "status": v} for k, v in statuses.items()],
        criteria={"C": 0.5, "R": 0.5, "L": 0.5, "D": 0.5, "A": 0},
        bloom_level="понимание", feedback_student="…", confidence=0.9,
    )


def test_chunks_respect_paragraphs_and_limits() -> None:
    chunks = chunk_material("Один. Два. Три. Четыре.\n\nПять. Шесть.")
    assert chunks == ["Один. Два. Три.", "Четыре.", "Пять. Шесть."]
    real = chunk_material(QUESTION.material)
    assert len(real) >= 4
    assert all(len(c) <= CHUNK_MAX_CHARS or ". " not in c for c in real)
    joined = " ".join(real)
    assert "коэффициент заполнения" in joined and "O(n)" in joined  # ничего не потеряно


def test_short_material_goes_whole() -> None:
    assert select_context(QUESTION, "ответ", use_embeddings=False) == QUESTION.material.strip()


def test_long_material_is_retrieved() -> None:
    filler = "\n\n".join(
        f"Абзац {i} про погоду и садоводство: полив, рассада, теплица." for i in range(80)
    )
    long_q = QUESTION.model_copy(update={"material": filler + "\n\n" + QUESTION.material})
    assert len(long_q.material) > MAX_FULL_MATERIAL_CHARS
    ctx = select_context(long_q, "Коллизии разрешают цепочками", use_embeddings=False)
    assert len(ctx) < len(long_q.material) / 2
    assert "коллизи" in ctx.lower() and "садоводство" not in ctx


def test_gap_order_errors_first() -> None:
    llm = llm_with({"hash_fn": "covered", "rehash": "partial", "worst_case": "wrong"})
    ids = [c.id for c in gap_concepts(QUESTION, llm)]
    assert ids[0] == "worst_case"  # сначала неверное
    assert ids[-1] == "rehash"  # частичное — в конце
    assert "hash_fn" not in ids  # раскрытое не повторяем


def test_reread_hints_point_to_relevant_text() -> None:
    llm = llm_with({c.id: "covered" for c in QUESTION.concepts} | {"load_factor": "missing"})
    hints = reread_hints(QUESTION, llm, use_embeddings=False)
    assert len(hints) == 1 and hints[0].concept_ids == ["load_factor"]
    assert "коэффициент" in hints[0].text.lower()


def test_reread_limited_and_empty_when_all_covered() -> None:
    all_missing = llm_with({c.id: "missing" for c in QUESTION.concepts})
    hints = reread_hints(QUESTION, all_missing, use_embeddings=False)
    assert 1 <= len(hints) <= 2
    full = llm_with({c.id: "covered" for c in QUESTION.concepts})
    assert reread_hints(QUESTION, full, use_embeddings=False) == []


def test_pipeline_and_card_show_reread() -> None:
    raw = {
        "concepts": [{"id": c.id, "status": "covered"} for c in QUESTION.concepts
                     if c.id != "collision"] + [{"id": "collision", "status": "missing"}],
        "criteria": {"C": 0.8, "R": 1, "L": 0.8, "D": 0.7, "A": 0},
        "bloom_level": "понимание", "feedback_student": "Почти.", "confidence": 0.9,
    }
    client = FakeClient(json.dumps(raw))
    e = asyncio.run(evaluate(QUESTION, "Ответ про хеш-таблицу.", client, use_embeddings=False))
    assert e.reread and e.reread[0].concept_ids == ["collision"]
    card = render_evaluation(QUESTION, e)
    assert "📖 <b>Перечитай в лекции:</b>" in card and "<blockquote>" in card
    # короткая лекция ушла модели целиком
    assert QUESTION.material.strip() in client.calls[0]["messages"][1]["content"]


@pytest.mark.parametrize("material", ["", "   "])
def test_no_material_no_hints(material: str) -> None:
    q = QUESTION.model_copy(update={"material": material})
    assert reread_hints(q, llm_with({"hash_fn": "missing"}), use_embeddings=False) == []
