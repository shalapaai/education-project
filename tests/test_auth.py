"""D5-11: вход в веб — регистрация студента и преподавателя, сессия, защита от подбора."""
import pytest
from conftest import PASSWORD, register
from test_bot import QUESTION

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api import auth
from api.app import create_app
from storage import Storage

CODE = "teacher-code-42"


@pytest.fixture
def db():
    storage = Storage(":memory:", b"secret")
    yield storage
    storage.close()


def _client(db, code: str = CODE) -> TestClient:
    return TestClient(create_app({QUESTION.id: QUESTION}, db=db, use_embeddings=False,
                                 teacher_code=code))


def _login(c: TestClient, login: str, password: str = PASSWORD):
    return c.post("/api/web/auth/login", json={"login": login, "password": password})


def test_register_login_logout(db) -> None:
    with _client(db) as c:
        assert c.get("/api/web/auth/me").status_code == 401
        assert register(c, "Ivan.Petrov").json() == {
            "login": "Ivan.Petrov", "role": "student", "full_name": "Тест Тестов",
            "group_id": None, "group": None}
        assert c.get("/api/web/auth/me").json()["role"] == "student"
        assert c.post("/api/web/auth/logout").status_code == 204
        assert c.get("/api/web/auth/me").status_code == 401
        assert _login(c, "ivan.petrov").status_code == 200  # логин без учёта регистра
        assert c.get("/api/web/questions").status_code == 200
        token = c.cookies["fa_auth"]
        c.post("/api/web/auth/logout")
        c.cookies.set("fa_auth", token)
        assert c.get("/api/web/auth/me").status_code == 401  # сессия удалена из базы


def test_password_is_hashed(db) -> None:
    with _client(db) as c:
        register(c, "anna")
    _, stored = db.account_by_login("anna")
    assert stored.startswith("scrypt$") and PASSWORD not in stored
    assert auth.verify_password(PASSWORD, stored) and not auth.verify_password("x", stored)
    assert not auth.verify_password(PASSWORD, "мусор")
    row = db.conn.execute("SELECT token_hash FROM sessions").fetchone()
    assert len(row["token_hash"]) == 64  # в базе хеш токена, а не сам токен


def test_bad_registrations(db) -> None:
    with _client(db) as c:
        register(c, "anna")
        bad = [
            ({"login": "ANNA"}, 409),  # занят, регистр не важен
            ({"login": "ан"}, 422),
            ({"login": "<script>"}, 422),
            ({"login": "boris", "password": "short"}, 422),
            ({"login": "boris", "role": "teacher", "teacher_code": "wrong"}, 403),
            ({"login": "boris", "role": "admin"}, 422),
            ({"login": "boris", "full_name": " Б "}, 422),  # без ФИО
            ({"login": "boris", "group_id": 7}, 422),  # нет такой группы
        ]
        for patch, status in bad:
            body = {"login": "x", "password": PASSWORD, "full_name": "Борис Б.", **patch}
            r = c.post("/api/web/auth/register", json=body)
            assert r.status_code == status, (patch, r.text)
            assert isinstance(r.json()["detail"], str) or status == 422


def test_teacher_needs_code(db) -> None:
    with _client(db, code="") as c:
        r = c.post("/api/web/auth/register", json={
            "login": "teacher", "password": PASSWORD, "role": "teacher", "teacher_code": ""})
        assert r.status_code == 403 and "закрыта" in r.json()["detail"]
    with _client(db) as c:
        register(c, "teacher", "teacher", CODE)
        me = c.get("/api/web/auth/me").json()
        assert (me["login"], me["role"], me["group"]) == ("teacher", "teacher", None)
        assert c.get("/api/web/teacher/questions").status_code == 200
    key = db.account_by_login("teacher")[0].user_key
    assert db.conn.execute("SELECT role FROM users WHERE user_key = ?", (key,)).fetchone()[0] \
        == "teacher"  # попытки преподавателя не идут в статистику


def test_student_has_no_teacher_routes(db) -> None:
    with _client(db) as c:
        register(c)
        assert c.get("/api/web/teacher/questions").status_code == 403
        assert c.post("/api/web/teacher/generate", data={"topic": "Стек"}).status_code == 403


def test_bruteforce_is_throttled(db, monkeypatch) -> None:
    with _client(db) as c:
        register(c, "anna")
        c.cookies.clear()
        for _ in range(auth.MAX_FAILED):
            assert _login(c, "anna", "wrong-password").status_code == 401
        assert _login(c, "anna").status_code == 429  # даже с верным паролем — подождать
        assert _login(c, "nobody", "whatever1").status_code == 401  # неизвестный логин
        monkeypatch.setattr(auth, "LOCK_SECONDS", 0)
        assert _login(c, "anna").status_code == 200


def test_anonymous_history_is_kept(db) -> None:
    """Студент прошлой версии веба (cookie fa_session) не теряет попытки при регистрации."""
    from test_storage import evaluation

    session = "a" * 32
    old_key = db.ensure_web_user(session)
    db.save_attempt(old_key, QUESTION.id, 1, evaluation(0.5), "test")
    with _client(db) as c:
        c.cookies.set("fa_session", session)
        r = register(c, "veteran")
        assert "fa_session" in r.headers.get("set-cookie", "")  # анонимная cookie стирается
        card = c.get("/api/web/questions").json()[0]
    assert db.account_by_login("veteran")[0].user_key == old_key
    assert card["progress"]["attempts"] == 1
