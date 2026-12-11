"""D5-10: самопроверка в вебе — набор по лекции или открытым источникам, цикл попыток."""
import json

import pytest
from conftest import FakeClient, authed_client, register
from test_bot import QUESTION

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api import web
from api.app import create_app
from core.open_sources import OpenMaterial, OpenSourceError
from storage import Storage

LECTURE = ("Стек работает по принципу LIFO: последним пришёл — первым ушёл. Очередь работает "
           "по принципу FIFO: первым пришёл — первым ушёл. ") * 10
PLAN = json.dumps({"questions": [
    {"focus": "LIFO и FIFO", "sections": [1], "bloom_target": "понимание"},
    {"focus": "примеры", "sections": [1], "bloom_target": "понимание"}]})
GENERATED = json.dumps({
    "title": "Стек и очередь", "question": "Сравните стек и очередь.",
    "requirements": ["Объясните LIFO и FIFO.", "Объём — 4–6 предложений."],
    "reference_answer": "Стек — LIFO, очередь — FIFO.",
    "concepts": [{"id": "lifo", "name": "LIFO", "description": "последним пришёл"},
                 {"id": "fifo", "name": "FIFO", "description": "первым пришёл"}],
    "relations": [{"source": "lifo", "label": "противоположен", "target": "fifo"}],
    "misconceptions": [{"id": "swapped", "text": "Стек — это FIFO.", "severity": 0.6}],
    "material": "Конспект модели: стек — LIFO, очередь — FIFO.",
}, ensure_ascii=False)
ASSESSMENT = json.dumps({
    "concepts": [{"id": "lifo", "status": "covered"}, {"id": "fifo", "status": "partial"}],
    "relations": [{"index": 0, "status": "correct"}],
    "criteria": {"C": 0.7, "R": 1, "L": 0.6, "D": 0.5, "A": 0},
    "misconceptions": [], "bloom_level": "понимание", "feedback_student": "Неплохо.",
    "hint_question": "А что с очередью?", "note_teacher": "Секрет для преподавателя.",
    "confidence": 0.9,
})


@pytest.fixture
def db():
    storage = Storage(":memory:", b"secret")
    yield storage
    storage.close()


def _client(db, *contents: str) -> tuple[TestClient, FakeClient]:
    fake = FakeClient(*contents)
    app = create_app({QUESTION.id: QUESTION}, db=db, client=fake, use_embeddings=False)
    return authed_client(app), fake


def _upload(c: TestClient, name: str = "stack_lecture.txt", data: bytes | None = None,
            **form):
    files = {"file": (name, data if data is not None else LECTURE.encode(), "text/plain")}
    return c.post("/api/web/practice", data={"count": "3", **form}, files=files)


def test_set_from_lecture_and_answer_cycle(db) -> None:
    c, fake = _client(db, PLAN, GENERATED, GENERATED, ASSESSMENT, ASSESSMENT)
    with c:
        created = _upload(c)
        assert created.status_code == 201, created.text
        s = created.json()
        assert s["topic"] == "stack lecture" and s["source_kind"] == "lecture"
        assert s["source_title"] == "Лекция «stack_lecture.txt»" and s["questions"] == 2
        assert s["items"][0]["requirements"] == ["Объясните LIFO и FIFO.", "Объём — 4–6 предложений."]
        assert [x["id"] for x in c.get("/api/web/practice").json()] == [s["id"]]

        base = f"/api/web/practice/{s['id']}/questions/1"
        state = c.post(f"{base}/answer", json={"answer": "Стек — LIFO, очередь — FIFO.",
                                               "cycle": 1}).json()
        a1 = state["attempts"][0]
        assert a1["review"] is None  # самопроверку преподаватель не проверяет
        assert "Секрет для преподавателя" not in json.dumps(state, ensure_ascii=False)
        assert a1["concepts"][0] == {"id": "lifo", "name": "LIFO", "status": "covered"}
        assert c.get(a1["radar_url"]).content.startswith(b"\x89PNG")
        state = c.post(f"{base}/answer", json={"answer": "Стек — LIFO. Очередь — FIFO.",
                                               "cycle": 1}).json()
        assert state["attempts"][1]["previous_score"] == a1["score"]
        progress = c.get(f"/api/web/practice/{s['id']}").json()
        assert progress["started"] == 1 and progress["items"][0]["progress"]["attempts"] == 2

    material = fake.calls[1]["messages"][1]["content"]
    assert "<<<МАТЕРИАЛ" in material and "LIFO" in material  # модель видит лекцию студента
    grading = fake.calls[3]["messages"][1]["content"]
    assert "ЧТО ТРЕБУЕТСЯ В ОТВЕТЕ" in grading and "Фрагменты лекции курса" not in grading
    # в статистику, очередь проверки и выгрузку преподавателя самопроверка не попадает
    assert db.next_review() is None and db.students_count() == 0


