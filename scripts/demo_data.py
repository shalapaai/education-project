"""Демо-база для показа прототипа: группы, курсы, студенты с историей попыток, очередь.

  python scripts/demo_data.py            # создаёт data/demo.db (уже есть — откажется)
  python scripts/demo_data.py --force    # пересоздать
  DATABASE_PATH=data/demo.db python -m api      # веб на демо-базе
  DATABASE_PATH=data/demo.db python -m bot.main # бот на демо-базе

Без запросов к DeepSeek: попытки — синтетические ответы датасета (data/dataset/answers.csv,
source=synthetic) с оценками, которые система уже поставила при прогоне
`python -m eval.run_eval` (eval/results/evaluations.jsonl). Ответов реальных студентов
здесь нет.

Что появляется (все имена вымышленные):
- учебные группы ПС-21 и ИВТ-22; два преподавателя, у каждого свой курс для своей
  группы — так видно, что курсы преподавателей не смешиваются;
- студенты с ФИО, по трое в группе (логины и пароли печатаются);
- у студентов — циклы попыток по вопросам курса с «было → стало»: ответ становится
  полнее от попытки к попытке, цикл заканчивается полным ответом или на последней
  попытке; даты — за последнюю неделю;
- ответы, которые система отправила бы преподавателю, стоят в очереди проверки
  нерешёнными — решения принимает преподаватель на показе (агент оценок не выставляет);
- черновик вопроса «Двоичная куча» в курсе первого преподавателя — рубрика составлена
  агентом, поэтому это черновик: проверить и опубликовать его для группы — часть показа.
  Курс второго преподавателя пуст: вопросы туда добавляют на показе.

Рабочую базу бота (data/bot.db) скрипт не трогает и перезаписать её откажется.
"""
import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from api.auth import hash_password
from core.config import ROOT, get_settings
from core.formative import MAX_ATTEMPTS, is_final
from core.models import Evaluation, Question
from core.questions import load_questions
from eval.generate import ANSWERS_CSV, read_csv
from storage import Storage, load_secret

DEMO_DB = ROOT / "data" / "demo.db"
EVALUATIONS = ROOT / "eval" / "results" / "evaluations.jsonl"
MODEL = "demo (оценка из eval/results)"

TEACHER = ("teacher", "teacher-demo")
TEACHER_PASSWORD = TEACHER[1]
# логин → ФИО, курс и его группа (имена вымышленные)
TEACHERS = {
    "teacher": ("Иванова Мария Сергеевна", "Структуры данных", "ПС-21",
                ("Кучи, деревья и хеш-таблицы. Отвечайте своими словами — у каждого "
                 "вопроса несколько попыток.")),
    "teacher2": ("Петров Илья Андреевич", "Графы и кратчайшие пути", "ИВТ-22",
                 "Обходы графов, алгоритм Дейкстры и его ограничения."),
}
STUDENT_PASSWORD = "student-demo"
GROUPS = ("ПС-21", "ИВТ-22")

# путь студента по вопросу — типы синтетических ответов по попыткам; цикл обрывается
# на полном ответе (так работает формирующий цикл)
PATHS = {
    "сильный": ["partial", "full"],
    "растёт": ["water", "partial", "full"],
    "исправил заблуждение": ["misconception", "short_correct", "paraphrase", "full"],
    "путал связь": ["relation_error", "partial", "full"],
    "своими словами": ["paraphrase", "full"],
    "кратко": ["short_correct", "partial"],
    "не по теме": ["off_topic", "water", "partial"],
    "сразу полный": ["full"],
}
# студент → ФИО и группа (вымышленные)
NAMES = {
    "anna": ("Анна Смирнова", "ПС-21"), "boris": ("Борис Котов", "ПС-21"),
    "vera": ("Вера Лебедева", "ПС-21"), "gleb": ("Глеб Орлов", "ИВТ-22"),
    "dina": ("Дина Морозова", "ИВТ-22"), "egor": ("Егор Волков", "ИВТ-22"),
}
# студент → путь по каждому вопросу общего курса (None — не отвечал)
STUDENTS = {
    "anna": ["сильный", "своими словами", "сразу полный", "растёт", "сильный"],
    "boris": ["растёт", "путал связь", "кратко", "исправил заблуждение", None],
    "vera": ["исправил заблуждение", "сильный", "растёт", None, "своими словами"],
    "gleb": ["не по теме", "растёт", None, "путал связь", "растёт"],
    "dina": ["своими словами", None, "исправил заблуждение", "сильный", "путал связь"],
    "egor": ["кратко", "не по теме", "путал связь", None, "исправил заблуждение"],
}

DRAFT = {
    "id": "qdemo_heap", "title": "Двоичная куча", "topic": "Структуры данных",
    "question": "Как устроена двоичная куча и почему вставка в неё занимает O(log n)?",
    "requirements": ["Опишите свойство кучи.",
                     "Объясните, как новый элемент поднимается при вставке.",
                     "Оцените сложность вставки и объясните оценку."],
    "bloom_target": "понимание",
    "material": "Двоичная куча — полное двоичное дерево, в котором ключ родителя не больше "
                "ключей детей (min-куча). Её хранят в массиве: дети элемента i — 2i+1 и "
                "2i+2. При вставке элемент кладут в конец массива и просеивают вверх: "
                "меняют с родителем, пока свойство кучи нарушено. Дерево полное, его высота "
                "— log n, поэтому обменов не больше log n.",
    "reference_answer": "Двоичная куча — полное двоичное дерево, где родитель не больше "
                        "детей; хранится в массиве. Новый элемент кладут в конец и "
                        "поднимают, меняя с родителем, пока свойство не восстановится. "
                        "Высота полного дерева — log n, поэтому вставка — O(log n).",
    "concepts": [
        {"id": "heap_property", "name": "Свойство кучи",
         "description": "ключ родителя не больше ключей детей"},
        {"id": "sift_up", "name": "Просеивание вверх",
         "description": "новый элемент меняют с родителем, пока свойство нарушено"},
        {"id": "height", "name": "Высота полного дерева",
         "description": "полное двоичное дерево из n узлов имеет высоту log n"},
    ],
    "relations": [["sift_up", "восстанавливает", "heap_property"],
                  ["height", "ограничивает число обменов в", "sift_up"]],
    "misconceptions": [
        {"id": "sorted_array", "text": "Куча — это отсортированный массив", "severity": 0.6},
        {"id": "insert_o1", "text": "Вставка в кучу всегда O(1)", "severity": 0.5},
    ],
}


