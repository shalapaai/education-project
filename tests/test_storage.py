"""D3-1: хранилище — псевдонимы, циклы попыток, заявки на проверку."""
import sqlite3
from pathlib import Path

import pytest

from core.models import LLMAssessment
from core.questions import load_question
from core.scoring import build_evaluation
from storage import Storage, load_secret

QUESTION = load_question(Path(__file__).parent / "fixtures" / "questions" / "hash_table.yaml")


def evaluation(c: float, confidence: float = 0.9, answer: str = "ответ"):
    llm = LLMAssessment(concepts=[], criteria={"C": c, "R": c, "L": c, "D": c, "A": 0},
                        bloom_level="понимание", feedback_student="…", confidence=confidence)
    return build_evaluation(QUESTION, answer, llm)


@pytest.fixture
def db():
    return Storage(":memory:", b"secret")


def test_pseudonym_is_stable_and_not_the_id(db) -> None:
    key = db.ensure_user(123456789)
    assert key == db.user_key(123456789) and "123456789" not in key
    assert key != Storage(":memory:", b"other").user_key(123456789)  # зависит от секрета
    db.ensure_user(123456789, "teacher")  # роль обновляется, дубля нет
    rows = db.conn.execute("SELECT role FROM users").fetchall()
    assert [r["role"] for r in rows] == ["teacher"]


def test_cycles_and_history(db) -> None:
    key = db.ensure_user(1)
    assert db.latest_cycle(key, QUESTION.id) is None and db.next_cycle(key, QUESTION.id) == 1
    first = db.save_attempt(key, QUESTION.id, 1, evaluation(0.2, answer="первый"), "m")
    second = db.save_attempt(key, QUESTION.id, 1, evaluation(0.5, answer="второй"), "m")
    assert (first.attempt_no, second.attempt_no) == (1, 2)
    cycle, history = db.latest_cycle(key, QUESTION.id)
    assert cycle == 1 and [e.answer for e in history] == ["первый", "второй"]
    assert history[1].criteria.C == 0.5  # Evaluation восстановлена целиком
    assert db.next_cycle(key, QUESTION.id) == 2
    assert db.latest_cycle(db.ensure_user(2), QUESTION.id) is None  # чужие попытки не видны


def test_flagged_attempt_creates_review_with_chat_id(db) -> None:
    key = db.ensure_user(1)
    plain = db.save_attempt(key, QUESTION.id, 1, evaluation(0.8), "m", chat_id=555)
    flagged = db.save_attempt(key, QUESTION.id, 1, evaluation(0.8, confidence=0.3), "m",
                              chat_id=555)
    assert plain.review_id is None and flagged.review_id is not None
    assert db.pending_reviews_count() == 1
    row = db.conn.execute("SELECT * FROM teacher_reviews").fetchone()
    assert row["status"] == "pending" and row["notify_chat_id"] == 555
    assert "не уверена" in row["reasons"]


def test_failed_save_rolls_back(db) -> None:
    key = db.ensure_user(1)
    db.save_attempt(key, QUESTION.id, 1, evaluation(0.5), "m")
    db.conn.execute("DROP TABLE evaluations")  # вставка оценки упадёт
    with pytest.raises(sqlite3.OperationalError):
        db.save_attempt(key, QUESTION.id, 1, evaluation(0.5), "m")
    assert db.conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0] == 1


def test_persists_on_disk(tmp_path) -> None:
    path = tmp_path / "bot.db"
    secret = load_secret(None, path)
    assert (tmp_path / "bot.db.secret").stat().st_mode & 0o777 == 0o600
    assert load_secret(None, path) == secret  # второй запуск — тот же секрет
    assert load_secret("из-env", path) == "из-env".encode()

    first = Storage(path, secret)
    key = first.ensure_user(42)
    first.save_attempt(key, QUESTION.id, 1, evaluation(0.4), "m")
    first.close()
    again = Storage(path, secret)
    assert again.user_key(42) == key
    assert len(again.latest_cycle(key, QUESTION.id)[1]) == 1