def test_without_file_uses_wikipedia_or_model(db, monkeypatch) -> None:
    async def wiki_ok(topic):
        return OpenMaterial("Википедия: «Стек»", LECTURE, ["https://ru.wikipedia.org/wiki/Стек"])

    async def wiki_down(topic):
        raise OpenSourceError("нет сети")

    c, fake = _client(db, PLAN, GENERATED, GENERATED, PLAN, GENERATED, GENERATED)
    with c:
        monkeypatch.setattr(web, "wikipedia", wiki_ok)
        s = c.post("/api/web/practice", data={"topic": "Стек", "count": "3"}).json()
        assert (s["source_kind"], s["links"]) == ("wiki", ["https://ru.wikipedia.org/wiki/Стек"])
        monkeypatch.setattr(web, "wikipedia", wiki_down)
        s = c.post("/api/web/practice", data={"topic": "Стек", "count": "3"}).json()
        assert s["source_kind"] == "model" and "Общие знания модели" in s["source_title"]
        key = db.account_by_login("student1")[0].user_key
        _, items = db.practice_set(key, s["id"])
        assert items[0].material.startswith("Конспект модели")
    assert "Материала нет" in fake.calls[3]["messages"][1]["content"]


def test_bad_requests(db, monkeypatch) -> None:
    c, fake = _client(db)
    with c:
        assert c.post("/api/web/practice", data={"topic": " "}).status_code == 422
        assert c.post("/api/web/practice", data={"topic": "Стек", "count": "5"}).status_code == 422
        assert c.post("/api/web/practice", data={"topic": "Стек", "count": "0"}).status_code == 422
        bad = _upload(c, name="lecture.exe")
        assert bad.status_code == 422 and "Поддерживаются PDF" in bad.json()["detail"]
        monkeypatch.setattr(web, "MAX_FILE_BYTES", 10)
        assert _upload(c).status_code == 413
        assert c.get("/api/web/practice/999").status_code == 404
    assert fake.calls == []  # ни одного запроса к модели


def test_sets_are_private_and_deletable(db, monkeypatch) -> None:
    monkeypatch.setattr(web, "MAX_SETS_PER_DAY", 1)
    c, _ = _client(db, PLAN, GENERATED, GENERATED, ASSESSMENT)
    with c:
        s = _upload(c).json()
        assert _upload(c).status_code == 429  # лимит на день
        q_url = f"/api/web/practice/{s['id']}/questions/1"
        a1 = c.post(f"{q_url}/answer", json={"answer": "Стек — LIFO.", "cycle": 1}).json()
        radar = a1["attempts"][0]["radar_url"]
        assert c.get(f"/api/web/practice/{s['id']}/questions/9").status_code == 404
        mine = c.cookies["fa_auth"]
        c.cookies.clear()
        register(c, "student2")  # другой студент
        assert c.get(f"/api/web/practice/{s['id']}").status_code == 404
        assert c.get(radar).status_code == 404
        assert c.delete(f"/api/web/practice/{s['id']}").status_code == 404  # чужой
        c.cookies.clear()
        c.cookies.set("fa_auth", mine)
        assert c.delete(f"/api/web/practice/{s['id']}").status_code == 204
        assert c.get("/api/web/practice").json() == []
