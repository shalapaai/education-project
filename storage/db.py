"""Хранилище на SQLite (D3-1): пользователи, попытки, оценки, проверки преподавателя.
Веб (D5-11): учётные записи, сессии входа и вопросы, добавленные преподавателем.
Курсы и группы (D5-12): у каждого преподавателя свои курсы, вопрос адресован группам.

Приватность:
- Telegram ID не хранится: вместо него user_key = HMAC-SHA256(секрет, id). Секрет
  лежит вне базы (PSEUDONYM_SECRET в .env или файл рядом с базой), поэтому по одной
  базе ID не восстановить перебором.
- Студент веб-интерфейса — случайный идентификатор сессии из cookie; в базе тоже только
  HMAC от него (с префиксом «web:», чтобы не пересечься с числовыми Telegram ID).
- Учётная запись веба (D5-11): логин и хеш пароля (scrypt, считает api.auth); сам пароль
  не хранится. Сессия входа — хеш токена из cookie, сам токен есть только у браузера.
  ФИО и группа (D5-12) хранятся в accounts и в попытки не попадают: там только user_key.
- Чтобы отправить студенту исправленную оценку (D3-3), нужен chat_id. Он хранится
  только в строке ожидающей проверки и стирается, когда проверка завершена.

Запросы синхронные: SQLite на локальном диске отвечает за доли миллисекунды,
это не блокирует бота заметно.
"""
import hashlib
import hmac
import json
import logging
import secrets
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from core.models import Evaluation, LectureSource, Question

log = logging.getLogger(__name__)

SCHEMA_VERSION = 6  # 2: teacher_reviews.new_grade5 (D3-3); 3: лекции (D3-7);
                    # 4: самопроверка студента (D5-10); 5: вход и вопросы преподавателя (D5-11);
                    # 6: курсы, группы, ФИО (D5-12)
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_key   TEXT PRIMARY KEY,               -- HMAC от Telegram ID
    role       TEXT NOT NULL DEFAULT 'student',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS attempts (
    id          INTEGER PRIMARY KEY,
    user_key    TEXT NOT NULL REFERENCES users(user_key),
    question_id TEXT NOT NULL,
    cycle       INTEGER NOT NULL,              -- номер прохода вопроса этим студентом
    attempt_no  INTEGER NOT NULL,              -- номер попытки внутри цикла, с 1
    answer      TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (user_key, question_id, cycle, attempt_no)
);

CREATE TABLE IF NOT EXISTS evaluations (
    attempt_id   INTEGER PRIMARY KEY REFERENCES attempts(id),
    score        REAL NOT NULL,
    grade5       INTEGER NOT NULL,
    verdict      TEXT NOT NULL,
    needs_review INTEGER NOT NULL,
    model        TEXT NOT NULL,
    data         TEXT NOT NULL                 -- Evaluation целиком, JSON
);

CREATE TABLE IF NOT EXISTS teacher_reviews (
    id             INTEGER PRIMARY KEY,
    attempt_id     INTEGER NOT NULL UNIQUE REFERENCES attempts(id),
    status         TEXT NOT NULL DEFAULT 'pending',  -- pending | agreed | changed | commented
    reasons        TEXT NOT NULL,                     -- почему ответ попал на проверку
    reviewer_key   TEXT,
    new_score      REAL,
    new_grade5     INTEGER,                           -- оценка преподавателя 1–5 (D3-3)
    comment        TEXT,
    notify_chat_id INTEGER,                           -- только пока проверка не завершена
    created_at     TEXT NOT NULL,
    resolved_at    TEXT
);