def load_evaluations(questions: dict[str, Question]) -> dict[tuple[str, str], Evaluation]:
    """(вопрос, тип ответа) → оценка; только синтетика и только совместимая с рубрикой."""
    if not EVALUATIONS.exists():
        raise SystemExit(f"Нет {EVALUATIONS.relative_to(ROOT)} — сначала "
                         "`python -m eval.run_eval` (с кешем бесплатно)")
    synthetic = {r["answer_id"]: r for r in read_csv(ANSWERS_CSV) if r["source"] == "synthetic"}
    result = {}
    for line in EVALUATIONS.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        item = synthetic.get(row["answer_id"])
        if item is None:  # ответы студентов в демо не берём
            continue
        e = Evaluation.model_validate(row["evaluation"])
        q = questions.get(e.question_id)
        if q is None or {c.id for c in e.llm.concepts} - {c.id for c in q.concepts}:
            continue  # рубрику вопроса поменяли после прогона
        result[(e.question_id, item["kind"])] = e
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--db", type=Path, default=DEMO_DB, help="куда писать (data/demo.db)")
    parser.add_argument("--force", action="store_true", help="пересоздать, если файл есть")
    args = parser.parse_args()
    path = args.db.resolve()
    if path == get_settings().database_path.resolve() or path.name == "bot.db":
        raise SystemExit("Это рабочая база бота — демо пишется только в отдельный файл")
    if path.exists():
        if not args.force:
            raise SystemExit(f"{path} уже есть — добавьте --force, чтобы пересоздать")
        for suffix in ("", "-wal", "-shm"):
            Path(f"{path}{suffix}").unlink(missing_ok=True)

    questions = load_questions()
    evaluations = load_evaluations(questions)
    db = Storage(path, load_secret(None, path))  # свой секрет рядом с демо-базой
    order = list(questions)

    groups = {name: db.create_group(name, None).group_id for name in GROUPS}
    teacher_hash = hash_password(TEACHER_PASSWORD)
    courses = {}
    for login, (full_name, title, group, description) in TEACHERS.items():
        key = db.create_account(login, teacher_hash, "teacher", full_name=full_name).user_key
        courses[login] = db.create_course(title, description, key, [groups[group]])
    teacher_key = db.account_by_login(TEACHER[0])[0].user_key
    student_hash = hash_password(STUDENT_PASSWORD)
    stamps: list[int] = []  # id попыток по порядку — потом разнесём по неделе
    for login, paths in STUDENTS.items():
        full_name, group = NAMES[login]
        key = db.create_account(login, student_hash, "student", full_name=full_name,
                                group_id=groups[group]).user_key
        for qid, name in zip(order, paths, strict=False):
            if name is None:
                continue
            history: list[Evaluation] = []
            for kind in PATHS[name][:MAX_ATTEMPTS]:
                e = evaluations.get((qid, kind))
                if e is None:
                    continue
                saved = db.save_attempt(key, qid, 1, e, MODEL)
                stamps.append(saved.attempt_id)
                history.append(e)
                if is_final(len(history), e):
                    break

    # даты: попытки за последнюю неделю, по порядку; заявки на проверку — вместе с попыткой
    start = datetime.now(UTC) - timedelta(days=7)
    step = timedelta(days=7) / max(len(stamps), 1)
    with db.conn:
        for n, attempt_id in enumerate(stamps):
            at = (start + step * n).isoformat(timespec="seconds")
            db.conn.execute("UPDATE attempts SET created_at = ? WHERE id = ?", (at, attempt_id))
            db.conn.execute("UPDATE teacher_reviews SET created_at = ? WHERE attempt_id = ?",
                            (at, attempt_id))

    db.add_course_question(Question.model_validate(DRAFT), "manual", teacher_key,
                           courses[TEACHER[0]])

    reviews = db.pending_reviews_count()
    db.close()
    print(f"Демо-база: {path}")
    print(f"  группы: {', '.join(GROUPS)}; студентов: {len(STUDENTS)}, попыток: {len(stamps)}, "
          f"ждут проверки: {reviews}")
    print("  черновик «Двоичная куча» в курсе «Структуры данных» (проверить и опубликовать)")
    print("Вход в веб:")
    for login, (full_name, title, group, _) in TEACHERS.items():
        print(f"  преподаватель {full_name}: {login} / {TEACHER_PASSWORD} — курс «{title}», {group}")
    for group in GROUPS:
        logins = [login for login, (_, g) in NAMES.items() if g == group]
        print(f"  студенты {group}: {', '.join(logins)} / {STUDENT_PASSWORD}")
    print("Запуск: DATABASE_PATH=data/demo.db python -m api")


if __name__ == "__main__":
    main()
