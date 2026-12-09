"""D5-10: вопросы для самопроверки по материалу — без запросов к DeepSeek."""
import asyncio
import json

import pytest
from conftest import FakeClient

from core import generation
from core.generation import GenerationError, generate_questions, sections, to_question
from core.llm import build_user_prompt

MATERIAL = "\n\n".join(  # абзацы по ~800 символов — каждый становится своим фрагментом
    f"Абзац {i}. " + "Стек работает по принципу LIFO: последним пришёл — первым ушёл. " * 12
    for i in range(1, 6))
PLAN = json.dumps({"questions": [
    {"focus": "LIFO и FIFO", "sections": [1], "bloom_target": "понимание"},
    {"focus": "применение стека", "sections": [99], "bloom_target": "применение"},
]})


def question_json(**extra) -> str:
    data = {
        "title": "Чем стек отличается от очереди — подробное сравнение", "question":
        "Сравните стек и очередь.", "requirements": ["Объясните LIFO.", "Объём — 5 предложений."],
        "reference_answer": "Стек — LIFO, очередь — FIFO.",
        "concepts": [{"id": "lifo", "name": "LIFO", "description": "последним пришёл"},
                     {"id": "Очередь", "name": "FIFO", "description": "первым пришёл"},
                     {"id": "lifo", "name": "вершина", "description": "дубль id"}],
        "relations": [{"source": "lifo", "label": "противоположен", "target": "Очередь"},
                      {"source": "lifo", "label": "битая", "target": "нет_такого"}],
        "misconceptions": [{"id": "new", "text": "Стек — это FIFO.", "severity": 3},
                           {"id": "swap", "text": "", "severity": 0.5}],
    }
    data.update(extra)
    return json.dumps(data, ensure_ascii=False)


def test_sections_split_and_sample_long_text() -> None:
    parts = sections(MATERIAL)
    assert all(len(p) <= generation.SECTION_CHARS for p in parts) and "Абзац 5" in parts[-1]
    long = "\n\n".join(f"Раздел {i}. " + "слово " * 150 for i in range(200))
    sampled = sections(long)
    assert len(sampled) == generation.MAX_PLAN_CHARS // generation.SECTION_CHARS
    last = int(sampled[-1].split(".")[0].removeprefix("Раздел "))
    assert sampled[0].startswith("Раздел 0.") and last > 150  # взято со всего текста
    huge = sections("Предложение. " * 2000)  # один огромный абзац режется
    assert all(len(p) <= generation.SECTION_CHARS for p in huge)


def test_to_question_repairs_ids_and_drops_broken_parts() -> None:
    q = to_question(json.loads(question_json()), "q1", "Стек", "материал лекции", "анализ")
    assert [c.id for c in q.concepts] == ["lifo", "c2", "c3"]  # кириллица и дубль — заменены
    assert [(r.source, r.target) for r in q.relations] == [("lifo", "c2")]
    assert [(m.id, m.severity) for m in q.misconceptions] == [("m1", 1.0)]  # «new» занят
    assert len(q.title) <= 40 and q.title.endswith("…")
    assert q.material == "материал лекции" and q.requirements[-1] == "Объём — 5 предложений."
    weird = to_question(json.loads(question_json()), "q2", "Стек", "м", "наизусть")
    assert weird.bloom_target == "понимание"


def test_generate_from_material_uses_only_chosen_sections() -> None:
    fake = FakeClient(PLAN, question_json(), question_json())
    questions = asyncio.run(generate_questions("Стек и очередь", MATERIAL, 3, client=fake))
    assert [q.id for q in questions] == ["q1", "q2"]
    assert "Абзац 1" in questions[0].material and "Абзац 5" not in questions[0].material
    assert questions[1].bloom_target == "применение"
    plan_prompt = fake.calls[0]["messages"][1]["content"]
    assert "<<<МАТЕРИАЛ" in plan_prompt and "[1] Абзац 1" in plan_prompt
    question_prompt = fake.calls[1]["messages"][1]["content"]
    assert "LIFO и FIFO" in question_prompt and "Абзац 5" not in question_prompt
    assert '"material"' not in fake.calls[1]["messages"][0]["content"]


def test_generate_from_model_knowledge_requires_summary() -> None:
    plan = json.dumps({"questions": [{"focus": "основы", "sections": []}]})
    fake = FakeClient(plan, question_json(material="Конспект: стек — это LIFO."))
    (q,) = asyncio.run(generate_questions("Стек", None, 3, client=fake))
    assert q.material == "Конспект: стек — это LIFO."
    assert '"material"' in fake.calls[1]["messages"][0]["content"]


def test_bad_question_is_skipped_and_all_bad_raises() -> None:
    fake = FakeClient(PLAN, question_json(), "не json", json.dumps({"title": "пусто"}))
    questions = asyncio.run(generate_questions("Стек", MATERIAL, 3, client=fake))
    assert len(questions) == 1  # второй вопрос не прошёл проверку и после повтора
    with pytest.raises(GenerationError):
        asyncio.run(generate_questions("Стек", MATERIAL, 3, client=FakeClient(
            json.dumps({"questions": []}), json.dumps({"questions": []}))))


def test_grading_prompt_has_requirements_and_scope_rule() -> None:
    q = to_question(json.loads(question_json()), "q1", "Стек", "материал", "понимание")
    prompt = build_user_prompt(q, "Стек — это LIFO.")
    assert "ЧТО ТРЕБУЕТСЯ В ОТВЕТЕ:\n- Объясните LIFO." in prompt
    from core.llm import SYSTEM_PROMPT
    assert "НЕ снижай ни один критерий за то, чего нет в" in SYSTEM_PROMPT
