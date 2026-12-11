"""Хранилище на SQLite (D3-1): пользователи, попытки, оценки, проверки преподавателя.
Веб (D5-11): учётные записи, сессии входа и вопросы, добавленные преподавателем.

Приватность:
- Telegram ID не хранится: вместо него user_key = HMAC-SHA256(секрет, id). Секрет
  лежит вне базы (PSEUDONYM_SECRET в .env или файл рядом с базой), поэтому по одной
  базе ID не восстановить перебором.
- Студент веб-интерфейса — случайный идентификатор сессии из cookie; в базе тоже только
  HMAC от него (с префиксом «web:», чтобы не пересечься с числовыми Telegram ID).
- Учётная запись веба (D5-11): логин и хеш пароля (scrypt, считает api.auth); сам пароль
  не хранится. Сессия входа — хеш токена из cookie, сам токен есть только у браузера.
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
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from core.models import Evaluation, LectureSource, Question

log = logging.getLogger(__name__)

SCHEMA_VERSION = 5  # 2: teacher_reviews.new_grade5 (D3-3); 3: лекции (D3-7);
                    # 4: самопроверка студента (D5-10); 5: вход и вопросы преподавателя (D5-11)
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
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,               -- SHA-256 токена из cookie
    account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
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
    updated_at TEXT NOT NULL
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
    """Учётная запись веба (D5-11)."""

    account_id: int
    login: str
    role: str  # student | teacher
    user_key: str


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

    def _migrate(self) -> None:
        """База, созданная прошлой версией: CREATE IF NOT EXISTS не добавит новые колонки."""
        columns = {r["name"] for r in self.conn.execute("PRAGMA table_info(teacher_reviews)")}
        if "new_grade5" not in columns:
            self.conn.execute("ALTER TABLE teacher_reviews ADD COLUMN new_grade5 INTEGER")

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

    def create_account(
        self, login: str, password_hash: str, role: str, user_key: str | None = None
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
                "INSERT INTO accounts (login, password_hash, user_key, role, created_at) "
                "VALUES (?, ?, ?, ?, ?)", (login, password_hash, user_key, role, _now()),
            ).lastrowid
        return Account(account_id, login, role, user_key)

    def account_by_login(self, login: str) -> tuple[Account, str] | None:
        """Учётная запись и хеш пароля; None — нет такого логина."""
        r = self.conn.execute(
            "SELECT id, login, role, user_key, password_hash FROM accounts WHERE login = ?",
            (login,)).fetchone()
        if r is None:
            return None
        return Account(r["id"], r["login"], r["role"], r["user_key"]), r["password_hash"]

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
            "SELECT a.id, a.login, a.role, a.user_key FROM sessions s "
            "JOIN accounts a ON a.id = s.account_id WHERE s.token_hash = ? AND s.expires_at > ?",
            (self._token_hash(token), _now())).fetchone()
        return Account(r["id"], r["login"], r["role"], r["user_key"]) if r else None

    def delete_session(self, token: str) -> None:
        self.conn.execute("DELETE FROM sessions WHERE token_hash = ?", (self._token_hash(token),))

    # ------------------------------------------------------------------ вопросы преподавателя (D5-11)

    def add_course_question(
        self, q: Question, source: str, created_by: str | None, status: str = "draft"
    ) -> None:
        if status not in QUESTION_STATUSES:
            raise ValueError(f"неизвестный статус вопроса: {status}")
        self.conn.execute(
            "INSERT INTO course_questions (id, status, source, data, created_by, created_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (q.id, status, source, q.model_dump_json(), created_by, _now(), _now()))

    def update_course_question(self, q: Question) -> bool:
        return self.conn.execute(
            "UPDATE course_questions SET data = ?, updated_at = ? WHERE id = ?",
            (q.model_dump_json(), _now(), q.id)).rowcount > 0

    def set_course_question_status(self, question_id: str, status: str) -> bool:
        if status not in QUESTION_STATUSES:
            raise ValueError(f"неизвестный статус вопроса: {status}")
        return self.conn.execute(
            "UPDATE course_questions SET status = ?, updated_at = ? WHERE id = ?",
            (status, _now(), question_id)).rowcount > 0

    def course_question(self, question_id: str) -> CourseQuestionInfo | None:
        r = self.conn.execute(
            "SELECT * FROM course_questions WHERE id = ?", (question_id,)).fetchone()
        return self._course_info(r) if r else None

    def course_questions(self) -> list[CourseQuestionInfo]:
        rows = self.conn.execute("SELECT * FROM course_questions ORDER BY created_at, id")
        return [self._course_info(r) for r in rows]

    def published_questions(self) -> dict[str, Question]:
        """Опубликованные вопросы преподавателя — их видят студенты в вебе и в боте."""
        rows = self.conn.execute(
            "SELECT data FROM course_questions WHERE status = 'published' "
            "ORDER BY created_at, id")
        return {(q := Question.model_validate_json(r["data"])).id: q for r in rows}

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
                                  r["source"], r["created_at"], r["updated_at"])

    @staticmethod
    def _practice_info(r: sqlite3.Row) -> PracticeSetInfo:
        return PracticeSetInfo(r["id"], r["topic"], r["source_kind"], r["source_title"],
                               json.loads(r["links"]), r["created_at"], r["questions"])

    def _transaction(self):
        return _Transaction(self.conn)


class _Transaction:
    """BEGIN IMMEDIATE … COMMIT/ROLLBACK (соединение в autocommit-режиме)."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> None:
        self.conn.execute("BEGIN IMMEDIATE")

    def __exit__(self, exc_type, exc, tb) -> None:
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
