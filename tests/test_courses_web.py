"""D5-12: курсы преподавателей, учебные группы, ФИО — кто какие вопросы видит."""
import sqlite3

import pytest
from conftest import PASSWORD, FakeClient, register
from test_bot import QUESTION
from test_teacher_web import ASSESS, CODE, NEW, T

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api.app import create_app
from storage import Storage


@pytest.fixture
def db():
    storage = Storage(":memory:", b"secret")
    yield storage
    storage.close()


def _client(db, *contents: str) -> TestClient:
    return TestClient(create_app({QUESTION.id: QUESTION}, db=db, client=FakeClient(*contents),
                                 use_embeddings=False, teacher_code=CODE))


def _as(c: TestClient, login: str) -> None:
    c.cookies.clear()
    assert c.post("/api/web/auth/login", json={"login": login, "password": PASSWORD}).is_success


def _ids(c: TestClient) -> list[str]:
    return [q["id"] for q in c.get("/api/web/questions").json()]


def _question(c: TestClient, course: int, groups: list[int] = (), publish: bool = True) -> str:
    r = c.post(f"{T}/questions", json={**NEW, "course_id": course, "group_ids": list(groups)})
    assert r.status_code == 201, r.text
    qid = r.json()["id"]
    if publish:
        assert c.post(f"{T}/questions/{qid}/publish").status_code == 200
    return qid


def _setup(c: TestClient) -> dict:
    """Преподаватель Иванова: группы ПС-21 и ИВТ-22; курс для ПС-21 с вопросом для курса и
    вопросом только для ИВТ-22; открытый курс. Студенты обеих групп."""
    register(c, "ivanova", "teacher", CODE, full_name="Иванова Анна Петровна")
    ps = c.post(f"{T}/groups", json={"name": " ПС-21 "}).json()
    ivt = c.post(f"{T}/groups", json={"name": "ИВТ-22"}).json()
    assert ps["name"] == "ПС-21"
    course = c.post(f"{T}/courses", json={
        "title": "Алгоритмы", "description": "Весенний семестр", "group_ids": [ps["id"]]}).json()
    assert course["group_ids"] == [ps["id"]]
    opened = c.post(f"{T}/courses", json={"title": "Открытые вопросы"}).json()
    ids = {"ps": ps["id"], "ivt": ivt["id"], "course": course["id"], "open": opened["id"]}
    ids["q_course"] = _question(c, course["id"])
    ids["q_ivt"] = _question(c, course["id"], [ivt["id"]])
    ids["q_open"] = _question(c, opened["id"])
    ids["q_draft"] = _question(c, opened["id"], publish=False)
    c.cookies.clear()
    register(c, "anna", group_id=ps["id"], full_name="Анна Смирнова")
    c.cookies.clear()
    register(c, "boris", group_id=ivt["id"], full_name="Борис Котов")
    return ids


def test_registration_with_name_and_group(db) -> None:
    with _client(db) as c:
        assert c.get("/api/web/auth/groups").json() == []  # групп нет — можно без группы
        register(c, "early")
        _as(c, "early")
        register(c, "teacher", "teacher", CODE)
        g = c.post(f"{T}/groups", json={"name": "ПС-21"}).json()
        assert c.post(f"{T}/groups", json={"name": "пс-21"}).status_code == 409
        assert c.post(f"{T}/groups", json={"name": "  "}).status_code == 422
        c.cookies.clear()
        assert c.get("/api/web/auth/groups").json() == [{"id": g["id"], "name": "ПС-21"}]
        body = {"login": "anna", "password": PASSWORD, "full_name": "Анна Смирнова"}
        r = c.post("/api/web/auth/register", json=body)
        assert r.status_code == 422 and "группу" in r.json()["detail"]
        me = register(c, "anna", group_id=g["id"], full_name="  Анна   Смирнова ").json()
        assert (me["full_name"], me["group"]) == ("Анна Смирнова", "ПС-21")
        assert c.get(f"{T}/groups").status_code == 403  # группы ведёт преподаватель

        # профиль: студент без группы (зарегистрировался до групп) выбирает её
        _as(c, "early")
        r = c.put("/api/web/auth/me", json={"full_name": "Ранний Студент", "group_id": None})
        assert r.status_code == 422
        me = c.put("/api/web/auth/me", json={"full_name": "Ранний Студент",
                                             "group_id": g["id"]}).json()
        assert me["group_id"] == g["id"] and c.get("/api/web/auth/me").json()["group"] == "ПС-21"


