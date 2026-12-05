"""Экспорт оценок в CSV (D3-5) — для журнала и для своих таблиц.

Два файла:
- журнал: строка — студент, столбец — вопрос, в ячейке итоговая оценка последней
  попытки (исправленная преподавателем, если он её менял);
- попытки: все попытки подробно — балл системы, вердикт, итог проверки.

Имён в базе нет (только псевдонимы), поэтому студент подписан коротким псевдонимом —
тем же, что в /review и на тепловой карте /stats. Формат — под русский Excel:
разделитель «;», UTF-8 с BOM.
"""
import csv
import io

from storage.db import Storage

DELIMITER = ";"

ATTEMPT_FIELDS = ["студент", "вопрос", "цикл", "попытка", "дата (UTC)", "балл системы",
                  "оценка системы", "вердикт", "проверка", "оценка преподавателя",
                  "итоговая оценка"]
REVIEW_LABELS = {"pending": "ждёт", "agreed": "согласен", "changed": "изменена",
                 "commented": "комментарий"}


def _csv(rows: list[list[object]]) -> bytes:
    buf = io.StringIO()
    csv.writer(buf, delimiter=DELIMITER, lineterminator="\r\n").writerows(rows)
    return buf.getvalue().encode("utf-8-sig")


def attempt_rows(db: Storage) -> list[dict[str, object]]:
    rows = db.conn.execute(
        "SELECT a.user_key, a.question_id, a.cycle, a.attempt_no, a.created_at, "
        "e.score, e.grade5, e.verdict, r.status AS review, r.new_grade5 "
        "FROM attempts a JOIN evaluations e ON e.attempt_id = a.id "
        "JOIN users u ON u.user_key = a.user_key "
        "LEFT JOIN teacher_reviews r ON r.attempt_id = a.id "
        "WHERE u.role = 'student' ORDER BY a.id"
    ).fetchall()
    return [
        {"student": r["user_key"][:6], "question_id": r["question_id"], "cycle": r["cycle"],
         "attempt_no": r["attempt_no"], "created_at": r["created_at"], "score": r["score"],
         "grade5": r["grade5"], "verdict": r["verdict"], "review": r["review"],
         "teacher_grade5": r["new_grade5"],
         "final_grade5": r["new_grade5"] if r["new_grade5"] is not None else r["grade5"]}
        for r in rows
    ]


def attempts_csv(db: Storage, titles: dict[str, str]) -> bytes:
    rows = [ATTEMPT_FIELDS] + [
        [r["student"], titles.get(r["question_id"], r["question_id"]), r["cycle"],
         r["attempt_no"], r["created_at"].replace("T", " ").removesuffix("+00:00"),
         f"{r['score']:.1f}".replace(".", ","), r["grade5"], r["verdict"],
         REVIEW_LABELS.get(r["review"], ""), r["teacher_grade5"] or "", r["final_grade5"]]
        for r in attempt_rows(db)
    ]
    return _csv(rows)


def journal_csv(db: Storage, titles: dict[str, str]) -> bytes:
    """Итоговая оценка последней попытки по каждому вопросу; пусто — не отвечал."""
    last: dict[tuple[str, str], int] = {}
    for r in attempt_rows(db):  # по порядку попыток — последняя перезапишет предыдущие
        last[(r["student"], r["question_id"])] = r["final_grade5"]
    students = sorted({s for s, _ in last})
    header = ["студент", *titles.values()]
    rows = [[s, *(last.get((s, qid), "") for qid in titles)] for s in students]
    return _csv([header, *rows])
