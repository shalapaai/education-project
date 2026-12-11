"""Демо-база (scripts/demo_data.py): группы, курсы, история попыток, очередь, черновик."""
import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("demo_data", ROOT / "scripts" / "demo_data.py")
demo = importlib.util.module_from_spec(spec)
spec.loader.exec_module(demo)

from api.auth import verify_password
from storage import Storage, load_secret


def key_of(db: Storage, login: str) -> str:
    return db.account_by_login(login)[0].user_key


def _run(monkeypatch, *args: str) -> None:
    monkeypatch.setattr(sys, "argv", ["demo_data.py", *args])
    demo.main()


@pytest.mark.skipif(not demo.EVALUATIONS.exists(), reason="нет eval/results — python -m eval.run_eval")
def test_demo_database(tmp_path, monkeypatch, capsys) -> None:
    path = tmp_path / "demo.db"
    _run(monkeypatch, "--db", str(path))
    assert "teacher / teacher-demo" in capsys.readouterr().out
    db = Storage(path, load_secret(None, path))
    try:
        account, stored = db.account_by_login("teacher")
        assert account.role == "teacher" and verify_password("teacher-demo", stored)
        assert db.students_count() == len(demo.STUDENTS)
        assert db.pending_reviews_count() > 0  # решения — за преподавателем
        assert db.published_questions() == {}
        draft = db.course_question("qdemo_heap")
        assert draft.status == "draft"
        assert [c.title for c in db.courses(owner_key=key_of(db, "teacher"))] == \
            ["Структуры данных"]
        assert draft.course_id == db.courses(owner_key=key_of(db, "teacher"))[0].course_id
        assert db.courses(owner_key=key_of(db, "teacher2"))[0].questions == 0
        anna = db.account_by_login("anna")[0]
        assert (anna.full_name, anna.group) == ("Анна Смирнова", "ПС-21")
        roster = db.group_students(anna.group_id, key_of(db, "teacher"))
        assert len(roster) == 3 and all(s.attempts for s in roster)
        key = db.account_by_login("anna")[0].user_key
        cycle, history = db.latest_cycle(key, "hash_table")
        assert cycle == 1 and history[-1].score > history[0].score  # «было → стало»
        answers = {r[0] for r in db.conn.execute("SELECT answer FROM attempts")}
        synthetic = {r["text"] for r in demo.read_csv(demo.ANSWERS_CSV)}
        assert answers <= synthetic  # только синтетика датасета
    finally:
        db.close()
    with pytest.raises(SystemExit, match="уже есть"):
        _run(monkeypatch, "--db", str(path))


def test_refuses_bot_database(tmp_path, monkeypatch) -> None:
    with pytest.raises(SystemExit, match="рабочая база"):
        _run(monkeypatch, "--db", str(tmp_path / "bot.db"), "--force")
    assert not (tmp_path / "bot.db").exists()