def test_students_see_questions_of_their_group(db) -> None:
    with _client(db) as c:
        ids = _setup(c)
        _as(c, "anna")  # ПС-21
        assert _ids(c) == [QUESTION.id, ids["q_course"], ids["q_open"]]
        cards = {q["id"]: q for q in c.get("/api/web/questions").json()}
        assert cards[QUESTION.id]["course"] is None  # общий курс из YAML
        assert cards[ids["q_course"]]["course"] == {
            "id": ids["course"], "title": "Алгоритмы", "description": "Весенний семестр",
            "teacher": "Иванова Анна Петровна"}
        assert c.get(f"/api/web/questions/{ids['q_ivt']}").status_code == 404
        assert c.get(f"/api/web/questions/{ids['q_draft']}").status_code == 404

        _as(c, "boris")  # ИВТ-22: курс не его, но один вопрос адресован его группе
        assert _ids(c) == [QUESTION.id, ids["q_ivt"], ids["q_open"]]

        c.cookies.clear()  # публичный API — только вопросы для всех
        assert [q["id"] for q in c.get("/questions").json()] == [QUESTION.id, ids["q_open"]]
        assert c.get(f"/questions/{ids['q_course']}").status_code == 404
    assert [i.question.id for i in db.visible_questions(None)] == [ids["q_open"]]


def test_teachers_do_not_see_each_others_courses(db) -> None:
    with _client(db) as c:
        ids = _setup(c)
        c.cookies.clear()
        register(c, "petrov", "teacher", CODE, full_name="Петров Олег")
        assert c.get(f"{T}/courses").json() == []
        assert [r["id"] for r in c.get(f"{T}/questions").json()] == [QUESTION.id]
        q = ids["q_course"]
        assert c.get(f"{T}/questions/{q}").status_code == 404
        body = {**NEW, "course_id": ids["course"]}
        assert c.put(f"{T}/questions/{q}", json=body).status_code == 404
        assert c.post(f"{T}/questions/{ids['q_draft']}/publish").status_code == 404
        assert c.put(f"{T}/questions/{q}/groups", json={"group_ids": []}).status_code == 404
        assert c.delete(f"{T}/questions/{q}").status_code == 404
        assert c.post(f"{T}/questions", json=body).status_code == 404  # в чужой курс
        assert c.put(f"{T}/courses/{ids['course']}", json={"title": "x"}).status_code == 404
        assert c.delete(f"{T}/courses/{ids['open']}").status_code == 404
        assert _ids(c) == [QUESTION.id]  # как студент видит только общий курс и свои

        own = c.post(f"{T}/courses", json={"title": "Мой курс"}).json()
        mine = _question(c, own["id"])
        assert [r["id"] for r in c.get(f"{T}/questions").json()] == [QUESTION.id, mine]
        _as(c, "ivanova")
        assert mine not in [r["id"] for r in c.get(f"{T}/questions").json()]
        assert [x["title"] for x in c.get(f"{T}/courses").json()] == ["Алгоритмы",
                                                                       "Открытые вопросы"]


