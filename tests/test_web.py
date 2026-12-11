"""D5-9: веб-интерфейс студента — сессия, формирующий цикл, картинки, проверка."""
import json

import pytest
from conftest import FakeClient, authed_client, register
from test_bot import LLM_JSON, QUESTION

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from api.app import create_app
from core.formative import MAX_ATTEMPTS
from storage import Storage

ANSWER = "Хеш-таблица всегда работает за O(1), коллизий не бывает."
FULL = json.dumps({
    **LLM_JSON, "misconceptions": [], "confidence": 0.95,
    "concepts": [{"id": c.id, "status": "covered"} for c in QUESTION.concepts],
    "criteria": {"C": 1, "R": 1, "L": 1, "D": 1, "A": 1},
})
PARTIAL = json.dumps(LLM_JSON)
BASE = f"/api/web/questions/{QUESTION.id}"


@pytest.fixture
def db():
    storage = Storage(":memory:", b"secret")
    yield storage
    storage.close()


def _client(db, *contents: str) -> tuple[TestClient, FakeClient]:
    fake = FakeClient(*contents)
    app = create_app({QUESTION.id: QUESTION}, db=db, client=fake, use_embeddings=False)
    return authed_client(app), fake


def _answer(c: TestClient, cycle: int, text: str = ANSWER):
    return c.post(f"{BASE}/answer", json={"answer": text, "cycle": cycle})


def test_index_and_static_served(db) -> None:
    with _client(db)[0] as c:
        page = c.get("/")
        assert page.status_code == 200 and "/static/app.js" in page.text
        assert c.get("/static/app.js").status_code == 200
        css = c.get("/static/style.css")
        assert css.status_code == 200
        # D5-14: браузер сверяет файлы при каждом открытии — новый дизайн виден сразу
        assert page.headers["cache-control"] == css.headers["cache-control"] == "no-cache"
        again = c.get("/static/style.css", headers={"If-None-Match": css.headers["etag"]})
        assert again.status_code == 304  # не изменился — тело не передаётся
        assert c.get("/static/fonts/golos-text-cyrillic.woff2").status_code == 200


def test_web_needs_login(db) -> None:
    app = create_app({QUESTION.id: QUESTION}, db=db, use_embeddings=False)
    with TestClient(app) as c:
        for url in ("/api/web/questions", BASE, "/api/web/practice"):
            assert c.get(url).status_code == 401
        r = register(c)
        assert "fa_auth" in r.cookies and "httponly" in r.headers["set-cookie"].lower()
        assert c.get("/api/web/questions").json()[0]["progress"] is None


def test_attempts_then_reference(db) -> None:
    c, fake = _client(db, *[PARTIAL] * (MAX_ATTEMPTS + 1))
    with c:
        state = c.get(BASE).json()
        assert (state["cycle"], state["attempts"], state["final"]) == (1, [], False)
        assert state["reference_answer"] is None and state["max_attempts"] == MAX_ATTEMPTS
        assert state["question"]["requirements"] == QUESTION.requirements

        one = _answer(c, 1).json()
        assert [a["attempt"] for a in one["attempts"]] == [1] and not one["final"]
        a1 = one["attempts"][0]
        assert a1["previous_score"] is None and a1["review"]["status"] == "pending"
        assert {x["status"] for x in a1["concepts"]} >= {"covered", "partial", "wrong"}
        assert a1["misconceptions"][0]["quote"] == "всегда <O(1)>"  # как есть, экранирует страница
        assert one["reference_answer"] is None

        two = _answer(c, 1).json()
        a2 = two["attempts"][1]
        assert a2["previous_score"] == a1["score"] and all(
            x["delta"] == 0 for x in a2["criteria"])
        assert two["reference_answer"] is None

        for _ in range(MAX_ATTEMPTS - 2):
            last = _answer(c, 1)
        assert last.status_code == 200
        final = last.json()
        assert final["final"] and final["reference_answer"] == QUESTION.reference_answer.strip()
        assert final["question"]["progress"] == {
            "attempts": MAX_ATTEMPTS, "max_attempts": MAX_ATTEMPTS, "final": True,
            "grade5": a1["grade5"], "score": a1["score"]}

        assert _answer(c, 1).status_code == 409  # цикл закончен
        again = _answer(c, final["next_cycle"]).json()  # «Пройти заново»
        assert again["cycle"] == 2 and len(again["attempts"]) == 1
    assert len(fake.calls) == MAX_ATTEMPTS + 1


def test_student_view_hides_teacher_data(db) -> None:
    c, _ = _client(db, PARTIAL)
    with c:
        text = _answer(c, 1).text
    for hidden in ("Типичная ошибка", "note_teacher", "confidence", "review_reasons", "c_emb"):
        assert hidden not in text


def test_full_answer_finishes_cycle_early(db) -> None:
    c, _ = _client(db, FULL)
    with c:
        state = _answer(c, 1).json()
    assert state["attempts"][0]["verdict"] == "полный" and state["final"]
    assert state["reference_answer"]


def test_failed_attempts_are_not_counted(db) -> None:
    c, fake = _client(db, "не json", "{}", PARTIAL)
    with c:
        short = _answer(c, 1, " ")
        assert short.status_code == 422 and "detail" in short.json()
        broken = _answer(c, 1)
        assert broken.status_code == 502 and "попробуйте" in broken.json()["detail"]
        assert c.get(BASE).json()["attempts"] == []  # ни одна попытка не потрачена
        assert _answer(c, 1).status_code == 200
        assert _answer(c, 5).status_code == 409  # такого цикла нет
    assert len(fake.calls) == 3


def test_images_only_for_own_attempts(db) -> None:
    c, _ = _client(db, PARTIAL, PARTIAL)
    with c:
        state = _answer(c, 1).json()
        state = _answer(c, 1).json()
        a2 = state["attempts"][1]
        for url in (a2["radar_url"], a2["graph_url"]):
            r = c.get(url)
            assert r.status_code == 200 and r.content.startswith(b"\x89PNG")
        assert c.get(f"{BASE}/cycles/1/attempts/3/radar.png").status_code == 404
        assert c.get(f"{BASE}/cycles/1/attempts/1/other.png").status_code == 404
        c.cookies.clear()
        assert c.get(a2["radar_url"]).status_code == 401  # без входа
        register(c, "student2")
        assert c.get(a2["radar_url"]).status_code == 404  # чужая попытка


def test_teacher_review_visible_and_attempts_in_stats(db) -> None:
    c, _ = _client(db, PARTIAL)
    with c:
        _answer(c, 1)
        item = db.next_review()
        assert item is not None and item.question_id == QUESTION.id
        db.resolve_review(item.review_id, "teacher", "changed", 4, "Неплохо, но про цепочки.")
        review = c.get(BASE).json()["attempts"][0]["review"]
    assert review == {"status": "changed", "grade5": 4, "comment": "Неплохо, но про цепочки."}
    assert len(db.student_histories(QUESTION.id)) == 1  # веб-студент виден в статистике
    assert db.next_cycle(db.web_user_key("x" * 32), QUESTION.id) == 1


def test_web_needs_database() -> None:
    app = create_app({QUESTION.id: QUESTION}, db=None, use_embeddings=False)
    with TestClient(app) as c:
        assert c.get("/api/web/questions").status_code == 503
        assert c.get("/questions").status_code == 200  # HTTP API без базы работает
