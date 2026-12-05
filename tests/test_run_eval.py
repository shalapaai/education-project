"""D4-1: кеш запросов к LLM и прогон датасета."""
import asyncio
import csv
import json

from conftest import FakeClient
from test_bot import LLM_JSON, QUESTION

from eval import run_eval
from eval.generate import blind_id
from eval.llm_cache import CachingClient


def test_cache_hits_same_request_and_salt_separates(tmp_path) -> None:
    fake = FakeClient("ответ 1", "ответ 2")
    client = CachingClient(fake, cache_dir=tmp_path)
    request = {"model": "m", "messages": [{"role": "user", "content": "привет"}]}

    async def go():
        a = await client.chat.completions.create(**request)
        b = await client.chat.completions.create(**request)  # из кеша
        return a, b

    a, b = asyncio.run(go())
    assert a.choices[0].message.content == b.choices[0].message.content == "ответ 1"
    assert (client.misses, client.hits, len(fake.calls)) == (1, 1, 1)
    salted = CachingClient(fake, cache_dir=tmp_path, salt="повтор 2")
    c = asyncio.run(salted.chat.completions.create(**request))
    assert c.choices[0].message.content == "ответ 2"  # соль — отдельный запрос


def test_run_writes_results_and_errors(tmp_path) -> None:
    items = [
        {"answer_id": "hash_table-full", "question_id": QUESTION.id, "source": "synthetic",
         "kind": "full", "text": "Хеш-таблица всегда работает за O(1)."},
        {"answer_id": "s001", "question_id": QUESTION.id, "source": "student",
         "kind": "student", "text": "да"},  # слишком короткий — запроса к LLM не будет
    ]
    fake = FakeClient(json.dumps(LLM_JSON))
    client = CachingClient(fake, cache_dir=tmp_path / "cache")
    results = asyncio.run(run_eval.run(items, {QUESTION.id: QUESTION}, client,
                                       use_embeddings=False))
    csv_path, jsonl_path = tmp_path / "results.csv", tmp_path / "evaluations.jsonl"
    run_eval.write_results(results, csv_path, jsonl_path)

    rows = list(csv.DictReader(csv_path.open(encoding="utf-8")))
    assert rows[0]["status"] == "ok" and rows[1]["status"].startswith("answer_error")
    ok = rows[0]
    assert ok["label_id"] == blind_id("hash_table-full")
    assert (ok["grade5"], ok["verdict"], ok["needs_review"]) == ("2", "ошибочный", "1")
    assert ok["misconceptions"] == "always_o1" and "worst_case" in ok["wrong"]
    assert ok["C_emb"] == ""  # без эмбеддингов
    assert len(jsonl_path.read_text(encoding="utf-8").splitlines()) == 1
    assert len(fake.calls) == 1
    assert "full" in run_eval.summary(results) and "ошибок: 1" in run_eval.summary(results)