CREATE TABLE IF NOT EXISTS lectures (
    id          INTEGER PRIMARY KEY,
    topic       TEXT NOT NULL,                 -- Question.topic: лекция идёт в RAG этой темы
    filename    TEXT NOT NULL,
    text        TEXT NOT NULL,
    uploaded_by TEXT REFERENCES users(user_key),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lecture_chunks (
    lecture_id INTEGER NOT NULL REFERENCES lectures(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    text       TEXT NOT NULL,
    PRIMARY KEY (lecture_id, idx)
);

-- Самопроверка (D5-10): вопросы, которые модель составила для одного студента по его
-- лекции или открытым источникам. Отдельно от вопросов курса: не попадают в статистику,
-- проверку и выгрузку преподавателя. Сам файл лекции не хранится — только фрагменты,
-- на которых основаны вопросы (внутри Question.material).
CREATE TABLE IF NOT EXISTS practice_sets (
    id           INTEGER PRIMARY KEY,
    user_key     TEXT NOT NULL REFERENCES users(user_key),
    topic        TEXT NOT NULL,
    source_kind  TEXT NOT NULL,                -- lecture | wiki | model
    source_title TEXT NOT NULL,
    links        TEXT NOT NULL DEFAULT '[]',   -- JSON: ссылки на открытые источники
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS practice_questions (
    set_id INTEGER NOT NULL REFERENCES practice_sets(id) ON DELETE CASCADE,
    idx    INTEGER NOT NULL,                   -- номер вопроса в наборе, с 1
    data   TEXT NOT NULL,                      -- Question целиком, JSON
    PRIMARY KEY (set_id, idx)
);

CREATE TABLE IF NOT EXISTS practice_attempts (
    id         INTEGER PRIMARY KEY,
    set_id     INTEGER NOT NULL REFERENCES practice_sets(id) ON DELETE CASCADE,
    idx        INTEGER NOT NULL,
    cycle      INTEGER NOT NULL,
    attempt_no INTEGER NOT NULL,
    model      TEXT NOT NULL,
    data       TEXT NOT NULL,                  -- Evaluation целиком, JSON
    created_at TEXT NOT NULL,
    UNIQUE (set_id, idx, cycle, attempt_no)
);

-- Вход в веб (D5-11). user_key — тот же псевдоним, что в attempts: логин в попытки не
-- попадает. Роль задаётся при регистрации; преподаватель — только по коду приглашения.
CREATE TABLE IF NOT EXISTS accounts (
    id            INTEGER PRIMARY KEY,
    login         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    user_key      TEXT NOT NULL UNIQUE REFERENCES users(user_key),
    role          TEXT NOT NULL,               -- student | teacher
    created_at    TEXT NOT NULL,
    full_name     TEXT NOT NULL DEFAULT '',    -- ФИО (D5-12)
    group_id      INTEGER REFERENCES study_groups(id)  -- группа студента (D5-12)
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,               -- SHA-256 токена из cookie
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);

-- Учебные группы (D5-12): общий список, его ведут преподаватели. Студент выбирает свою.
CREATE TABLE IF NOT EXISTS study_groups (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE COLLATE NOCASE,  -- «ПС-21»
    created_by TEXT REFERENCES users(user_key),
    created_at TEXT NOT NULL
);

-- Курсы (D5-12): у каждого преподавателя свои, чужие он не видит и не правит.
-- Группы курса — кому по умолчанию видны его вопросы; нет групп — всем студентам.
CREATE TABLE IF NOT EXISTS courses (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    owner_key   TEXT REFERENCES users(user_key),
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS course_groups (
    course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
    group_id  INTEGER NOT NULL REFERENCES study_groups(id),
    PRIMARY KEY (course_id, group_id)
);

-- Вопросы курса, которые преподаватель добавил в вебе (D5-11). Вопросы из YAML живут в
-- data/questions/ и сюда не попадают. Студенты видят только опубликованные.
CREATE TABLE IF NOT EXISTS course_questions (
    id         TEXT PRIMARY KEY,               -- Question.id
    status     TEXT NOT NULL DEFAULT 'draft',  -- draft | published
    source     TEXT NOT NULL DEFAULT 'manual', -- manual | lecture | wiki | model
    data       TEXT NOT NULL,                  -- Question целиком, JSON
    created_by TEXT REFERENCES users(user_key),
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    course_id  INTEGER REFERENCES courses(id)  -- D5-12
);

-- Кому адресован вопрос (D5-12). Нет строк — как у курса.
CREATE TABLE IF NOT EXISTS question_groups (
    question_id TEXT NOT NULL REFERENCES course_questions(id) ON DELETE CASCADE,
    group_id    INTEGER NOT NULL REFERENCES study_groups(id),
    PRIMARY KEY (question_id, group_id)
);

CREATE INDEX IF NOT EXISTS attempts_by_user ON attempts (user_key, question_id, cycle);
CREATE INDEX IF NOT EXISTS practice_sets_by_user ON practice_sets (user_key);
CREATE INDEX IF NOT EXISTS reviews_by_status ON teacher_reviews (status);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def load_secret(configured: str | None, db_path: Path) -> bytes:
    """Секрет псевдонимизации: из .env, иначе из файла рядом с базой (создаётся один раз)."""
    if configured:
        return configured.encode()
    path = db_path.with_name(db_path.name + ".secret")
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(secrets.token_hex(32), encoding="utf-8")
        path.chmod(0o600)
        log.warning("PSEUDONYM_SECRET не задан — создан %s. Не теряй его: без него "
                    "студенты получат новые псевдонимы", path)
    return path.read_text(encoding="utf-8").strip().encode()


@dataclass(frozen=True)
class ReviewItem:
    """Ответ в очереди на проверку."""

    review_id: int
    reasons: str
    user_key: str
    question_id: str
    attempt_no: int
    evaluation: Evaluation
    remaining: int  # сколько всего ждёт проверки, включая этот


@dataclass(frozen=True)
class ResolvedReview:
    """Итог проверки — что сообщить студенту."""

    review_id: int
    status: str
    question_id: str
    old_grade5: int
    old_score: float
    new_grade5: int | None
    comment: str | None
    chat_id: int | None  # куда отправить; в базе уже стёрт


REVIEW_STATUSES = ("agreed", "changed", "commented")


@dataclass(frozen=True)
class LectureInfo:
    lecture_id: int
    topic: str
    filename: str
    chars: int
    chunks: int
    created_at: str


@dataclass(frozen=True)
class AttemptReview:
    """Проверка попытки преподавателем — для студента в веб-интерфейсе."""

    status: str  # pending | agreed | changed | commented
    new_grade5: int | None
    comment: str | None


@dataclass(frozen=True)
class PracticeSetInfo:
    """Набор самопроверки (D5-10)."""

    set_id: int
    topic: str
    source_kind: str  # lecture | wiki | model
    source_title: str
    links: list[str]
    created_at: str
    questions: int


@dataclass(frozen=True)
class Account:
    """Учётная запись веба (D5-11); ФИО и группа — D5-12."""

    account_id: int
    login: str
    role: str  # student | teacher
    user_key: str
    full_name: str = ""
    group_id: int | None = None
    group: str | None = None  # название группы


@dataclass(frozen=True)
class GroupInfo:
    """Учебная группа (D5-12)."""

    group_id: int
    name: str
    students: int


@dataclass(frozen=True)
class StudentInfo:
    """Студент группы и его ответы на общий курс и курсы одного преподавателя (D5-12)."""

    login: str
    full_name: str
    questions: int  # на сколько вопросов отвечал
    attempts: int
    avg_score: float | None
    last_at: str | None


@dataclass(frozen=True)
class CourseInfo:
    """Курс преподавателя (D5-12)."""

    course_id: int
    title: str
    description: str
    owner_key: str | None
    owner_name: str  # ФИО преподавателя
    group_ids: list[int]  # кому по умолчанию видны вопросы; пусто — всем
    questions: int
    published: int


class GroupExists(ValueError):
    """Группа с таким названием уже есть."""


class GroupInUse(ValueError):
    """Группу нельзя удалить: в ней студенты или ей адресованы курсы и вопросы."""


class AccountExists(ValueError):
    """Логин уже занят."""


QUESTION_STATUSES = ("draft", "published")


@dataclass(frozen=True)
class CourseQuestionInfo:
    """Вопрос, добавленный преподавателем в вебе (D5-11)."""

    question: Question
    status: str  # draft | published
    source: str  # manual | lecture | wiki | model
    created_at: str
    updated_at: str
    course_id: int | None = None
    group_ids: list[int] = field(default_factory=list)  # пусто — как у курса


@dataclass(frozen=True)
class SavedAttempt:
    attempt_id: int
    attempt_no: int
    review_id: int | None


class Storage:
    def __init__(self, path: Path | str, secret: bytes) -> None:
        if not secret:
            raise ValueError("пустой секрет псевдонимизации")
        self._secret = secret
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.executescript(SCHEMA)
        self._migrate()
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _columns(self, table: str) -> set[str]:
        return {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self) -> None:
        """База, созданная прошлой версией: CREATE IF NOT EXISTS не добавит новые колонки."""
        if "new_grade5" not in self._columns("teacher_reviews"):
            self.conn.execute("ALTER TABLE teacher_reviews ADD COLUMN new_grade5 INTEGER")
        accounts = self._columns("accounts")
        if "full_name" not in accounts:
            self.conn.execute("ALTER TABLE accounts ADD COLUMN full_name TEXT NOT NULL DEFAULT ''")
        if "group_id" not in accounts:
            self.conn.execute("ALTER TABLE accounts ADD COLUMN group_id INTEGER "
                              "REFERENCES study_groups(id)")
        if "course_id" not in self._columns("course_questions"):
            self.conn.execute("ALTER TABLE course_questions ADD COLUMN course_id INTEGER "
                              "REFERENCES courses(id)")
        # вопросы из D5-11 были без курса: каждому автору — курс «Мои вопросы», открытый всем
        authors = [r[0] for r in self.conn.execute(
            "SELECT DISTINCT created_by FROM course_questions WHERE course_id IS NULL")]
        for author in authors:
            course_id = self.conn.execute(
                "INSERT INTO courses (title, owner_key, created_at) VALUES (?, ?, ?)",
                ("Мои вопросы", author, _now())).lastrowid
            self.conn.execute(
                "UPDATE course_questions SET course_id = ? WHERE course_id IS NULL "
                "AND created_by IS ?", (course_id, author))
        self.conn.execute("CREATE INDEX IF NOT EXISTS questions_by_course "
                          "ON course_questions (course_id)")
        self.conn.execute("CREATE INDEX IF NOT EXISTS accounts_by_group ON accounts (group_id)")

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------------ пользователи

    def user_key(self, telegram_id: int) -> str:
        return hmac.new(self._secret, str(telegram_id).encode(), hashlib.sha256).hexdigest()[:32]

    def web_user_key(self, session_id: str) -> str:
        """Псевдоним студента веб-интерфейса (D5-9); сам идентификатор сессии не хранится."""
        return hmac.new(self._secret, f"web:{session_id}".encode(),
                        hashlib.sha256).hexdigest()[:32]

    def ensure_web_user(self, session_id: str) -> str:
        key = self.web_user_key(session_id)
        self.conn.execute(
            "INSERT INTO users (user_key, role, created_at) VALUES (?, 'student', ?) "
            "ON CONFLICT (user_key) DO NOTHING", (key, _now()))
        return key

    def ensure_user(self, telegram_id: int, role: str = "student") -> str:
        key = self.user_key(telegram_id)
        self.conn.execute(
            "INSERT INTO users (user_key, role, created_at) VALUES (?, ?, ?) "
            "ON CONFLICT (user_key) DO UPDATE SET role = excluded.role",
            (key, role, _now()),
        )
        return key

    # ------------------------------------------------------------------ попытки

    def next_cycle(self, user_key: str, question_id: str) -> int:
        """Номер нового прохода вопроса (предыдущие циклы остаются в истории)."""
        row = self.conn.execute(
            "SELECT MAX(cycle) FROM attempts WHERE user_key = ? AND question_id = ?",
            (user_key, question_id),
        ).fetchone()
        return (row[0] or 0) + 1

    def cycle_history(self, user_key: str, question_id: str, cycle: int) -> list[Evaluation]:
        rows = self.conn.execute(
            "SELECT e.data FROM attempts a JOIN evaluations e ON e.attempt_id = a.id "
            "WHERE a.user_key = ? AND a.question_id = ? AND a.cycle = ? ORDER BY a.attempt_no",
            (user_key, question_id, cycle),
        ).fetchall()
        return [Evaluation.model_validate_json(r["data"]) for r in rows]

    def cycle_reviews(
        self, user_key: str, question_id: str, cycle: int
    ) -> dict[int, AttemptReview]:
        """Проверки попыток цикла: номер попытки → статус, оценка и комментарий."""
        rows = self.conn.execute(
            "SELECT a.attempt_no, r.status, r.new_grade5, r.comment FROM attempts a "
            "JOIN teacher_reviews r ON r.attempt_id = a.id "
            "WHERE a.user_key = ? AND a.question_id = ? AND a.cycle = ?",
            (user_key, question_id, cycle),
        ).fetchall()
        return {r["attempt_no"]: AttemptReview(r["status"], r["new_grade5"], r["comment"])
                for r in rows}

    def latest_cycle(self, user_key: str, question_id: str) -> tuple[int, list[Evaluation]] | None:
        """Последний цикл по вопросу с его попытками; None — студент ещё не отвечал."""
        cycle = self.next_cycle(user_key, question_id) - 1
        if cycle == 0:
            return None
        return cycle, self.cycle_history(user_key, question_id, cycle)

    def save_attempt(
        self,
        user_key: str,
        question_id: str,
        cycle: int,
        evaluation: Evaluation,
        model: str,
        chat_id: int | None = None,
        allow_review: bool = True,
    ) -> SavedAttempt:
        """Попытка, её оценка и (если нужен флаг) заявка на проверку — одной транзакцией.

        allow_review=False — попытки преподавателя в очередь проверки не попадают."""
        with self._transaction():
            attempt_no = self.conn.execute(
                "SELECT COUNT(*) FROM attempts WHERE user_key = ? AND question_id = ? "
                "AND cycle = ?", (user_key, question_id, cycle),
            ).fetchone()[0] + 1
            attempt_id = self.conn.execute(
                "INSERT INTO attempts (user_key, question_id, cycle, attempt_no, answer, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_key, question_id, cycle, attempt_no, evaluation.answer, _now()),
            ).lastrowid
            self.conn.execute(
                "INSERT INTO evaluations (attempt_id, score, grade5, verdict, needs_review, "
                "model, data) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (attempt_id, evaluation.score, evaluation.grade5, evaluation.verdict,
                 int(evaluation.needs_review), model, evaluation.model_dump_json()),
            )
            review_id = None
            if evaluation.needs_review and allow_review:
                review_id = self.conn.execute(
                    "INSERT INTO teacher_reviews (attempt_id, reasons, notify_chat_id, "
                    "created_at) VALUES (?, ?, ?, ?)",
                    (attempt_id, "; ".join(evaluation.review_reasons), chat_id, _now()),
                ).lastrowid
        return SavedAttempt(attempt_id, attempt_no, review_id)

    def question_summary(self) -> dict[str, dict[str, float]]:
        """Сводка по вопросам — только ответы студентов (попытки преподавателя не считаем)."""
        rows = self.conn.execute(
            "SELECT a.question_id, COUNT(DISTINCT a.user_key) AS students, "
            "COUNT(*) AS attempts, AVG(e.score) AS avg_score, "
            "AVG(e.verdict = 'полный') AS full_share "
            "FROM attempts a JOIN evaluations e ON e.attempt_id = a.id "
            "JOIN users u ON u.user_key = a.user_key WHERE u.role = 'student' "
            "GROUP BY a.question_id"
        ).fetchall()
        return {r["question_id"]: dict(r) for r in rows}

    def student_histories(self, question_id: str) -> dict[str, list[Evaluation]]:
        """Все попытки каждого студента по вопросу, по порядку (для сводки D3-4)."""
        rows = self.conn.execute(
            "SELECT a.user_key, e.data FROM attempts a "
            "JOIN evaluations e ON e.attempt_id = a.id "
            "JOIN users u ON u.user_key = a.user_key "
            "WHERE a.question_id = ? AND u.role = 'student' ORDER BY a.id",
            (question_id,),
        ).fetchall()
        result: dict[str, list[Evaluation]] = {}
        for r in rows:
            result.setdefault(r["user_key"], []).append(Evaluation.model_validate_json(r["data"]))
        return result

    def students_count(self) -> int:
        """Студенты, у которых есть хотя бы одна оценённая попытка."""
        return self.conn.execute(
            "SELECT COUNT(DISTINCT a.user_key) FROM attempts a "
            "JOIN users u ON u.user_key = a.user_key WHERE u.role = 'student'"
        ).fetchone()[0]

    # ------------------------------------------------------------------ проверка (D3-3)

    def next_review(self, after_id: int = 0) -> ReviewItem | None:
        """Самый старый непроверенный ответ с id больше after_id (after_id — «пропустить»)."""
        row = self.conn.execute(
            "SELECT r.id, r.reasons, a.user_key, a.question_id, a.attempt_no, e.data "
            "FROM teacher_reviews r JOIN attempts a ON a.id = r.attempt_id "
            "JOIN evaluations e ON e.attempt_id = a.id "
            "WHERE r.status = 'pending' AND r.id > ? ORDER BY r.id LIMIT 1",
            (after_id,),
        ).fetchone()
        if row is None:
            return None
        return ReviewItem(
            review_id=row["id"], reasons=row["reasons"], user_key=row["user_key"],
            question_id=row["question_id"], attempt_no=row["attempt_no"],
            evaluation=Evaluation.model_validate_json(row["data"]),
            remaining=self.pending_reviews_count(),
        )

    def resolve_review(
        self,
        review_id: int,
        reviewer_key: str,
        status: str,
        new_grade5: int | None = None,
        comment: str | None = None,
    ) -> ResolvedReview | None:
        """Закрыть заявку. None — её уже закрыли (например, другой преподаватель)."""
        if status not in REVIEW_STATUSES:
            raise ValueError(f"неизвестный статус проверки: {status}")
        if new_grade5 is not None and not 1 <= new_grade5 <= 5:
            raise ValueError("оценка — от 1 до 5")
        with self._transaction():
            row = self.conn.execute(
                "SELECT r.notify_chat_id, a.question_id, e.grade5, e.score "
                "FROM teacher_reviews r JOIN attempts a ON a.id = r.attempt_id "
                "JOIN evaluations e ON e.attempt_id = a.id "
                "WHERE r.id = ? AND r.status = 'pending'",
                (review_id,),
            ).fetchone()
            if row is None:
                return None
            self.conn.execute(
                "UPDATE teacher_reviews SET status = ?, reviewer_key = ?, new_grade5 = ?, "
                "comment = ?, notify_chat_id = NULL, resolved_at = ? WHERE id = ?",
                (status, reviewer_key, new_grade5, comment, _now(), review_id),
            )
        return ResolvedReview(
            review_id=review_id, status=status, question_id=row["question_id"],
            old_grade5=row["grade5"], old_score=row["score"], new_grade5=new_grade5,
            comment=comment, chat_id=row["notify_chat_id"],
        )

    # ------------------------------------------------------------------ лекции (D3-7)

    def add_lecture(
        self, topic: str, filename: str, text: str, chunks: list[str], uploaded_by: str | None
    ) -> int:
        with self._transaction():
            lecture_id = self.conn.execute(
                "INSERT INTO lectures (topic, filename, text, uploaded_by, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (topic, filename, text, uploaded_by, _now()),
            ).lastrowid
            self.conn.executemany(
                "INSERT INTO lecture_chunks (lecture_id, idx, text) VALUES (?, ?, ?)",
                [(lecture_id, i, c) for i, c in enumerate(chunks)],
            )
        return lecture_id

    def lectures(self) -> list[LectureInfo]:
        rows = self.conn.execute(
            "SELECT l.id, l.topic, l.filename, LENGTH(l.text) AS chars, l.created_at, "
            "(SELECT COUNT(*) FROM lecture_chunks c WHERE c.lecture_id = l.id) AS chunks "
            "FROM lectures l ORDER BY l.topic, l.id"
        ).fetchall()
        return [LectureInfo(r["id"], r["topic"], r["filename"], r["chars"], r["chunks"],
                            r["created_at"]) for r in rows]

    def lecture_sources(self, topic: str) -> list[LectureSource]:
        """Лекции темы с фрагментами — источник для RAG (D3-8)."""
        lectures = self.conn.execute(
            "SELECT id, filename FROM lectures WHERE topic = ? ORDER BY id", (topic,)
        ).fetchall()
        return [
            LectureSource(title=lec["filename"], chunks=[r["text"] for r in self.conn.execute(
                "SELECT text FROM lecture_chunks WHERE lecture_id = ? ORDER BY idx",
                (lec["id"],))])
            for lec in lectures
        ]

    def delete_lecture(self, lecture_id: int) -> bool:
        return self.conn.execute(
            "DELETE FROM lectures WHERE id = ?", (lecture_id,)).rowcount > 0

    def pending_reviews_count(self) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM teacher_reviews WHERE status = 'pending'"
        ).fetchone()[0]

    # ------------------------------------------------------------------ самопроверка (D5-10)

    def create_practice_set(
        self, user_key: str, topic: str, source_kind: str, source_title: str,
        links: list[str], questions: list[Question],
    ) -> int:
        with self._transaction():
            set_id = self.conn.execute(
                "INSERT INTO practice_sets (user_key, topic, source_kind, source_title, links, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (user_key, topic, source_kind, source_title, json.dumps(links), _now()),
            ).lastrowid
            self.conn.executemany(
                "INSERT INTO practice_questions (set_id, idx, data) VALUES (?, ?, ?)",
                [(set_id, i, q.model_dump_json()) for i, q in enumerate(questions, start=1)],
            )
        return set_id

    def practice_sets(self, user_key: str) -> list[PracticeSetInfo]:
        rows = self.conn.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM practice_questions q WHERE q.set_id = s.id) "
            "AS questions FROM practice_sets s WHERE s.user_key = ? ORDER BY s.id DESC",
            (user_key,),
        ).fetchall()
        return [self._practice_info(r) for r in rows]

    def practice_set(
        self, user_key: str, set_id: int
    ) -> tuple[PracticeSetInfo, list[Question]] | None:
        """Набор с вопросами; None — нет такого или он чужой."""
        row = self.conn.execute(
            "SELECT s.*, (SELECT COUNT(*) FROM practice_questions q WHERE q.set_id = s.id) "
            "AS questions FROM practice_sets s WHERE s.id = ? AND s.user_key = ?",
            (set_id, user_key),
        ).fetchone()
        if row is None:
            return None
        questions = self.conn.execute(
            "SELECT data FROM practice_questions WHERE set_id = ? ORDER BY idx", (set_id,)
        ).fetchall()
        return (self._practice_info(row),
                [Question.model_validate_json(q["data"]) for q in questions])

    def practice_sets_today(self, user_key: str) -> int:
        return self.conn.execute(
            "SELECT COUNT(*) FROM practice_sets WHERE user_key = ? AND created_at >= ?",
            (user_key, _now()[:10]),
        ).fetchone()[0]

    def delete_practice_set(self, user_key: str, set_id: int) -> bool:
        return self.conn.execute(
            "DELETE FROM practice_sets WHERE id = ? AND user_key = ?", (set_id, user_key)
        ).rowcount > 0

    def practice_next_cycle(self, set_id: int, idx: int) -> int:
        row = self.conn.execute(
            "SELECT MAX(cycle) FROM practice_attempts WHERE set_id = ? AND idx = ?",
            (set_id, idx),
        ).fetchone()
        return (row[0] or 0) + 1

    def practice_history(self, set_id: int, idx: int, cycle: int) -> list[Evaluation]:
        rows = self.conn.execute(
            "SELECT data FROM practice_attempts WHERE set_id = ? AND idx = ? AND cycle = ? "
            "ORDER BY attempt_no", (set_id, idx, cycle),
        ).fetchall()
        return [Evaluation.model_validate_json(r["data"]) for r in rows]

    def save_practice_attempt(
        self, set_id: int, idx: int, cycle: int, evaluation: Evaluation, model: str
    ) -> int:
        with self._transaction():
            attempt_no = self.conn.execute(
                "SELECT COUNT(*) FROM practice_attempts WHERE set_id = ? AND idx = ? "
                "AND cycle = ?", (set_id, idx, cycle),
            ).fetchone()[0] + 1
            self.conn.execute(
                "INSERT INTO practice_attempts (set_id, idx, cycle, attempt_no, model, data, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (set_id, idx, cycle, attempt_no, model, evaluation.model_dump_json(), _now()),
            )
        return attempt_no

    # ------------------------------------------------------------------ вход (D5-11)

    @staticmethod
    def _token_hash(token: str) -> str:
        # токен — 256 случайных бит: перебор не грозит, хватает простого хеша
        return hashlib.sha256(token.encode()).hexdigest()

    _ACCOUNT_SQL = (
        "SELECT a.id, a.login, a.role, a.user_key, a.full_name, a.group_id, g.name AS grp, "
        "a.password_hash FROM accounts a LEFT JOIN study_groups g ON g.id = a.group_id")

    @staticmethod
    def _account(r: sqlite3.Row) -> Account:
        return Account(r["id"], r["login"], r["role"], r["user_key"], r["full_name"],
                       r["group_id"], r["grp"])

    def create_account(
        self, login: str, password_hash: str, role: str, user_key: str | None = None,
        full_name: str = "", group_id: int | None = None,
    ) -> Account:
        """Новая учётная запись. user_key — продолжить историю анонимного веб-студента
        (если у этого псевдонима ещё нет учётной записи); иначе — новый псевдоним."""
        if role not in ("student", "teacher"):
            raise ValueError(f"неизвестная роль: {role}")
        with self._transaction():
            if self.conn.execute("SELECT 1 FROM accounts WHERE login = ?", (login,)).fetchone():
                raise AccountExists(login)
            if user_key is not None and self.conn.execute(
                    "SELECT 1 FROM accounts WHERE user_key = ?", (user_key,)).fetchone():
                user_key = None
            if user_key is None:
                user_key = secrets.token_hex(16)
            self.conn.execute(
                "INSERT INTO users (user_key, role, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT (user_key) DO UPDATE SET role = excluded.role",
                (user_key, role, _now()))
            account_id = self.conn.execute(
                "INSERT INTO accounts (login, password_hash, user_key, role, created_at, "
                "full_name, group_id) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (login, password_hash, user_key, role, _now(), full_name, group_id),
            ).lastrowid
        return self.account(account_id)

    def account(self, account_id: int) -> Account:
        return self._account(self.conn.execute(
            self._ACCOUNT_SQL + " WHERE a.id = ?", (account_id,)).fetchone())

    def account_by_login(self, login: str) -> tuple[Account, str] | None:
        """Учётная запись и хеш пароля; None — нет такого логина."""
        r = self.conn.execute(self._ACCOUNT_SQL + " WHERE a.login = ?", (login,)).fetchone()
        if r is None:
            return None
        return self._account(r), r["password_hash"]

    def update_profile(self, account_id: int, full_name: str, group_id: int | None) -> Account:
        """ФИО и группа (D5-12)."""
        self.conn.execute("UPDATE accounts SET full_name = ?, group_id = ? WHERE id = ?",
                          (full_name, group_id, account_id))
        return self.account(account_id)

    def has_web_user(self, user_key: str) -> bool:
        return self.conn.execute(
            "SELECT 1 FROM users WHERE user_key = ?", (user_key,)).fetchone() is not None

    def create_session(self, account_id: int, token: str, expires_at: str) -> None:
        with self._transaction():
            self.conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_now(),))
            self.conn.execute(
                "INSERT INTO sessions (token_hash, account_id, expires_at) VALUES (?, ?, ?)",
                (self._token_hash(token), account_id, expires_at))

    def session_account(self, token: str) -> Account | None:
        r = self.conn.execute(
            self._ACCOUNT_SQL + " JOIN sessions s ON s.account_id = a.id "
            "WHERE s.token_hash = ? AND s.expires_at > ?",
            (self._token_hash(token), _now())).fetchone()
        return self._account(r) if r else None

    def delete_session(self, token: str) -> None:
        self.conn.execute("DELETE FROM sessions WHERE token_hash = ?", (self._token_hash(token),))

    # ------------------------------------------------------------------ группы (D5-12)

    def create_group(self, name: str, created_by: str | None) -> GroupInfo:
        """Новая группа; «пс-21» и «ПС-21» — одна (NOCASE в SQLite не знает кириллицу)."""
        with self._transaction():
            taken = {r[0].casefold() for r in self.conn.execute("SELECT name FROM study_groups")}
            if name.casefold() in taken:
                raise GroupExists(name)
            group_id = self.conn.execute(
                "INSERT INTO study_groups (name, created_by, created_at) VALUES (?, ?, ?)",
                (name, created_by, _now())).lastrowid
        return GroupInfo(group_id, name, 0)

    def groups(self) -> list[GroupInfo]:
        rows = self.conn.execute(
            "SELECT g.id, g.name, (SELECT COUNT(*) FROM accounts a WHERE a.group_id = g.id "
            "AND a.role = 'student') AS students FROM study_groups g ORDER BY g.name")
        return [GroupInfo(r["id"], r["name"], r["students"]) for r in rows]

    def group(self, group_id: int) -> GroupInfo | None:
        return next((g for g in self.groups() if g.group_id == group_id), None)

    def unknown_groups(self, group_ids: list[int]) -> list[int]:
        known = {g.group_id for g in self.groups()}
        return [g for g in group_ids if g not in known]

    def delete_group(self, group_id: int) -> bool:
        """Только пустую и ни к чему не привязанную: иначе вопрос, адресованный одной этой
        группе, после удаления стал бы виден всем."""
        with self._transaction():
            for sql in ("SELECT 1 FROM accounts WHERE group_id = ?",
                        "SELECT 1 FROM course_groups WHERE group_id = ?",
                        "SELECT 1 FROM question_groups WHERE group_id = ?"):
                if self.conn.execute(sql, (group_id,)).fetchone():
                    raise GroupInUse(group_id)
            return self.conn.execute(
                "DELETE FROM study_groups WHERE id = ?", (group_id,)).rowcount > 0

    def group_students(self, group_id: int, owner_key: str) -> list[StudentInfo]:
        """Студенты группы и их ответы: на общий курс (вопросы из YAML) и на курсы этого
        преподавателя. Ответы на курсы других преподавателей не в счёт."""
        rows = self.conn.execute(
            "SELECT a.login, a.full_name, COUNT(w.question_id) AS attempts, "
            "COUNT(DISTINCT w.question_id) AS questions, AVG(w.score) AS avg_score, "
            "MAX(w.created_at) AS last_at FROM accounts a LEFT JOIN ("
            "  SELECT t.user_key, t.question_id, t.created_at, e.score FROM attempts t "
            "  JOIN evaluations e ON e.attempt_id = t.id "
            "  LEFT JOIN course_questions q ON q.id = t.question_id "
            "  LEFT JOIN courses c ON c.id = q.course_id "
            "  WHERE q.id IS NULL OR c.owner_key = ?"
            ") w ON w.user_key = a.user_key "
            "WHERE a.group_id = ? AND a.role = 'student' GROUP BY a.id "
            "ORDER BY a.full_name COLLATE NOCASE, a.login", (owner_key, group_id))
        return [StudentInfo(r["login"], r["full_name"], r["questions"], r["attempts"],
                            r["avg_score"], r["last_at"]) for r in rows]

    # ------------------------------------------------------------------ курсы (D5-12)

    def create_course(
        self, title: str, description: str, owner_key: str | None, group_ids: list[int]
    ) -> int:
        with self._transaction():
            course_id = self.conn.execute(
                "INSERT INTO courses (title, description, owner_key, created_at) "
                "VALUES (?, ?, ?, ?)", (title, description, owner_key, _now())).lastrowid
            self._set_course_groups(course_id, group_ids)
        return course_id

    def update_course(
        self, course_id: int, title: str, description: str, group_ids: list[int]
    ) -> None:
        with self._transaction():
            self.conn.execute("UPDATE courses SET title = ?, description = ? WHERE id = ?",
                              (title, description, course_id))
            self._set_course_groups(course_id, group_ids)

    def _set_course_groups(self, course_id: int, group_ids: list[int]) -> None:
        self.conn.execute("DELETE FROM course_groups WHERE course_id = ?", (course_id,))
        self.conn.executemany("INSERT INTO course_groups (course_id, group_id) VALUES (?, ?)",
                              [(course_id, g) for g in dict.fromkeys(group_ids)])

    def courses(self, owner_key: str | None = None) -> list[CourseInfo]:
        """Курсы одного преподавателя или все (owner_key=None)."""
        where, args = ("WHERE c.owner_key = ?", (owner_key,)) if owner_key else ("", ())
        rows = self.conn.execute(
            "SELECT c.*, COALESCE((SELECT full_name FROM accounts a "
            "WHERE a.user_key = c.owner_key), '') AS owner_name, "
            "(SELECT GROUP_CONCAT(group_id) FROM course_groups g WHERE g.course_id = c.id) "
            "AS group_ids, (SELECT COUNT(*) FROM course_questions q WHERE q.course_id = c.id) "
            "AS questions, (SELECT COUNT(*) FROM course_questions q WHERE q.course_id = c.id "
            f"AND q.status = 'published') AS published FROM courses c {where} ORDER BY c.id",
            args)
        return [CourseInfo(r["id"], r["title"], r["description"], r["owner_key"],
                           r["owner_name"], _ids(r["group_ids"]), r["questions"],
                           r["published"]) for r in rows]

    def course(self, course_id: int) -> CourseInfo | None:
        return next((c for c in self.courses() if c.course_id == course_id), None)

    def delete_course(self, course_id: int) -> bool:
        """Только пустой курс — вопросы удаляет или переносит вызывающий."""
        if self.conn.execute("SELECT 1 FROM course_questions WHERE course_id = ?",
                             (course_id,)).fetchone():
            raise ValueError("в курсе есть вопросы")
        return self.conn.execute("DELETE FROM courses WHERE id = ?", (course_id,)).rowcount > 0

    # ------------------------------------------------------------------ вопросы преподавателя (D5-11)

    _QUESTION_SQL = (
        "SELECT q.*, (SELECT GROUP_CONCAT(group_id) FROM question_groups g "
        "WHERE g.question_id = q.id) AS group_ids FROM course_questions q")

    def add_course_question(
        self, q: Question, source: str, created_by: str | None, course_id: int | None = None,
        status: str = "draft", group_ids: list[int] = (),
    ) -> None:
        if status not in QUESTION_STATUSES:
            raise ValueError(f"неизвестный статус вопроса: {status}")
        with self._transaction():
            self.conn.execute(
                "INSERT INTO course_questions (id, status, source, data, created_by, created_at, "
                "updated_at, course_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (q.id, status, source, q.model_dump_json(), created_by, _now(), _now(),
                 course_id))
            self._set_question_groups(q.id, group_ids)

    def update_course_question(self, q: Question, course_id: int | None = None) -> bool:
        """Новая версия вопроса; course_id — перенести в другой курс."""
        return self.conn.execute(
            "UPDATE course_questions SET data = ?, updated_at = ?, "
            "course_id = COALESCE(?, course_id) WHERE id = ?",
            (q.model_dump_json(), _now(), course_id, q.id)).rowcount > 0

    def set_question_groups(self, question_id: str, group_ids: list[int]) -> None:
        """Кому адресован вопрос; пусто — как у курса. Можно менять и после ответов."""
        with self._transaction():
            self._set_question_groups(question_id, group_ids)
            self.conn.execute("UPDATE course_questions SET updated_at = ? WHERE id = ?",
                              (_now(), question_id))

    def _set_question_groups(self, question_id: str, group_ids: list[int]) -> None:
        self.conn.execute("DELETE FROM question_groups WHERE question_id = ?", (question_id,))
        self.conn.executemany(
            "INSERT INTO question_groups (question_id, group_id) VALUES (?, ?)",
            [(question_id, g) for g in dict.fromkeys(group_ids)])

    def set_course_question_status(self, question_id: str, status: str) -> bool:
        if status not in QUESTION_STATUSES:
            raise ValueError(f"неизвестный статус вопроса: {status}")
        return self.conn.execute(
            "UPDATE course_questions SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), question_id)).rowcount > 0

    def course_question(self, question_id: str) -> CourseQuestionInfo | None:
        r = self.conn.execute(self._QUESTION_SQL + " WHERE q.id = ?", (question_id,)).fetchone()
        return self._course_info(r) if r else None

    def course_questions(
        self, owner_key: str | None = None, status: str | None = None
    ) -> list[CourseQuestionInfo]:
        """Вопросы всех курсов или курсов одного преподавателя; status — только такие."""
        where, args = [], []
        if owner_key is not None:
            where.append("q.course_id IN (SELECT id FROM courses WHERE owner_key = ?)")
            args.append(owner_key)
        if status is not None:
            where.append("q.status = ?")
            args.append(status)
        sql = self._QUESTION_SQL + (" WHERE " + " AND ".join(where) if where else "")
        rows = self.conn.execute(sql + " ORDER BY q.course_id, q.created_at, q.id", args)
        return [self._course_info(r) for r in rows]

    def published_questions(self) -> dict[str, Question]:
        """Все опубликованные вопросы преподавателей — для поиска по id (бот, статистика).
        Кому что показывать — visible_questions."""
        return {i.question.id: i.question for i in self.course_questions(status="published")}

    def visible_questions(self, group_id: int | None) -> list[CourseQuestionInfo]:
        """Опубликованные вопросы, которые видит студент группы group_id (D5-12).

        Кому виден вопрос: его группы, если заданы; иначе группы курса; нет и их — всем.
        group_id=None — студент без группы и Telegram-бот: только вопросы для всех."""
        rows = self.conn.execute(
            self._QUESTION_SQL + " WHERE q.status = 'published' AND CASE "
            "WHEN EXISTS (SELECT 1 FROM question_groups g WHERE g.question_id = q.id) "
            "THEN EXISTS (SELECT 1 FROM question_groups g WHERE g.question_id = q.id "
            "             AND g.group_id = :g) "
            "WHEN EXISTS (SELECT 1 FROM course_groups g WHERE g.course_id = q.course_id) "
            "THEN EXISTS (SELECT 1 FROM course_groups g WHERE g.course_id = q.course_id "
            "             AND g.group_id = :g) "
            "ELSE 1 END ORDER BY q.course_id, q.created_at, q.id", {"g": group_id})
        return [self._course_info(r) for r in rows]

    def student_attempts(self, question_id: str) -> int:
        """Попытки студентов по вопросу (попытки преподавателя не считаются)."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM attempts a JOIN users u ON u.user_key = a.user_key "
            "WHERE a.question_id = ? AND u.role = 'student'", (question_id,)).fetchone()[0]

    def delete_course_question(self, question_id: str) -> bool:
        """Удалить вопрос вместе с попытками преподавателя. Вопрос, на который уже
        отвечали студенты, удалять нельзя — это проверяет вызывающий (student_attempts)."""
        with self._transaction():
            ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM attempts WHERE question_id = ?", (question_id,))]
            for table, column in (("teacher_reviews", "attempt_id"),
                                  ("evaluations", "attempt_id"), ("attempts", "id")):
                self.conn.executemany(f"DELETE FROM {table} WHERE {column} = ?",
                                      [(i,) for i in ids])
            return self.conn.execute(
                "DELETE FROM course_questions WHERE id = ?", (question_id,)).rowcount > 0

    @staticmethod
    def _course_info(r: sqlite3.Row) -> CourseQuestionInfo:
        return CourseQuestionInfo(Question.model_validate_json(r["data"]), r["status"],
                                  r["source"], r["created_at"], r["updated_at"],
                                  r["course_id"], _ids(r["group_ids"]))

    @staticmethod
    def _practice_info(r: sqlite3.Row) -> PracticeSetInfo:
        return PracticeSetInfo(r["id"], r["topic"], r["source_kind"], r["source_title"],
                               json.loads(r["links"]), r["created_at"], r["questions"])

    def _transaction(self):
        return _Transaction(self.conn)


def _ids(joined: str | None) -> list[int]:
    """GROUP_CONCAT(id) → список id по возрастанию."""
    return sorted(int(x) for x in joined.split(",")) if joined else []


class _Transaction:
    """BEGIN IMMEDIATE … COMMIT/ROLLBACK (соединение в autocommit-режиме)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
