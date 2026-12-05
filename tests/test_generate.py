"""D2-8: генерация синтетических ответов и таблица для слепой разметки."""
import asyncio
import json
from pathlib import Path

import pytest
from conftest import FakeClient
from pydantic import ValidationError

import eval.generate as gen
from core.questions import load_question

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")


def generated_json(**override) -> str:
    answers = [{"kind": k, "misconception_id": "", "text": f"Ответ типа {k}, достаточно длинный."}
               for k in gen.KINDS]
    answers[2]["misconception_id"] = "always_o1"  # misconception
    answers[0]["misconception_id"] = "always_o1"  # лишний id у полного — должен очиститься
    return json.dumps({"answers": answers, **override})


@pytest.fixture(autouse=True)
def tmp_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(gen, "CACHE", tmp_path / "cache")
    monkeypatch.setattr(gen, "ANSWERS_CSV", tmp_path / "answers.csv")
    monkeypatch.setattr(gen, "STUDENTS_CSV", tmp_path / "private" / "students.csv")
    monkeypatch.setattr(gen, "LABELING_CSV", tmp_path / "private" / "labeling.csv")
    return tmp_path


def test_prompt_has_rubric_and_json_word() -> None:
    prompt = gen.build_prompt(QUESTION)
    assert "json" in prompt  # требование JSON-режима DeepSeek
    assert all(k in prompt for k in gen.KINDS)
    assert "always_o1" in prompt and QUESTION.reference_answer.strip()[:40] in prompt


def test_set_requires_each_kind_once() -> None:
    data = json.loads(generated_json())
    data["answers"][1]["kind"] = "full"  # два full, нет partial
    with pytest.raises(ValidationError, match="ровно по одному"):
        gen.GeneratedSet.model_validate(data)


def test_generate_validates_retries_and_caches() -> None:
    bad = json.loads(generated_json())
    bad["answers"][2]["misconception_id"] = "нет_такого"
    client = FakeClient(json.dumps(bad), generated_json())
    result = asyncio.run(gen.generate_for(QUESTION, client))
    assert len(client.calls) == 2  # неизвестное заблуждение — один повтор
    assert client.calls[0]["response_format"] == {"type": "json_object"}
    by_kind = {a.kind: a for a in result.answers}
    assert by_kind["misconception"].misconception_id == "always_o1"
    assert by_kind["full"].misconception_id == ""
    again = asyncio.run(gen.generate_for(QUESTION, FakeClient()))  # из кеша, без запросов
    assert again == result


def test_merge_keeps_existing_rows() -> None:
    result = gen.GeneratedSet.model_validate_json(generated_json())
    rows = gen.merge_rows([], QUESTION, result)
    assert len(rows) == 8 and rows[0]["answer_id"] == "hash_table-full"
    rows[0]["text"] = "поправлено вручную"
    again = gen.merge_rows(rows, QUESTION, result)
    assert len(again) == 8 and again[0]["text"] == "поправлено вручную"


def test_labeling_is_blind_and_shuffled(tmp_paths) -> None:
    result = gen.GeneratedSet.model_validate_json(generated_json())
    answers = gen.merge_rows([], QUESTION, result)
    gen.write_csv(gen.ANSWERS_CSV, gen.ANSWER_FIELDS, answers)
    students = [{"answer_id": "s001", "question_id": "hash_table", "text": "Ответ студента."}]
    gen.write_csv(gen.STUDENTS_CSV, gen.STUDENT_FIELDS, students)

    rows = gen.labeling_rows(answers, students, {QUESTION.id: QUESTION})
    assert len(rows) == 9
    assert set(rows[0]) == set(gen.LABEL_FIELDS)
    assert "kind" not in rows[0] and "source" not in rows[0]  # эксперт не видит тип
    ids = [r["label_id"] for r in rows]
    assert ids != [gen.blind_id(r["answer_id"]) for r in [*answers, *students]]  # перемешано
    assert all("full" not in i and "partial" not in i for i in ids)  # id не выдаёт тип
    assert gen.blind_id("hash_table-full") in ids  # но сопоставить можно
    assert all(r["score_0_10"] == "" for r in rows)  # оценки ставит человек


def test_labeling_never_overwrites(tmp_paths, monkeypatch) -> None:
    monkeypatch.setattr(gen, "load_questions", lambda: {QUESTION.id: QUESTION})
    gen.cmd_labeling()
    assert gen.LABELING_CSV.exists() and gen.STUDENTS_CSV.exists()  # шаблон для студентов
    gen.LABELING_CSV.write_text("разметка эксперта", encoding="utf-8")
    with pytest.raises(SystemExit):
        gen.cmd_labeling()
    assert gen.LABELING_CSV.read_text(encoding="utf-8") == "разметка эксперта"
