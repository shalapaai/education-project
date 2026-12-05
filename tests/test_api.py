"""D5-1: HTTP API поверх того же core.pipeline — без сети и без DeepSeek."""
import json

import pytest
from conftest import FakeClient
from test_bot import LLM_JSON, QUESTION

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api.app import create_app
from storage import Storage

ANSWER = "Хеш-таблица всегда работает за O(1), коллизий не бывает."


def _client(fake=None, db=None, token: str = "") -> TestClient:
    app = create_app({QUESTION.id: QUESTION}, db=db, client=fake, use_embeddings=False,
                     api_token=token)
    return TestClient(app)


def test_health_and_questions_hide_reference() -> None:
    with _client() as c:
        assert c.get("/health").json() == {
            "status": "ok", "questions": 1, "embeddings": False, "lectures": False}
        listed = c.get("/questions").json()
        assert [q["id"] for q in listed] == [QUESTION.id]
        assert "reference_answer" not in listed[0] and "concepts" not in listed[0]
        assert c.get(f"/questions/{QUESTION.id}").json()["question"] == QUESTION.question
        assert c.get("/questions/nope").status_code == 404
        assert "/evaluate" in c.get("/openapi.json").json()["paths"]  # Swagger собирается


def test_evaluate_returns_same_evaluation_as_core() -> None:
    fake = FakeClient(json.dumps(LLM_JSON))
    with _client(fake) as c:
        r = c.post("/evaluate", json={"question_id": QUESTION.id, "answer": ANSWER})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["question_id"] == QUESTION.id and body["answer"] == ANSWER
    assert body["grade5"] == 2 and body["verdict"] == "ошибочный"
    assert [m["id"] for m in body["llm"]["misconceptions"]] == ["always_o1"]
    assert len(fake.calls) == 1


def test_evaluate_errors() -> None:
    fake = FakeClient("не json", "{}")  # оба ответа модели невалидны → после повтора 502
    with _client(fake) as c:
        assert c.post("/evaluate", json={"question_id": "nope", "answer": ANSWER}
                      ).status_code == 404
        short = c.post("/evaluate", json={"question_id": QUESTION.id, "answer": " "})
        assert short.status_code == 422 and len(fake.calls) == 0  # до LLM не дошло
        assert c.post("/evaluate", json={"question_id": QUESTION.id, "answer": "x" * 20_001}
                      ).status_code == 422
        bad = c.post("/evaluate", json={"question_id": QUESTION.id, "answer": ANSWER})
        assert bad.status_code == 502 and len(fake.calls) == 2


def test_token_required_when_configured() -> None:
    fake = FakeClient(json.dumps(LLM_JSON))
    body = {"question_id": QUESTION.id, "answer": ANSWER}
    with _client(fake, token="s3cret") as c:
        assert c.post("/evaluate", json=body).status_code == 401
        assert c.post("/evaluate", json=body,
                      headers={"Authorization": "Bearer wrong"}).status_code == 401
        assert c.get("/questions").status_code == 200  # чтение вопросов — без токена
        ok = c.post("/evaluate", json=body, headers={"Authorization": "Bearer s3cret"})
        assert ok.status_code == 200
    assert len(fake.calls) == 1


def test_lectures_from_bot_database_reach_prompt() -> None:
    db = Storage(":memory:", b"secret")
    db.add_lecture(QUESTION.topic, "лекция.pdf", "текст",
                   ["Коллизии в хеш-таблице разрешают цепочками или открытой адресацией."], None)
    fake = FakeClient(json.dumps(LLM_JSON))
    with _client(fake, db=db) as c:
        assert c.get("/health").json()["lectures"] is True
        c.post("/evaluate", json={"question_id": QUESTION.id, "answer": ANSWER})
    prompt = "\n".join(m["content"] for m in fake.calls[0]["messages"])
    assert "лекция.pdf" in prompt and "открытой адресацией" in prompt
