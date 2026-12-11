"""D5-11: преподаватель в вебе — вопрос вручную и черновиком модели, публикация, защита рубрики."""
import json

import pytest
from conftest import PASSWORD, FakeClient, register
from test_bot import QUESTION
from test_practice_web import GENERATED, LECTURE, PLAN

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api.app import create_app
from storage import Storage

CODE = "teacher-code-42"
T = "/api/web/teacher"
NEW = {
    "title": "Двоичная куча", "topic": "Кучи",
    "question": "Как устроена двоичная куча и почему вставка занимает O(log n)?",
    "requirements": ["Опишите свойство кучи.", "  ", "Объясните оценку вставки."],
    "bloom_target": "понимание", "material": "",
    "reference_answer": "Куча — полное двоичное дерево, родитель не больше детей; "
                        "вставка поднимает элемент вверх по высоте дерева, это O(log n).",
    "concepts": [{"id": "c1", "name": "Свойство кучи", "description": "родитель ≤ детей"},
                 {"id": "c2", "name": "Высота дерева", "description": "log n"}],
    "relations": [{"source": "c1", "label": "восстанавливается за", "target": "c2"}],
    "misconceptions": [{"id": "m1", "text": "Куча — отсортированный массив", "severity": 0.5}],
}
ASSESS = json.dumps({
    "concepts": [{"id": "c1", "status": "covered"}, {"id": "c2", "status": "partial"}],
    "relations": [{"index": 0, "status": "correct"}],
    "criteria": {"C": 0.7, "R": 1, "L": 0.6, "D": 0.5, "A": 0},
    "misconceptions": [], "bloom_level": "понимание", "feedback_student": "Неплохо.",
    "confidence": 0.3,  # низкая уверенность — у студента ответ ушёл бы на проверку
})


@pytest.fixture
def db():
    storage = Storage(":memory:", b"secret")
    yield storage
    storage.close()


def _client(db, *contents: str) -> TestClient:
    app = create_app({QUESTION.id: QUESTION}, db=db, client=FakeClient(*contents),
                     use_embeddings=False, teacher_code=CODE)
    return TestClient(app)


def _as(c: TestClient, login: str) -> None:
    c.cookies.clear()
    assert c.post("/api/web/auth/login", json={"login": login, "password": PASSWORD}).is_success


def test_manual_question_draft_then_published(db) -> None:
    with _client(db, ASSESS, ASSESS) as c:
        register(c, "teacher", "teacher", CODE)
        created = c.post(f"{T}/questions", json=NEW)
        assert created.status_code == 201, created.text
        q = created.json()
        qid = q["id"]
        assert (q["status"], q["source"], q["editable"]) == ("draft", "manual", True)
        assert q["data"]["requirements"] == ["Опишите свойство кучи.", "Объясните оценку вставки."]
        assert q["data"]["material"] == NEW["reference_answer"]  # без материала — эталон

        register(c, "student1")
        assert [x["id"] for x in c.get("/api/web/questions").json()] == [QUESTION.id]
        assert c.get(f"/api/web/questions/{qid}").status_code == 404  # черновик не виден

        _as(c, "teacher")
        assert c.post(f"{T}/questions/{qid}/publish").json()["status"] == "published"
        # преподаватель может пройти вопрос сам — попытка не идёт на проверку и в статистику
        r = c.post(f"/api/web/questions/{qid}/answer", json={"answer": "Куча — дерево.",
                                                              "cycle": 1})
        assert r.status_code == 200 and db.next_review() is None
        assert c.get(f"{T}/questions/{qid}").json()["editable"]

        _as(c, "student1")
        ids = [x["id"] for x in c.get("/api/web/questions").json()]
        assert ids == [QUESTION.id, qid]
        r = c.post(f"/api/web/questions/{qid}/answer", json={"answer": "Куча — дерево.",
                                                              "cycle": 1})
        assert r.status_code == 200 and db.next_review() is not None

        _as(c, "teacher")
        row = c.get(f"{T}/questions/{qid}").json()
        assert (row["students"], row["attempts"], row["editable"]) == (1, 1, False)
        # студенты уже отвечали — рубрику не меняем, вопрос не снимаем и не удаляем
        assert c.put(f"{T}/questions/{qid}", json=NEW).status_code == 409
        assert c.post(f"{T}/questions/{qid}/unpublish").status_code == 409
        assert c.delete(f"{T}/questions/{qid}").status_code == 409
    assert qid in db.published_questions()


def test_edit_unpublish_delete_draft(db) -> None:
    with _client(db) as c:
        register(c, "teacher", "teacher", CODE)
        qid = c.post(f"{T}/questions", json=NEW).json()["id"]
        changed = c.put(f"{T}/questions/{qid}", json={**NEW, "title": "Куча"}).json()
        assert changed["data"]["title"] == "Куча" and changed["data"]["id"] == qid
        c.post(f"{T}/questions/{qid}/publish")
        assert c.post(f"{T}/questions/{qid}/unpublish").json()["status"] == "draft"
        assert c.delete(f"{T}/questions/{qid}").status_code == 204
        assert c.get(f"{T}/questions/{qid}").status_code == 404
        assert c.post(f"{T}/questions/{qid}/publish").status_code == 404


def test_validation_messages_in_russian(db) -> None:
    with _client(db) as c:
        register(c, "teacher", "teacher", CODE)
        cases = [
            ({"concepts": []}, "Понятия"),
            ({"title": "x" * 41}, "Название: не длиннее 40"),
            ({"relations": [{"source": "c1", "label": "ведёт к", "target": "c9"}]},
             "неизвестные понятия"),
            ({"misconceptions": [{"id": "m1", "text": "…", "severity": 2}]}, "тяжесть"),
            ({"reference_answer": ""}, "Эталонный ответ: не заполнено"),
        ]
        for patch, expected in cases:
            r = c.post(f"{T}/questions", json={**NEW, **patch})
            assert r.status_code == 422 and expected in r.json()["detail"], (patch, r.text)
    assert db.course_questions() == []


def test_yaml_questions_are_read_only(db) -> None:
    with _client(db) as c:
        register(c, "teacher", "teacher", CODE)
        rows = c.get(f"{T}/questions").json()
        assert rows[0]["id"] == QUESTION.id and rows[0]["status"] == "file"
        assert not rows[0]["editable"]
        detail = c.get(f"{T}/questions/{QUESTION.id}").json()
        assert detail["data"]["reference_answer"]  # можно посмотреть и сделать копию
        assert c.put(f"{T}/questions/{QUESTION.id}", json=NEW).status_code == 409
        assert c.delete(f"{T}/questions/{QUESTION.id}").status_code == 409


def test_drafts_from_lecture(db) -> None:
    with _client(db, PLAN, GENERATED, GENERATED) as c:
        register(c, "teacher", "teacher", CODE)
        r = c.post(f"{T}/generate", data={"topic": "Стек и очередь", "count": "3"},
                   files={"file": ("lecture.txt", LECTURE.encode(), "text/plain")})
        assert r.status_code == 201, r.text
        rows = r.json()
        assert len(rows) == 2 and {x["status"] for x in rows} == {"draft"}
        assert {x["source"] for x in rows} == {"lecture"} and rows[0]["id"] != rows[1]["id"]
        assert rows[0]["topic"] == "Стек и очередь"
        detail = c.get(f"{T}/questions/{rows[0]['id']}").json()
        assert detail["data"]["concepts"][0]["id"] == "lifo"
        assert c.post(f"{T}/generate", data={"topic": " "}).status_code == 422
    assert db.published_questions() == {}  # без проверки преподавателем студенты не видят