def test_audience_changes_after_answers_and_roster(db) -> None:
    with _client(db, ASSESS) as c:
        ids = _setup(c)
        q = ids["q_course"]
        _as(c, "anna")
        r = c.post(f"/api/web/questions/{q}/answer", json={"answer": "Куча — дерево.",
                                                           "cycle": 1})
        assert r.status_code == 200

        _as(c, "ivanova")
        roster = c.get(f"{T}/groups/{ids['ps']}").json()
        assert roster["name"] == "ПС-21" and roster["students"] == 1
        (anna,) = roster["students_list"]
        assert (anna["full_name"], anna["login"], anna["questions"], anna["attempts"]) == \
            ("Анна Смирнова", "anna", 1, 1)
        assert anna["avg_score"] > 0 and anna["last_at"]

        # рубрику менять нельзя, а кому показывать — можно
        assert c.put(f"{T}/questions/{q}", json={**NEW, "course_id": ids["course"]}
                     ).status_code == 409
        r = c.put(f"{T}/questions/{q}/groups", json={"group_ids": [ids["ivt"]]})
        assert r.status_code == 200 and r.json()["group_ids"] == [ids["ivt"]]
        assert c.put(f"{T}/questions/{q}/groups", json={"group_ids": [999]}).status_code == 422
        assert c.put(f"{T}/questions/{QUESTION.id}/groups", json={"group_ids": []}
                     ).status_code == 409
        # курс с вопросами и группу со студентами не удалить; пустые — можно
        assert c.delete(f"{T}/courses/{ids['course']}").status_code == 409
        assert c.delete(f"{T}/groups/{ids['ps']}").status_code == 409
        empty = c.post(f"{T}/groups", json={"name": "Пустая"}).json()
        assert c.delete(f"{T}/groups/{empty['id']}").status_code == 204
        spare = c.post(f"{T}/courses", json={"title": "Черновой"}).json()
        assert c.delete(f"{T}/courses/{spare['id']}").status_code == 204

        _as(c, "anna")
        assert q not in _ids(c)
        _as(c, "boris")
        assert q in _ids(c)
        c.cookies.clear()
        register(c, "petrov", "teacher", CODE, full_name="Петров Олег")
        roster = c.get(f"{T}/groups/{ids['ps']}").json()  # чужие курсы в счёт не идут
        assert roster["students_list"][0]["attempts"] == 0
    from test_storage import evaluation

    anna = db.account_by_login("anna")[0].user_key
    db.save_attempt(anna, QUESTION.id, 1, evaluation(0.5), "test")  # общий курс — у всех
    petrov = db.account_by_login("petrov")[0].user_key
    (row,) = db.group_students(ids["ps"], petrov)
    assert (row.questions, row.attempts) == (1, 1)
    ivanova = db.account_by_login("ivanova")[0].user_key
    assert db.group_students(ids["ps"], ivanova)[0].questions == 2


def test_migration_from_v5(tmp_path) -> None:
    """База D5-11: вопросы без курса, учётные записи без ФИО."""
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE users (user_key TEXT PRIMARY KEY, role TEXT NOT NULL DEFAULT 'student',
                            created_at TEXT NOT NULL);
        CREATE TABLE accounts (id INTEGER PRIMARY KEY, login TEXT NOT NULL UNIQUE COLLATE NOCASE,
            password_hash TEXT NOT NULL, user_key TEXT NOT NULL UNIQUE, role TEXT NOT NULL,
            created_at TEXT NOT NULL);
        CREATE TABLE course_questions (id TEXT PRIMARY KEY, status TEXT NOT NULL DEFAULT 'draft',
            source TEXT NOT NULL DEFAULT 'manual', data TEXT NOT NULL, created_by TEXT,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
        INSERT INTO users VALUES ('tkey', 'teacher', '2026-01-01');
        INSERT INTO accounts VALUES (1, 'teacher', 'x', 'tkey', 'teacher', '2026-01-01');
    """)
    conn.execute("INSERT INTO course_questions VALUES ('qold', 'published', 'manual', ?, "
                 "'tkey', '2026-01-01', '2026-01-01')",
                 (QUESTION.model_copy(update={"id": "qold"}).model_dump_json(),))
    conn.commit()
    conn.close()

    db = Storage(path, b"secret")
    (course,) = db.courses(owner_key="tkey")
    assert (course.title, course.group_ids, course.questions) == ("Мои вопросы", [], 1)
    assert db.course_question("qold").course_id == course.course_id
    assert [i.question.id for i in db.visible_questions(None)] == ["qold"]  # как раньше — всем
    assert db.account_by_login("teacher")[0].full_name == ""
    db.close()
    assert Storage(path, b"secret").courses()[0].course_id == course.course_id  # повторно — тот же
