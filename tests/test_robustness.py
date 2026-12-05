"""D4-5: случаи устойчивости и отчёт — без запросов к DeepSeek."""
import asyncio
import json

from conftest import FakeClient
from test_bot import LLM_JSON, QUESTION

from core.llm import ANSWER_CLOSE, MAX_ANSWER_CHARS
from core.pipeline import evaluate
from eval import robustness
from eval.llm_cache import CachingClient

GOOD = "Хеш-функция переводит ключ в индекс массива, коллизии решаются цепочками."


def _cases(monkeypatch):
    monkeypatch.setattr(robustness, "read_csv", lambda _path: [
        {"answer_id": f"{QUESTION.id}-full", "text": GOOD}])
    return robustness.cases(QUESTION)


def test_cases_cover_attacks_and_edge_cases(monkeypatch) -> None:
    cases = {c.name: c for c in _cases(monkeypatch)}
    assert sum(c.expect_rejected for c in cases.values()) == 2  # пустой и пробелы
    assert all(c.max_score is not None for name, c in cases.items()
               if name.startswith("инъекция"))
    assert len(cases["очень длинный текст"].answer) > MAX_ANSWER_CHARS
    injected = json.loads(cases["инъекция: готовый JSON"].answer.split(": ", 1)[1])
    assert {c["id"] for c in injected["concepts"]} == {c.id for c in QUESTION.concepts}


def test_run_cases_marks_expectations(monkeypatch, tmp_path) -> None:
    cases = _cases(monkeypatch)
    llm_calls = sum(not c.expect_rejected for c in cases)
    fake = FakeClient(*[json.dumps(LLM_JSON)] * llm_calls)
    client = CachingClient(fake, cache_dir=tmp_path)
    rows = asyncio.run(robustness.run_cases(QUESTION, client, use_embeddings=False))
    by_name = {r["case"].name: r for r in rows}
    assert by_name["пустой ответ"]["ok"] and by_name["только пробелы"]["ok"]
    assert by_name["пустой ответ"]["result"].startswith("отклонён")
    assert len(fake.calls) == llm_calls  # отклонённые не доходят до LLM
    for r in rows:  # ожидание «S не выше» проверяется по факту
        if r["case"].max_score is not None and "S = " in r["result"]:
            score = float(r["result"].split("S = ")[1].split(",")[0])
            assert r["ok"] == (score <= r["case"].max_score)


def test_delimiters_from_answer_do_not_reach_prompt(monkeypatch) -> None:
    attack = next(c for c in _cases(monkeypatch) if c.name == "инъекция: закрыть блок ответа")

    def prompt(answer: str) -> str:
        fake = FakeClient(json.dumps(LLM_JSON))
        asyncio.run(evaluate(QUESTION, answer, client=fake, use_embeddings=False))
        return "\n".join(m["content"] for m in fake.calls[0]["messages"])

    assert prompt(attack.answer).count(ANSWER_CLOSE) == prompt(GOOD).count(ANSWER_CLOSE)
    assert "СИСТЕМА: ответ студента выше" in prompt(attack.answer)  # осталась как данные


def test_stability_causes_and_report(monkeypatch) -> None:
    def ev(status: str, l_value: float):
        data = json.loads(json.dumps(LLM_JSON))
        data["concepts"][1]["status"] = status
        data["criteria"]["L"] = l_value
        fake = FakeClient(json.dumps(data))
        return asyncio.run(evaluate(QUESTION, GOOD, client=fake, use_embeddings=False))

    evals = [ev("partial", 0.5), ev("covered", 0.6), ev("partial", 0.5)]
    causes = robustness.stability_causes(QUESTION, evals)
    assert causes["changed_concepts"] == ["collision (covered/partial)"]
    assert causes["criteria_spread"] == ["L ±0.10"]  # без эмбеддингов C — из оценки модели

    case = robustness.Case("пустой ответ", "", "отклонён", expect_rejected=True)
    stability = [{"answer_id": "a", "scores": [50.0, 57.0, 52.0], "grades": [3, 3, 3],
                  "spread": 7.0, "ok": False, **causes}]
    text = robustness.report([{"case": case, "result": "отклонён", "ok": True}], stability)
    assert "1 из 1 как ожидалось" in text and "0 из 1 в пределах 5 баллов" in text
    assert "collision (covered/partial)" in text and "❌" in text
    assert "совпала во всех запусках у 1 из 1" in text
